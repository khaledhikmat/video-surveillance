"""Admin notifications and Server-Sent Events (SSE) real-time stream endpoints."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.auth import (
    AuthContext,
    get_db,
    get_tenant_or_404,
    require_api_key,
    require_sse_api_key,
    verify_tenant_access,
)
from app.models import Notification
from app.routers.deps import get_notifier
from app.schemas import MarkAllReadResponse, NotificationResponse
from app.services.notifier import NotifierService, format_sse

router = APIRouter(tags=["notifications"])


@router.get("/api/v1/tenants/{tenant_id}/notifications", response_model=list[NotificationResponse])
def list_tenant_notifications(
    tenant_id: str,
    unread_only: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> list[NotificationResponse]:
    verify_tenant_access(auth, tenant_id)
    get_tenant_or_404(db, tenant_id)

    stmt = (
        select(Notification)
        .where(Notification.tenant_id == tenant_id)
        .order_by(Notification.created_at.desc())
        .limit(limit)
    )
    if unread_only:
        stmt = stmt.where(Notification.read.is_(False))

    rows = db.execute(stmt).scalars().all()
    return [NotificationResponse.model_validate(n) for n in rows]


@router.post("/api/v1/notifications/{notification_id}/read", response_model=NotificationResponse)
def mark_notification_read(
    notification_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> NotificationResponse:
    notif = db.get(Notification, notification_id)
    if notif is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Notification '{notification_id}' not found",
        )
    verify_tenant_access(auth, notif.tenant_id)
    notif.read = True
    db.commit()
    db.refresh(notif)
    return NotificationResponse.model_validate(notif)


@router.post(
    "/api/v1/tenants/{tenant_id}/notifications/read-all",
    response_model=MarkAllReadResponse,
)
def mark_all_notifications_read(
    tenant_id: str,
    auth: AuthContext = Depends(require_api_key),
    db: Session = Depends(get_db),
) -> MarkAllReadResponse:
    verify_tenant_access(auth, tenant_id)
    get_tenant_or_404(db, tenant_id)

    result = db.execute(
        update(Notification)
        .where(Notification.tenant_id == tenant_id, Notification.read.is_(False))
        .values(read=True)
    )
    db.commit()
    return MarkAllReadResponse(updated=int(result.rowcount or 0))


@router.get("/api/v1/tenants/{tenant_id}/events")
async def tenant_events_sse(
    tenant_id: str,
    request: Request,
    max_events: int | None = Query(default=None, ge=1, le=100),
    auth: AuthContext = Depends(require_sse_api_key),
    db: Session = Depends(get_db),
    notifier: NotifierService = Depends(get_notifier),
) -> StreamingResponse:
    verify_tenant_access(auth, tenant_id)
    get_tenant_or_404(db, tenant_id)

    queue = notifier.subscribe(tenant_id)

    async def event_stream() -> AsyncGenerator[str, None]:
        sent = 0
        try:
            yield format_sse("connected", {"tenant_id": tenant_id})
            sent += 1
            if max_events is not None and sent >= max_events:
                return

            while True:
                if await request.is_disconnected():
                    break
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield format_sse(item["event"], item["data"])
                    sent += 1
                    if max_events is not None and sent >= max_events:
                        break
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            notifier.unsubscribe(tenant_id, queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
