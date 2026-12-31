"""Appliance lifecycle, registration, heartbeat, config sync, failover reconcile, and camera discovery."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from sqlalchemy import func, select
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
from app.models import Appliance, Camera, CameraDetector, utcnow
from app.routers.deps import get_notifier
from app.schemas import (
    ApplianceConfigResponse,
    ApplianceCreate,
    ApplianceHeartbeatRequest,
    ApplianceHeartbeatResponse,
    ApplianceRegisterRequest,
    ApplianceResponse,
    ApplianceUpdate,
    DeleteResponse,
    DiscoverCameraRequest,
    DiscoverCameraResponse,
    ReconcileResponse,
)
from app.services.notifier import NotifierService
from app.services.reconciler import (
    build_appliance_config,
    normalize_camera_pause,
    reconcile_tenant_appliances,
    resolve_detectors_by_key,
    serialize_camera,
)

router = APIRouter(tags=["appliances"])


def _get_appliance_or_404(db: Session, appliance_id: str) -> Appliance:
    appliance = db.get(Appliance, appliance_id)
    if appliance is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Appliance '{appliance_id}' not found",
        )
    return appliance


def _camera_counts_by_appliance(db: Session, tenant_id: str) -> dict[str, int]:
    rows = db.execute(
        select(Camera.appliance_id, func.count(Camera.id))
        .where(Camera.tenant_id == tenant_id, Camera.appliance_id.is_not(None))
        .group_by(Camera.appliance_id)
    ).all()
    return {app_id: int(count) for app_id, count in rows if app_id is not None}


def _serialize_appliance(appliance: Appliance, camera_count: int) -> ApplianceResponse:
    base = ApplianceResponse.model_validate(appliance)
    return base.model_copy(update={"camera_count": camera_count})


@router.get("/api/v1/tenants/{tenant_id}/appliances", response_model=list[ApplianceResponse])
def list_tenant_appliances(
    tenant_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> list[ApplianceResponse]:
    verify_tenant_access(auth, tenant_id)
    get_tenant_or_404(db, tenant_id)
    appliances = db.execute(
        select(Appliance)
        .where(Appliance.tenant_id == tenant_id)
        .order_by(Appliance.created_at.asc(), Appliance.id.asc())
    ).scalars().all()
    counts = _camera_counts_by_appliance(db, tenant_id)
    return [_serialize_appliance(a, counts.get(a.id, 0)) for a in appliances]


@router.post(
    "/api/v1/tenants/{tenant_id}/appliances",
    response_model=ApplianceResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_tenant_appliance(
    tenant_id: str,
    payload: ApplianceCreate,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> ApplianceResponse:
    verify_tenant_access(auth, tenant_id)
    get_tenant_or_404(db, tenant_id)
    data = payload.model_dump(exclude_none=True)
    appliance = Appliance(tenant_id=tenant_id, last_heartbeat_at=utcnow(), **data)
    db.add(appliance)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Appliance with this id already exists",
        ) from exc
    db.refresh(appliance)
    return _serialize_appliance(appliance, 0)


@router.post("/api/v1/appliances/register", response_model=ApplianceResponse)
def register_appliance(
    payload: ApplianceRegisterRequest,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> ApplianceResponse:
    """Idempotent upsert used by Go appliances on startup."""
    verify_tenant_access(auth, payload.tenant_id)
    get_tenant_or_404(db, payload.tenant_id)
    now = utcnow()

    existing: Appliance | None = None
    if payload.id:
        existing = db.get(Appliance, payload.id)
        if existing is not None and existing.tenant_id != payload.tenant_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Appliance id belongs to a different tenant",
            )
    else:
        existing = db.execute(
            select(Appliance).where(
                Appliance.tenant_id == payload.tenant_id,
                Appliance.name == payload.name,
            )
        ).scalar_one_or_none()

    if existing is not None:
        existing.name = payload.name
        existing.role = payload.role
        existing.max_cameras = payload.max_cameras
        existing.metadata_json = payload.metadata_json
        existing.status = "online"
        existing.last_heartbeat_at = now
        appliance = existing
    else:
        data = payload.model_dump(exclude_none=True)
        appliance = Appliance(
            status="online",
            last_heartbeat_at=now,
            **data,
        )
        db.add(appliance)

    db.commit()
    db.refresh(appliance)
    counts = _camera_counts_by_appliance(db, appliance.tenant_id)
    return _serialize_appliance(appliance, counts.get(appliance.id, 0))


@router.patch("/api/v1/appliances/{appliance_id}", response_model=ApplianceResponse)
def update_appliance(
    appliance_id: str,
    payload: ApplianceUpdate,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> ApplianceResponse:
    appliance = _get_appliance_or_404(db, appliance_id)
    verify_tenant_access(auth, appliance.tenant_id)

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(appliance, field, value)

    db.commit()
    db.refresh(appliance)
    counts = _camera_counts_by_appliance(db, appliance.tenant_id)
    return _serialize_appliance(appliance, counts.get(appliance.id, 0))


@router.delete("/api/v1/appliances/{appliance_id}", response_model=DeleteResponse)
def delete_appliance(
    appliance_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> DeleteResponse:
    appliance = _get_appliance_or_404(db, appliance_id)
    verify_tenant_access(auth, appliance.tenant_id)
    now = utcnow()

    cameras = db.execute(
        select(Camera).where(
            Camera.tenant_id == appliance.tenant_id,
            Camera.appliance_id == appliance.id,
        )
    ).scalars().all()
    for cam in cameras:
        cam.appliance_id = None
        if not normalize_camera_pause(cam, now=now):
            cam.status = "unassigned"

    db.delete(appliance)
    db.commit()
    return DeleteResponse(deleted=True, id=appliance_id)


@router.post(
    "/api/v1/appliances/{appliance_id}/heartbeat",
    response_model=ApplianceHeartbeatResponse,
)
async def appliance_heartbeat(
    appliance_id: str,
    payload: ApplianceHeartbeatRequest,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
    notifier: NotifierService = Depends(get_notifier),
) -> ApplianceHeartbeatResponse:
    verify_tenant_access(auth, payload.tenant_id)
    appliance = _get_appliance_or_404(db, appliance_id)
    verify_tenant_access(auth, appliance.tenant_id)

    if appliance.tenant_id != payload.tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Appliance does not belong to the specified tenant",
        )

    now = utcnow()
    appliance.last_heartbeat_at = now
    appliance.status = "online"
    if payload.role is not None:
        appliance.role = payload.role

    updated_cameras = 0
    notifications_emitted = 0

    for item in payload.camera_statuses:
        cam = db.get(Camera, item.camera_id)
        if cam is None or cam.tenant_id != appliance.tenant_id:
            continue

        prev_status = cam.status
        cam.consecutive_failures = item.consecutive_failures
        cam.last_error = item.last_error
        if item.status == "online":
            cam.last_seen_at = now

        is_paused = normalize_camera_pause(cam, now=now)
        if not is_paused:
            cam.status = item.status

        updated_cameras += 1

        if item.status != prev_status:
            notifier.publish_event(
                appliance.tenant_id,
                "camera_status",
                {
                    "camera_id": cam.id,
                    "camera_name": cam.name,
                    "appliance_id": appliance.id,
                    "status": cam.status,
                    "consecutive_failures": cam.consecutive_failures,
                    "last_error": cam.last_error,
                },
            )

        if item.status in ("failing", "offline"):
            err_detail = f" Last error: {item.last_error}" if item.last_error else ""
            notif = await notifier.emit_notification(
                db,
                tenant_id=appliance.tenant_id,
                severity="critical",
                category="camera_failure",
                title=f"Camera {item.status}: {cam.name}",
                message=(
                    f"Camera '{cam.name}' ({cam.id}) on appliance '{appliance.name}' reported "
                    f"status '{item.status}' ({item.consecutive_failures} consecutive failures)."
                    f"{err_detail}"
                ),
                resource_type="camera",
                resource_id=cam.id,
                deduplicate=True,
                send_email=True,
                now=now,
            )
            if notif is not None:
                notifications_emitted += 1

    db.commit()
    return ApplianceHeartbeatResponse(
        status="ok",
        appliance_id=appliance.id,
        last_heartbeat_at=now,
        updated_cameras=updated_cameras,
        notifications_emitted=notifications_emitted,
    )


@router.get(
    "/api/v1/appliances/{appliance_id}/config",
    response_model=ApplianceConfigResponse,
)
def get_appliance_config(
    appliance_id: str,
    response: Response,
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
):
    appliance = _get_appliance_or_404(db, appliance_id)
    verify_tenant_access(auth, appliance.tenant_id)

    config = build_appliance_config(db, appliance)
    etag = f'"{config.revision}"'

    if if_none_match:
        normalized_inm = if_none_match.strip().removeprefix("W/").strip().strip('"')
        if normalized_inm == config.revision:
            return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers={"ETag": etag})

    response.headers["ETag"] = etag
    return config


@router.post("/api/v1/appliances/{appliance_id}/reconcile", response_model=ReconcileResponse)
async def reconcile_appliance_fleet(
    appliance_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
    notifier: NotifierService = Depends(get_notifier),
    settings: Settings = Depends(get_app_settings),
) -> ReconcileResponse:
    appliance = _get_appliance_or_404(db, appliance_id)
    verify_tenant_access(auth, appliance.tenant_id)
    return await reconcile_tenant_appliances(
        db,
        appliance,
        notifier,
        timeout_sec=settings.appliance_timeout_sec,
    )


@router.post(
    "/api/v1/appliances/{appliance_id}/discover-camera",
    response_model=DiscoverCameraResponse,
)
async def discover_camera(
    appliance_id: str,
    payload: DiscoverCameraRequest,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
    notifier: NotifierService = Depends(get_notifier),
) -> DiscoverCameraResponse:
    verify_tenant_access(auth, payload.tenant_id)
    appliance = _get_appliance_or_404(db, appliance_id)
    verify_tenant_access(auth, appliance.tenant_id)
    if appliance.tenant_id != payload.tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Appliance does not belong to the specified tenant",
        )

    existing = db.execute(
        select(Camera)
        .options(selectinload(Camera.detector_links).selectinload(CameraDetector.detector))
        .where(
            Camera.tenant_id == payload.tenant_id,
            Camera.rtsp_url == payload.rtsp_url,
        )
    ).scalar_one_or_none()
    if existing is not None:
        cam_resp = serialize_camera(existing)
        return DiscoverCameraResponse(**cam_resp.model_dump(), created=False)

    resolved_detectors = resolve_detectors_by_key(db, payload.tenant_id, payload.detector_keys)

    current_load = (
        db.execute(
            select(func.count(Camera.id)).where(
                Camera.tenant_id == payload.tenant_id,
                Camera.appliance_id == appliance.id,
            )
        ).scalar_one()
        or 0
    )
    can_pair = appliance.role in ("worker", "hybrid") and int(current_load) < appliance.max_cameras

    camera = Camera(
        tenant_id=payload.tenant_id,
        appliance_id=appliance.id if can_pair else None,
        name=payload.name,
        location=payload.location,
        rtsp_url=payload.rtsp_url,
        enabled=True,
        status="online" if can_pair else "unassigned",
    )
    db.add(camera)
    db.flush()

    for key in payload.detector_keys:
        det = resolved_detectors[key]
        db.add(CameraDetector(camera_id=camera.id, detector_id=det.id))

    pairing_msg = (
        f"auto-paired to appliance '{appliance.name}'"
        if can_pair
        else "left unassigned pending available worker capacity"
    )
    await notifier.emit_notification(
        db,
        tenant_id=payload.tenant_id,
        severity="info",
        category="camera_discovered",
        title=f"New camera discovered: {camera.name}",
        message=f"Discovered RTSP camera '{camera.name}' ({camera.rtsp_url}); {pairing_msg}.",
        resource_type="camera",
        resource_id=camera.id,
        deduplicate=False,
        send_email=False,
    )

    db.commit()

    hydrated = db.execute(
        select(Camera)
        .options(selectinload(Camera.detector_links).selectinload(CameraDetector.detector))
        .where(Camera.id == camera.id)
    ).scalar_one()
    cam_resp = serialize_camera(hydrated)
    return DiscoverCameraResponse(**cam_resp.model_dump(), created=True)
