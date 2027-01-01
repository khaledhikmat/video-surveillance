# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""FastAPI serving surface for inference-backend (ADK Web + A2A + custom REST endpoints)."""

from __future__ import annotations

import base64
import contextlib
import hmac
import json
import logging
import mimetypes
import os
import re
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Literal

from a2a.server.tasks import InMemoryTaskStore
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from google.adk.cli.fast_api import get_fast_api_app
from google.adk.runners import Runner
from google.genai import types

from app.app_utils import services
from app.app_utils.a2a import attach_a2a_routes
from app.config import get_settings, parse_infer_mode
from app.metrics import (
    maybe_flush_metrics,
    record_appliance_upload_metrics,
    record_ingest_duration,
    record_pipeline_e2e_duration,
)
from app.queue import InferenceJobQueue, QueueFullError
from app.schemas import (
    ClearOrSkippedOutput,
    EvidenceCaptureOutput,
    InferJobStatusResponse,
    InferResponse,
    InferUriRequest,
    InferenceInput,
    ReviewDecisionRequest,
    ReviewDecisionResponse,
    SignedUploadRequest,
    SignedUploadResponse,
    UploadMetricsReportRequest,
    WebhookDispatchSummary,
)
from app.tools import (
    generate_gcs_signed_upload_url,
    parse_gcs_uri,
    upload_ingest_clip,
)

load_dotenv()
logger = logging.getLogger(__name__)

ADK_USER_ID = "inference-service"
ADK_REQUEST_INPUT_FUNCTION_NAME = "adk_request_input"
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")

allow_origins = (
    [o.strip() for o in os.getenv("ALLOW_ORIGINS", "").split(",") if o.strip()]
    if os.getenv("ALLOW_ORIGINS")
    else ["*"]
)
otel_to_cloud = os.getenv("OTEL_TO_CLOUD", "false").strip().lower() in {
    "1",
    "true",
    "yes",
}
os.environ.setdefault("OTEL_TRACES_SAMPLER", "always_on")

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _require_api_key(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> None:
    expected = get_settings().internal_service_api_key
    if not x_api_key or not hmac.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


def _get_runner(request: Request) -> Runner:
    runner: Runner | None = getattr(request.app.state, "runner", None)
    if runner is not None:
        return runner
    from app.agent import app as adk_app

    runner = Runner(
        app=adk_app,
        session_service=services.get_session_service(),
        artifact_service=services.get_artifact_service(),
        auto_create_session=True,
    )
    request.app.state.runner = runner
    request.app.state.agent_app_name = adk_app.name
    return runner


def _get_job_queue(request: Request) -> InferenceJobQueue:
    queue: InferenceJobQueue | None = getattr(request.app.state, "job_queue", None)
    if queue is not None:
        return queue
    settings = get_settings()
    queue = InferenceJobQueue(
        max_size=settings.infer_queue_max_size,
        worker_count=settings.infer_workers,
    )
    request.app.state.job_queue = queue
    return queue


@contextlib.asynccontextmanager
async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
    from app.agent import app as adk_app
    from app.agent import root_agent

    settings = get_settings()
    settings.evidence_dir.mkdir(parents=True, exist_ok=True)

    runner = Runner(
        app=adk_app,
        session_service=services.get_session_service(),
        artifact_service=services.get_artifact_service(),
        auto_create_session=True,
    )
    fastapi_app.state.runner = runner
    fastapi_app.state.agent_app_name = adk_app.name

    job_queue = InferenceJobQueue(
        max_size=settings.infer_queue_max_size,
        worker_count=settings.infer_workers,
    )
    if settings.infer_queue_backend == "memory":
        await job_queue.start()
    else:
        logger.info(
            "Using external async queue backend (%s); skipping in-memory worker pool startup",
            settings.infer_queue_backend,
        )
    fastapi_app.state.job_queue = job_queue

    await attach_a2a_routes(
        fastapi_app,
        agent=root_agent,
        runner=runner,
        task_store=InMemoryTaskStore(),
        rpc_path=f"/a2a/{adk_app.name}",
    )
    try:
        yield
    finally:
        await job_queue.stop()


app: FastAPI = get_fast_api_app(
    agents_dir=AGENT_DIR,
    web=True,
    artifact_service_uri=services.ARTIFACT_SERVICE_URI,
    allow_origins=allow_origins,
    session_service_uri=services.SESSION_SERVICE_URI,
    otel_to_cloud=otel_to_cloud,
    lifespan=lifespan,
)
app.title = "inference-backend"
app.description = "Video threat-detection inference service powered by Google ADK Workflow + Gemini"


@app.get("/api/v1/health")
@app.get("/health")
async def health(request: Request) -> dict[str, Any]:
    settings = get_settings()
    queue: InferenceJobQueue | None = getattr(request.app.state, "job_queue", None)
    return {
        "status": "ok",
        "model": settings.detector_model,
        "description_model": settings.description_model,
        "description_mode": settings.description_mode,
        "detection_execution_mode": settings.detection_execution_mode,
        "infer_default_mode": settings.infer_default_mode,
        "infer_queue_backend": settings.infer_queue_backend,
        "queue_depth": queue.depth if queue is not None else 0,
        "ingest_bucket": settings.ingest_bucket,
        "media_input_strategy": (
            "vertex_gcs_uri"
            if (settings.use_vertex_ai and settings.ingest_bucket)
            else "inline_bytes"
        ),
        "otel_to_cloud": otel_to_cloud,
        "mock_mode": settings.mock_inference,
    }


async def _authorize_infer_caller(
    x_api_key: str | None,
    tenant_id: str,
) -> None:
    """Authorizes either INTERNAL_SERVICE_API_KEY or a valid tenant-scoped X-API-Key."""
    if not x_api_key:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")
    expected = get_settings().internal_service_api_key
    if hmac.compare_digest(x_api_key, expected):
        return
    # Validate tenant-scoped API key against configuration-backend
    from app.tools import _make_http_client

    settings = get_settings()
    url = f"{settings.config_backend_url}/api/v1/tenants/{tenant_id}"
    try:
        async with _make_http_client() as client:
            resp = await client.get(
                url,
                headers={"X-API-Key": x_api_key, "X-Tenant-Id": tenant_id},
            )
        if resp.status_code == 200:
            return
    except Exception:
        logger.debug("Tenant API key validation lookup failed for tenant %s", tenant_id)
    raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


async def _execute_inference_workflow(
    runner: Runner,
    workflow_input: InferenceInput,
) -> InferResponse:
    """Runs the ADK video_detection_workflow synchronously and maps its terminal or paused output."""
    t0 = time.perf_counter()
    outcome = "error"
    settings = get_settings()
    adk_session_id = f"infer-{uuid.uuid4().hex}"
    user_msg = types.Content(
        role="user",
        parts=[types.Part.from_text(text=workflow_input.model_dump_json())],
    )

    pending_evidence: EvidenceCaptureOutput | None = None
    paused_interrupt_id: str | None = None
    paused_invocation_id: str | None = None
    clear_or_skipped: ClearOrSkippedOutput | None = None
    last_error: str | None = None

    try:
        async for event in runner.run_async(
            user_id=ADK_USER_ID,
            session_id=adk_session_id,
            new_message=user_msg,
        ):
            if event.error_message:
                last_error = f"{event.error_code or 'ERROR'}: {event.error_message}"

            if event.long_running_tool_ids:
                paused_invocation_id = event.invocation_id
                paused_interrupt_id = next(iter(event.long_running_tool_ids))
                if event.content and event.content.parts:
                    for part in event.content.parts:
                        if part.function_call and part.function_call.args:
                            payload = part.function_call.args.get("payload")
                            if isinstance(payload, dict):
                                pending_evidence = EvidenceCaptureOutput.model_validate(payload)

            if isinstance(event.output, dict):
                if (
                    "detection_id" in event.output
                    and "interrupt_id" in event.output
                    and "frame_url" in event.output
                    and "detection" in event.output
                ):
                    pending_evidence = EvidenceCaptureOutput.model_validate(event.output)
                elif event.output.get("status") in {"clear", "skipped"}:
                    clear_or_skipped = ClearOrSkippedOutput.model_validate(event.output)

        if paused_interrupt_id and pending_evidence is not None:
            outcome = "pending_review"
            return InferResponse(
                status="pending_review",
                detection_id=pending_evidence.detection_id,
                detector_key=pending_evidence.detection.detector_key,
                confidence=pending_evidence.detection.confidence,
                aborted_early=pending_evidence.aborted_early,
                execution_mode=pending_evidence.execution_mode,
                matched_detections=pending_evidence.matched_detections
                or [pending_evidence.detection],
                frame_url=pending_evidence.frame_url,
                clip_url=pending_evidence.clip_url,
                clip_gcs_uri=workflow_input.clip_gcs_uri,
                summary=pending_evidence.detection.summary,
                description=pending_evidence.description or None,
                description_mode=pending_evidence.description_mode,
                adk_session_id=adk_session_id,
                adk_invocation_id=paused_invocation_id or pending_evidence.adk_invocation_id,
                interrupt_id=paused_interrupt_id,
            )

        if last_error and clear_or_skipped is None:
            raise RuntimeError(f"Workflow execution error: {last_error}")

        clip_url = (
            f"/api/v1/evidence/{workflow_input.clip_filename}"
            if workflow_input.clip_filename
            else None
        )
        if clear_or_skipped is not None:
            outcome = clear_or_skipped.status
            clear_summary = " | ".join(
                f"{r.detector_key} ({r.confidence:.0%}): {r.summary}"
                for r in clear_or_skipped.all_results
                if r.summary
            ) or None
            return InferResponse(
                status=clear_or_skipped.status,
                aborted_early=clear_or_skipped.aborted_early,
                clip_url=clip_url,
                clip_gcs_uri=workflow_input.clip_gcs_uri,
                summary=clear_summary,
                reason=clear_or_skipped.reason,
                adk_session_id=adk_session_id,
            )

        outcome = "clear"
        return InferResponse(
            status="clear",
            clip_url=clip_url,
            clip_gcs_uri=workflow_input.clip_gcs_uri,
            adk_session_id=adk_session_id,
        )
    finally:
        record_pipeline_e2e_duration(
            time.perf_counter() - t0,
            outcome=outcome,
            execution_mode=settings.detection_execution_mode,
        )


async def _dispatch_inference(
    request: Request,
    workflow_input: InferenceInput,
    requested_mode: str | None,
    *,
    endpoint: str = "infer",
) -> Response | InferResponse:
    """Runs workflow synchronously (200 OK) or enqueues asynchronously (202 Accepted)."""
    settings = get_settings()
    effective_mode = (
        parse_infer_mode(requested_mode, default=settings.infer_default_mode)
        if requested_mode
        else settings.infer_default_mode
    )
    runner = _get_runner(request)

    if effective_mode == "async":
        queue = _get_job_queue(request)
        enqueue_t0 = time.perf_counter()
        enqueue_status = "ok"
        try:
            job = await queue.enqueue(
                workflow_input,
                lambda inp: _execute_inference_workflow(runner, inp),
            )
        except QueueFullError as exc:
            enqueue_status = "error"
            raise HTTPException(
                status_code=429,
                detail=str(exc),
                headers={"Retry-After": "5"},
            ) from exc
        except Exception as exc:
            enqueue_status = "error"
            logger.exception("Failed to enqueue async inference job")
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        finally:
            record_ingest_duration(
                time.perf_counter() - enqueue_t0,
                endpoint=endpoint,
                stage="enqueue",
                infer_mode="async",
                status=enqueue_status,
            )

        accepted = InferResponse(
            status="accepted",
            job_id=job.job_id,
            status_url=f"/api/v1/infer/jobs/{job.job_id}",
            clip_gcs_uri=workflow_input.clip_gcs_uri,
        )
        if otel_to_cloud:
            await maybe_flush_metrics()
        return JSONResponse(status_code=202, content=accepted.model_dump())

    try:
        return await _execute_inference_workflow(runner, workflow_input)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Workflow execution failed for camera=%s", workflow_input.camera_id)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        if otel_to_cloud:
            await maybe_flush_metrics()


@app.post(
    "/api/v1/infer",
    response_model=InferResponse,
)
async def infer_clip(
    request: Request,
    file: UploadFile = File(...),
    tenant_id: str = Form(...),
    camera_id: str = Form(...),
    appliance_id: str = Form("manual-upload"),
    captured_at: str | None = Form(None),
    form_mode: str | None = Form(None, alias="mode"),
    query_mode: Literal["sync", "async"] | None = Query(default=None, alias="mode"),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> Response | InferResponse:
    """Ingests a 5-second MP4 clip over HTTP multipart and runs sync (200) or async (202) inference."""
    ingest_t0 = time.perf_counter()
    await _authorize_infer_caller(x_api_key, tenant_id)
    settings = get_settings()
    settings.evidence_dir.mkdir(parents=True, exist_ok=True)

    requested_mode = query_mode or form_mode
    effective_mode = (
        parse_infer_mode(requested_mode, default=settings.infer_default_mode)
        if requested_mode
        else settings.infer_default_mode
    )

    orig_name = Path(file.filename or "clip.mp4").name
    safe_stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(orig_name).stem).strip("_")[:48] or "clip"
    suffix = Path(orig_name).suffix.lower()
    if suffix not in {".mp4", ".mov", ".mkv", ".webm"}:
        suffix = ".mp4"
    clip_filename = f"{safe_stem}_{uuid.uuid4().hex[:10]}{suffix}"
    clip_path = settings.evidence_dir / clip_filename

    receive_t0 = time.perf_counter()
    clip_bytes = await file.read()
    if not clip_bytes:
        record_ingest_duration(
            time.perf_counter() - receive_t0,
            endpoint="infer",
            stage="receive",
            infer_mode=effective_mode,
            status="error",
        )
        raise HTTPException(status_code=400, detail="Uploaded clip file is empty")
    clip_path.write_bytes(clip_bytes)
    record_ingest_duration(
        time.perf_counter() - receive_t0,
        endpoint="infer",
        stage="receive",
        infer_mode=effective_mode,
        status="ok",
    )

    clip_gcs_uri: str | None = None
    # When dispatching via Cloud Tasks or using Vertex AI with INGEST_BUCKET,
    # stage the clip in GCS so remote workers / Vertex Part.from_uri can read it directly.
    if settings.ingest_bucket and (
        (effective_mode == "async" and settings.infer_queue_backend == "cloud_tasks")
        or (settings.use_vertex_ai and not settings.mock_inference)
    ):
        stage_t0 = time.perf_counter()
        stage_status = "ok"
        try:
            clip_gcs_uri = await upload_ingest_clip(
                clip_path,
                tenant_id=tenant_id,
                camera_id=camera_id,
                filename=clip_filename,
            )
        except Exception:
            stage_status = "error"
            raise
        finally:
            record_ingest_duration(
                time.perf_counter() - stage_t0,
                endpoint="infer",
                stage="gcs_stage",
                infer_mode=effective_mode,
                status=stage_status,
            )

    record_ingest_duration(
        time.perf_counter() - ingest_t0,
        endpoint="infer",
        stage="total",
        infer_mode=effective_mode,
        status="ok",
    )

    workflow_input = InferenceInput(
        tenant_id=tenant_id,
        camera_id=camera_id,
        appliance_id=appliance_id,
        clip_path=str(clip_path),
        clip_filename=clip_filename,
        clip_gcs_uri=clip_gcs_uri,
        captured_at=captured_at,
    )
    return await _dispatch_inference(request, workflow_input, requested_mode, endpoint="infer")


@app.post(
    "/api/v1/uploads/sign",
    response_model=SignedUploadResponse,
)
async def sign_gcs_upload(
    body: SignedUploadRequest,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> SignedUploadResponse:
    """Mints a short-lived V4 GCS signed PUT URL so appliances upload MP4 clips directly to GCS."""
    await _authorize_infer_caller(x_api_key, body.tenant_id)
    t0 = time.perf_counter()
    status = "ok"
    try:
        return await generate_gcs_signed_upload_url(
            tenant_id=body.tenant_id,
            camera_id=body.camera_id,
            filename=body.filename,
            content_type=body.content_type,
        )
    except RuntimeError as exc:
        status = "error"
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        status = "error"
        logger.exception("Failed to generate GCS signed upload URL")
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        record_ingest_duration(
            time.perf_counter() - t0,
            endpoint="uploads_sign",
            stage="total",
            infer_mode="async",
            status=status,
        )


@app.post(
    "/api/v1/infer/uri",
    response_model=InferResponse,
)
async def infer_clip_by_uri(
    body: InferUriRequest,
    request: Request,
    query_mode: Literal["sync", "async"] | None = Query(default=None, alias="mode"),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> Response | InferResponse:
    """Triggers sync (200) or async (202) inference on a clip already uploaded to GCS (gs://...)."""
    t0 = time.perf_counter()
    await _authorize_infer_caller(x_api_key, body.tenant_id)
    try:
        _, blob_name = parse_gcs_uri(body.gcs_uri)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    settings = get_settings()
    requested_mode = query_mode or body.mode
    effective_mode = (
        parse_infer_mode(requested_mode, default=settings.infer_default_mode)
        if requested_mode
        else settings.infer_default_mode
    )

    if body.upload_metrics is not None:
        um = body.upload_metrics
        record_appliance_upload_metrics(
            upload_mode=um.upload_mode,
            infer_mode=um.infer_mode or effective_mode,
            status=um.status,
            sign_duration_ms=um.sign_duration_ms,
            transfer_duration_ms=um.transfer_duration_ms,
            trigger_duration_ms=um.trigger_duration_ms,
            total_duration_ms=um.total_duration_ms,
            clip_bytes=um.clip_bytes,
        )

    record_ingest_duration(
        time.perf_counter() - t0,
        endpoint="infer_uri",
        stage="total",
        infer_mode=effective_mode,
        status="ok",
    )

    clip_filename = Path(blob_name).name or f"clip_{uuid.uuid4().hex[:10]}.mp4"
    workflow_input = InferenceInput(
        tenant_id=body.tenant_id,
        camera_id=body.camera_id,
        appliance_id=body.appliance_id,
        clip_path="",
        clip_filename=clip_filename,
        clip_gcs_uri=body.gcs_uri,
        captured_at=body.captured_at,
    )
    return await _dispatch_inference(request, workflow_input, requested_mode, endpoint="infer_uri")


@app.post(
    "/api/v1/metrics/upload",
    status_code=202,
)
async def report_appliance_upload_metrics(
    body: UploadMetricsReportRequest,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> dict[str, str]:
    """Ingests client-measured appliance -> inference/GCS upload latency telemetry (Option 1).

    Allows on-prem Go appliances (and CLI test scripts) to report exact monotonic upload
    durations into GCP Cloud Monitoring via inference-backend using only X-API-Key auth
    (no GCP credentials needed on the edge).
    """
    await _authorize_infer_caller(x_api_key, body.tenant_id)
    record_appliance_upload_metrics(
        upload_mode=body.upload_mode,
        infer_mode=body.infer_mode,
        status=body.status,
        sign_duration_ms=body.sign_duration_ms,
        transfer_duration_ms=body.transfer_duration_ms,
        trigger_duration_ms=body.trigger_duration_ms,
        total_duration_ms=body.total_duration_ms,
        clip_bytes=body.clip_bytes,
    )
    if otel_to_cloud:
        await maybe_flush_metrics()
    return {"status": "recorded"}


@app.post(
    "/api/v1/infer/gcs-event",
    status_code=202,
    response_model=InferResponse,
    dependencies=[Depends(_require_api_key)],
)
async def infer_from_gcs_event(
    request: Request,
) -> Response | InferResponse:
    """Accepts GCS Eventarc CloudEvents or Pub/Sub push notifications for uploaded ingest clips.

    Expects object paths structured as: ``{ingest_gcs_prefix}/{tenant_id}/{camera_id}/{filename}``.
    """
    t0 = time.perf_counter()
    raw_body = await request.json()
    payload = raw_body
    # Unwrap Pub/Sub push envelope if present
    if isinstance(raw_body, dict) and isinstance(raw_body.get("message"), dict):
        data_b64 = raw_body["message"].get("data")
        if data_b64:
            payload = json.loads(base64.b64decode(data_b64).decode("utf-8"))

    bucket = str(payload.get("bucket") or "")
    blob_name = str(payload.get("name") or "")
    if not bucket or not blob_name:
        raise HTTPException(status_code=400, detail="GCS event missing 'bucket' or 'name'")

    parts = [p for p in blob_name.strip("/").split("/") if p]
    settings = get_settings()
    if len(parts) < 4 or parts[0] != settings.ingest_gcs_prefix:
        return JSONResponse(
            status_code=200,
            content=InferResponse(
                status="skipped",
                reason=f"ignored_non_ingest_object:{blob_name}",
            ).model_dump(),
        )

    tenant_id, camera_id, clip_filename = parts[1], parts[2], parts[-1]
    gcs_uri = f"gs://{bucket}/{blob_name}"
    workflow_input = InferenceInput(
        tenant_id=tenant_id,
        camera_id=camera_id,
        appliance_id="gcs-event",
        clip_path="",
        clip_filename=clip_filename,
        clip_gcs_uri=gcs_uri,
        captured_at=payload.get("timeCreated"),
    )
    record_ingest_duration(
        time.perf_counter() - t0,
        endpoint="gcs_event",
        stage="total",
        infer_mode="async",
        status="ok",
    )
    return await _dispatch_inference(request, workflow_input, "async", endpoint="gcs_event")


@app.get(
    "/api/v1/infer/jobs/{job_id}",
    response_model=InferJobStatusResponse,
)
async def get_infer_job_status(
    job_id: str,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> InferJobStatusResponse:
    """Returns live status and result for a queued/completed 202 Accepted inference job."""
    queue = _get_job_queue(request)
    job = queue.get_job(job_id)
    if job is None:
        # Validate auth before confirming non-existence to prevent unauthenticated probing
        _require_api_key(x_api_key)
        raise HTTPException(status_code=404, detail=f"Inference job not found: {job_id}")
    await _authorize_infer_caller(x_api_key, job.tenant_id)
    return job


@app.post(
    "/api/v1/infer/worker",
    response_model=InferJobStatusResponse,
    dependencies=[Depends(_require_api_key)],
)
async def execute_queued_worker_job(
    request: Request,
) -> InferJobStatusResponse:
    """Internal Cloud Tasks worker target executing a single queued InferenceInput.

    Runs the ADK workflow directly (via job status tracker) and returns 502 on failure
    so Cloud Tasks automatically retries transient errors with exponential backoff.
    """
    body = await request.json()
    job_id = str(body.get("job_id") or f"job-{uuid.uuid4().hex[:14]}")
    wf_input = InferenceInput.model_validate(body.get("workflow_input") or body)
    runner = _get_runner(request)
    queue = _get_job_queue(request)
    job = await queue.execute_job(
        job_id,
        wf_input,
        lambda inp: _execute_inference_workflow(runner, inp),
    )
    if otel_to_cloud:
        await maybe_flush_metrics()
    if job.status == "failed":
        raise HTTPException(
            status_code=502,
            detail=job.error or f"Inference worker job {job_id} failed",
        )
    return job


async def _resolve_invocation_id(
    runner: Runner,
    app_name: str,
    session_id: str,
    interrupt_id: str,
    provided_invocation_id: str | None,
) -> str:
    session = await runner.session_service.get_session(
        app_name=app_name,
        user_id=ADK_USER_ID,
        session_id=session_id,
    )
    if session is None:
        raise HTTPException(status_code=404, detail=f"ADK session not found: {session_id}")

    if provided_invocation_id:
        return provided_invocation_id

    for ev in reversed(session.events):
        if ev.long_running_tool_ids and interrupt_id in ev.long_running_tool_ids:
            return ev.invocation_id

    raise HTTPException(
        status_code=404,
        detail=f"No paused interrupt '{interrupt_id}' found in session '{session_id}'",
    )


@app.post(
    "/api/v1/reviews/{detection_id}/decision",
    response_model=ReviewDecisionResponse,
    dependencies=[Depends(_require_api_key)],
)
async def submit_review_decision(
    detection_id: str,
    body: ReviewDecisionRequest,
    request: Request,
) -> ReviewDecisionResponse:
    """Resumes a paused ADK HITL workflow session with the human reviewer's decision."""
    runner = _get_runner(request)
    app_name = getattr(request.app.state, "agent_app_name", "app")

    invocation_id = await _resolve_invocation_id(
        runner=runner,
        app_name=app_name,
        session_id=body.adk_session_id,
        interrupt_id=body.interrupt_id,
        provided_invocation_id=body.adk_invocation_id,
    )

    resume_msg = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id=body.interrupt_id,
                    name=ADK_REQUEST_INPUT_FUNCTION_NAME,
                    response={
                        "approved": body.approved,
                        "reviewer": body.reviewer,
                        "notes": body.notes,
                    },
                )
            )
        ],
    )

    dispatch_summary: WebhookDispatchSummary | None = None
    last_error: str | None = None

    async for event in runner.run_async(
        user_id=ADK_USER_ID,
        session_id=body.adk_session_id,
        invocation_id=invocation_id,
        new_message=resume_msg,
    ):
        if event.error_message:
            last_error = f"{event.error_code or 'ERROR'}: {event.error_message}"
        if isinstance(event.output, dict) and event.output.get("status") in {
            "confirmed",
            "dismissed",
        } and "deliveries" in event.output:
            dispatch_summary = WebhookDispatchSummary.model_validate(event.output)

    if otel_to_cloud:
        await maybe_flush_metrics()

    if dispatch_summary is None:
        if last_error:
            raise HTTPException(status_code=500, detail=f"Workflow resume error: {last_error}")
        raise HTTPException(
            status_code=409,
            detail=f"Workflow for detection '{detection_id}' did not produce a review outcome",
        )

    return ReviewDecisionResponse(
        detection_id=dispatch_summary.detection_id or detection_id,
        status=dispatch_summary.status,
        deliveries=[d.model_dump() for d in dispatch_summary.deliveries],
    )


@app.get("/api/v1/evidence/{filename}")
async def get_evidence_file(filename: str) -> Response:
    """Safely serves stored JPEG frames and MP4 clips from local EVIDENCE_DIR or GCS EVIDENCE_BUCKET."""
    if not filename or ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(status_code=400, detail="Invalid evidence filename")
    if not _SAFE_FILENAME_RE.match(filename):
        raise HTTPException(status_code=400, detail="Invalid evidence filename")

    settings = get_settings()
    evidence_root = settings.evidence_dir.resolve()
    target = (evidence_root / filename).resolve()
    if target.is_relative_to(evidence_root) and target.is_file():
        media_type, _ = mimetypes.guess_type(str(target))
        return FileResponse(path=str(target), media_type=media_type or "application/octet-stream")

    if settings.evidence_bucket:
        from app.tools import download_evidence_bytes

        gcs_result = await download_evidence_bytes(filename)
        if gcs_result is not None:
            data, gcs_ctype = gcs_result
            guessed, _ = mimetypes.guess_type(filename)
            return Response(
                content=data,
                media_type=guessed or gcs_ctype or "application/octet-stream",
                headers={"Cache-Control": "private, max-age=3600"},
            )

    raise HTTPException(status_code=404, detail="Evidence file not found")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
