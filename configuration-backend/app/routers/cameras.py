"""Camera CRUD, enable/disable, pause/resume, detector attachments, and inference config."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.auth import (
    AuthContext,
    get_db,
    get_tenant_or_404,
    require_api_key,
    verify_tenant_access,
)
from app.models import Appliance, Camera, CameraDetector, ensure_utc, utcnow
from app.schemas import (
    CameraCreate,
    CameraDetectorsUpdateRequest,
    CameraInferenceConfigResponse,
    CameraPauseRequest,
    CameraResponse,
    CameraUpdate,
    DeleteResponse,
    InferenceDetectorSpec,
)
from app.services.reconciler import (
    normalize_camera_pause,
    resolve_detectors_by_key,
    serialize_camera,
)

router = APIRouter(tags=["cameras"])


def _get_camera_or_404(db: Session, camera_id: str) -> Camera:
    camera = db.execute(
        select(Camera)
        .options(selectinload(Camera.detector_links).selectinload(CameraDetector.detector))
        .where(Camera.id == camera_id)
    ).scalar_one_or_none()
    if camera is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Camera '{camera_id}' not found",
        )
    return camera


def _validate_appliance_assignment(
    db: Session,
    *,
    tenant_id: str,
    appliance_id: str,
    excluding_camera_id: str | None = None,
) -> Appliance:
    appliance = db.get(Appliance, appliance_id)
    if appliance is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Appliance '{appliance_id}' not found",
        )
    if appliance.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Appliance belongs to a different tenant",
        )
    stmt = select(func.count(Camera.id)).where(
        Camera.tenant_id == tenant_id,
        Camera.appliance_id == appliance_id,
    )
    if excluding_camera_id:
        stmt = stmt.where(Camera.id != excluding_camera_id)
    current_count = int(db.execute(stmt).scalar_one() or 0)
    if current_count >= appliance.max_cameras:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Appliance '{appliance_id}' is at max_cameras capacity ({appliance.max_cameras})",
        )
    return appliance


@router.get("/api/v1/tenants/{tenant_id}/cameras", response_model=list[CameraResponse])
def list_tenant_cameras(
    tenant_id: str,
    appliance_id: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    enabled: bool | None = Query(default=None),
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> list[CameraResponse]:
    verify_tenant_access(auth, tenant_id)
    get_tenant_or_404(db, tenant_id)
    now = utcnow()

    stmt = (
        select(Camera)
        .options(selectinload(Camera.detector_links).selectinload(CameraDetector.detector))
        .where(Camera.tenant_id == tenant_id)
        .order_by(Camera.created_at.asc(), Camera.id.asc())
    )
    if appliance_id is not None:
        stmt = stmt.where(Camera.appliance_id == appliance_id)
    if enabled is not None:
        stmt = stmt.where(Camera.enabled.is_(enabled))

    cameras = db.execute(stmt).scalars().all()
    dirty = False
    results: list[CameraResponse] = []
    for cam in cameras:
        had_pause = cam.paused_until is not None
        is_paused = normalize_camera_pause(cam, now=now)
        if had_pause and not is_paused:
            dirty = True
        if status_filter is not None and cam.status != status_filter:
            continue
        results.append(serialize_camera(cam, now=now))

    if dirty:
        db.commit()
    return results


@router.post(
    "/api/v1/tenants/{tenant_id}/cameras",
    response_model=CameraResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_camera(
    tenant_id: str,
    payload: CameraCreate,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> CameraResponse:
    verify_tenant_access(auth, tenant_id)
    get_tenant_or_404(db, tenant_id)

    if payload.appliance_id is not None:
        _validate_appliance_assignment(
            db, tenant_id=tenant_id, appliance_id=payload.appliance_id
        )

    resolved_detectors = resolve_detectors_by_key(db, tenant_id, payload.detector_keys)

    camera = Camera(
        **({"id": payload.id} if payload.id else {}),
        tenant_id=tenant_id,
        appliance_id=payload.appliance_id,
        name=payload.name,
        location=payload.location,
        rtsp_url=payload.rtsp_url,
        enabled=payload.enabled,
        motion_threshold=payload.motion_threshold,
        keepalive_interval_sec=payload.keepalive_interval_sec,
        status="online" if payload.appliance_id else "unassigned",
    )
    db.add(camera)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Camera with this id already exists",
        ) from exc

    for key in dict.fromkeys(payload.detector_keys):
        db.add(CameraDetector(camera_id=camera.id, detector_id=resolved_detectors[key].id))

    db.commit()
    return serialize_camera(_get_camera_or_404(db, camera.id))


@router.get("/api/v1/cameras/{camera_id}", response_model=CameraResponse)
def get_camera(
    camera_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> CameraResponse:
    camera = _get_camera_or_404(db, camera_id)
    verify_tenant_access(auth, camera.tenant_id)
    had_pause = camera.paused_until is not None
    resp = serialize_camera(camera)
    if had_pause and not resp.is_paused:
        db.commit()
    return resp


@router.patch("/api/v1/cameras/{camera_id}", response_model=CameraResponse)
def update_camera(
    camera_id: str,
    payload: CameraUpdate,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> CameraResponse:
    camera = _get_camera_or_404(db, camera_id)
    verify_tenant_access(auth, camera.tenant_id)
    updates = payload.model_dump(exclude_unset=True)

    detector_keys = updates.pop("detector_keys", None)
    if "appliance_id" in updates:
        new_app_id = updates["appliance_id"]
        if new_app_id is not None:
            _validate_appliance_assignment(
                db,
                tenant_id=camera.tenant_id,
                appliance_id=new_app_id,
                excluding_camera_id=camera.id,
            )
            if camera.status == "unassigned":
                camera.status = "online"
        else:
            if not normalize_camera_pause(camera):
                camera.status = "unassigned"

    for field, value in updates.items():
        setattr(camera, field, value)

    if detector_keys is not None:
        resolved = resolve_detectors_by_key(db, camera.tenant_id, detector_keys)
        camera.detector_links.clear()
        db.flush()
        for key in dict.fromkeys(detector_keys):
            camera.detector_links.append(
                CameraDetector(camera_id=camera.id, detector_id=resolved[key].id)
            )

    camera.updated_at = utcnow()
    db.commit()
    return serialize_camera(_get_camera_or_404(db, camera.id))


@router.delete("/api/v1/cameras/{camera_id}", response_model=DeleteResponse)
def delete_camera(
    camera_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> DeleteResponse:
    camera = _get_camera_or_404(db, camera_id)
    verify_tenant_access(auth, camera.tenant_id)
    db.delete(camera)
    db.commit()
    return DeleteResponse(deleted=True, id=camera_id)


@router.get(
    "/api/v1/cameras/{camera_id}/inference-config",
    response_model=CameraInferenceConfigResponse,
)
def get_camera_inference_config(
    camera_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> CameraInferenceConfigResponse:
    camera = _get_camera_or_404(db, camera_id)
    verify_tenant_access(auth, camera.tenant_id)
    now = utcnow()
    had_pause = camera.paused_until is not None
    is_paused = normalize_camera_pause(camera, now=now)
    if had_pause and not is_paused:
        db.commit()

    detectors: list[InferenceDetectorSpec] = []
    for link in sorted(
        camera.detector_links,
        key=lambda l: l.detector.key if l.detector else "",
    ):
        det = link.detector
        if det is None or not det.enabled:
            continue
        threshold = (
            link.threshold_override
            if link.threshold_override is not None
            else det.default_threshold
        )
        detectors.append(
            InferenceDetectorSpec(
                key=det.key,
                display_name=det.display_name,
                prompt_instructions=det.prompt_instructions,
                threshold=threshold,
                abort_on_detect=det.abort_on_detect,
            )
        )

    return CameraInferenceConfigResponse(
        tenant_id=camera.tenant_id,
        camera_id=camera.id,
        camera_name=camera.name,
        camera_location=camera.location,
        enabled=camera.enabled,
        is_paused=is_paused,
        paused_until=ensure_utc(camera.paused_until),
        detectors=detectors,
    )


@router.post("/api/v1/cameras/{camera_id}/enable", response_model=CameraResponse)
def enable_camera(
    camera_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> CameraResponse:
    camera = _get_camera_or_404(db, camera_id)
    verify_tenant_access(auth, camera.tenant_id)
    camera.enabled = True
    camera.updated_at = utcnow()
    db.commit()
    return serialize_camera(_get_camera_or_404(db, camera.id))


@router.post("/api/v1/cameras/{camera_id}/disable", response_model=CameraResponse)
def disable_camera(
    camera_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> CameraResponse:
    camera = _get_camera_or_404(db, camera_id)
    verify_tenant_access(auth, camera.tenant_id)
    camera.enabled = False
    camera.updated_at = utcnow()
    db.commit()
    return serialize_camera(_get_camera_or_404(db, camera.id))


@router.post("/api/v1/cameras/{camera_id}/pause", response_model=CameraResponse)
def pause_camera(
    camera_id: str,
    payload: CameraPauseRequest,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> CameraResponse:
    camera = _get_camera_or_404(db, camera_id)
    verify_tenant_access(auth, camera.tenant_id)
    now = utcnow()

    if payload.paused_until is not None:
        target = ensure_utc(payload.paused_until)
        assert target is not None
        if target <= now:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="paused_until must be in the future",
            )
    elif payload.duration_minutes is not None:
        target = now + timedelta(minutes=payload.duration_minutes)
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Either duration_minutes or paused_until must be provided",
        )

    camera.paused_until = target
    camera.status = "paused"
    camera.updated_at = now
    db.commit()
    return serialize_camera(_get_camera_or_404(db, camera.id), now=now)


@router.post("/api/v1/cameras/{camera_id}/resume", response_model=CameraResponse)
def resume_camera(
    camera_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> CameraResponse:
    camera = _get_camera_or_404(db, camera_id)
    verify_tenant_access(auth, camera.tenant_id)
    camera.paused_until = None
    if camera.status == "paused":
        camera.status = "online" if camera.appliance_id else "unassigned"
    camera.updated_at = utcnow()
    db.commit()
    return serialize_camera(_get_camera_or_404(db, camera.id))


@router.put("/api/v1/cameras/{camera_id}/detectors", response_model=CameraResponse)
def set_camera_detectors(
    camera_id: str,
    payload: CameraDetectorsUpdateRequest,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> CameraResponse:
    camera = _get_camera_or_404(db, camera_id)
    verify_tenant_access(auth, camera.tenant_id)

    keys = [item.detector_key for item in payload.detectors]
    resolved = resolve_detectors_by_key(db, camera.tenant_id, keys)

    # Deduplicate by detector_id while keeping the latest config if duplicate key passed.
    by_detector_id: dict[str, CameraDetector] = {}
    for item in payload.detectors:
        det = resolved[item.detector_key]
        by_detector_id[det.id] = CameraDetector(
            camera_id=camera.id,
            detector_id=det.id,
            threshold_override=item.threshold_override,
            config_json=item.config_json,
        )

    camera.detector_links.clear()
    db.flush()
    for link in by_detector_id.values():
        camera.detector_links.append(link)

    camera.updated_at = utcnow()
    db.commit()
    return serialize_camera(_get_camera_or_404(db, camera.id))
