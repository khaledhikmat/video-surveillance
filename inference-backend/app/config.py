"""Runtime configuration for inference-backend."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

logger = logging.getLogger(__name__)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent

DescriptionMode = Literal["frame_only", "frame_and_clip", "disabled"]
DetectionExecutionMode = Literal["respect_detector", "no_abort", "abort_on_first"]

_DESCRIPTION_MODE_ALIASES: dict[str, DescriptionMode] = {
    "frame_only": "frame_only",
    "frame": "frame_only",
    "jpeg": "frame_only",
    "image": "frame_only",
    "frame_and_clip": "frame_and_clip",
    "both": "frame_and_clip",
    "frame+clip": "frame_and_clip",
    "clip": "frame_and_clip",
    "disabled": "disabled",
    "off": "disabled",
    "none": "disabled",
    "false": "disabled",
}

_DETECTION_EXECUTION_MODE_ALIASES: dict[str, DetectionExecutionMode] = {
    "respect_detector": "respect_detector",
    "per_detector": "respect_detector",
    "detector": "respect_detector",
    "auto": "respect_detector",
    "no_abort": "no_abort",
    "collect_all": "no_abort",
    "parallel_all": "no_abort",
    "all": "no_abort",
    "off": "no_abort",
    "false": "no_abort",
    "abort_on_first": "abort_on_first",
    "strict": "abort_on_first",
    "first_hit": "abort_on_first",
    "abort": "abort_on_first",
    "true": "abort_on_first",
}


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def parse_description_mode(
    value: str | None,
    default: DescriptionMode = "frame_only",
) -> DescriptionMode:
    """Normalizes DESCRIPTION_MODE into 'frame_only', 'frame_and_clip', or 'disabled'."""
    if value is None or not value.strip():
        return default
    normalized = value.strip().lower()
    if normalized in _DESCRIPTION_MODE_ALIASES:
        return _DESCRIPTION_MODE_ALIASES[normalized]
    logger.warning(
        "Unknown DESCRIPTION_MODE=%r; falling back to %r (valid: frame_only, frame_and_clip, disabled)",
        value,
        default,
    )
    return default


def parse_detection_execution_mode(
    value: str | None,
    default: DetectionExecutionMode = "respect_detector",
) -> DetectionExecutionMode:
    """Normalizes DETECTION_EXECUTION_MODE into 'respect_detector', 'no_abort', or 'abort_on_first'."""
    if value is None or not value.strip():
        return default
    normalized = value.strip().lower()
    if normalized in _DETECTION_EXECUTION_MODE_ALIASES:
        return _DETECTION_EXECUTION_MODE_ALIASES[normalized]
    logger.warning(
        "Unknown DETECTION_EXECUTION_MODE=%r; falling back to %r "
        "(valid: respect_detector, no_abort, abort_on_first)",
        value,
        default,
    )
    return default


@dataclass(frozen=True)
class Settings:
    detector_model: str
    description_model: str
    description_mode: DescriptionMode
    detection_execution_mode: DetectionExecutionMode
    gemini_api_key: str | None
    use_vertex_ai: bool
    gcp_project: str | None
    gcp_location: str
    config_backend_url: str
    internal_service_api_key: str
    evidence_dir: Path
    evidence_bucket: str | None
    evidence_gcs_prefix: str
    public_base_url: str
    mock_inference: bool
    mock_trigger_detector: str | None
    webhook_max_retries: int
    webhook_retry_base_delay_sec: float
    http_timeout_sec: float


def get_settings() -> Settings:
    """Reads settings dynamically from the environment so tests can override env vars."""
    raw_evidence = os.getenv("EVIDENCE_DIR", "./data/evidence")
    evidence_path = Path(raw_evidence)
    if not evidence_path.is_absolute():
        evidence_path = (_PROJECT_ROOT / evidence_path).resolve()

    detector_model = os.getenv("DETECTOR_MODEL", "gemini-helium")
    description_model = (os.getenv("DESCRIPTION_MODEL") or "").strip() or detector_model

    return Settings(
        detector_model=detector_model,
        description_model=description_model,
        description_mode=parse_description_mode(os.getenv("DESCRIPTION_MODE"), default="frame_only"),
        detection_execution_mode=parse_detection_execution_mode(
            os.getenv("DETECTION_EXECUTION_MODE"),
            default="respect_detector",
        ),
        gemini_api_key=os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"),
        use_vertex_ai=_parse_bool(os.getenv("GOOGLE_GENAI_USE_VERTEXAI"), default=False),
        gcp_project=os.getenv("GOOGLE_CLOUD_PROJECT"),
        gcp_location=os.getenv("GOOGLE_CLOUD_LOCATION", "global"),
        config_backend_url=os.getenv("CONFIG_BACKEND_URL", "http://localhost:8001").rstrip("/"),
        internal_service_api_key=os.getenv("INTERNAL_SERVICE_API_KEY", "dev-internal-key"),
        evidence_dir=evidence_path,
        evidence_bucket=os.getenv("EVIDENCE_BUCKET") or None,
        evidence_gcs_prefix=(os.getenv("EVIDENCE_GCS_PREFIX", "evidence").strip("/") or "evidence"),
        public_base_url=os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/"),
        mock_inference=_parse_bool(os.getenv("MOCK_INFERENCE"), default=False),
        mock_trigger_detector=os.getenv("MOCK_TRIGGER_DETECTOR") or None,
        webhook_max_retries=int(os.getenv("WEBHOOK_MAX_RETRIES", "3")),
        webhook_retry_base_delay_sec=float(os.getenv("WEBHOOK_RETRY_BASE_DELAY_SEC", "0.5")),
        http_timeout_sec=float(os.getenv("HTTP_TIMEOUT_SEC", "15.0")),
    )
