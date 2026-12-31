"""Tenant CRUD and dashboard summary endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import (
    AuthContext,
    get_db,
    get_tenant_or_404,
    require_api_key,
    require_internal,
    verify_tenant_access,
)
from app.models import Appliance, Camera, DetectionEvent, Notification, Tenant, utcnow
from app.schemas import (
    DeleteResponse,
    TenantCreate,
    TenantResponse,
    TenantSummaryResponse,
    TenantUpdate,
)
from app.services.reconciler import normalize_camera_pause

router = APIRouter(prefix="/api/v1/tenants", tags=["tenants"])


@router.get("", response_model=list[TenantResponse])
def list_tenants(
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> list[TenantResponse]:
    if auth.is_internal:
        tenants = db.execute(select(Tenant).order_by(Tenant.created_at.asc())).scalars().all()
    else:
        tenant = db.get(Tenant, auth.tenant_id)
        tenants = [tenant] if tenant is not None else []
    return [TenantResponse.model_validate(t) for t in tenants]


@router.post("", response_model=TenantResponse, status_code=status.HTTP_201_CREATED)
def create_tenant(
    payload: TenantCreate,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> TenantResponse:
    require_internal(auth)
    data = payload.model_dump(exclude_none=True)
    tenant = Tenant(**data)
    db.add(tenant)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Tenant with this id, slug, or api_key already exists",
        ) from exc
    db.refresh(tenant)
    return TenantResponse.model_validate(tenant)


@router.get("/{tenant_id}", response_model=TenantResponse)
def get_tenant(
    tenant_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> TenantResponse:
    verify_tenant_access(auth, tenant_id)
    tenant = get_tenant_or_404(db, tenant_id)
    return TenantResponse.model_validate(tenant)


@router.patch("/{tenant_id}", response_model=TenantResponse)
def update_tenant(
    tenant_id: str,
    payload: TenantUpdate,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> TenantResponse:
    verify_tenant_access(auth, tenant_id)
    tenant = get_tenant_or_404(db, tenant_id)

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(tenant, field, value)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Tenant slug or api_key conflicts with an existing tenant",
        ) from exc
    db.refresh(tenant)
    return TenantResponse.model_validate(tenant)


@router.delete("/{tenant_id}", response_model=DeleteResponse)
def delete_tenant(
    tenant_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> DeleteResponse:
    verify_tenant_access(auth, tenant_id)
    tenant = get_tenant_or_404(db, tenant_id)
    db.delete(tenant)
    db.commit()
    return DeleteResponse(deleted=True, id=tenant_id)


@router.get("/{tenant_id}/summary", response_model=TenantSummaryResponse)
def get_tenant_summary(
    tenant_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> TenantSummaryResponse:
    verify_tenant_access(auth, tenant_id)
    get_tenant_or_404(db, tenant_id)
    now = utcnow()

    appliances = db.execute(
        select(Appliance).where(Appliance.tenant_id == tenant_id)
    ).scalars().all()
    appliances_total = len(appliances)
    appliances_online = sum(1 for a in appliances if a.status == "online")
    appliances_offline = sum(1 for a in appliances if a.status == "offline")

    cameras = db.execute(select(Camera).where(Camera.tenant_id == tenant_id)).scalars().all()
    dirty = False
    cameras_online = 0
    cameras_failing = 0
    cameras_paused = 0
    for cam in cameras:
        had_pause = cam.paused_until is not None
        is_paused = normalize_camera_pause(cam, now=now)
        if had_pause and not is_paused:
            dirty = True
        if is_paused or cam.status == "paused":
            cameras_paused += 1
        elif cam.status == "online":
            cameras_online += 1
        elif cam.status in ("failing", "offline"):
            cameras_failing += 1
    if dirty:
        db.commit()

    det_counts = dict(
        db.execute(
            select(DetectionEvent.status, func.count(DetectionEvent.id))
            .where(DetectionEvent.tenant_id == tenant_id)
            .group_by(DetectionEvent.status)
        ).all()
    )

    unread_notifications = (
        db.execute(
            select(func.count(Notification.id)).where(
                Notification.tenant_id == tenant_id,
                Notification.read.is_(False),
            )
        ).scalar_one()
        or 0
    )

    return TenantSummaryResponse(
        appliances_total=appliances_total,
        appliances_online=appliances_online,
        appliances_offline=appliances_offline,
        cameras_total=len(cameras),
        cameras_online=cameras_online,
        cameras_failing=cameras_failing,
        cameras_paused=cameras_paused,
        pending_reviews=int(det_counts.get("pending_review", 0)),
        confirmed_alerts=int(det_counts.get("confirmed", 0)),
        dismissed_alerts=int(det_counts.get("dismissed", 0)),
        unread_notifications=int(unread_notifications),
    )
