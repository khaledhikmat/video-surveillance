"""Multimodal scene description generator for post-extraction human review triage."""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from google.genai import types

from app.config import DescriptionMode, get_settings
from app.detectors import _get_genai_client
from app.schemas import ExtractedEvidenceOutput, SceneDescriptionResponse

logger = logging.getLogger(__name__)

DescriberCallable = Callable[
    [ExtractedEvidenceOutput, bytes, bytes | None, DescriptionMode],
    Awaitable[str],
]

_describer_override: DescriberCallable | None = None


def set_describer_callable(fn: DescriberCallable | None) -> None:
    """Registers a custom describer callable (used in tests/offline verification)."""
    global _describer_override
    _describer_override = fn


def reset_describer_callable() -> None:
    """Clears any custom describer callable override."""
    set_describer_callable(None)


def get_describer_callable() -> DescriberCallable:
    """Returns the active describer callable (override or Gemini implementation)."""
    if _describer_override is not None:
        return _describer_override
    return describe_detection_with_gemini


def _format_description(parsed: SceneDescriptionResponse) -> str:
    scene = (parsed.scene_description or "").strip()
    caveats = (parsed.false_positive_notes or "").strip()
    if scene and caveats:
        return f"{scene}\n\nReviewer caveats: {caveats}"
    return scene or caveats


def _build_description_prompt(
    evidence: ExtractedEvidenceOutput,
    mode: DescriptionMode,
) -> str:
    det = evidence.detection
    location_part = (
        f" (location: {evidence.camera_location})"
        if evidence.camera_location
        else ""
    )
    bbox_part = (
        f"Normalized bounding box [ymin, xmin, ymax, xmax] (0-1000): {det.bounding_box}\n"
        if det.bounding_box
        else ""
    )
    ts_part = (
        f"Peak detection timestamp: {det.timestamp_sec:.2f}s into 5s clip\n"
        if det.timestamp_sec is not None
        else ""
    )
    if mode == "frame_and_clip":
        media_guidance = (
            "You are given BOTH the extracted JPEG evidence frame (the still image the human "
            "reviewer sees) AND the full 5-second MP4 surveillance clip.\n"
            "Describe what is visible in the evidence frame and explain the motion, progression, "
            "and apparent intent observed across the 5-second clip."
        )
    else:
        media_guidance = (
            "You are given the extracted JPEG evidence frame (the exact still image the human "
            "reviewer sees).\n"
            "Describe objectively what is visible in this frame, including whether the flagged "
            "object or hazard is clearly visible inside or near the bounding box."
        )

    secondary = [
        d for d in (evidence.matched_detections or []) if d.detector_key != det.detector_key
    ]
    co_detected_part = ""
    if secondary:
        lines = [
            f"  - {d.detector_key} ({d.confidence:.0%}"
            + (f", @{d.timestamp_sec:.2f}s" if d.timestamp_sec is not None else "")
            + f"): {d.summary or 'No summary'}"
            for d in secondary
        ]
        co_detected_part = (
            "Additional co-detected threats in this same clip:\n"
            + "\n".join(lines)
            + "\nAddress both the primary and co-detected threats in your description.\n"
        )

    return (
        "You are a senior Security Operations Center (SOC) triage analyst preparing a brief for "
        "a human reviewer who must decide whether to confirm or dismiss an automated alert.\n\n"
        f"Camera: {evidence.camera_name or evidence.camera_id}{location_part}\n"
        f"Primary triggered detector: {det.detector_key} (confidence: {det.confidence:.0%})\n"
        f"{ts_part}"
        f"{bbox_part}"
        f"Initial detector note: {det.summary or 'None'}\n"
        f"{co_detected_part}\n"
        f"{media_guidance}\n\n"
        "Return JSON strictly matching the schema:\n"
        "- scene_description: Detailed 2-4 sentence factual, objective description of subjects, "
        "appearance/clothing, the flagged object or hazard, spatial location in the scene, and "
        "observed actions.\n"
        "- false_positive_notes: Concise note on any visual ambiguity, blur, occlusion, or "
        "plausible benign explanation (e.g., phone, tool, umbrella, steam, glare) the reviewer "
        "should double-check; leave empty if visually unambiguous.\n"
    )


async def describe_detection_mock(
    evidence: ExtractedEvidenceOutput,
    frame_bytes: bytes,
    mp4_bytes: bytes | None,
    mode: DescriptionMode,
) -> str:
    """Deterministic offline scene description for MOCK_INFERENCE=true mode."""
    det = evidence.detection
    cam_label = evidence.camera_name or evidence.camera_id
    if evidence.camera_location:
        cam_label = f"{cam_label} ({evidence.camera_location})"

    if mode == "frame_and_clip" and mp4_bytes is not None:
        media_detail = (
            f"extracted JPEG frame ({len(frame_bytes)} bytes) and 5-second MP4 clip "
            f"({len(mp4_bytes)} bytes)"
        )
    else:
        media_detail = f"extracted JPEG frame ({len(frame_bytes)} bytes)"

    ts_detail = (
        f" around {det.timestamp_sec:.2f}s"
        if det.timestamp_sec is not None
        else ""
    )
    secondary = [
        d for d in (evidence.matched_detections or []) if d.detector_key != det.detector_key
    ]
    co_detail = ""
    if secondary:
        co_list = ", ".join(f"{d.detector_key} ({d.confidence:.0%})" for d in secondary)
        co_detail = f" Co-detected: {co_list}."
    return (
        f"[MOCK/{mode}] Inspected {media_detail} from {cam_label}. "
        f"Flagged '{det.detector_key}' at {det.confidence:.0%} confidence{ts_detail}.{co_detail} "
        f"{det.summary}"
    ).strip()


async def describe_detection_with_gemini(
    evidence: ExtractedEvidenceOutput,
    frame_bytes: bytes,
    mp4_bytes: bytes | None,
    mode: DescriptionMode,
) -> str:
    """Calls Gemini multimodal to produce a human-review triage description."""
    settings = get_settings()
    if settings.mock_inference:
        return await describe_detection_mock(evidence, frame_bytes, mp4_bytes, mode)

    client = _get_genai_client()
    prompt = _build_description_prompt(evidence, mode)

    contents: list[Any] = [
        types.Part.from_bytes(data=frame_bytes, mime_type="image/jpeg"),
    ]
    if mode == "frame_and_clip":
        if settings.use_vertex_ai and evidence.clip_gcs_uri:
            contents.append(
                types.Part.from_uri(
                    file_uri=evidence.clip_gcs_uri,
                    mime_type="video/mp4",
                )
            )
        elif mp4_bytes:
            contents.append(types.Part.from_bytes(data=mp4_bytes, mime_type="video/mp4"))
    contents.append(prompt)

    response = await client.aio.models.generate_content(
        model=settings.description_model,
        contents=contents,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=SceneDescriptionResponse,
            temperature=0.2,
        ),
    )

    if getattr(response, "parsed", None) is not None:
        parsed = response.parsed
        if isinstance(parsed, SceneDescriptionResponse):
            return _format_description(parsed)
        return _format_description(SceneDescriptionResponse.model_validate(parsed))

    raw_text = (response.text or "").strip()
    if not raw_text:
        return ""
    try:
        return _format_description(SceneDescriptionResponse.model_validate(json.loads(raw_text)))
    except Exception:
        return raw_text
