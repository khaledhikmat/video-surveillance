"""Integration tests for the full ADK Workflow HITL pause, SQLite restart survival, and resume."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from google.adk.apps import App, ResumabilityConfig
from google.adk.runners import Runner
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types

from app.agent import build_video_detection_workflow
from app.describer import set_describer_callable
from app.detectors import set_detector_callable
from app.schemas import (
    ClearOrSkippedOutput,
    DetectorResult,
    DetectorSpec,
    InferenceInput,
    ResolvedInferenceContext,
    WebhookDispatchSummary,
)
from app.tools import set_http_client_factory, sign_webhook_payload


def _make_mock_backend_and_webhooks(
    *,
    camera_paused: bool = False,
    camera_enabled: bool = True,
    fail_first_webhook_attempt: bool = False,
) -> tuple[httpx.MockTransport, dict[str, Any]]:
    """Builds an httpx.MockTransport simulating configuration-backend + tenant webhook receivers."""
    state: dict[str, Any] = {
        "registered_detections": [],
        "webhook_calls": [],
        "delivery_logs": [],
        "webhook_attempts_seen": 0,
    }
    webhook_secret = "super-secret-hmac-key"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        path = request.url.path

        # Configuration-backend calls must include X-API-Key
        if url.startswith("http://config-backend.test"):
            assert request.headers.get("X-API-Key") == "test-internal-key"

            if request.method == "GET" and path.endswith("/inference-config"):
                return httpx.Response(
                    200,
                    json={
                        "tenant_id": "tenant-acme",
                        "camera_id": "cam-1",
                        "camera_name": "Lobby North",
                        "camera_location": "Main Floor Entrance",
                        "enabled": camera_enabled,
                        "is_paused": camera_paused,
                        "paused_until": "2099-01-01T00:00:00Z" if camera_paused else None,
                        "detectors": [
                            {
                                "key": "firearm",
                                "display_name": "Firearm",
                                "prompt_instructions": "Detect firearms.",
                                "threshold": 0.70,
                                "abort_on_detect": True,
                            },
                            {
                                "key": "fire",
                                "display_name": "Fire",
                                "prompt_instructions": "Detect fire.",
                                "threshold": 0.70,
                                "abort_on_detect": True,
                            },
                        ],
                    },
                )

            if request.method == "POST" and path == "/api/v1/detections":
                body = json.loads(request.content.decode("utf-8"))
                state["registered_detections"].append(body)
                return httpx.Response(201, json=body)

            if request.method == "GET" and path == "/api/v1/tenants/tenant-acme/webhooks":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": "wh-match",
                            "tenant_id": "tenant-acme",
                            "name": "SOC Primary",
                            "url": "http://webhook.test/primary",
                            "secret": webhook_secret,
                            "detector_keys": ["firearm"],
                            "enabled": True,
                        },
                        {
                            "id": "wh-other-detector",
                            "tenant_id": "tenant-acme",
                            "name": "Fire Only",
                            "url": "http://webhook.test/fire-only",
                            "secret": "other-secret",
                            "detector_keys": ["fire"],
                            "enabled": True,
                        },
                        {
                            "id": "wh-disabled",
                            "tenant_id": "tenant-acme",
                            "name": "Disabled Hook",
                            "url": "http://webhook.test/disabled",
                            "secret": "disabled-secret",
                            "detector_keys": [],
                            "enabled": False,
                        },
                    ],
                )

            if request.method == "POST" and path.endswith("/webhook-deliveries"):
                body = json.loads(request.content.decode("utf-8"))
                state["delivery_logs"].append(body)
                return httpx.Response(201, json={"ok": True})

            return httpx.Response(404, json={"detail": f"Unmocked config path: {path}"})

        # Tenant webhook receiver
        if url.startswith("http://webhook.test"):
            state["webhook_attempts_seen"] += 1
            raw_bytes = request.content
            state["webhook_calls"].append(
                {
                    "url": url,
                    "signature": request.headers.get("X-VideoDetector-Signature"),
                    "raw_bytes": raw_bytes,
                    "json": json.loads(raw_bytes.decode("utf-8")),
                }
            )
            if fail_first_webhook_attempt and state["webhook_attempts_seen"] == 1:
                return httpx.Response(503, text="temporary outage")
            return httpx.Response(200, text='{"received":true}')

        return httpx.Response(404, text=f"Unexpected URL: {url}")

    return httpx.MockTransport(handler), state


@pytest.mark.asyncio
async def test_workflow_hitl_confirm_dispatches_signed_webhook_across_restart(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
):
    """Full ADK workflow pause -> SQLite reload -> resume approved=True -> HMAC webhook + delivery audit."""
    monkeypatch.setenv("CONFIG_BACKEND_URL", "http://config-backend.test")
    monkeypatch.setenv("INTERNAL_SERVICE_API_KEY", "test-internal-key")
    monkeypatch.setenv("EVIDENCE_DIR", str(tmp_path / "evidence"))
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://localhost:8000")
    monkeypatch.setenv("WEBHOOK_RETRY_BASE_DELAY_SEC", "0.0")

    transport, mock_state = _make_mock_backend_and_webhooks(fail_first_webhook_attempt=True)
    set_http_client_factory(lambda: httpx.AsyncClient(transport=transport))

    async def fake_detector(
        spec: DetectorSpec,
        mp4_bytes: bytes,
        ctx: ResolvedInferenceContext,
    ) -> DetectorResult:
        if spec.key == "firearm":
            return DetectorResult(
                detector_key="firearm",
                detected=True,
                confidence=0.92,
                timestamp_sec=2.0,
                bounding_box=[100, 150, 600, 550],
                summary="Confirmed firearm in lobby.",
            )
        return DetectorResult(detector_key=spec.key, detected=False, confidence=0.03)

    set_detector_callable(fake_detector)

    async def fake_describer(ev, frame_bytes, mp4_bytes, mode):
        assert frame_bytes[:2] == b"\xff\xd8"
        assert mp4_bytes is None
        assert mode == "frame_only"
        assert ev.camera_location == "Main Floor Entrance"
        return "Detailed triage brief: individual in black coat aiming a handgun near lobby turnstile."

    set_describer_callable(fake_describer)

    db_path = str(tmp_path / "adk_sessions.db")
    workflow = build_video_detection_workflow()
    adk_app = App(
        root_agent=workflow,
        name="app",
        resumability_config=ResumabilityConfig(is_resumable=True),
    )

    # Phase 1: Initial inference run -> should extract frame, register pending detection, and PAUSE
    session_svc_1 = SqliteSessionService(db_path=db_path)
    runner_1 = Runner(app=adk_app, session_service=session_svc_1, auto_create_session=True)

    inp = InferenceInput(
        tenant_id="tenant-acme",
        camera_id="cam-1",
        appliance_id="app-worker-1",
        clip_path=str(synthetic_mp4_path),
        clip_filename=synthetic_mp4_path.name,
    )

    paused_interrupt_id = None
    paused_invocation_id = None
    async for ev in runner_1.run_async(
        user_id="inference-service",
        session_id="sess-confirm-1",
        new_message=types.Content(role="user", parts=[types.Part.from_text(text=inp.model_dump_json())]),
    ):
        if ev.long_running_tool_ids:
            paused_interrupt_id = next(iter(ev.long_running_tool_ids))
            paused_invocation_id = ev.invocation_id

    assert paused_interrupt_id is not None and paused_interrupt_id.startswith("review_det-")
    assert paused_invocation_id is not None
    assert len(mock_state["registered_detections"]) == 1
    reg = mock_state["registered_detections"][0]
    assert reg["status"] == "pending_review"
    assert reg["interrupt_id"] == paused_interrupt_id
    assert reg["adk_session_id"] == "sess-confirm-1"
    assert reg["adk_invocation_id"] == paused_invocation_id
    assert "Detailed triage brief:" in reg["description"]
    # Evidence JPEG frame was actually extracted by ffmpeg
    frame_file = tmp_path / "evidence" / f"{reg['id']}.jpg"
    assert frame_file.exists() and frame_file.stat().st_size > 100
    assert frame_file.read_bytes()[:2] == b"\xff\xd8"
    # Zero webhooks fired while paused!
    assert len(mock_state["webhook_calls"]) == 0

    # Phase 2: Simulate process restart with a fresh SqliteSessionService + Runner on the same DB
    session_svc_2 = SqliteSessionService(db_path=db_path)
    runner_2 = Runner(app=adk_app, session_service=session_svc_2, auto_create_session=False)

    resume_msg = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id=paused_interrupt_id,
                    name="adk_request_input",
                    response={
                        "approved": True,
                        "reviewer": "soc-analyst@acme.com",
                        "notes": "Verified weapon on camera",
                    },
                )
            )
        ],
    )

    summary_out: WebhookDispatchSummary | None = None
    async for ev in runner_2.run_async(
        user_id="inference-service",
        session_id="sess-confirm-1",
        invocation_id=paused_invocation_id,
        new_message=resume_msg,
    ):
        if isinstance(ev.output, dict) and ev.output.get("status") in {"confirmed", "dismissed"}:
            summary_out = WebhookDispatchSummary.model_validate(ev.output)

    assert summary_out is not None
    assert summary_out.status == "confirmed"
    assert summary_out.detection_id == reg["id"]
    assert len(summary_out.deliveries) == 1
    assert summary_out.deliveries[0].webhook_id == "wh-match"
    assert summary_out.deliveries[0].status == "success"
    assert summary_out.deliveries[0].attempts == 2  # retried after 503

    # Only matching enabled webhook received POSTs (2 attempts due to simulated 503 then 200)
    assert len(mock_state["webhook_calls"]) == 2
    assert all(c["url"] == "http://webhook.test/primary" for c in mock_state["webhook_calls"])

    # Verify exact HMAC-SHA256 signature and frozen payload contract
    call = mock_state["webhook_calls"][-1]
    expected_sig = sign_webhook_payload("super-secret-hmac-key", call["raw_bytes"])
    assert call["signature"] == expected_sig
    payload = call["json"]
    assert payload["event"] == "detection.confirmed"
    assert payload["detection_id"] == reg["id"]
    assert payload["tenant_id"] == "tenant-acme"
    assert payload["camera_id"] == "cam-1"
    assert payload["camera_name"] == "Lobby North"
    assert payload["detector_key"] == "firearm"
    assert "Detailed triage brief:" in payload["description"]
    assert payload["reviewed_by"] == "soc-analyst@acme.com"
    assert payload["frame_url"].startswith("http://localhost:8000/api/v1/evidence/")
    assert payload["clip_url"].startswith("http://localhost:8000/api/v1/evidence/")

    # Delivery audit logged back to configuration-backend
    assert len(mock_state["delivery_logs"]) == 1
    assert mock_state["delivery_logs"][0]["webhook_id"] == "wh-match"
    assert mock_state["delivery_logs"][0]["status"] == "success"
    assert mock_state["delivery_logs"][0]["attempts"] == 2


@pytest.mark.asyncio
async def test_workflow_hitl_dismiss_skips_webhooks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
):
    """Resuming a paused ADK workflow with approved=False dismisses without calling any webhook."""
    monkeypatch.setenv("CONFIG_BACKEND_URL", "http://config-backend.test")
    monkeypatch.setenv("INTERNAL_SERVICE_API_KEY", "test-internal-key")
    monkeypatch.setenv("EVIDENCE_DIR", str(tmp_path / "evidence"))

    transport, mock_state = _make_mock_backend_and_webhooks()
    set_http_client_factory(lambda: httpx.AsyncClient(transport=transport))

    async def fake_detector(
        spec: DetectorSpec,
        mp4_bytes: bytes,
        ctx: ResolvedInferenceContext,
    ) -> DetectorResult:
        if spec.key == "firearm":
            return DetectorResult(
                detector_key="firearm",
                detected=True,
                confidence=0.81,
                timestamp_sec=1.0,
                summary="Possible toy prop.",
            )
        return DetectorResult(detector_key=spec.key, detected=False, confidence=0.01)

    set_detector_callable(fake_detector)

    async def fake_describer_dismiss(ev, frame_bytes, mp4_bytes, mode):
        return "Appears to be a curved umbrella handle held at waist height."

    set_describer_callable(fake_describer_dismiss)

    db_path = str(tmp_path / "adk_sessions_dismiss.db")
    adk_app = App(
        root_agent=build_video_detection_workflow(),
        name="app",
        resumability_config=ResumabilityConfig(is_resumable=True),
    )
    svc = SqliteSessionService(db_path=db_path)
    runner = Runner(app=adk_app, session_service=svc, auto_create_session=True)

    inp = InferenceInput(
        tenant_id="tenant-acme",
        camera_id="cam-1",
        clip_path=str(synthetic_mp4_path),
        clip_filename=synthetic_mp4_path.name,
    )

    paused_interrupt_id = None
    paused_invocation_id = None
    async for ev in runner.run_async(
        user_id="inference-service",
        session_id="sess-dismiss-1",
        new_message=types.Content(role="user", parts=[types.Part.from_text(text=inp.model_dump_json())]),
    ):
        if ev.long_running_tool_ids:
            paused_interrupt_id = next(iter(ev.long_running_tool_ids))
            paused_invocation_id = ev.invocation_id

    assert paused_interrupt_id is not None

    resume_msg = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id=paused_interrupt_id,
                    name="adk_request_input",
                    response={
                        "approved": False,
                        "reviewer": "soc-analyst@acme.com",
                        "notes": "False positive - umbrella handle",
                    },
                )
            )
        ],
    )

    summary_out: WebhookDispatchSummary | None = None
    async for ev in runner.run_async(
        user_id="inference-service",
        session_id="sess-dismiss-1",
        invocation_id=paused_invocation_id,
        new_message=resume_msg,
    ):
        if isinstance(ev.output, dict) and ev.output.get("status") in {"confirmed", "dismissed"}:
            summary_out = WebhookDispatchSummary.model_validate(ev.output)

    assert summary_out is not None
    assert summary_out.status == "dismissed"
    assert summary_out.deliveries == []
    assert len(mock_state["webhook_calls"]) == 0
    assert len(mock_state["delivery_logs"]) == 0


@pytest.mark.asyncio
async def test_workflow_skips_paused_camera(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
):
    """Paused camera routes load_config_node -> finish_clear_node with status='skipped'."""
    monkeypatch.setenv("CONFIG_BACKEND_URL", "http://config-backend.test")
    monkeypatch.setenv("INTERNAL_SERVICE_API_KEY", "test-internal-key")
    monkeypatch.setenv("EVIDENCE_DIR", str(tmp_path / "evidence"))

    transport, mock_state = _make_mock_backend_and_webhooks(camera_paused=True)
    set_http_client_factory(lambda: httpx.AsyncClient(transport=transport))

    detector_invoked = False

    async def should_not_run(spec, mp4_bytes, ctx):
        nonlocal detector_invoked
        detector_invoked = True
        return DetectorResult(detector_key=spec.key, detected=False, confidence=0.0)

    set_detector_callable(should_not_run)

    adk_app = App(
        root_agent=build_video_detection_workflow(),
        name="app",
        resumability_config=ResumabilityConfig(is_resumable=True),
    )
    svc = SqliteSessionService(db_path=str(tmp_path / "paused.db"))
    runner = Runner(app=adk_app, session_service=svc, auto_create_session=True)

    inp = InferenceInput(
        tenant_id="tenant-acme",
        camera_id="cam-1",
        clip_path=str(synthetic_mp4_path),
    )

    clear_out: ClearOrSkippedOutput | None = None
    async for ev in runner.run_async(
        user_id="inference-service",
        session_id="sess-paused-1",
        new_message=types.Content(role="user", parts=[types.Part.from_text(text=inp.model_dump_json())]),
    ):
        if isinstance(ev.output, dict) and ev.output.get("status") in {"clear", "skipped"}:
            clear_out = ClearOrSkippedOutput.model_validate(ev.output)

    assert detector_invoked is False
    assert clear_out is not None
    assert clear_out.status == "skipped"
    assert clear_out.reason == "camera_paused"
    assert len(mock_state["registered_detections"]) == 0


@pytest.mark.asyncio
async def test_workflow_no_abort_co_detections_fan_out_matching_webhooks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
):
    """In no_abort mode, co-detected threats produce one unified review and dispatch webhooks matching any detected key."""
    monkeypatch.setenv("CONFIG_BACKEND_URL", "http://config-backend.test")
    monkeypatch.setenv("INTERNAL_SERVICE_API_KEY", "test-internal-key")
    monkeypatch.setenv("EVIDENCE_DIR", str(tmp_path / "evidence"))
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://localhost:8000")
    monkeypatch.setenv("DETECTION_EXECUTION_MODE", "no_abort")
    monkeypatch.setenv("WEBHOOK_RETRY_BASE_DELAY_SEC", "0.0")

    transport, mock_state = _make_mock_backend_and_webhooks()
    set_http_client_factory(lambda: httpx.AsyncClient(transport=transport))

    async def both_trigger(
        spec: DetectorSpec,
        mp4_bytes: bytes,
        ctx: ResolvedInferenceContext,
    ) -> DetectorResult:
        if spec.key == "firearm":
            return DetectorResult(
                detector_key="firearm",
                detected=True,
                confidence=0.93,
                timestamp_sec=1.5,
                bounding_box=[100, 100, 500, 500],
                summary="Handgun visible.",
            )
        return DetectorResult(
            detector_key="fire",
            detected=True,
            confidence=0.84,
            timestamp_sec=2.2,
            summary="Smoke and flames visible in background.",
        )

    set_detector_callable(both_trigger)

    seen_co_detections: list[str] = []

    async def capture_describer(ev, frame_bytes, mp4_bytes, mode):
        seen_co_detections.extend(d.detector_key for d in ev.matched_detections)
        return "Both firearm and fire observed in lobby scene."

    set_describer_callable(capture_describer)

    adk_app = App(
        root_agent=build_video_detection_workflow(),
        name="app",
        resumability_config=ResumabilityConfig(is_resumable=True),
    )
    svc = SqliteSessionService(db_path=str(tmp_path / "no_abort.db"))
    runner = Runner(app=adk_app, session_service=svc, auto_create_session=True)

    inp = InferenceInput(
        tenant_id="tenant-acme",
        camera_id="cam-1",
        appliance_id="app-worker-1",
        clip_path=str(synthetic_mp4_path),
        clip_filename=synthetic_mp4_path.name,
    )

    paused_interrupt_id = None
    paused_invocation_id = None
    async for ev in runner.run_async(
        user_id="inference-service",
        session_id="sess-no-abort-1",
        new_message=types.Content(role="user", parts=[types.Part.from_text(text=inp.model_dump_json())]),
    ):
        if ev.long_running_tool_ids:
            paused_interrupt_id = next(iter(ev.long_running_tool_ids))
            paused_invocation_id = ev.invocation_id

    assert paused_interrupt_id is not None
    assert seen_co_detections == ["firearm", "fire"]
    assert len(mock_state["registered_detections"]) == 1
    reg = mock_state["registered_detections"][0]
    assert reg["detector_key"] == "firearm"
    assert [d["detector_key"] for d in reg["matched_detections_json"]] == ["firearm", "fire"]

    # Confirm review -> BOTH wh-match (firearm) AND wh-other-detector (fire) should fire!
    resume_msg = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id=paused_interrupt_id,
                    name="adk_request_input",
                    response={
                        "approved": True,
                        "reviewer": "operator@acme.com",
                        "notes": "Confirmed both threats",
                    },
                )
            )
        ],
    )
    summary_out: WebhookDispatchSummary | None = None
    async for ev in runner.run_async(
        user_id="inference-service",
        session_id="sess-no-abort-1",
        invocation_id=paused_invocation_id,
        new_message=resume_msg,
    ):
        if isinstance(ev.output, dict) and ev.output.get("status") == "confirmed":
            summary_out = WebhookDispatchSummary.model_validate(ev.output)

    assert summary_out is not None
    assert len(summary_out.deliveries) == 2
    urls_called = {c["url"] for c in mock_state["webhook_calls"]}
    assert urls_called == {"http://webhook.test/primary", "http://webhook.test/fire-only"}
    for call in mock_state["webhook_calls"]:
        assert call["json"]["matched_detectors"] == ["firearm", "fire"]
        assert len(call["json"]["matched_detections"]) == 2
