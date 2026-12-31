"""Tenant webhook CRUD and HMAC-SHA256 signed test endpoint."""

from __future__ import annotations

import hashlib
import hmac
import json

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import (
    AuthContext,
    get_db,
    get_tenant_or_404,
    require_api_key,
    verify_tenant_access,
)
from app.models import Webhook, utcnow
from app.routers.deps import get_http_client
from app.schemas import (
    DeleteResponse,
    WebhookCreate,
    WebhookResponse,
    WebhookTestResponse,
    WebhookUpdate,
)

router = APIRouter(tags=["webhooks"])


def _get_webhook_or_404(db: Session, webhook_id: str) -> Webhook:
    webhook = db.get(Webhook, webhook_id)
    if webhook is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Webhook '{webhook_id}' not found",
        )
    return webhook


def compute_hmac_signature(secret: str, raw_body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


@router.get("/api/v1/tenants/{tenant_id}/webhooks", response_model=list[WebhookResponse])
def list_tenant_webhooks(
    tenant_id: str,
    detector_key: str | None = Query(default=None),
    enabled_only: bool = Query(default=False),
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> list[WebhookResponse]:
    verify_tenant_access(auth, tenant_id)
    get_tenant_or_404(db, tenant_id)

    stmt = (
        select(Webhook)
        .where(Webhook.tenant_id == tenant_id)
        .order_by(Webhook.created_at.asc(), Webhook.id.asc())
    )
    if enabled_only:
        stmt = stmt.where(Webhook.enabled.is_(True))

    rows = db.execute(stmt).scalars().all()
    if detector_key:
        rows = [
            w for w in rows if not w.detector_keys or detector_key in w.detector_keys
        ]
    return [WebhookResponse.model_validate(w) for w in rows]


@router.post(
    "/api/v1/tenants/{tenant_id}/webhooks",
    response_model=WebhookResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_webhook(
    tenant_id: str,
    payload: WebhookCreate,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> WebhookResponse:
    verify_tenant_access(auth, tenant_id)
    get_tenant_or_404(db, tenant_id)

    data = payload.model_dump(exclude_none=True)
    webhook = Webhook(tenant_id=tenant_id, **data)
    db.add(webhook)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Webhook with this id already exists",
        ) from exc
    db.refresh(webhook)
    return WebhookResponse.model_validate(webhook)


@router.patch("/api/v1/webhooks/{webhook_id}", response_model=WebhookResponse)
def update_webhook(
    webhook_id: str,
    payload: WebhookUpdate,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> WebhookResponse:
    webhook = _get_webhook_or_404(db, webhook_id)
    verify_tenant_access(auth, webhook.tenant_id)

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(webhook, field, value)

    db.commit()
    db.refresh(webhook)
    return WebhookResponse.model_validate(webhook)


@router.delete("/api/v1/webhooks/{webhook_id}", response_model=DeleteResponse)
def delete_webhook(
    webhook_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> DeleteResponse:
    webhook = _get_webhook_or_404(db, webhook_id)
    verify_tenant_access(auth, webhook.tenant_id)
    db.delete(webhook)
    db.commit()
    return DeleteResponse(deleted=True, id=webhook_id)


@router.post("/api/v1/webhooks/{webhook_id}/test", response_model=WebhookTestResponse)
async def test_webhook(
    webhook_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
    http_client: httpx.AsyncClient = Depends(get_http_client),
) -> WebhookTestResponse:
    webhook = _get_webhook_or_404(db, webhook_id)
    verify_tenant_access(auth, webhook.tenant_id)

    test_payload = {
        "event": "webhook.test",
        "webhook_id": webhook.id,
        "webhook_name": webhook.name,
        "tenant_id": webhook.tenant_id,
        "timestamp": utcnow().isoformat(),
        "message": "Test delivery from Video Detectors configuration-backend",
    }
    raw_body = json.dumps(test_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signature = compute_hmac_signature(webhook.secret or "", raw_body)

    headers = {
        "Content-Type": "application/json",
        "X-VideoDetector-Signature": signature,
        "X-Signature-256": signature,
        **(webhook.headers_json or {}),
    }

    try:
        resp = await http_client.post(webhook.url, content=raw_body, headers=headers)
        return WebhookTestResponse(
            success=200 <= resp.status_code < 300,
            http_status=resp.status_code,
            response_snippet=resp.text[:500],
            signature=signature,
        )
    except httpx.HTTPError as exc:
        return WebhookTestResponse(
            success=False,
            http_status=None,
            response_snippet=str(exc)[:500],
            signature=signature,
        )
