"""Unit & integration tests for custom OpenTelemetry latency and upload metrics."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from google.adk.apps import App, ResumabilityConfig
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from httpx import ASGITransport
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from app import metrics as app_metrics
from app.agent import build_video_detection_workflow
from app.app_utils.services import reset_session_service_cache
from app.describer import reset_describer_callable, set_describer_callable
from app.detectors import ParallelEarlyAbortDetectorNode, reset_detector_callable
from app.fast_api_app import app as fastapi_app
from app.queue import reset_cloud_tasks_dispatcher
from app.schemas import DetectorResult, DetectorSpec, InferenceInput
from app.tools import reset_http_client_factory, set_http_client_factory

FORBIDDEN_HIGH_CARDINALITY_KEYS = {"tenant_id", "camera_id", "appliance_id", "job_id", "detection_id"}


def _collect_metrics(reader: InMemoryMetricReader) -> dict[str, list[dict[str, Any]]]:
    """Extracts collected histogram datapoints grouped by OTel instrument name."""
    data = reader.get_metrics_data()
    out: dict[str, list[dict[str, Any]]] = {}
    if data is None:
        return out
    for rm in data.resource_metrics:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                points = []
                for dp in metric.data.data_points:
                    attrs = dict(dp.attributes or {})
                    points.append(
                        {
                            "attributes": attrs,
                            "count": getattr(dp, "count", None),
                            "sum": getattr(dp, "sum", None),
                        }
                    )
                out.setdefault(metric.name, []).extend(points)
    return out


@pytest.fixture
def otel_metric_reader(monkeypatch: pytest.MonkeyPatch) -> InMemoryMetricReader:
    """Installs an isolated SDK MeterProvider + InMemoryMetricReader for app.metrics."""
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    monkeypatch.setattr(app_metrics.metrics, "get_meter", provider.get_meter)
    monkeypatch.setattr(app_metrics.metrics, "get_meter_provider", lambda: provider)
    app_metrics.reset_metrics_cache()
    try:
        yield reader
    finally:
        app_metrics.reset_metrics_cache()
        provider.shutdown()


@pytest.mark.asyncio
async def test_pipeline_node_and_detector_metrics_recorded(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
    otel_metric_reader: InMemoryMetricReader,
):
    """Verifies every executed ADK workflow node and detector emits low-cardinality histograms."""
    monkeypatch.setenv("EVIDENCE_DIR", str(tmp_path / "evidence"))
    monkeypatch.setenv("CONFIG_BACKEND_URL", "http://config.test")
    monkeypatch.setenv("INTERNAL_SERVICE_API_KEY", "test-key")
    monkeypatch.setenv("MOCK_INFERENCE", "false")
    monkeypatch.setenv("DETECTOR_MODEL", "gemini-helium")
    monkeypatch.setenv("DESCRIPTION_MODE", "frame_only")

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/internal/detections":
            body = json.loads(request.content.decode())
            return httpx.Response(201, json={"id": body["id"], "status": "pending_review"})
        if request.method == "GET" and "/webhooks" in request.url.path:
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    set_http_client_factory(lambda: httpx.AsyncClient(transport=httpx.MockTransport(_handler)))

    async def _fake_detector(spec: DetectorSpec, mp4_bytes: bytes, ctx) -> DetectorResult:
        return DetectorResult(
            detector_key=spec.key,
            detected=(spec.key == "firearm"),
            confidence=0.95 if spec.key == "firearm" else 0.05,
            timestamp_sec=1.0 if spec.key == "firearm" else None,
            summary="Detected firearm" if spec.key == "firearm" else "Clear",
        )

    async def _fake_describer(extracted, frame_bytes, mp4_bytes, mode) -> str:
        return "Person holding a handgun near the lobby entrance."

    set_describer_callable(_fake_describer)
    try:
        node = ParallelEarlyAbortDetectorNode(
            name="parallel_detect_node",
            detector_fn=_fake_detector,
            execution_mode="no_abort",
        )
        wf = build_video_detection_workflow(detector_node=node)
        runner = Runner(
            app=App(
                root_agent=wf,
                name="test_metrics_app",
                resumability_config=ResumabilityConfig(is_resumable=True),
            ),
            session_service=InMemorySessionService(),
            auto_create_session=True,
        )

        wf_input = InferenceInput(
            tenant_id="tenant-acme",
            camera_id="cam-1",
            appliance_id="app-1",
            clip_path=str(synthetic_mp4_path),
            clip_filename=synthetic_mp4_path.name,
            skip_remote_config=True,
            detectors=[
                DetectorSpec(key="firearm", threshold=0.7, abort_on_detect=False),
                DetectorSpec(key="fire", threshold=0.7, abort_on_detect=False),
            ],
        )

        interrupt_id = None
        invocation_id = None
        async for ev in runner.run_async(
            user_id="tester",
            session_id="sess-metrics-1",
            new_message=types.Content(
                role="user", parts=[types.Part.from_text(text=wf_input.model_dump_json())]
            ),
        ):
            if ev.long_running_tool_ids:
                interrupt_id = next(iter(ev.long_running_tool_ids))
                invocation_id = ev.invocation_id

        assert interrupt_id is not None and invocation_id is not None

        # Resume with approval to also cover human_review_node(confirmed) + dispatch_webhooks_node
        async for _ in runner.run_async(
            user_id="tester",
            session_id="sess-metrics-1",
            invocation_id=invocation_id,
            new_message=types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            id=interrupt_id,
                            name="adk_request_input",
                            response={"approved": True, "reviewer": "secops@acme.io", "notes": "ok"},
                        )
                    )
                ],
            ),
        ):
            pass

        collected = _collect_metrics(otel_metric_reader)

        # Check all expected pipeline nodes emitted duration points
        node_points = collected.get("video_surveillance.pipeline.node.duration", [])
        observed_nodes = {p["attributes"]["node"] for p in node_points}
        assert {
            "load_config_node",
            "parallel_detect_node",
            "extract_frame_node",
            "describe_detection_node",
            "register_review_node",
            "human_review_node",
            "dispatch_webhooks_node",
        }.issubset(observed_nodes)

        # Check per-detector metrics
        det_points = collected.get("video_surveillance.detector.duration", [])
        observed_detectors = {
            (p["attributes"]["detector_key"], p["attributes"]["outcome"]) for p in det_points
        }
        assert ("firearm", "detected") in observed_detectors
        assert ("fire", "clear") in observed_detectors

        # Verify strict low-cardinality policy across ALL recorded metrics
        for metric_name, points in collected.items():
            for p in points:
                forbidden = FORBIDDEN_HIGH_CARDINALITY_KEYS & set(p["attributes"].keys())
                assert not forbidden, f"{metric_name} leaked high-cardinality labels: {forbidden}"
    finally:
        reset_describer_callable()
        reset_detector_callable()
        reset_http_client_factory()


@pytest.mark.asyncio
async def test_upload_metrics_endpoint_and_uri_inline_metrics(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
    otel_metric_reader: InMemoryMetricReader,
):
    """Verifies POST /api/v1/metrics/upload and inline upload_metrics on /api/v1/infer/uri."""
    monkeypatch.setenv("CONFIG_BACKEND_URL", "http://config.test")
    monkeypatch.setenv("INTERNAL_SERVICE_API_KEY", "metrics-secret")
    monkeypatch.setenv("EVIDENCE_DIR", str(tmp_path / "evidence"))
    monkeypatch.setenv("SESSION_SERVICE_URI", f"sqlite+aiosqlite:///{tmp_path / 'sess.db'}")
    monkeypatch.setenv("MOCK_INFERENCE", "true")
    monkeypatch.setenv("INFER_QUEUE_BACKEND", "memory")

    reset_session_service_cache()
    if hasattr(fastapi_app.state, "runner"):
        delattr(fastapi_app.state, "runner")

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and "/inference-config" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "tenant_id": "tenant-acme",
                    "camera_id": "cam-1",
                    "camera_name": "Lobby",
                    "enabled": True,
                    "is_paused": False,
                    "detectors": [{"key": "firearm", "threshold": 0.7}],
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/internal/detections":
            body = json.loads(request.content.decode())
            return httpx.Response(201, json={"id": body["id"], "status": "pending_review"})
        return httpx.Response(404)

    set_http_client_factory(lambda: httpx.AsyncClient(transport=httpx.MockTransport(_handler)))

    # Patch GCS download so /api/v1/infer/uri uses our local synthetic clip
    from app import tools as app_tools

    async def _fake_download(gcs_uri: str, local_path: Path) -> Path:
        local_path.parent.mkdir(parents=True, exist_ok=True)
        local_path.write_bytes(synthetic_mp4_path.read_bytes())
        return local_path

    monkeypatch.setattr(app_tools, "download_gcs_uri_to_file", _fake_download)

    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=fastapi_app),
            base_url="http://testserver",
        ) as client:
            # 1. Auth guard on /api/v1/metrics/upload
            unauth = await client.post(
                "/api/v1/metrics/upload",
                json={
                    "tenant_id": "tenant-acme",
                    "upload_mode": "http",
                    "infer_mode": "async",
                    "status": "ok",
                    "total_duration_ms": 245.5,
                    "clip_bytes": 123456,
                },
            )
            assert unauth.status_code == 401

            # 2. Valid HTTP upload metrics report
            ok_resp = await client.post(
                "/api/v1/metrics/upload",
                headers={"X-API-Key": "metrics-secret"},
                json={
                    "tenant_id": "tenant-acme",
                    "upload_mode": "http",
                    "infer_mode": "async",
                    "status": "ok",
                    "transfer_duration_ms": 240.0,
                    "total_duration_ms": 245.5,
                    "clip_bytes": 512000,
                },
            )
            assert ok_resp.status_code == 202
            assert ok_resp.json() == {"status": "recorded"}

            # 3. Inline upload_metrics piggybacked on POST /api/v1/infer/uri (sync)
            uri_resp = await client.post(
                "/api/v1/infer/uri",
                headers={"X-API-Key": "metrics-secret"},
                json={
                    "tenant_id": "tenant-acme",
                    "camera_id": "cam-1",
                    "appliance_id": "app-1",
                    "gcs_uri": "gs://test-bucket/ingest/tenant-acme/cam-1/calm_clip.mp4",
                    "mode": "sync",
                    "upload_metrics": {
                        "upload_mode": "gcs_signed_url",
                        "infer_mode": "sync",
                        "status": "ok",
                        "sign_duration_ms": 42.0,
                        "transfer_duration_ms": 188.0,
                        "clip_bytes": 1048576,
                    },
                },
            )
            assert uri_resp.status_code == 200
            assert uri_resp.json()["status"] == "clear"

        collected = _collect_metrics(otel_metric_reader)

        upload_pts = collected.get("video_surveillance.appliance.upload.duration", [])
        observed_upload_phases = {
            (p["attributes"]["upload_mode"], p["attributes"]["phase"]) for p in upload_pts
        }
        assert ("http", "transfer") in observed_upload_phases
        assert ("http", "total") in observed_upload_phases
        assert ("gcs_signed_url", "sign") in observed_upload_phases
        assert ("gcs_signed_url", "transfer") in observed_upload_phases

        bytes_pts = collected.get("video_surveillance.appliance.upload.bytes", [])
        assert {p["attributes"]["upload_mode"] for p in bytes_pts} == {"http", "gcs_signed_url"}

        assert "video_surveillance.ingest.duration" in collected
        assert "video_surveillance.pipeline.e2e.duration" in collected

        for metric_name, points in collected.items():
            for p in points:
                forbidden = FORBIDDEN_HIGH_CARDINALITY_KEYS & set(p["attributes"].keys())
                assert not forbidden, f"{metric_name} leaked high-cardinality labels: {forbidden}"
    finally:
        reset_cloud_tasks_dispatcher()
        reset_http_client_factory()


@pytest.mark.asyncio
async def test_maybe_flush_metrics_respects_cooldown(monkeypatch: pytest.MonkeyPatch):
    """Verifies maybe_flush_metrics flushes once and respects the minimum cooldown interval."""
    calls: list[int] = []

    class _FakeProvider:
        def force_flush(self, timeout_millis: int = 2000) -> bool:
            calls.append(timeout_millis)
            return True

    monkeypatch.setattr(app_metrics.metrics, "get_meter_provider", lambda: _FakeProvider())
    monkeypatch.setenv("OTEL_METRICS_FLUSH_MIN_INTERVAL_SEC", "60")
    app_metrics.reset_metrics_cache()

    first = await app_metrics.maybe_flush_metrics(timeout_millis=1500)
    second = await app_metrics.maybe_flush_metrics(timeout_millis=1500)
    assert first is True
    assert second is False
    assert calls == [1500]
