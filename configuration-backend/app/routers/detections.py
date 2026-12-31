"""Detection event ingestion, human-in-the-loop review proxy, and webhook delivery audit endpoints."""

from __future__ import annotations

import logging

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.auth import (
    AuthContext,
    get_app_settings,
    get_db,
    get_tenant_or_404,
    require_api_key,
    verify_tenant_access,
)
from app.config import Settings
from app.models import Appliance, Camera, DetectionEvent, Webhook, WebhookDelivery, utcnow
from app.routers.deps import get_http_client, get_notifier
from app.schemas import (
    DetectionCreate,
    DetectionResponse,
    DetectionReviewRequest,
    WebhookDeliveryCreate,
    WebhookDeliveryResponse,
)
from app.services.notifier import NotifierService

logger = logging.getLogger(__name__)
router = APIRouter(tags=["detections"])


def _get_detection_or_404(db: Session, detection_id: str) -> DetectionEvent:
    detection = db.execute(
        select(DetectionEvent)
        .options(
            selectinload(DetectionEvent.camera),
            selectinload(DetectionEvent.deliveries),
        )
        .where(DetectionEvent.id == detection_id)
    ).scalar_one_or_none()
    if detection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Detection '{detection_id}' not found",
        )
    return detection


def _serialize_detection(
    detection: DetectionEvent,
    *,
    inference_resume_status: str | None = None,
) -> DetectionResponse:
    base = DetectionResponse.model_validate(detection)
    return base.model_copy(
        update={
            "camera_name": detection.camera.name if detection.camera else None,
            "deliveries": [
                WebhookDeliveryResponse.model_validate(d) for d in (detection.deliveries or [])
            ],
            "inference_resume_status": inference_resume_status,
        }
    )


@router.get("/api/v1/tenants/{tenant_id}/detections", response_model=list[DetectionResponse])
def list_tenant_detections(
    tenant_id: str,
    status_filter: str | None = Query(default=None, alias="status"),
    camera_id: str | None = Query(default=None),
    detector_key: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> list[DetectionResponse]:
    verify_tenant_access(auth, tenant_id)
    get_tenant_or_404(db, tenant_id)

    stmt = (
        select(DetectionEvent)
        .options(
            selectinload(DetectionEvent.camera),
            selectinload(DetectionEvent.deliveries),
        )
        .where(DetectionEvent.tenant_id == tenant_id)
        .order_by(DetectionEvent.created_at.desc())
        .limit(limit)
    )
    if status_filter:
        stmt = stmt.where(DetectionEvent.status == status_filter)
    if camera_id:
        stmt = stmt.where(DetectionEvent.camera_id == camera_id)
    if detector_key:
        stmt = stmt.where(DetectionEvent.detector_key == detector_key)

    rows = db.execute(stmt).scalars().all()
    return [_serialize_detection(d) for d in rows]


@router.post(
    "/api/v1/detections",
    response_model=DetectionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_detection(
    payload: DetectionCreate,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
    notifier: NotifierService = Depends(get_notifier),
) -> DetectionResponse:
    verify_tenant_access(auth, payload.tenant_id)
    get_tenant_or_404(db, payload.tenant_id)

    camera = db.get(Camera, payload.camera_id)
    if camera is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Camera '{payload.camera_id}' not found",
        )
    if camera.tenant_id != payload.tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Camera does not belong to the specified tenant",
        )

    effective_appliance_id = (
        None
        if payload.appliance_id in (None, "", "manual-upload", "gcs-event")
        else payload.appliance_id
    )
    if effective_appliance_id is not None:
        appliance = db.get(Appliance, effective_appliance_id)
        if appliance is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Appliance '{effective_appliance_id}' not found",
            )
        if appliance.tenant_id != payload.tenant_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Appliance does not belong to the specified tenant",
            )

    data = payload.model_dump(exclude_none=True)
    if effective_appliance_id is None:
        data.pop("appliance_id", None)
    detection = DetectionEvent(status="pending_review", **data)
    db.add(detection)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Detection with this id already exists",
        ) from exc

    matched_keys: list[str] = []
    for item in payload.matched_detections_json or []:
        if isinstance(item, dict) and item.get("detector_key"):
            k = str(item["detector_key"])
            if k not in matched_keys:
                matched_keys.append(k)
    if payload.detector_key not in matched_keys:
        matched_keys.insert(0, payload.detector_key)

    extra_keys = [k for k in matched_keys if k != payload.detector_key]
    severity = "critical" if any(k in ("firearm", "fire") for k in matched_keys) else "warning"
    title_detectors = (
        f"{payload.detector_key} (+{', '.join(extra_keys)})"
        if extra_keys
        else payload.detector_key
    )
    extra_msg = (
        f" Co-detected: {', '.join(extra_keys)}."
        if extra_keys
        else ""
    )
    await notifier.emit_notification(
        db,
        tenant_id=payload.tenant_id,
        severity=severity,
        category="detection_pending",
        title=f"Pending review: {title_detectors} on {camera.name}",
        message=(
            f"Detector '{payload.detector_key}' triggered on camera '{camera.name}' "
            f"(confidence {payload.confidence:.0%}).{extra_msg} Human review required."
        ),
        resource_type="detection",
        resource_id=detection.id,
        deduplicate=False,
        send_email=False,
    )

    db.commit()
    hydrated = _get_detection_or_404(db, detection.id)
    notifier.publish_event(
        payload.tenant_id,
        "detection_pending",
        {
            "detection_id": hydrated.id,
            "camera_id": hydrated.camera_id,
            "camera_name": camera.name,
            "detector_key": hydrated.detector_key,
            "matched_detectors": matched_keys,
            "confidence": hydrated.confidence,
            "status": hydrated.status,
            "frame_url": hydrated.frame_url,
        },
    )
    return _serialize_detection(hydrated)


@router.get("/api/v1/detections/{detection_id}", response_model=DetectionResponse)
def get_detection(
    detection_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> DetectionResponse:
    detection = _get_detection_or_404(db, detection_id)
    verify_tenant_access(auth, detection.tenant_id)
    return _serialize_detection(detection)


@router.post("/api/v1/detections/{detection_id}/review", response_model=DetectionResponse)
async def review_detection(
    detection_id: str,
    payload: DetectionReviewRequest,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    http_client: httpx.AsyncClient = Depends(get_http_client),
    notifier: NotifierService = Depends(get_notifier),
) -> DetectionResponse:
    detection = _get_detection_or_404(db, detection_id)
    verify_tenant_access(auth, detection.tenant_id)

    if detection.status != "pending_review":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Detection '{detection_id}' has already been reviewed ({detection.status})",
        )

    now = utcnow()
    detection.status = payload.decision
    detection.reviewed_by = payload.reviewer
    detection.reviewed_at = now
    detection.review_notes = payload.notes

    # Commit before invoking inference-backend so callback writes (e.g. webhook-deliveries)
    # do not contend with an open SQLite transaction.
    adk_payload = {
        "approved": payload.decision == "confirmed",
        "reviewer": payload.reviewer,
        "notes": payload.notes or "",
        "adk_session_id": detection.adk_session_id,
        "adk_invocation_id": detection.adk_invocation_id,
        "interrupt_id": detection.interrupt_id,
    }
    tenant_id = detection.tenant_id
    db.commit()

    resume_url = (
        f"{settings.inference_backend_url.rstrip('/')}/api/v1/reviews/{detection_id}/decision"
    )
    inference_resume_status = "resumed"
    try:
        resp = await http_client.post(
            resume_url,
            json=adk_payload,
            headers={"X-API-Key": settings.internal_service_api_key},
        )
        if resp.status_code >= 400:
            inference_resume_status = f"error:{resp.status_code}"
            logger.warning(
                "inference-backend resume returned %s for detection %s: %s",
                resp.status_code,
                detection_id,
                resp.text[:300],
            )
    except httpx.HTTPError as exc:
        inference_resume_status = "unreachable"
        logger.warning(
            "Could not reach inference-backend at %s for detection %s: %s",
            resume_url,
            detection_id,
            exc,
        )

    db.expire_all()
    refreshed = _get_detection_or_404(db, detection_id)
    notifier.publish_event(
        tenant_id,
        "detection_reviewed",
        {
            "detection_id": refreshed.id,
            "status": refreshed.status,
            "reviewed_by": refreshed.reviewed_by,
            "reviewed_at": refreshed.reviewed_at.isoformat() if refreshed.reviewed_at else None,
        },
    )
    return _serialize_detection(refreshed, inference_resume_status=inference_resume_status)


@router.post(
    "/api/v1/detections/{detection_id}/webhook-deliveries",
    response_model=WebhookDeliveryResponse,
    status_code=status.HTTP_201_CREATED,
)
def record_webhook_delivery(
    detection_id: str,
    payload: WebhookDeliveryCreate,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> WebhookDeliveryResponse:
    detection = _get_detection_or_404(db, detection_id)
    verify_tenant_access(auth, detection.tenant_id)

    if payload.webhook_id is not None:
        webhook = db.get(Webhook, payload.webhook_id)
        if webhook is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Webhook '{payload.webhook_id}' not found",
            )
        if webhook.tenant_id != detection.tenant_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Webhook belongs to a different tenant",
            )

    delivery = WebhookDelivery(
        detection_id=detection.id,
        tenant_id=detection.tenant_id,
        **payload.model_dump(),
    )
    db.add(delivery)
    db.commit()
    db.refresh(delivery)
    return WebhookDeliveryResponse.model_validate(delivery)


@router.get(
    "/api/v1/detections/{detection_id}/deliveries",
    response_model=list[WebhookDeliveryResponse],
)
def list_detection_deliveries(
    detection_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> list[WebhookDeliveryResponse]:
    detection = _get_detection_or_404(db, detection_id)
    verify_tenant_access(auth, detection.tenant_id)
    rows = db.execute(
        select(WebhookDelivery)
        .where(
            WebhookDelivery.detection_id == detection.id,
            WebhookDelivery.tenant_id == detection.tenant_id,
        )
        .order_by(WebhookDelivery.created_at.desc())
    ).scalars().all()
    return [WebhookDeliveryResponse.model_validate(r) for r in rows]
