"""ADK 2.17+ Resumable Graph Workflow for video threat detection and HITL review.

Graph topology:
    START -> load_config_node
        --("skip")-----> finish_clear_node
        --("analyze")--> parallel_detect_node
            --("clear")----> finish_clear_node
            --("detected")--> extract_frame_node
                           --> describe_detection_node
                           --> register_review_node
                           --> human_review_node (RequestInput pause)
                --("confirmed")--> dispatch_webhooks_node
                --("dismissed")--> record_dismissal_node
"""

from __future__ import annotations

import datetime
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any

from google.adk.agents.context import Context
from google.adk.apps import App, ResumabilityConfig
from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput
from google.adk.workflow import START, Workflow, node
from google.genai import types

from app.config import get_settings
from app.describer import get_describer_callable
from app.detectors import ParallelEarlyAbortDetectorNode
from app.metrics import record_node_duration
from app.schemas import (
    ClearOrSkippedOutput,
    DescribedEvidenceOutput,
    EvidenceCaptureOutput,
    ExtractedEvidenceOutput,
    HumanReviewDecision,
    InferenceInput,
    ParallelDetectionOutput,
    ResolvedInferenceContext,
    ReviewedDetectionOutput,
    WebhookDispatchSummary,
)
from app.tools import (
    dispatch_tenant_webhooks,
    download_gcs_uri_to_file,
    extract_evidence_frame,
    fetch_camera_inference_config,
    register_pending_detection,
    upload_evidence_file,
)

logger = logging.getLogger(__name__)


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


def _parse_inference_input(node_input: Any) -> InferenceInput | None:
    """Extracts InferenceInput from types.Content, JSON string, dict, or model."""
    if isinstance(node_input, InferenceInput):
        return node_input
    if isinstance(node_input, dict):
        return InferenceInput.model_validate(node_input)
    if isinstance(node_input, types.Content):
        parts = node_input.parts or []
        text_chunks = [p.text for p in parts if getattr(p, "text", None)]
        raw_text = "\n".join(text_chunks).strip()
        if not raw_text:
            return None
        try:
            return InferenceInput.model_validate(json.loads(raw_text))
        except Exception:
            return None
    if isinstance(node_input, str):
        try:
            return InferenceInput.model_validate(json.loads(node_input))
        except Exception:
            return None
    return None


@node(name="load_config_node")
async def load_config_node(ctx: Context, node_input: Any) -> Event:
    """Loads camera active/pause state and attached detectors from configuration-backend."""
    t0 = time.perf_counter()
    route = "skip"
    status = "ok"
    try:
        parsed = _parse_inference_input(node_input)
        if parsed is None:
            skipped = ResolvedInferenceContext(
                tenant_id="",
                camera_id="",
                camera_name="",
                appliance_id="unknown",
                clip_path="",
                clip_filename="",
                captured_at=_utc_now_iso(),
                detectors=[],
                skip_reason="invalid_input",
            )
            return Event(output=skipped.model_dump(), route="skip")

        captured_at = parsed.captured_at or _utc_now_iso()
        clip_filename = (
            parsed.clip_filename
            or (Path(parsed.clip_path).name if parsed.clip_path else "")
            or (Path(parsed.clip_gcs_uri).name if parsed.clip_gcs_uri else "clip.mp4")
        )

        if parsed.skip_remote_config and parsed.detectors is not None:
            if not parsed.detectors:
                skipped = ResolvedInferenceContext(
                    tenant_id=parsed.tenant_id,
                    camera_id=parsed.camera_id,
                    camera_name=parsed.camera_name or parsed.camera_id,
                    appliance_id=parsed.appliance_id,
                    clip_path=parsed.clip_path,
                    clip_filename=clip_filename,
                    captured_at=captured_at,
                    detectors=[],
                    skip_reason="no_detectors",
                )
                return Event(output=skipped.model_dump(), route="skip")

            resolved = ResolvedInferenceContext(
                tenant_id=parsed.tenant_id,
                camera_id=parsed.camera_id,
                camera_name=parsed.camera_name or parsed.camera_id,
                camera_location=parsed.camera_location,
                appliance_id=parsed.appliance_id,
                clip_path=parsed.clip_path,
                clip_filename=clip_filename,
                clip_gcs_uri=parsed.clip_gcs_uri,
                captured_at=captured_at,
                detectors=parsed.detectors,
            )
            route = "analyze"
            return Event(
                output=resolved.model_dump(),
                route="analyze",
                state={"inference_context": resolved.model_dump()},
            )

        camera_cfg = await fetch_camera_inference_config(parsed.tenant_id, parsed.camera_id)
        if camera_cfg is None:
            skipped = ResolvedInferenceContext(
                tenant_id=parsed.tenant_id,
                camera_id=parsed.camera_id,
                camera_name=parsed.camera_name or parsed.camera_id,
                appliance_id=parsed.appliance_id,
                clip_path=parsed.clip_path,
                clip_filename=clip_filename,
                captured_at=captured_at,
                detectors=[],
                skip_reason="camera_not_found_or_tenant_mismatch",
            )
            return Event(output=skipped.model_dump(), route="skip")

        if not camera_cfg.enabled:
            skipped = ResolvedInferenceContext(
                tenant_id=parsed.tenant_id,
                camera_id=parsed.camera_id,
                camera_name=camera_cfg.camera_name or parsed.camera_id,
                appliance_id=parsed.appliance_id,
                clip_path=parsed.clip_path,
                clip_filename=clip_filename,
                captured_at=captured_at,
                detectors=[],
                skip_reason="camera_disabled",
            )
            return Event(output=skipped.model_dump(), route="skip")

        if camera_cfg.is_paused:
            skipped = ResolvedInferenceContext(
                tenant_id=parsed.tenant_id,
                camera_id=parsed.camera_id,
                camera_name=camera_cfg.camera_name or parsed.camera_id,
                appliance_id=parsed.appliance_id,
                clip_path=parsed.clip_path,
                clip_filename=clip_filename,
                captured_at=captured_at,
                detectors=[],
                skip_reason="camera_paused",
            )
            return Event(output=skipped.model_dump(), route="skip")

        if not camera_cfg.detectors:
            skipped = ResolvedInferenceContext(
                tenant_id=parsed.tenant_id,
                camera_id=parsed.camera_id,
                camera_name=camera_cfg.camera_name or parsed.camera_id,
                appliance_id=parsed.appliance_id,
                clip_path=parsed.clip_path,
                clip_filename=clip_filename,
                captured_at=captured_at,
                detectors=[],
                skip_reason="no_detectors",
            )
            return Event(output=skipped.model_dump(), route="skip")

        resolved = ResolvedInferenceContext(
            tenant_id=parsed.tenant_id,
            camera_id=parsed.camera_id,
            camera_name=camera_cfg.camera_name or parsed.camera_name or parsed.camera_id,
            camera_location=camera_cfg.camera_location or parsed.camera_location,
            appliance_id=parsed.appliance_id,
            clip_path=parsed.clip_path,
            clip_filename=clip_filename,
            clip_gcs_uri=parsed.clip_gcs_uri,
            captured_at=captured_at,
            detectors=camera_cfg.detectors,
        )
        route = "analyze"
        return Event(
            output=resolved.model_dump(),
            route="analyze",
            state={"inference_context": resolved.model_dump()},
        )
    except Exception:
        status = "error"
        raise
    finally:
        record_node_duration(
            "load_config_node",
            time.perf_counter() - t0,
            route=route,
            status=status,
        )


@node(name="finish_clear_node")
async def finish_clear_node(ctx: Context, node_input: Any) -> Event:
    """Terminal node for skipped or threat-free clips."""
    t0 = time.perf_counter()
    route = "clear"
    status = "ok"
    try:
        if isinstance(node_input, dict) and node_input.get("skip_reason"):
            route = "skipped"
            result = ClearOrSkippedOutput(
                status="skipped",
                reason=str(node_input["skip_reason"]),
                tenant_id=str(node_input.get("tenant_id", "")),
                camera_id=str(node_input.get("camera_id", "")),
            )
        elif isinstance(node_input, dict) and "triggered" in node_input:
            det_out = ParallelDetectionOutput.model_validate(node_input)
            result = ClearOrSkippedOutput(
                status="clear",
                reason="no_detection_above_threshold",
                tenant_id=det_out.tenant_id,
                camera_id=det_out.camera_id,
                aborted_early=det_out.aborted_early,
                all_results=det_out.all_results,
            )
        else:
            result = ClearOrSkippedOutput(status="clear", reason="completed")

        return Event(output=result.model_dump())
    except Exception:
        status = "error"
        raise
    finally:
        record_node_duration(
            "finish_clear_node",
            time.perf_counter() - t0,
            route=route,
            status=status,
        )


parallel_detect_node = ParallelEarlyAbortDetectorNode(name="parallel_detect_node")


@node(name="extract_frame_node")
async def extract_frame_node(ctx: Context, node_input: Any) -> Event:
    """Extracts the detected evidence JPEG frame via ffmpeg and uploads evidence artifacts."""
    t0 = time.perf_counter()
    status = "ok"
    try:
        det_out = (
            node_input
            if isinstance(node_input, ParallelDetectionOutput)
            else ParallelDetectionOutput.model_validate(node_input)
        )
        assert det_out.winning_detection is not None
        winning = det_out.winning_detection

        settings = get_settings()
        detection_id = f"det-{uuid.uuid4().hex[:12]}"
        frame_filename = f"{detection_id}.jpg"
        frame_path = settings.evidence_dir / frame_filename

        clip_filename = (
            det_out.clip_filename
            or (Path(det_out.clip_path).name if det_out.clip_path else "")
            or (Path(det_out.clip_gcs_uri).name if det_out.clip_gcs_uri else f"{detection_id}.mp4")
        )
        local_clip_path = (
            Path(det_out.clip_path) if det_out.clip_path else (settings.evidence_dir / clip_filename)
        )
        # In Vertex AI gs:// URI mode, the clip was never downloaded during clear screening;
        # download it now only because a threat was confirmed and ffmpeg needs the frame.
        if not local_clip_path.is_file() and det_out.clip_gcs_uri:
            local_clip_path = settings.evidence_dir / clip_filename
            await download_gcs_uri_to_file(det_out.clip_gcs_uri, local_clip_path)

        await extract_evidence_frame(
            clip_path=str(local_clip_path),
            timestamp_sec=winning.timestamp_sec,
            output_path=frame_path,
        )

        frame_url = f"/api/v1/evidence/{frame_filename}"
        clip_url = f"/api/v1/evidence/{clip_filename}"

        # Persist detected evidence to GCS when EVIDENCE_BUCKET is configured (Cloud Run)
        await upload_evidence_file(frame_path, frame_filename, content_type="image/jpeg")
        await upload_evidence_file(local_clip_path, clip_filename, content_type="video/mp4")

        extracted = ExtractedEvidenceOutput(
            detection_id=detection_id,
            tenant_id=det_out.tenant_id,
            camera_id=det_out.camera_id,
            camera_name=det_out.camera_name,
            camera_location=det_out.camera_location,
            appliance_id=det_out.appliance_id,
            clip_path=str(local_clip_path),
            clip_filename=clip_filename,
            clip_gcs_uri=det_out.clip_gcs_uri,
            frame_path=str(frame_path),
            frame_url=frame_url,
            clip_url=clip_url,
            captured_at=det_out.captured_at,
            aborted_early=det_out.aborted_early,
            execution_mode=det_out.execution_mode,
            cancelled_detectors=det_out.cancelled_detectors,
            detection=winning,
            matched_detections=det_out.matched_detections or [winning],
        )
        return Event(
            output=extracted.model_dump(),
            state={"extracted_evidence": extracted.model_dump()},
        )
    except Exception:
        status = "error"
        raise
    finally:
        record_node_duration(
            "extract_frame_node",
            time.perf_counter() - t0,
            route="next",
            status=status,
        )


@node(name="describe_detection_node")
async def describe_detection_node(ctx: Context, node_input: Any) -> Event:
    """Generates an operator-facing scene description using the JPEG frame or frame + clip.

    Controlled by DESCRIPTION_MODE ('frame_only', 'frame_and_clip', or 'disabled').
    Always fails open to the detector's original summary so a description error never
    blocks a threat from reaching human review.
    """
    t0 = time.perf_counter()
    route = "frame_only"
    status = "ok"
    try:
        extracted = (
            node_input
            if isinstance(node_input, ExtractedEvidenceOutput)
            else ExtractedEvidenceOutput.model_validate(node_input)
        )
        settings = get_settings()
        mode = settings.description_mode
        route = mode
        fallback_summary = extracted.detection.summary

        if mode == "disabled":
            described = DescribedEvidenceOutput(
                **extracted.model_dump(),
                description=fallback_summary,
                description_mode="disabled",
            )
            return Event(
                output=described.model_dump(),
                state={"described_evidence": described.model_dump()},
            )

        try:
            frame_file = Path(extracted.frame_path)
            frame_bytes = frame_file.read_bytes() if frame_file.is_file() else b""
            if not frame_bytes:
                raise FileNotFoundError(f"Evidence frame missing or empty: {extracted.frame_path}")

            mp4_bytes: bytes | None = None
            if mode == "frame_and_clip" and not (
                settings.use_vertex_ai and extracted.clip_gcs_uri and not settings.mock_inference
            ):
                clip_file = Path(extracted.clip_path)
                if clip_file.is_file():
                    mp4_bytes = clip_file.read_bytes()
                else:
                    logger.warning(
                        "DESCRIPTION_MODE=frame_and_clip but clip missing at %s; describing frame only",
                        extracted.clip_path,
                    )

            describer_fn = get_describer_callable()
            description_text = (await describer_fn(extracted, frame_bytes, mp4_bytes, mode)).strip()
            if not description_text:
                raise ValueError("Describer returned empty description")

            described = DescribedEvidenceOutput(
                **extracted.model_dump(),
                description=description_text,
                description_mode=mode,
            )
        except Exception as exc:
            logger.exception(
                "describe_detection_node failed for detection %s (mode=%s); falling back to detector summary: %s",
                extracted.detection_id,
                mode,
                exc,
            )
            route = "fallback"
            described = DescribedEvidenceOutput(
                **extracted.model_dump(),
                description=fallback_summary,
                description_mode="fallback",
            )

        return Event(
            output=described.model_dump(),
            state={"described_evidence": described.model_dump()},
        )
    except Exception:
        status = "error"
        raise
    finally:
        record_node_duration(
            "describe_detection_node",
            time.perf_counter() - t0,
            route=route,
            status=status,
        )


@node(name="register_review_node")
async def register_review_node(ctx: Context, node_input: Any) -> Event:
    """Registers the pending_review detection (with frame and description) in configuration-backend."""
    t0 = time.perf_counter()
    status = "ok"
    try:
        described = (
            node_input
            if isinstance(node_input, DescribedEvidenceOutput)
            else DescribedEvidenceOutput.model_validate(node_input)
        )
        winning = described.detection
        detection_id = described.detection_id

        adk_session_id = ctx.session.id if ctx.session else ""
        adk_invocation_id = ctx.invocation_id or ""
        interrupt_id = f"review_{detection_id}"

        matched = described.matched_detections or [winning]
        registration_payload: dict[str, Any] = {
            "id": detection_id,
            "tenant_id": described.tenant_id,
            "camera_id": described.camera_id,
            "appliance_id": (
                None
                if described.appliance_id in ("", "manual-upload", "gcs-event")
                else described.appliance_id
            ),
            "detector_key": winning.detector_key,
            "confidence": winning.confidence,
            "timestamp_sec": winning.timestamp_sec if winning.timestamp_sec is not None else 0.0,
            "bounding_box": winning.bounding_box,
            "bounding_box_json": winning.bounding_box,
            "matched_detections_json": [d.model_dump() for d in matched],
            "summary": winning.summary,
            "description": described.description,
            "frame_url": described.frame_url,
            "clip_url": described.clip_url,
            "adk_session_id": adk_session_id,
            "adk_invocation_id": adk_invocation_id,
            "interrupt_id": interrupt_id,
            "status": "pending_review",
        }

        persisted = await register_pending_detection(registration_payload)
        resolved_detection_id = str(
            persisted.get("id") or persisted.get("detection_id") or detection_id
        )

        evidence = EvidenceCaptureOutput(
            detection_id=resolved_detection_id,
            interrupt_id=interrupt_id,
            adk_session_id=adk_session_id,
            adk_invocation_id=adk_invocation_id,
            tenant_id=described.tenant_id,
            camera_id=described.camera_id,
            camera_name=described.camera_name,
            camera_location=described.camera_location,
            appliance_id=described.appliance_id,
            frame_path=described.frame_path,
            frame_url=described.frame_url,
            clip_url=described.clip_url,
            captured_at=described.captured_at,
            aborted_early=described.aborted_early,
            execution_mode=described.execution_mode,
            cancelled_detectors=described.cancelled_detectors,
            detection=winning,
            matched_detections=matched,
            description=described.description,
            description_mode=described.description_mode,
        )
        return Event(
            output=evidence.model_dump(),
            state={"pending_evidence": evidence.model_dump()},
        )
    except Exception:
        status = "error"
        raise
    finally:
        record_node_duration(
            "register_review_node",
            time.perf_counter() - t0,
            route="next",
            status=status,
        )


@node(name="human_review_node", rerun_on_resume=True)
async def human_review_node(ctx: Context, node_input: Any):
    """Pauses workflow via ADK RequestInput until a human reviewer confirms or dismisses."""
    t0 = time.perf_counter()
    route = "pause"
    status = "ok"
    try:
        evidence = (
            node_input
            if isinstance(node_input, EvidenceCaptureOutput)
            else EvidenceCaptureOutput.model_validate(node_input)
        )
        interrupt_id = evidence.interrupt_id

        if interrupt_id not in ctx.resume_inputs:
            route = "pause"
            yield RequestInput(
                interrupt_id=interrupt_id,
                message=(
                    f"Human review required: {evidence.detection.detector_key} detected "
                    f"({evidence.detection.confidence:.0%}) on camera "
                    f"{evidence.camera_name or evidence.camera_id}."
                ),
                payload=evidence.model_dump(),
                response_schema=HumanReviewDecision,
            )
            return

        raw_decision = ctx.resume_inputs[interrupt_id]
        decision = (
            raw_decision
            if isinstance(raw_decision, HumanReviewDecision)
            else HumanReviewDecision.model_validate(raw_decision)
        )
        reviewed = ReviewedDetectionOutput(
            evidence=evidence,
            decision=decision,
            reviewed_at=_utc_now_iso(),
        )
        route = "confirmed" if decision.approved else "dismissed"
        yield Event(
            output=reviewed.model_dump(),
            route=route,
            state={"review_decision": decision.model_dump()},
        )
    except Exception:
        status = "error"
        raise
    finally:
        record_node_duration(
            "human_review_node",
            time.perf_counter() - t0,
            route=route,
            status=status,
        )


@node(name="dispatch_webhooks_node")
async def dispatch_webhooks_node(ctx: Context, node_input: Any) -> Event:
    """Dispatches HMAC-SHA256 signed webhook alerts for human-confirmed detections."""
    t0 = time.perf_counter()
    status = "ok"
    try:
        reviewed = (
            node_input
            if isinstance(node_input, ReviewedDetectionOutput)
            else ReviewedDetectionOutput.model_validate(node_input)
        )
        ev = reviewed.evidence
        deliveries = await dispatch_tenant_webhooks(
            detection_id=ev.detection_id,
            tenant_id=ev.tenant_id,
            camera_id=ev.camera_id,
            camera_name=ev.camera_name,
            detector_key=ev.detection.detector_key,
            confidence=ev.detection.confidence,
            timestamp_sec=ev.detection.timestamp_sec,
            summary=ev.detection.summary,
            description=ev.description,
            matched_detections=[d.model_dump() for d in (ev.matched_detections or [ev.detection])],
            frame_url=ev.frame_url,
            clip_url=ev.clip_url,
            reviewed_by=reviewed.decision.reviewer,
            reviewed_at=reviewed.reviewed_at,
        )
        summary = WebhookDispatchSummary(
            detection_id=ev.detection_id,
            status="confirmed",
            reviewer=reviewed.decision.reviewer,
            reviewed_at=reviewed.reviewed_at,
            deliveries=deliveries,
        )
        return Event(output=summary.model_dump())
    except Exception:
        status = "error"
        raise
    finally:
        record_node_duration(
            "dispatch_webhooks_node",
            time.perf_counter() - t0,
            route="confirmed",
            status=status,
        )


@node(name="record_dismissal_node")
async def record_dismissal_node(ctx: Context, node_input: Any) -> Event:
    """Finalizes a human-dismissed detection without firing tenant webhooks."""
    t0 = time.perf_counter()
    status = "ok"
    try:
        reviewed = (
            node_input
            if isinstance(node_input, ReviewedDetectionOutput)
            else ReviewedDetectionOutput.model_validate(node_input)
        )
        summary = WebhookDispatchSummary(
            detection_id=reviewed.evidence.detection_id,
            status="dismissed",
            reviewer=reviewed.decision.reviewer,
            reviewed_at=reviewed.reviewed_at,
            deliveries=[],
        )
        return Event(output=summary.model_dump())
    except Exception:
        status = "error"
        raise
    finally:
        record_node_duration(
            "record_dismissal_node",
            time.perf_counter() - t0,
            route="dismissed",
            status=status,
        )


def build_video_detection_workflow(
    detector_node: ParallelEarlyAbortDetectorNode | None = None,
) -> Workflow:
    """Constructs the ADK graph Workflow for video threat detection."""
    detect = detector_node or parallel_detect_node
    return Workflow(
        # Keep in sync with create_params.root_agent_name in agents-cli-manifest.yaml.
        name="video_detection_workflow",
        edges=[
            (START, load_config_node),
            (
                load_config_node,
                {
                    "skip": finish_clear_node,
                    "analyze": detect,
                },
            ),
            (
                detect,
                {
                    "clear": finish_clear_node,
                    "detected": extract_frame_node,
                },
            ),
            (extract_frame_node, describe_detection_node),
            (describe_detection_node, register_review_node),
            (register_review_node, human_review_node),
            (
                human_review_node,
                {
                    "confirmed": dispatch_webhooks_node,
                    "dismissed": record_dismissal_node,
                },
            ),
        ],
    )


root_agent = build_video_detection_workflow()

app = App(
    root_agent=root_agent,
    name="app",
    resumability_config=ResumabilityConfig(is_resumable=True),
)
