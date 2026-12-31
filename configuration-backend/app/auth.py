"""X-API-Key authentication and strict multi-tenant authorization dependencies."""

from __future__ import annotations

import hmac
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Tenant


@dataclass(frozen=True)
class AuthContext:
    is_internal: bool
    tenant_id: str | None
    header_tenant_id: str | None = None


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_db(request: Request):
    session_factory = request.app.state.session_factory
    db = session_factory()
    try:
        yield db
    finally:
        db.close()


def _authenticate_key(
    provided_key: str | None,
    x_tenant_id: str | None,
    settings: Settings,
    db: Session,
) -> AuthContext:
    if not provided_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing X-API-Key header",
        )

    if hmac.compare_digest(provided_key, settings.internal_service_api_key):
        return AuthContext(
            is_internal=True,
            tenant_id=None,
            header_tenant_id=x_tenant_id,
        )

    tenant = db.execute(select(Tenant).where(Tenant.api_key == provided_key)).scalar_one_or_none()
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )

    if x_tenant_id and x_tenant_id != tenant.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="X-Tenant-Id header does not match authenticated tenant",
        )

    return AuthContext(
        is_internal=False,
        tenant_id=tenant.id,
        header_tenant_id=x_tenant_id,
    )


def require_api_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id"),
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
) -> AuthContext:
    return _authenticate_key(x_api_key, x_tenant_id, settings, db)


def require_sse_api_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    api_key: str | None = Query(default=None),
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id"),
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
) -> AuthContext:
    """Allow X-API-Key header or api_key query param for browser EventSource SSE connections."""
    return _authenticate_key(x_api_key or api_key, x_tenant_id, settings, db)


def verify_tenant_access(auth: AuthContext, tenant_id: str) -> None:
    """Ensure the caller is authorized to access resources belonging to `tenant_id`."""
    if not auth.is_internal and auth.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: API key cannot access this tenant",
        )
    if auth.header_tenant_id and auth.header_tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: X-Tenant-Id header mismatches target tenant",
        )


def require_internal(auth: AuthContext) -> None:
    if not auth.is_internal:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: internal service API key required",
        )


def get_tenant_or_404(db: Session, tenant_id: str) -> Tenant:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Tenant '{tenant_id}' not found",
        )
    return tenant
