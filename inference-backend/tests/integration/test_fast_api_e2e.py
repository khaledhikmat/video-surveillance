"""FastAPI end-to-end integration tests with a real 5-second synthetic ffmpeg MP4 clip."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import ASGITransport

from app.app_utils.services import reset_session_service_cache
from app.fast_api_app import app as fastapi_app
from app.tools import set_http_client_factory, sign_webhook_payload


def _build_mock_transport() -> tuple[httpx.MockTransport, dict[str, Any]]:
    records: dict[str, Any] = {
        "detections": [],
        "webhooks_sent": [],
        "deliveries_logged": [],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        path = request.url.path

        if url.startswith("http://config-backend.test"):
            assert request.headers.get("X-API-Key") == "e2e-secret-key"

            if request.method == "GET" and path.endswith("/inference-config"):
                return httpx.Response(
                    200,
                    json={
                        "tenant_id": "tenant-acme",
                        "camera_id": "cam-e2e",
                        "camera_name": "Main Entrance",
                        "enabled": True,
                        "is_paused": False,
                        "paused_until": None,
                        "detectors": [
                            {
                                "key": "firearm",
                                "display_name": "Firearm",
                                "prompt_instructions": "Detect firearms.",
                                "threshold": 0.70,
                                "abort_on_detect": True,
                            },
                            {
                                "key": "crowd",
                                "display_name": "Crowd",
                                "prompt_instructions": "Detect crowd surges.",
                                "threshold": 0.70,
                                "abort_on_detect": True,
                            },
                        ],
                    },
                )

            if request.method == "POST" and path == "/api/v1/detections":
                body = json.loads(request.content.decode("utf-8"))
                records["detections"].append(body)
                return httpx.Response(201, json=body)

            if request.method == "GET" and path == "/api/v1/tenants/tenant-acme/webhooks":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": "wh-e2e",
                            "tenant_id": "tenant-acme",
                            "name": "Local Echo",
                            "url": "http://echo-webhook.test/hook",
                            "secret": "e2e-wh-secret",
                            "detector_keys": [],
                            "enabled": True,
                        }
                    ],
                )

            if request.method == "POST" and path.endswith("/webhook-deliveries"):
                body = json.loads(request.content.decode("utf-8"))
                records["deliveries_logged"].append(body)
                return httpx.Response(201, json={"ok": True})

            return httpx.Response(404, json={"detail": path})

        if url == "http://echo-webhook.test/hook":
            records["webhooks_sent"].append(
                {
                    "signature": request.headers.get("X-VideoDetector-Signature"),
                    "raw": request.content,
                    "json": json.loads(request.content.decode("utf-8")),
                }
            )
            return httpx.Response(200, text="ok")

        return httpx.Response(404, text=url)

    return httpx.MockTransport(handler), records


@pytest.mark.asyncio
async def test_fastapi_e2e_infer_frame_evidence_and_review_resume(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
):
    """Verifies /api/v1/health, X-API-Key auth, /api/v1/infer with real MP4, /api/v1/evidence, and /api/v1/reviews/{id}/decision."""
    evidence_dir = tmp_path / "evidence"
    session_db = tmp_path / "e2e_sessions.db"

    monkeypatch.setenv("CONFIG_BACKEND_URL", "http://config-backend.test")
    monkeypatch.setenv("INTERNAL_SERVICE_API_KEY", "e2e-secret-key")
    monkeypatch.setenv("EVIDENCE_DIR", str(evidence_dir))
    monkeypatch.setenv("SESSION_SERVICE_URI", f"sqlite+aiosqlite:///{session_db}")
    monkeypatch.setenv("MOCK_INFERENCE", "true")
    monkeypatch.setenv("DETECTOR_MODEL", "gemini-helium")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://localhost:8000")
    monkeypatch.setenv("WEBHOOK_RETRY_BASE_DELAY_SEC", "0.0")

    reset_session_service_cache()
    if hasattr(fastapi_app.state, "runner"):
        delattr(fastapi_app.state, "runner")

    transport, records = _build_mock_transport()
    set_http_client_factory(lambda: httpx.AsyncClient(transport=transport))

    async with httpx.AsyncClient(
        transport=ASGITransport(app=fastapi_app),
        base_url="http://testserver",
    ) as client:
        # 1. Health endpoint
        health_resp = await client.get("/api/v1/health")
        assert health_resp.status_code == 200
        health_data = health_resp.json()
        assert health_data["status"] == "ok"
        assert health_data["model"] == "gemini-helium"
        assert health_data["description_model"] == "gemini-helium"
        assert health_data["description_mode"] == "frame_only"
        assert health_data["detection_execution_mode"] == "respect_detector"
        assert health_data["mock_mode"] is True

        # 2. Auth enforcement on /api/v1/infer
        unauth = await client.post(
            "/api/v1/infer",
            data={"tenant_id": "tenant-acme", "camera_id": "cam-e2e"},
            files={"file": ("synthetic_5s_firearm.mp4", synthetic_mp4_path.read_bytes(), "video/mp4")},
        )
        assert unauth.status_code == 401

        # 3. Authenticated /api/v1/infer with real 5s synthetic MP4 triggering firearm mock
        infer_resp = await client.post(
            "/api/v1/infer",
            headers={"X-API-Key": "e2e-secret-key"},
            data={
                "tenant_id": "tenant-acme",
                "camera_id": "cam-e2e",
                "appliance_id": "manual-upload",
                "captured_at": "2026-12-27T18:00:00Z",
            },
            files={"file": ("synthetic_5s_firearm.mp4", synthetic_mp4_path.read_bytes(), "video/mp4")},
        )
        assert infer_resp.status_code == 200, infer_resp.text
        infer_data = infer_resp.json()
        assert infer_data["status"] == "pending_review"
        assert infer_data["detector_key"] == "firearm"
        assert infer_data["confidence"] >= 0.70
        assert infer_data["detection_id"].startswith("det-")
        assert infer_data["frame_url"].startswith("/api/v1/evidence/")
        assert infer_data["clip_url"].startswith("/api/v1/evidence/")
        assert infer_data["description"]
        assert "[MOCK/frame_only]" in infer_data["description"]
        assert infer_data["description_mode"] == "frame_only"
        assert infer_data["adk_session_id"]
        assert infer_data["interrupt_id"] == f"review_{infer_data['detection_id']}"
        assert len(records["detections"]) == 1
        assert records["detections"][0]["description"] == infer_data["description"]

        # 4. Serve extracted JPEG evidence frame & saved MP4 clip
        frame_resp = await client.get(infer_data["frame_url"])
        assert frame_resp.status_code == 200
        assert frame_resp.headers["content-type"].startswith("image/jpeg")
        assert frame_resp.content[:2] == b"\xff\xd8"

        clip_resp = await client.get(infer_data["clip_url"])
        assert clip_resp.status_code == 200
        assert len(clip_resp.content) == synthetic_mp4_path.stat().st_size

        # 5. Path traversal protection on /api/v1/evidence/{filename}
        traversal_resp = await client.get("/api/v1/evidence/..%2Fpyproject.toml")
        assert traversal_resp.status_code in {400, 404}
        dotdot_resp = await client.get("/api/v1/evidence/..secret.jpg")
        assert dotdot_resp.status_code == 400

        # 6. Auth enforcement on /api/v1/reviews/{id}/decision
        unauth_review = await client.post(
            f"/api/v1/reviews/{infer_data['detection_id']}/decision",
            json={
                "approved": True,
                "reviewer": "admin@acme.com",
                "notes": "Confirmed",
                "adk_session_id": infer_data["adk_session_id"],
                "interrupt_id": infer_data["interrupt_id"],
            },
        )
        assert unauth_review.status_code == 401

        # 7. Resume workflow via /api/v1/reviews/{id}/decision (omitting adk_invocation_id to test SQLite lookup!)
        review_resp = await client.post(
            f"/api/v1/reviews/{infer_data['detection_id']}/decision",
            headers={"X-API-Key": "e2e-secret-key"},
            json={
                "approved": True,
                "reviewer": "admin@acme.com",
                "notes": "Confirmed real threat",
                "adk_session_id": infer_data["adk_session_id"],
                "interrupt_id": infer_data["interrupt_id"],
            },
        )
        assert review_resp.status_code == 200, review_resp.text
        review_data = review_resp.json()
        assert review_data["detection_id"] == infer_data["detection_id"]
        assert review_data["status"] == "confirmed"
        assert len(review_data["deliveries"]) == 1
        assert review_data["deliveries"][0]["status"] == "success"

        # Verify HMAC signature on delivered webhook
        assert len(records["webhooks_sent"]) == 1
        sent = records["webhooks_sent"][0]
        assert sent["signature"] == sign_webhook_payload("e2e-wh-secret", sent["raw"])
        assert sent["json"]["event"] == "detection.confirmed"
        assert sent["json"]["reviewed_by"] == "admin@acme.com"
        assert len(records["deliveries_logged"]) == 1

        # 8. Clear clip (no matching keyword in filename -> clear)
        clear_resp = await client.post(
            "/api/v1/infer",
            headers={"X-API-Key": "e2e-secret-key"},
            data={"tenant_id": "tenant-acme", "camera_id": "cam-e2e"},
            files={"file": ("empty_hallway.mp4", synthetic_mp4_path.read_bytes(), "video/mp4")},
        )
        assert clear_resp.status_code == 200, clear_resp.text
        assert clear_resp.json()["status"] == "clear"

        # 9. Verify DESCRIPTION_MODE=frame_and_clip end-to-end
        monkeypatch.setenv("DESCRIPTION_MODE", "frame_and_clip")
        clip_mode_resp = await client.post(
            "/api/v1/infer",
            headers={"X-API-Key": "e2e-secret-key"},
            data={"tenant_id": "tenant-acme", "camera_id": "cam-e2e"},
            files={"file": ("synthetic_5s_firearm.mp4", synthetic_mp4_path.read_bytes(), "video/mp4")},
        )
        assert clip_mode_resp.status_code == 200, clip_mode_resp.text
        clip_mode_data = clip_mode_resp.json()
        assert clip_mode_data["status"] == "pending_review"
        assert clip_mode_data["description_mode"] == "frame_and_clip"
        assert "[MOCK/frame_and_clip]" in clip_mode_data["description"]
        assert "5-second MP4 clip" in clip_mode_data["description"]


@pytest.mark.asyncio
async def test_fastapi_lifespan_registers_a2a_agent_card(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    """Verifies FastAPI lifespan initializes durable SQLite session service and A2A agent card."""
    monkeypatch.setenv("EVIDENCE_DIR", str(tmp_path / "evidence"))
    monkeypatch.setenv("SESSION_SERVICE_URI", f"sqlite+aiosqlite:///{tmp_path / 'a2a_sessions.db'}")
    reset_session_service_cache()

    async with fastapi_app.router.lifespan_context(fastapi_app):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=fastapi_app),
            base_url="http://testserver",
        ) as client:
            card_resp = await client.get("/a2a/app/.well-known/agent-card.json")
            assert card_resp.status_code == 200, card_resp.text
            card = card_resp.json()
            assert card["name"] == "video_detection_workflow"

