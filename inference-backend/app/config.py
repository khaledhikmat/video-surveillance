"""Runtime configuration for inference-backend."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    detector_model: str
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

    return Settings(
        detector_model=os.getenv("DETECTOR_MODEL", "gemini-helium"),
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
