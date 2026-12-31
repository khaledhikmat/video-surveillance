"""External integration helpers: config-backend client, ffmpeg frame capture, and HMAC webhooks."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import hmac
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx

from app.config import get_settings
from app.schemas import CameraInferenceConfig, SignedUploadResponse, WebhookDeliveryRecord

logger = logging.getLogger(__name__)

HttpClientFactory = Callable[[], httpx.AsyncClient]
GcsSignerCallable = Callable[[str, str, str, str], Awaitable[SignedUploadResponse]]
GcsDownloaderCallable = Callable[[str, Path], Awaitable[Path]]

_http_client_factory: HttpClientFactory | None = None
_gcs_signer_override: GcsSignerCallable | None = None
_gcs_downloader_override: GcsDownloaderCallable | None = None
_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9._-]+")


def set_http_client_factory(factory: HttpClientFactory | None) -> None:
    """Allows tests to inject a custom httpx.AsyncClient (e.g. MockTransport)."""
    global _http_client_factory
    _http_client_factory = factory


def reset_http_client_factory() -> None:
    """Restores the default httpx.AsyncClient factory."""
    set_http_client_factory(None)


def set_gcs_signer_override(fn: GcsSignerCallable | None) -> None:
    """Allows tests to inject a mock GCS signed-URL generator."""
    global _gcs_signer_override
    _gcs_signer_override = fn


def set_gcs_downloader_override(fn: GcsDownloaderCallable | None) -> None:
    """Allows tests to inject a mock gs:// clip downloader."""
    global _gcs_downloader_override
    _gcs_downloader_override = fn


def reset_gcs_overrides() -> None:
    """Restores default GCS signing and download implementations."""
    set_gcs_signer_override(None)
    set_gcs_downloader_override(None)


def _make_http_client() -> httpx.AsyncClient:
    if _http_client_factory is not None:
        return _http_client_factory()
    settings = get_settings()
    return httpx.AsyncClient(timeout=settings.http_timeout_sec)


def _service_headers() -> dict[str, str]:
    settings = get_settings()
    return {"X-API-Key": settings.internal_service_api_key}


def _parse_iso_utc(raw: str | None) -> datetime.datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.UTC)
        return dt.astimezone(datetime.UTC)
    except ValueError:
        return None


def sign_webhook_payload(secret: str, body_bytes: bytes) -> str:
    """Computes the frozen X-VideoDetector-Signature HMAC-SHA256 header value."""
    digest = hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def build_public_evidence_url(relative_or_absolute: str) -> str:
    """Converts a relative /api/v1/evidence/... path to an absolute public URL."""
    if relative_or_absolute.startswith(("http://", "https://")):
        return relative_or_absolute
    settings = get_settings()
    path = relative_or_absolute if relative_or_absolute.startswith("/") else f"/{relative_or_absolute}"
    return f"{settings.public_base_url}{path}"


async def fetch_camera_inference_config(
    tenant_id: str,
    camera_id: str,
) -> CameraInferenceConfig | None:
    """Fetches camera active/paused state and attached detectors from configuration-backend."""
    settings = get_settings()
    url = f"{settings.config_backend_url}/api/v1/cameras/{camera_id}/inference-config"
    async with _make_http_client() as client:
        resp = await client.get(url, headers=_service_headers())
        if resp.status_code == 404:
            logger.info("Camera %s not found in configuration-backend", camera_id)
            return None
        resp.raise_for_status()
        cfg = CameraInferenceConfig.model_validate(resp.json())

    # Strict tenant isolation check
    if cfg.tenant_id != tenant_id:
        logger.warning(
            "Tenant mismatch for camera %s: requested=%s actual=%s",
            camera_id,
            tenant_id,
            cfg.tenant_id,
        )
        return None

    # Double-check paused_until timestamp defensively
    if not cfg.is_paused and cfg.paused_until:
        paused_dt = _parse_iso_utc(cfg.paused_until)
        if paused_dt and paused_dt > datetime.datetime.now(datetime.UTC):
            cfg.is_paused = True

    return cfg


async def extract_evidence_frame(
    clip_path: str,
    timestamp_sec: float | None,
    output_path: Path,
) -> Path:
    """Extracts a single JPEG evidence frame from a 5s MP4 clip using ffmpeg."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    ts = max(0.0, float(timestamp_sec)) if timestamp_sec is not None else 0.0

    async def _run_ffmpeg(seek_sec: float) -> tuple[int, bytes]:
        cmd = [
            "ffmpeg",
            "-y",
            "-ss",
            f"{seek_sec:.3f}",
            "-i",
            str(clip_path),
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(output_path),
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        return proc.returncode or 0, stderr

    rc, stderr = await _run_ffmpeg(ts)
    if (rc != 0 or not output_path.exists() or output_path.stat().st_size == 0) and ts > 0.0:
        logger.warning(
            "ffmpeg seek at %.3fs produced no frame for %s; retrying at 0.0s",
            ts,
            clip_path,
        )
        rc, stderr = await _run_ffmpeg(0.0)

    if rc != 0 or not output_path.exists() or output_path.stat().st_size == 0:
        err_text = stderr.decode("utf-8", errors="replace")[-500:]
        raise RuntimeError(f"ffmpeg frame extraction failed (rc={rc}): {err_text}")

    return output_path


_gcs_client: Any | None = None


def _get_gcs_client() -> Any:
    global _gcs_client
    if _gcs_client is None:
        from google.cloud import storage

        _gcs_client = storage.Client()
    return _gcs_client


async def upload_evidence_file(
    local_path: Path,
    filename: str,
    content_type: str | None = None,
) -> None:
    """Uploads an evidence frame or clip to GCS when EVIDENCE_BUCKET is configured."""
    settings = get_settings()
    if not settings.evidence_bucket or not local_path.is_file():
        return

    blob_name = f"{settings.evidence_gcs_prefix}/{filename}"

    def _upload() -> None:
        client = _get_gcs_client()
        bucket = client.bucket(settings.evidence_bucket)
        blob = bucket.blob(blob_name)
        blob.upload_from_filename(str(local_path), content_type=content_type)

    await asyncio.to_thread(_upload)
    logger.info(
        "Uploaded evidence artifact to gs://%s/%s",
        settings.evidence_bucket,
        blob_name,
    )


async def download_evidence_bytes(filename: str) -> tuple[bytes, str] | None:
    """Downloads an evidence file from GCS when EVIDENCE_BUCKET is configured."""
    settings = get_settings()
    if not settings.evidence_bucket:
        return None

    blob_name = f"{settings.evidence_gcs_prefix}/{filename}"

    def _download() -> tuple[bytes, str] | None:
        client = _get_gcs_client()
        bucket = client.bucket(settings.evidence_bucket)
        blob = bucket.blob(blob_name)
        if not blob.exists():
            return None
        data = blob.download_as_bytes()
        ctype = blob.content_type or "application/octet-stream"
        return data, ctype

    return await asyncio.to_thread(_download)


def parse_gcs_uri(gcs_uri: str) -> tuple[str, str]:
    """Parses a gs://bucket/blob/path URI into (bucket, blob_name)."""
    raw = (gcs_uri or "").strip()
    if not raw.startswith("gs://"):
        raise ValueError(f"Invalid GCS URI (must start with gs://): {gcs_uri!r}")
    rest = raw[5:]
    if "/" not in rest:
        raise ValueError(f"Invalid GCS URI (missing object path): {gcs_uri!r}")
    bucket, blob_name = rest.split("/", 1)
    if not bucket or not blob_name:
        raise ValueError(f"Invalid GCS URI: {gcs_uri!r}")
    return bucket, blob_name


def _sanitize_gcs_segment(value: str, fallback: str) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("_", (value or "").strip()).strip("._")
    return cleaned[:80] or fallback


async def generate_gcs_signed_upload_url(
    *,
    tenant_id: str,
    camera_id: str,
    filename: str = "clip.mp4",
    content_type: str = "video/mp4",
) -> SignedUploadResponse:
    """Mints a short-lived V4 GCS signed PUT URL for direct appliance upload.

    Supports both local service-account key credentials and keyless Cloud Run ADC
    (via IAM signBlob using service_account_email + access_token).
    """
    if _gcs_signer_override is not None:
        return await _gcs_signer_override(tenant_id, camera_id, filename, content_type)

    settings = get_settings()
    if not settings.ingest_bucket:
        raise RuntimeError(
            "INGEST_BUCKET (or EVIDENCE_BUCKET) must be configured to mint GCS signed upload URLs."
        )

    safe_tenant = _sanitize_gcs_segment(tenant_id, "tenant")
    safe_cam = _sanitize_gcs_segment(camera_id, "camera")
    orig = Path(filename or "clip.mp4").name
    safe_stem = _sanitize_gcs_segment(Path(orig).stem, "clip")[:48]
    suffix = Path(orig).suffix.lower()
    if suffix not in {".mp4", ".mov", ".mkv", ".webm"}:
        suffix = ".mp4"
    blob_name = f"{settings.ingest_gcs_prefix}/{safe_tenant}/{safe_cam}/{safe_stem}_{uuid.uuid4().hex[:12]}{suffix}"
    bucket_name = settings.ingest_bucket
    expires_sec = settings.signed_url_ttl_sec

    def _sign() -> str:
        import google.auth
        from google.auth.transport.requests import Request as GoogleAuthRequest

        client = _get_gcs_client()
        bucket = client.bucket(bucket_name)
        blob = bucket.blob(blob_name)

        kwargs: dict[str, Any] = {
            "version": "v4",
            "expiration": datetime.timedelta(seconds=expires_sec),
            "method": "PUT",
            "content_type": content_type,
        }

        # On Cloud Run / GCE metadata ADC, credentials lack a local private key;
        # pass service_account_email + access_token so google-cloud-storage uses IAM signBlob.
        credentials, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        if not hasattr(credentials, "sign_bytes"):
            credentials.refresh(GoogleAuthRequest())
            sa_email = settings.gcs_signing_service_account or getattr(
                credentials, "service_account_email", None
            )
            if not sa_email:
                raise RuntimeError(
                    "Unable to determine service account email for keyless GCS V4 signing. "
                    "Set GCS_SIGNING_SERVICE_ACCOUNT."
                )
            kwargs["service_account_email"] = sa_email
            kwargs["access_token"] = credentials.token

        return blob.generate_signed_url(**kwargs)

    upload_url = await asyncio.to_thread(_sign)
    return SignedUploadResponse(
        upload_url=upload_url,
        gcs_uri=f"gs://{bucket_name}/{blob_name}",
        bucket=bucket_name,
        blob_name=blob_name,
        method="PUT",
        content_type=content_type,
        expires_in_sec=expires_sec,
    )


async def download_gcs_uri_to_file(gcs_uri: str, local_path: Path) -> Path:
    """Downloads a gs://bucket/object clip to local_path."""
    if _gcs_downloader_override is not None:
        return await _gcs_downloader_override(gcs_uri, local_path)

    bucket_name, blob_name = parse_gcs_uri(gcs_uri)
    local_path.parent.mkdir(parents=True, exist_ok=True)

    def _download_to_file() -> None:
        client = _get_gcs_client()
        bucket = client.bucket(bucket_name)
        blob = bucket.blob(blob_name)
        blob.download_to_filename(str(local_path))

    await asyncio.to_thread(_download_to_file)
    logger.info("Downloaded %s -> %s", gcs_uri, local_path)
    return local_path


async def upload_ingest_clip(
    local_path: Path,
    *,
    tenant_id: str,
    camera_id: str,
    filename: str,
) -> str | None:
    """Uploads a local MP4 clip to INGEST_BUCKET (if configured) and returns its gs:// URI."""
    settings = get_settings()
    if not settings.ingest_bucket or not local_path.is_file():
        return None
    safe_tenant = _sanitize_gcs_segment(tenant_id, "tenant")
    safe_cam = _sanitize_gcs_segment(camera_id, "camera")
    blob_name = f"{settings.ingest_gcs_prefix}/{safe_tenant}/{safe_cam}/{filename}"
    bucket_name = settings.ingest_bucket

    def _upload() -> None:
        client = _get_gcs_client()
        bucket = client.bucket(bucket_name)
        blob = bucket.blob(blob_name)
        blob.upload_from_filename(str(local_path), content_type="video/mp4")

    await asyncio.to_thread(_upload)
    gcs_uri = f"gs://{bucket_name}/{blob_name}"
    logger.info("Uploaded ingest clip to %s", gcs_uri)
    return gcs_uri


async def register_pending_detection(payload: dict[str, Any]) -> dict[str, Any]:
    """Registers a pending_review detection event with configuration-backend."""
    settings = get_settings()
    url = f"{settings.config_backend_url}/api/v1/detections"
    async with _make_http_client() as client:
        resp = await client.post(url, json=payload, headers=_service_headers())
        resp.raise_for_status()
        return resp.json()


async def fetch_tenant_webhooks(tenant_id: str) -> list[dict[str, Any]]:
    """Fetches configured webhooks for a tenant from configuration-backend."""
    settings = get_settings()
    url = f"{settings.config_backend_url}/api/v1/tenants/{tenant_id}/webhooks"
    async with _make_http_client() as client:
        resp = await client.get(url, headers=_service_headers())
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return data["items"]
        return []


async def log_webhook_delivery(
    detection_id: str,
    delivery_payload: dict[str, Any],
) -> None:
    """Records a webhook delivery attempt/outcome in configuration-backend."""
    settings = get_settings()
    url = f"{settings.config_backend_url}/api/v1/detections/{detection_id}/webhook-deliveries"
    try:
        async with _make_http_client() as client:
            resp = await client.post(url, json=delivery_payload, headers=_service_headers())
            resp.raise_for_status()
    except Exception:
        logger.exception(
            "Failed to record webhook delivery for detection %s webhook %s",
            detection_id,
            delivery_payload.get("webhook_id"),
        )


async def dispatch_tenant_webhooks(
    *,
    detection_id: str,
    tenant_id: str,
    camera_id: str,
    camera_name: str,
    detector_key: str,
    confidence: float,
    timestamp_sec: float | None,
    summary: str,
    description: str = "",
    matched_detections: list[dict[str, Any]] | None = None,
    frame_url: str,
    clip_url: str,
    reviewed_by: str,
    reviewed_at: str,
) -> list[WebhookDeliveryRecord]:
    """Fetches matching enabled tenant webhooks, sends HMAC-signed POSTs with retries, and logs deliveries."""
    settings = get_settings()
    webhooks = await fetch_tenant_webhooks(tenant_id)

    matched_list = list(matched_detections or [])
    matched_keys = {detector_key} | {
        str(d.get("detector_key"))
        for d in matched_list
        if isinstance(d, dict) and d.get("detector_key")
    }

    matching: list[dict[str, Any]] = []
    for wh in webhooks:
        if not wh.get("enabled", True):
            continue
        wh_keys = wh.get("detector_keys") or []
        if wh_keys and not (matched_keys & set(wh_keys)):
            continue
        matching.append(wh)

    alert_payload: dict[str, Any] = {
        "event": "detection.confirmed",
        "detection_id": detection_id,
        "tenant_id": tenant_id,
        "camera_id": camera_id,
        "camera_name": camera_name,
        "detector_key": detector_key,
        "matched_detectors": [
            str(d.get("detector_key"))
            for d in matched_list
            if isinstance(d, dict) and d.get("detector_key")
        ]
        or [detector_key],
        "matched_detections": matched_list,
        "confidence": confidence,
        "timestamp_sec": timestamp_sec if timestamp_sec is not None else 0.0,
        "summary": summary,
        "description": description,
        "frame_url": build_public_evidence_url(frame_url),
        "clip_url": build_public_evidence_url(clip_url),
        "reviewed_by": reviewed_by,
        "reviewed_at": reviewed_at,
    }
    body_bytes = json.dumps(alert_payload, separators=(",", ":"), sort_keys=True).encode("utf-8")

    records: list[WebhookDeliveryRecord] = []
    max_retries = max(1, settings.webhook_max_retries)

    async with _make_http_client() as client:
        for wh in matching:
            wh_id = str(wh.get("id", ""))
            wh_name = str(wh.get("name", ""))
            wh_url = str(wh["url"])
            secret = str(wh.get("secret") or "")
            custom_headers = wh.get("headers_json") or wh.get("headers") or {}

            headers: dict[str, str] = {
                "Content-Type": "application/json",
                "X-VideoDetector-Signature": sign_webhook_payload(secret, body_bytes),
            }
            if isinstance(custom_headers, dict):
                for k, v in custom_headers.items():
                    headers[str(k)] = str(v)

            http_status: int | None = None
            response_snippet = ""
            status: str = "failed"
            attempts = 0

            for attempt in range(1, max_retries + 1):
                attempts = attempt
                try:
                    resp = await client.post(wh_url, content=body_bytes, headers=headers)
                    http_status = resp.status_code
                    response_snippet = (resp.text or "")[:500]
                    if 200 <= resp.status_code < 300:
                        status = "success"
                        break
                    if resp.status_code < 500 and resp.status_code != 429:
                        # Non-retryable 4xx client error
                        break
                except Exception as exc:
                    response_snippet = str(exc)[:500]

                if attempt < max_retries:
                    delay = settings.webhook_retry_base_delay_sec * (2 ** (attempt - 1))
                    if delay > 0:
                        await asyncio.sleep(delay)

            record = WebhookDeliveryRecord(
                webhook_id=wh_id,
                webhook_name=wh_name,
                url=wh_url,
                status="success" if status == "success" else "failed",
                http_status=http_status,
                attempts=attempts,
                response_snippet=response_snippet,
            )
            records.append(record)

            await log_webhook_delivery(
                detection_id,
                {
                    "webhook_id": wh_id,
                    "tenant_id": tenant_id,
                    "status": record.status,
                    "http_status": record.http_status,
                    "attempts": record.attempts,
                    "response_snippet": record.response_snippet,
                    "payload_json": alert_payload,
                },
            )

    return records
