"""OpenTelemetry custom latency and upload metrics for video-surveillance inference.

All instruments use low-cardinality attributes only (no tenant_id, camera_id,
appliance_id, or job_id labels) to keep Cloud Monitoring time-series volume and
cost minimal.

When ``OTEL_TO_CLOUD=true``, Google ADK configures the global OpenTelemetry
``MeterProvider`` to export over OTLP to ``https://telemetry.googleapis.com/v1/metrics``,
where these histograms appear in Cloud Monitoring (under ``Prometheus Target``) as:
  - ``prometheus.googleapis.com/video_surveillance.pipeline.node.duration/histogram``
  - ``prometheus.googleapis.com/video_surveillance.detector.duration/histogram``
  - ``prometheus.googleapis.com/video_surveillance.pipeline.e2e.duration/histogram``
  - ``prometheus.googleapis.com/video_surveillance.queue.wait.duration/histogram``
  - ``prometheus.googleapis.com/video_surveillance.ingest.duration/histogram``
  - ``prometheus.googleapis.com/video_surveillance.appliance.upload.duration/histogram``
  - ``prometheus.googleapis.com/video_surveillance.appliance.upload.bytes/histogram``
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from dataclasses import dataclass

from opentelemetry import metrics

logger = logging.getLogger(__name__)

_METER_NAME = "video_surveillance.inference"
_METER_VERSION = "0.1.0"

# Explicit histogram bucket boundaries (in seconds) tuned for video ingest + Gemini calls.
_LATENCY_BUCKETS_SEC: list[float] = [
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    20.0,
    40.0,
    60.0,
]

_BYTES_BUCKETS: list[float] = [
    65_536,
    262_144,
    524_288,
    1_048_576,
    2_097_152,
    5_242_880,
    10_485_760,
    20_971_520,
]


@dataclass(frozen=True)
class _Instruments:
    pipeline_node_duration: metrics.Histogram
    detector_duration: metrics.Histogram
    pipeline_e2e_duration: metrics.Histogram
    queue_wait_duration: metrics.Histogram
    ingest_duration: metrics.Histogram
    appliance_upload_duration: metrics.Histogram
    appliance_upload_bytes: metrics.Histogram


_instruments_lock = threading.Lock()
_instruments: _Instruments | None = None

_flush_lock = threading.Lock()
_last_flush_monotonic: float = 0.0


def _build_instruments() -> _Instruments:
    meter = metrics.get_meter(_METER_NAME, version=_METER_VERSION)
    return _Instruments(
        pipeline_node_duration=meter.create_histogram(
            name="video_surveillance.pipeline.node.duration",
            unit="s",
            description="Execution latency of each ADK video detection workflow node.",
            explicit_bucket_boundaries_advisory=_LATENCY_BUCKETS_SEC,
        ),
        detector_duration=meter.create_histogram(
            name="video_surveillance.detector.duration",
            unit="s",
            description="Latency of each individual Gemini detector call inside parallel_detect_node.",
            explicit_bucket_boundaries_advisory=_LATENCY_BUCKETS_SEC,
        ),
        pipeline_e2e_duration=meter.create_histogram(
            name="video_surveillance.pipeline.e2e.duration",
            unit="s",
            description="End-to-end execution latency of one ADK video_detection_workflow run.",
            explicit_bucket_boundaries_advisory=_LATENCY_BUCKETS_SEC,
        ),
        queue_wait_duration=meter.create_histogram(
            name="video_surveillance.queue.wait.duration",
            unit="s",
            description="Wait time between async job enqueue and worker execution start.",
            explicit_bucket_boundaries_advisory=_LATENCY_BUCKETS_SEC,
        ),
        ingest_duration=meter.create_histogram(
            name="video_surveillance.ingest.duration",
            unit="s",
            description="Server-side clip ingest latency (receive, GCS staging, queue enqueue).",
            explicit_bucket_boundaries_advisory=_LATENCY_BUCKETS_SEC,
        ),
        appliance_upload_duration=meter.create_histogram(
            name="video_surveillance.appliance.upload.duration",
            unit="s",
            description="Client-measured edge appliance to inference/GCS upload latency.",
            explicit_bucket_boundaries_advisory=_LATENCY_BUCKETS_SEC,
        ),
        appliance_upload_bytes=meter.create_histogram(
            name="video_surveillance.appliance.upload.bytes",
            unit="By",
            description="Size in bytes of MP4 clips uploaded by edge appliances.",
            explicit_bucket_boundaries_advisory=_BYTES_BUCKETS,
        ),
    )


def _get_instruments() -> _Instruments:
    global _instruments
    if _instruments is not None:
        return _instruments
    with _instruments_lock:
        if _instruments is None:
            _instruments = _build_instruments()
        return _instruments


def reset_metrics_cache() -> None:
    """Clears cached instruments and flush state (used in tests when swapping MeterProvider)."""
    global _instruments, _last_flush_monotonic
    with _instruments_lock:
        _instruments = None
    with _flush_lock:
        _last_flush_monotonic = 0.0


def _clamp_non_negative(value: float) -> float:
    return value if value >= 0.0 else 0.0


def record_node_duration(
    node: str,
    duration_sec: float,
    *,
    route: str = "next",
    status: str = "ok",
) -> None:
    """Records duration in seconds for a single ADK workflow node."""
    _get_instruments().pipeline_node_duration.record(
        _clamp_non_negative(duration_sec),
        attributes={
            "node": node,
            "route": route or "next",
            "status": status,
        },
    )


def record_detector_duration(
    detector_key: str,
    duration_sec: float,
    *,
    model: str,
    input_mode: str,
    outcome: str,
) -> None:
    """Records duration in seconds for a single detector invocation."""
    _get_instruments().detector_duration.record(
        _clamp_non_negative(duration_sec),
        attributes={
            "detector_key": detector_key,
            "model": model or "unknown",
            "input_mode": input_mode,
            "outcome": outcome,
        },
    )


def record_pipeline_e2e_duration(
    duration_sec: float,
    *,
    outcome: str,
    execution_mode: str,
) -> None:
    """Records end-to-end ADK workflow execution duration in seconds."""
    _get_instruments().pipeline_e2e_duration.record(
        _clamp_non_negative(duration_sec),
        attributes={
            "outcome": outcome,
            "execution_mode": execution_mode,
        },
    )


def record_queue_wait_duration(
    duration_sec: float,
    *,
    queue_backend: str,
) -> None:
    """Records async queue wait duration (worker start - enqueue timestamp) in seconds."""
    _get_instruments().queue_wait_duration.record(
        _clamp_non_negative(duration_sec),
        attributes={
            "queue_backend": queue_backend,
        },
    )


def record_ingest_duration(
    duration_sec: float,
    *,
    endpoint: str,
    stage: str,
    infer_mode: str,
    status: str = "ok",
) -> None:
    """Records server-side clip ingest stage latency in seconds."""
    _get_instruments().ingest_duration.record(
        _clamp_non_negative(duration_sec),
        attributes={
            "endpoint": endpoint,
            "stage": stage,
            "infer_mode": infer_mode,
            "status": status,
        },
    )


def record_appliance_upload_metrics(
    *,
    upload_mode: str,
    infer_mode: str,
    status: str = "ok",
    sign_duration_ms: float | None = None,
    transfer_duration_ms: float | None = None,
    trigger_duration_ms: float | None = None,
    total_duration_ms: float | None = None,
    clip_bytes: int | None = None,
) -> None:
    """Records client-measured appliance -> inference/GCS upload durations and payload size."""
    inst = _get_instruments()
    phases: list[tuple[str, float | None]] = [
        ("sign", sign_duration_ms),
        ("transfer", transfer_duration_ms),
        ("trigger", trigger_duration_ms),
        ("total", total_duration_ms),
    ]
    for phase, dur_ms in phases:
        if dur_ms is not None and dur_ms >= 0.0:
            inst.appliance_upload_duration.record(
                dur_ms / 1000.0,
                attributes={
                    "upload_mode": upload_mode,
                    "phase": phase,
                    "infer_mode": infer_mode,
                    "status": status,
                },
            )
    if clip_bytes is not None and clip_bytes >= 0:
        inst.appliance_upload_bytes.record(
            float(clip_bytes),
            attributes={"upload_mode": upload_mode},
        )


def _flush_min_interval_sec() -> float:
    raw = os.getenv("OTEL_METRICS_FLUSH_MIN_INTERVAL_SEC", "10.0").strip()
    try:
        return max(5.0, float(raw))
    except ValueError:
        return 10.0


async def maybe_flush_metrics(timeout_millis: int = 2000) -> bool:
    """Flushes the active SDK MeterProvider with a cooldown for Cloud Run CPU-throttling.

    Under Cloud Run request-based CPU throttling, the PeriodicExportingMetricReader's
    background thread is starved after a request completes. Flushing at most once per
    cooldown window ensures sparse test clips still export promptly without violating
    Cloud Monitoring's minimum sampling interval.
    """
    global _last_flush_monotonic
    provider = metrics.get_meter_provider()
    force_flush = getattr(provider, "force_flush", None)
    if not callable(force_flush):
        return False

    now = time.monotonic()
    min_interval = _flush_min_interval_sec()
    with _flush_lock:
        if _last_flush_monotonic > 0.0 and (now - _last_flush_monotonic) < min_interval:
            return False
        _last_flush_monotonic = now

    try:
        return bool(await asyncio.to_thread(force_flush, timeout_millis))
    except Exception as exc:
        logger.debug("OTEL MeterProvider force_flush failed (non-fatal): %s", exc)
        return False
