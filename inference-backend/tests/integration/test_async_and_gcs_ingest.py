"""Integration tests for Async 202 Accepted queue, GCS signed URLs, Eventarc, Cloud Tasks, and Vertex AI Part.from_uri."""

from __future__ import annotations

import asyncio
import base64
import json
import shutil
from pathlib import Path
from typing import Any

import httpx
import pytest
from google.genai import types
from httpx import ASGITransport

import app.detectors as detectors_mod
from app.app_utils.services import reset_session_service_cache
from app.detectors import analyze_clip_with_gemini, set_detector_callable
from app.fast_api_app import app as fastapi_app
from app.queue import InferenceJobQueue, reset_cloud_tasks_dispatcher, set_cloud_tasks_dispatcher
from app.schemas import DetectorResult, DetectorSpec, ResolvedInferenceContext, SignedUploadResponse
from app.tools import (
    reset_gcs_overrides,
    set_gcs_downloader_override,
    set_gcs_signer_override,
    set_http_client_factory,
)


def _mock_config_transport() -> tuple[httpx.MockTransport, dict[str, Any]]:
    records: dict[str, Any] = {"detections": []}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith("/inference-config"):
            return httpx.Response(
                200,
                json={
                    "tenant_id": "tenant-acme",
                    "camera_id": "cam-async",
                    "camera_name": "Dock Gate",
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
                        }
                    ],
                },
            )
        if request.method == "POST" and path == "/api/v1/detections":
            body = json.loads(request.content.decode("utf-8"))
            records["detections"].append(body)
            return httpx.Response(201, json=body)
        return httpx.Response(404, json={"detail": path})

    return httpx.MockTransport(handler), records


async def _poll_job_until_done(
    client: httpx.AsyncClient,
    job_id: str,
    api_key: str,
    timeout_sec: float = 5.0,
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout_sec
    while asyncio.get_running_loop().time() < deadline:
        resp = await client.get(
            f"/api/v1/infer/jobs/{job_id}",
            headers={"X-API-Key": api_key},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        if data["status"] in {"completed", "failed"}:
            return data
        await asyncio.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish within {timeout_sec}s")


@pytest.mark.asyncio
async def test_async_202_infer_and_job_status_polling(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
):
    """POST /api/v1/infer?mode=async returns 202 Accepted and completes in background worker pool."""
    monkeypatch.setenv("CONFIG_BACKEND_URL", "http://config-backend.test")
    monkeypatch.setenv("INTERNAL_SERVICE_API_KEY", "async-key")
    monkeypatch.setenv("EVIDENCE_DIR", str(tmp_path / "evidence"))
    monkeypatch.setenv("SESSION_SERVICE_URI", f"sqlite+aiosqlite:///{tmp_path / 's.db'}")
    monkeypatch.setenv("MOCK_INFERENCE", "true")

    reset_session_service_cache()
    for attr in ("runner", "job_queue"):
        if hasattr(fastapi_app.state, attr):
            delattr(fastapi_app.state, attr)

    transport, records = _mock_config_transport()
    set_http_client_factory(lambda: httpx.AsyncClient(transport=transport))

    queue = InferenceJobQueue(max_size=16, worker_count=2)
    await queue.start()
    fastapi_app.state.job_queue = queue

    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=fastapi_app),
            base_url="http://testserver",
        ) as client:
            resp = await client.post(
                "/api/v1/infer?mode=async",
                headers={"X-API-Key": "async-key"},
                data={"tenant_id": "tenant-acme", "camera_id": "cam-async"},
                files={
                    "file": (
                        "synthetic_5s_firearm.mp4",
                        synthetic_mp4_path.read_bytes(),
                        "video/mp4",
                    )
                },
            )
            assert resp.status_code == 202, resp.text
            accepted = resp.json()
            assert accepted["status"] == "accepted"
            assert accepted["job_id"].startswith("job-")
            assert accepted["status_url"] == f"/api/v1/infer/jobs/{accepted['job_id']}"

            job = await _poll_job_until_done(client, accepted["job_id"], "async-key")
            assert job["status"] == "completed", job
            assert job["result"]["status"] == "pending_review"
            assert job["result"]["detector_key"] == "firearm"
            assert len(records["detections"]) == 1
    finally:
        await queue.stop()


@pytest.mark.asyncio
async def test_async_queue_full_returns_429(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
):
    """Bounded async queue rejects overflow with 429 Too Many Requests and Retry-After header."""
    monkeypatch.setenv("CONFIG_BACKEND_URL", "http://config-backend.test")
    monkeypatch.setenv("INTERNAL_SERVICE_API_KEY", "async-key")
    monkeypatch.setenv("EVIDENCE_DIR", str(tmp_path / "evidence"))
    monkeypatch.setenv("SESSION_SERVICE_URI", f"sqlite+aiosqlite:///{tmp_path / 's429.db'}")

    reset_session_service_cache()
    if hasattr(fastapi_app.state, "runner"):
        delattr(fastapi_app.state, "runner")

    transport, _ = _mock_config_transport()
    set_http_client_factory(lambda: httpx.AsyncClient(transport=transport))

    release = asyncio.Event()
    started = asyncio.Event()

    async def slow_detector(spec, mp4_bytes, ctx):
        started.set()
        await release.wait()
        return DetectorResult(detector_key=spec.key, detected=False, confidence=0.01)

    set_detector_callable(slow_detector)

    # 1 worker + queue max_size=1: item 1 runs in worker, item 2 fills queue, item 3 -> 429
    queue = InferenceJobQueue(max_size=1, worker_count=1)
    await queue.start()
    fastapi_app.state.job_queue = queue

    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=fastapi_app),
            base_url="http://testserver",
        ) as client:
            mp4 = synthetic_mp4_path.read_bytes()
            r1 = await client.post(
                "/api/v1/infer?mode=async",
                headers={"X-API-Key": "async-key"},
                data={"tenant_id": "tenant-acme", "camera_id": "cam-async"},
                files={"file": ("clip1.mp4", mp4, "video/mp4")},
            )
            assert r1.status_code == 202
            await asyncio.wait_for(started.wait(), timeout=2.0)

            r2 = await client.post(
                "/api/v1/infer?mode=async",
                headers={"X-API-Key": "async-key"},
                data={"tenant_id": "tenant-acme", "camera_id": "cam-async"},
                files={"file": ("clip2.mp4", mp4, "video/mp4")},
            )
            assert r2.status_code == 202

            r3 = await client.post(
                "/api/v1/infer?mode=async",
                headers={"X-API-Key": "async-key"},
                data={"tenant_id": "tenant-acme", "camera_id": "cam-async"},
                files={"file": ("clip3.mp4", mp4, "video/mp4")},
            )
            assert r3.status_code == 429
            assert r3.headers.get("retry-after") == "5"
    finally:
        release.set()
        await queue.stop()


@pytest.mark.asyncio
async def test_gcs_signed_upload_uri_infer_and_eventarc_trigger(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
):
    """Verifies /api/v1/uploads/sign, /api/v1/infer/uri (sync & async), and /api/v1/infer/gcs-event."""
    monkeypatch.setenv("CONFIG_BACKEND_URL", "http://config-backend.test")
    monkeypatch.setenv("INTERNAL_SERVICE_API_KEY", "gcs-key")
    monkeypatch.setenv("EVIDENCE_DIR", str(tmp_path / "evidence"))
    monkeypatch.setenv("SESSION_SERVICE_URI", f"sqlite+aiosqlite:///{tmp_path / 'sgcs.db'}")
    monkeypatch.setenv("MOCK_INFERENCE", "true")

    reset_session_service_cache()
    if hasattr(fastapi_app.state, "runner"):
        delattr(fastapi_app.state, "runner")

    transport, records = _mock_config_transport()
    set_http_client_factory(lambda: httpx.AsyncClient(transport=transport))

    async def fake_signer(tenant_id, camera_id, filename, content_type):
        return SignedUploadResponse(
            upload_url="https://storage.googleapis.com/signed-test-url",
            gcs_uri=f"gs://test-evidence-bucket/ingest/{tenant_id}/{camera_id}/{filename}",
            bucket="test-evidence-bucket",
            blob_name=f"ingest/{tenant_id}/{camera_id}/{filename}",
            method="PUT",
            content_type=content_type,
            expires_in_sec=300,
        )

    downloaded_uris: list[str] = []

    async def fake_downloader(gcs_uri: str, local_path: Path) -> Path:
        downloaded_uris.append(gcs_uri)
        local_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(synthetic_mp4_path, local_path)
        return local_path

    set_gcs_signer_override(fake_signer)
    set_gcs_downloader_override(fake_downloader)

    queue = InferenceJobQueue(max_size=16, worker_count=2)
    await queue.start()
    fastapi_app.state.job_queue = queue

    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=fastapi_app),
            base_url="http://testserver",
        ) as client:
            # 1. Mint signed upload URL
            sign_resp = await client.post(
                "/api/v1/uploads/sign",
                headers={"X-API-Key": "gcs-key"},
                json={
                    "tenant_id": "tenant-acme",
                    "camera_id": "cam-async",
                    "appliance_id": "app-worker-1",
                    "filename": "dock_firearm.mp4",
                },
            )
            assert sign_resp.status_code == 200, sign_resp.text
            signed = sign_resp.json()
            assert signed["upload_url"] == "https://storage.googleapis.com/signed-test-url"
            assert signed["gcs_uri"].startswith("gs://test-evidence-bucket/ingest/tenant-acme/cam-async/")

            # 2. Trigger async URI inference (202 Accepted)
            uri_resp = await client.post(
                "/api/v1/infer/uri",
                headers={"X-API-Key": "gcs-key"},
                json={
                    "tenant_id": "tenant-acme",
                    "camera_id": "cam-async",
                    "appliance_id": "app-worker-1",
                    "gcs_uri": signed["gcs_uri"],
                    "mode": "async",
                },
            )
            assert uri_resp.status_code == 202, uri_resp.text
            uri_accepted = uri_resp.json()
            assert uri_accepted["clip_gcs_uri"] == signed["gcs_uri"]

            job = await _poll_job_until_done(client, uri_accepted["job_id"], "gcs-key")
            assert job["status"] == "completed", job
            assert job["result"]["status"] == "pending_review"
            assert job["result"]["detector_key"] == "firearm"
            assert signed["gcs_uri"] in downloaded_uris

            # 3. Trigger via GCS Pub/Sub wrapped Eventarc notification
            event_payload = {
                "bucket": "test-evidence-bucket",
                "name": "ingest/tenant-acme/cam-async/eventarc_firearm.mp4",
                "timeCreated": "2026-12-31T16:00:00Z",
            }
            pubsub_envelope = {
                "message": {
                    "data": base64.b64encode(json.dumps(event_payload).encode("utf-8")).decode("ascii")
                }
            }
            ev_resp = await client.post(
                "/api/v1/infer/gcs-event",
                headers={"X-API-Key": "gcs-key"},
                json=pubsub_envelope,
            )
            assert ev_resp.status_code == 202, ev_resp.text
            ev_job = await _poll_job_until_done(client, ev_resp.json()["job_id"], "gcs-key")
            assert ev_job["status"] == "completed", ev_job
            assert ev_job["result"]["status"] == "pending_review"
            assert len(records["detections"]) == 2
    finally:
        reset_gcs_overrides()
        await queue.stop()


@pytest.mark.asyncio
async def test_vertex_ai_uses_part_from_uri_without_inline_bytes(
    monkeypatch: pytest.MonkeyPatch,
):
    """When GOOGLE_GENAI_USE_VERTEXAI=true and clip_gcs_uri is set, Gemini receives Part.from_uri('gs://...')."""
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "adk-agents-518720")
    monkeypatch.setenv("MOCK_INFERENCE", "false")

    captured_contents: list[Any] = []

    class _FakeModels:
        async def generate_content(self, *, model, contents, config):
            captured_contents.extend(contents)

            class _Resp:
                parsed = DetectorResult(
                    detector_key="firearm",
                    detected=False,
                    confidence=0.02,
                    summary="Clear via Vertex GCS URI.",
                )
                text = ""

            return _Resp()

    class _FakeClient:
        aio = type("_Aio", (), {"models": _FakeModels()})()

    monkeypatch.setattr(detectors_mod, "_genai_client", _FakeClient())

    spec = DetectorSpec(key="firearm", display_name="Firearm", threshold=0.70)
    ctx = ResolvedInferenceContext(
        tenant_id="tenant-acme",
        camera_id="cam-1",
        camera_name="Lobby",
        appliance_id="app-1",
        clip_path="",
        clip_filename="seg_0001.mp4",
        clip_gcs_uri="gs://adk-agents-518720-video-evidence/ingest/tenant-acme/cam-1/seg_0001.mp4",
        captured_at="2026-12-31T16:00:00Z",
        detectors=[spec],
    )

    result = await analyze_clip_with_gemini(spec, b"", ctx)
    assert result.detected is False
    assert len(captured_contents) == 2
    media_part = captured_contents[0]
    assert isinstance(media_part, types.Part)
    assert media_part.file_data is not None
    assert (
        media_part.file_data.file_uri
        == "gs://adk-agents-518720-video-evidence/ingest/tenant-acme/cam-1/seg_0001.mp4"
    )
    assert media_part.file_data.mime_type == "video/mp4"
    assert media_part.inline_data is None


@pytest.mark.asyncio
async def test_cloud_tasks_backend_dispatches_and_worker_executes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    synthetic_mp4_path: Path,
):
    """INFER_QUEUE_BACKEND=cloud_tasks dispatches to Cloud Tasks and /api/v1/infer/worker runs the job."""
    monkeypatch.setenv("CONFIG_BACKEND_URL", "http://config-backend.test")
    monkeypatch.setenv("INTERNAL_SERVICE_API_KEY", "tasks-key")
    monkeypatch.setenv("EVIDENCE_DIR", str(tmp_path / "evidence"))
    monkeypatch.setenv("SESSION_SERVICE_URI", f"sqlite+aiosqlite:///{tmp_path / 'stasks.db'}")
    monkeypatch.setenv("INFER_QUEUE_BACKEND", "cloud_tasks")
    monkeypatch.setenv("MOCK_INFERENCE", "true")

    reset_session_service_cache()
    if hasattr(fastapi_app.state, "runner"):
        delattr(fastapi_app.state, "runner")

    transport, _ = _mock_config_transport()
    set_http_client_factory(lambda: httpx.AsyncClient(transport=transport))

    dispatched: list[tuple[str, dict[str, Any]]] = []

    async def fake_dispatcher(job_id, wf_input):
        dispatched.append((job_id, wf_input.model_dump()))

    set_cloud_tasks_dispatcher(fake_dispatcher)

    try:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=fastapi_app),
            base_url="http://testserver",
        ) as client:
            resp = await client.post(
                "/api/v1/infer?mode=async",
                headers={"X-API-Key": "tasks-key"},
                data={"tenant_id": "tenant-acme", "camera_id": "cam-async"},
                files={
                    "file": (
                        "synthetic_5s_firearm.mp4",
                        synthetic_mp4_path.read_bytes(),
                        "video/mp4",
                    )
                },
            )
            assert resp.status_code == 202, resp.text
            job_id = resp.json()["job_id"]
            assert len(dispatched) == 1
            assert dispatched[0][0] == job_id

            # Simulate Cloud Tasks invoking POST /api/v1/infer/worker
            worker_resp = await client.post(
                "/api/v1/infer/worker",
                headers={"X-API-Key": "tasks-key"},
                json={"job_id": job_id, "workflow_input": dispatched[0][1]},
            )
            assert worker_resp.status_code == 200, worker_resp.text
            worker_data = worker_resp.json()
            assert worker_data["status"] == "completed"
            assert worker_data["result"]["status"] == "pending_review"
    finally:
        reset_cloud_tasks_dispatcher()
