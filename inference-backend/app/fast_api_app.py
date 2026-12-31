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

import contextlib
import hmac
import logging
import mimetypes
import os
import re
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from a2a.server.tasks import InMemoryTaskStore
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from google.adk.cli.fast_api import get_fast_api_app
from google.adk.runners import Runner
from google.genai import types

from app.app_utils import services
from app.app_utils.a2a import attach_a2a_routes
from app.config import get_settings
from app.schemas import (
    ClearOrSkippedOutput,
    EvidenceCaptureOutput,
    InferResponse,
    InferenceInput,
    ReviewDecisionRequest,
    ReviewDecisionResponse,
    WebhookDispatchSummary,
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
    await attach_a2a_routes(
        fastapi_app,
        agent=root_agent,
        runner=runner,
        task_store=InMemoryTaskStore(),
        rpc_path=f"/a2a/{adk_app.name}",
    )
    yield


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
async def health() -> dict[str, Any]:
    settings = get_settings()
    return {
        "status": "ok",
        "model": settings.detector_model,
        "description_model": settings.description_model,
        "description_mode": settings.description_mode,
        "detection_execution_mode": settings.detection_execution_mode,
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
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> InferResponse:
    """Ingests a 5-second MP4 clip and runs the ADK video_detection_workflow."""
    await _authorize_infer_caller(x_api_key, tenant_id)
    settings = get_settings()
    settings.evidence_dir.mkdir(parents=True, exist_ok=True)

    orig_name = Path(file.filename or "clip.mp4").name
    safe_stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(orig_name).stem).strip("_")[:48] or "clip"
    suffix = Path(orig_name).suffix.lower()
    if suffix not in {".mp4", ".mov", ".mkv", ".webm"}:
        suffix = ".mp4"
    clip_filename = f"{safe_stem}_{uuid.uuid4().hex[:10]}{suffix}"
    clip_path = settings.evidence_dir / clip_filename

    clip_bytes = await file.read()
    if not clip_bytes:
        raise HTTPException(status_code=400, detail="Uploaded clip file is empty")
    clip_path.write_bytes(clip_bytes)

    workflow_input = InferenceInput(
        tenant_id=tenant_id,
        camera_id=camera_id,
        appliance_id=appliance_id,
        clip_path=str(clip_path),
        clip_filename=clip_filename,
        captured_at=captured_at,
    )

    runner = _get_runner(request)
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
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Workflow execution failed for camera=%s", camera_id)
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if paused_interrupt_id and pending_evidence is not None:
        return InferResponse(
            status="pending_review",
            detection_id=pending_evidence.detection_id,
            detector_key=pending_evidence.detection.detector_key,
            confidence=pending_evidence.detection.confidence,
            aborted_early=pending_evidence.aborted_early,
            execution_mode=pending_evidence.execution_mode,
            matched_detections=pending_evidence.matched_detections or [pending_evidence.detection],
            frame_url=pending_evidence.frame_url,
            clip_url=pending_evidence.clip_url,
            summary=pending_evidence.detection.summary,
            description=pending_evidence.description or None,
            description_mode=pending_evidence.description_mode,
            adk_session_id=adk_session_id,
            adk_invocation_id=paused_invocation_id or pending_evidence.adk_invocation_id,
            interrupt_id=paused_interrupt_id,
        )

    if last_error and clear_or_skipped is None:
        raise HTTPException(status_code=502, detail=f"Workflow execution error: {last_error}")

    if clear_or_skipped is not None:
        clear_summary = " | ".join(
            f"{r.detector_key} ({r.confidence:.0%}): {r.summary}"
            for r in clear_or_skipped.all_results
            if r.summary
        ) or None
        return InferResponse(
            status=clear_or_skipped.status,
            aborted_early=clear_or_skipped.aborted_early,
            clip_url=f"/api/v1/evidence/{clip_filename}",
            summary=clear_summary,
            reason=clear_or_skipped.reason,
            adk_session_id=adk_session_id,
        )

    return InferResponse(
        status="clear",
        clip_url=f"/api/v1/evidence/{clip_filename}",
        adk_session_id=adk_session_id,
    )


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
