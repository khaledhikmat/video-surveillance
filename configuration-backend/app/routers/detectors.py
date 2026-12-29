"""Extensible global and tenant-scoped detector definition endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import (
    AuthContext,
    get_db,
    get_tenant_or_404,
    require_api_key,
    require_internal,
    verify_tenant_access,
)
from app.models import DetectorDefinition
from app.schemas import DeleteResponse, DetectorCreate, DetectorResponse, DetectorUpdate

router = APIRouter(prefix="/api/v1/detectors", tags=["detectors"])


@router.get("", response_model=list[DetectorResponse])
def list_detectors(
    tenant_id: str | None = Query(default=None),
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> list[DetectorResponse]:
    effective_tenant_id = tenant_id
    if effective_tenant_id is not None:
        verify_tenant_access(auth, effective_tenant_id)
        get_tenant_or_404(db, effective_tenant_id)
    elif not auth.is_internal:
        effective_tenant_id = auth.tenant_id

    if effective_tenant_id is not None:
        stmt = (
            select(DetectorDefinition)
            .where(
                (DetectorDefinition.tenant_id.is_(None))
                | (DetectorDefinition.tenant_id == effective_tenant_id)
            )
            .order_by(DetectorDefinition.tenant_id.is_not(None), DetectorDefinition.key.asc())
        )
    else:
        stmt = select(DetectorDefinition).order_by(
            DetectorDefinition.tenant_id.is_not(None), DetectorDefinition.key.asc()
        )

    rows = db.execute(stmt).scalars().all()
    return [DetectorResponse.model_validate(r) for r in rows]


@router.post("", response_model=DetectorResponse, status_code=status.HTTP_201_CREATED)
def create_detector(
    payload: DetectorCreate,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> DetectorResponse:
    if payload.tenant_id is None:
        require_internal(auth)
    else:
        verify_tenant_access(auth, payload.tenant_id)
        get_tenant_or_404(db, payload.tenant_id)

    duplicate_stmt = select(DetectorDefinition).where(DetectorDefinition.key == payload.key)
    if payload.tenant_id is None:
        duplicate_stmt = duplicate_stmt.where(DetectorDefinition.tenant_id.is_(None))
    else:
        duplicate_stmt = duplicate_stmt.where(DetectorDefinition.tenant_id == payload.tenant_id)

    if db.execute(duplicate_stmt).scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Detector with key '{payload.key}' already exists in this scope",
        )

    detector = DetectorDefinition(**payload.model_dump())
    db.add(detector)
    db.commit()
    db.refresh(detector)
    return DetectorResponse.model_validate(detector)


@router.patch("/{detector_id}", response_model=DetectorResponse)
def update_detector(
    detector_id: str,
    payload: DetectorUpdate,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> DetectorResponse:
    detector = db.get(DetectorDefinition, detector_id)
    if detector is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Detector '{detector_id}' not found",
        )

    if detector.tenant_id is None:
        require_internal(auth)
    else:
        verify_tenant_access(auth, detector.tenant_id)

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(detector, field, value)

    db.commit()
    db.refresh(detector)
    return DetectorResponse.model_validate(detector)


@router.delete("/{detector_id}", response_model=DeleteResponse)
def delete_detector(
    detector_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> DeleteResponse:
    detector = db.get(DetectorDefinition, detector_id)
    if detector is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Detector '{detector_id}' not found",
        )

    if detector.tenant_id is None:
        require_internal(auth)
    else:
        verify_tenant_access(auth, detector.tenant_id)

    db.delete(detector)
    db.commit()
    return DeleteResponse(deleted=True, id=detector_id)
