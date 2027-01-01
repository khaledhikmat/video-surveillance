"""Gemini multimodal video detectors and strict first-hit early-abort ADK workflow node."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path
from typing import Any

from google import genai
from google.adk.agents.context import Context
from google.adk.events.event import Event
from google.adk.workflow import Node
from google.genai import types
from pydantic import Field

from app.config import DetectionExecutionMode, get_settings
from app.metrics import record_detector_duration, record_node_duration
from app.schemas import (
    DetectorResult,
    DetectorSpec,
    ParallelDetectionOutput,
    ResolvedInferenceContext,
)

logger = logging.getLogger(__name__)

DetectorCallable = Callable[
    [DetectorSpec, bytes, ResolvedInferenceContext],
    Awaitable[DetectorResult],
]

_detector_override: DetectorCallable | None = None
_genai_client: genai.Client | None = None


def set_detector_callable(fn: DetectorCallable | None) -> None:
    """Registers a custom detector callable (used in tests/offline verification)."""
    global _detector_override
    _detector_override = fn


def reset_detector_callable() -> None:
    """Clears any custom detector callable override."""
    set_detector_callable(None)


def _get_genai_client() -> genai.Client:
    """Returns a configured google.genai.Client (AI Studio by default, Vertex AI optional)."""
    global _genai_client
    if _genai_client is not None:
        return _genai_client

    settings = get_settings()
    if settings.use_vertex_ai:
        _genai_client = genai.Client(
            vertexai=True,
            project=settings.gcp_project,
            location=settings.gcp_location,
        )
    else:
        if not settings.gemini_api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not set in inference-backend. "
                "Export GEMINI_API_KEY before starting Docker Compose, or set MOCK_INFERENCE=true."
            )
        _genai_client = genai.Client(api_key=settings.gemini_api_key)
    return _genai_client


def _build_detector_prompt(spec: DetectorSpec, context: ResolvedInferenceContext) -> str:
    instructions = spec.prompt_instructions.strip() or (
        f"Inspect this 5-second security camera clip for any evidence of '{spec.key}'."
    )
    return (
        f"You are an automated physical security video detector.\n"
        f"Detector key: {spec.key}\n"
        f"Detector display name: {spec.display_name or spec.key}\n"
        f"Camera: {context.camera_name or context.camera_id} (tenant: {context.tenant_id})\n"
        f"Detection instructions:\n{instructions}\n\n"
        f"Analyze the entire 5-second MP4 video clip carefully.\n"
        f"Return JSON strictly matching the schema:\n"
        f"- detector_key: MUST be '{spec.key}'\n"
        f"- detected: true if clearly present, false otherwise\n"
        f"- confidence: float in [0.0, 1.0]\n"
        f"- timestamp_sec: float seconds into the clip where the threat is most clearly visible (null if not detected)\n"
        f"- bounding_box: optional [ymin, xmin, ymax, xmax] integer coordinates normalized to 0-1000 (null if not detected)\n"
        f"- summary: concise 1-2 sentence factual justification.\n"
    )


async def analyze_clip_mock(
    spec: DetectorSpec,
    mp4_bytes: bytes,
    context: ResolvedInferenceContext,
) -> DetectorResult:
    """Deterministic offline detector for MOCK_INFERENCE=true mode."""
    settings = get_settings()
    filename_stem = Path(context.clip_filename or context.clip_path).stem.lower()
    filename_tokens = {tok for tok in re.split(r"[^a-z0-9]+", filename_stem) if tok}
    trigger_env = (settings.mock_trigger_detector or "").strip().lower()

    should_trigger = False
    if trigger_env and trigger_env == spec.key.lower():
        should_trigger = True
    elif trigger_env == "any":
        should_trigger = True
    elif spec.key.lower() in filename_tokens:
        should_trigger = True
    elif bool(filename_tokens & {"threat", "alert", "trigger"}) and spec.key.lower() == "firearm":
        should_trigger = True

    if should_trigger:
        return DetectorResult(
            detector_key=spec.key,
            detected=True,
            confidence=0.92,
            timestamp_sec=1.5,
            bounding_box=[180, 220, 740, 680],
            summary=f"[MOCK] Confirmed {spec.display_name or spec.key} in clip {context.clip_filename or context.clip_path} ({len(mp4_bytes)} bytes).",
        )

    return DetectorResult(
        detector_key=spec.key,
        detected=False,
        confidence=0.04,
        timestamp_sec=None,
        bounding_box=None,
        summary=f"[MOCK] No {spec.display_name or spec.key} detected.",
    )


async def analyze_clip_with_gemini(
    spec: DetectorSpec,
    mp4_bytes: bytes,
    context: ResolvedInferenceContext,
) -> DetectorResult:
    """Runs Gemini multimodal video understanding via Vertex AI gs:// URI or inline MP4 bytes."""
    settings = get_settings()
    if settings.mock_inference:
        return await analyze_clip_mock(spec, mp4_bytes, context)

    use_gcs_uri = settings.use_vertex_ai and bool(context.clip_gcs_uri)
    if use_gcs_uri:
        video_part = types.Part.from_uri(
            file_uri=context.clip_gcs_uri,  # type: ignore[arg-type]
            mime_type="video/mp4",
        )
    else:
        if len(mp4_bytes) > 19 * 1024 * 1024:
            raise ValueError(
                f"Clip is {len(mp4_bytes) / (1024 * 1024):.1f} MB, exceeding the 19 MB inline Gemini limit. "
                "Upload a shorter ~5-second MP4 clip or use Vertex AI with GCS upload."
            )
        video_part = types.Part.from_bytes(data=mp4_bytes, mime_type="video/mp4")

    client = _get_genai_client()
    prompt = _build_detector_prompt(spec, context)
    logger.info(
        "Running Gemini detector=%s model=%s input=%s clip=%s",
        spec.key,
        settings.detector_model,
        "vertex_gcs_uri" if use_gcs_uri else f"inline_bytes({len(mp4_bytes)})",
        context.clip_gcs_uri or context.clip_filename or context.clip_path,
    )

    gen_config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=DetectorResult,
        temperature=0.1,
        thinking_config=types.ThinkingConfig(thinking_level="low"),
        http_options=types.HttpOptions(timeout=45_000),
    )

    response = await asyncio.wait_for(
        client.aio.models.generate_content(
            model=settings.detector_model,
            contents=[video_part, prompt],
            config=gen_config,
        ),
        timeout=50.0,
    )

    if getattr(response, "parsed", None) is not None:
        parsed = response.parsed
        if isinstance(parsed, DetectorResult):
            result = parsed
        else:
            result = DetectorResult.model_validate(parsed)
    else:
        raw_text = (response.text or "").strip()
        result = DetectorResult.model_validate(json.loads(raw_text))

    # Guarantee detector_key matches spec and confidence stays clamped
    return result.model_copy(
        update={
            "detector_key": spec.key,
            "confidence": max(0.0, min(1.0, float(result.confidence))),
        }
    )


class ParallelEarlyAbortDetectorNode(Node):
    """Custom ADK Workflow Node running attached detectors concurrently.

    Supports three configurable execution modes (via ``DETECTION_EXECUTION_MODE`` or
    node-level ``execution_mode`` override):
      - ``respect_detector`` (default): honors each detector's ``abort_on_detect`` flag.
      - ``no_abort``: never cancels sibling detectors; collects every positive hit.
      - ``abort_on_first``: cancels remaining detectors immediately on the first positive hit.
    """

    name: str = "parallel_detect"
    detector_fn: Any = Field(default=None, exclude=True)
    execution_mode: DetectionExecutionMode | None = Field(default=None, exclude=True)

    def _resolve_detector_fn(self) -> DetectorCallable:
        if self.detector_fn is not None:
            return self.detector_fn
        if _detector_override is not None:
            return _detector_override
        return analyze_clip_with_gemini

    def _resolve_execution_mode(self) -> DetectionExecutionMode:
        if self.execution_mode is not None:
            return self.execution_mode
        return get_settings().detection_execution_mode

    async def _run_one(
        self,
        spec: DetectorSpec,
        mp4_bytes: bytes,
        context: ResolvedInferenceContext,
    ) -> DetectorResult:
        fn = self._resolve_detector_fn()
        settings = get_settings()
        if settings.mock_inference:
            input_mode = "mock"
        elif settings.use_vertex_ai and context.clip_gcs_uri:
            input_mode = "gcs_uri"
        else:
            input_mode = "inline"

        t0 = time.perf_counter()
        outcome = "error"
        try:
            result = await fn(spec, mp4_bytes, context)
            outcome = (
                "detected"
                if (result.detected and result.confidence >= spec.threshold)
                else "clear"
            )
            return result
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception:
            outcome = "error"
            raise
        finally:
            record_detector_duration(
                spec.key,
                time.perf_counter() - t0,
                model=settings.detector_model,
                input_mode=input_mode,
                outcome=outcome,
            )

    async def run_node_impl(
        self, *, ctx: Context, node_input: Any
    ) -> AsyncGenerator[Any, None]:
        node_t0 = time.perf_counter()
        node_route = "clear"
        node_status = "ok"
        try:
            resolved = (
                node_input
                if isinstance(node_input, ResolvedInferenceContext)
                else ResolvedInferenceContext.model_validate(node_input)
            )
            exec_mode = self._resolve_execution_mode()
            detectors = resolved.detectors
            if not detectors:
                output = ParallelDetectionOutput(
                    triggered=False,
                    aborted_early=False,
                    execution_mode=exec_mode,
                    tenant_id=resolved.tenant_id,
                    camera_id=resolved.camera_id,
                    camera_name=resolved.camera_name,
                    camera_location=resolved.camera_location,
                    appliance_id=resolved.appliance_id,
                    clip_path=resolved.clip_path,
                    clip_filename=resolved.clip_filename,
                    captured_at=resolved.captured_at,
                )
                node_route = "clear"
                yield Event(
                    output=output.model_dump(),
                    route="clear",
                    state={"detection_output": output.model_dump()},
                )
                return

            clip_path_str = resolved.clip_path
            mp4_bytes = b""
            settings = get_settings()
            use_vertex_gcs_uri = (
                settings.use_vertex_ai
                and bool(resolved.clip_gcs_uri)
                and not settings.mock_inference
                and self.detector_fn is None
                and _detector_override is None
            )
            if not use_vertex_gcs_uri:
                clip_file = Path(clip_path_str) if clip_path_str else None
                if (clip_file is None or not clip_file.is_file()) and resolved.clip_gcs_uri:
                    from app.tools import download_gcs_uri_to_file

                    fallback_name = (
                        resolved.clip_filename or Path(resolved.clip_gcs_uri).name or "clip.mp4"
                    )
                    target_path = settings.evidence_dir / fallback_name
                    await download_gcs_uri_to_file(resolved.clip_gcs_uri, target_path)
                    clip_file = target_path
                    clip_path_str = str(target_path)
                    resolved = resolved.model_copy(
                        update={"clip_path": clip_path_str, "clip_filename": fallback_name}
                    )
                if clip_file is not None and clip_file.is_file():
                    mp4_bytes = clip_file.read_bytes()

            task_to_spec: dict[asyncio.Task[DetectorResult], DetectorSpec] = {
                asyncio.create_task(
                    self._run_one(spec, mp4_bytes, resolved),
                    name=f"detector:{spec.key}",
                ): spec
                for spec in detectors
            }
            pending: set[asyncio.Task[DetectorResult]] = set(task_to_spec.keys())

            all_results: list[DetectorResult] = []
            matched_detections: list[DetectorResult] = []
            detector_errors: list[str] = []
            cancelled_detectors: list[str] = []
            aborted_early = False

            try:
                while pending:
                    done, pending = await asyncio.wait(
                        pending,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    abort_now = False
                    for finished_task in done:
                        spec = task_to_spec[finished_task]
                        try:
                            result = finished_task.result()
                        except asyncio.CancelledError:
                            cancelled_detectors.append(spec.key)
                            continue
                        except Exception as exc:
                            logger.exception("Detector %s failed: %s", spec.key, exc)
                            detector_errors.append(f"{spec.key}: {exc}")
                            result = DetectorResult(
                                detector_key=spec.key,
                                detected=False,
                                confidence=0.0,
                                summary=f"Detector execution error: {exc}",
                            )

                        all_results.append(result)

                        if result.detected and result.confidence >= spec.threshold:
                            matched_detections.append(result)
                            should_abort = exec_mode == "abort_on_first" or (
                                exec_mode == "respect_detector" and spec.abort_on_detect
                            )
                            if should_abort:
                                abort_now = True
                                break

                    if abort_now and pending:
                        aborted_early = True
                        for p_task in pending:
                            cancelled_detectors.append(task_to_spec[p_task].key)
                            p_task.cancel()
                        await asyncio.gather(*pending, return_exceptions=True)
                        pending.clear()
                        break
                    if abort_now:
                        break
            finally:
                # Ensure no orphan tasks remain on outer cancellation or exception
                if pending:
                    for p_task in pending:
                        p_task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)

            if not matched_detections and len(detector_errors) == len(detectors):
                raise RuntimeError(f"All detectors failed: {'; '.join(detector_errors)}")

            # Order matched detections by highest confidence (preserving arrival order on ties)
            ordered_matches = sorted(
                matched_detections,
                key=lambda d: d.confidence,
                reverse=True,
            )
            winning_detection = ordered_matches[0] if ordered_matches else None

            output = ParallelDetectionOutput(
                triggered=winning_detection is not None,
                aborted_early=aborted_early,
                execution_mode=exec_mode,
                winning_detection=winning_detection,
                matched_detections=ordered_matches,
                all_results=all_results,
                cancelled_detectors=cancelled_detectors,
                tenant_id=resolved.tenant_id,
                camera_id=resolved.camera_id,
                camera_name=resolved.camera_name,
                camera_location=resolved.camera_location,
                appliance_id=resolved.appliance_id,
                clip_path=resolved.clip_path,
                clip_filename=resolved.clip_filename,
                clip_gcs_uri=resolved.clip_gcs_uri,
                captured_at=resolved.captured_at,
            )

            node_route = "detected" if winning_detection is not None else "clear"
            yield Event(
                output=output.model_dump(),
                route=node_route,
                state={"detection_output": output.model_dump()},
            )
        except Exception:
            node_status = "error"
            raise
        finally:
            record_node_duration(
                self.name or "parallel_detect_node",
                time.perf_counter() - node_t0,
                route=node_route,
                status=node_status,
            )
