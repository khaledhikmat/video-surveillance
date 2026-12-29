"""Notification persistence, cooldown deduplication, SSE pub/sub, and async SMTP emails."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from datetime import datetime, timedelta
from email.message import EmailMessage
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Notification, Tenant, utcnow

logger = logging.getLogger(__name__)


class NotifierService:
    """Handles UI notifications, 5-minute deduplication cooldowns, SSE pub/sub, and SMTP email."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)

    def subscribe(self, tenant_id: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers[tenant_id].add(queue)
        return queue

    def unsubscribe(self, tenant_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        subs = self._subscribers.get(tenant_id)
        if not subs:
            return
        subs.discard(queue)
        if not subs:
            self._subscribers.pop(tenant_id, None)

    def publish_event(self, tenant_id: str, event_type: str, data: dict[str, Any]) -> None:
        """Broadcast an SSE event to all active subscribers for `tenant_id`."""
        subs = list(self._subscribers.get(tenant_id, ()))
        if not subs:
            return
        payload = {"event": event_type, "data": data}
        for queue in subs:
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()
                    queue.put_nowait(payload)
                except asyncio.QueueEmpty:
                    pass

    def _is_within_cooldown(
        self,
        db: Session,
        *,
        tenant_id: str,
        category: str,
        resource_id: str | None,
        now: datetime,
    ) -> bool:
        if not resource_id or self.settings.notification_cooldown_sec <= 0:
            return False
        cutoff = now - timedelta(seconds=self.settings.notification_cooldown_sec)
        recent = db.execute(
            select(Notification.id)
            .where(
                Notification.tenant_id == tenant_id,
                Notification.category == category,
                Notification.resource_id == resource_id,
                Notification.created_at >= cutoff,
            )
            .limit(1)
        ).scalar_one_or_none()
        return recent is not None

    async def _send_email_alert(
        self,
        recipients: list[str],
        subject: str,
        body: str,
    ) -> bool:
        if not recipients:
            return False
        if not self.settings.smtp_host:
            logger.info(
                "SMTP_HOST unset; logging email alert locally. recipients=%s subject=%r body=%r",
                recipients,
                subject,
                body,
            )
            return False

        try:
            import aiosmtplib

            msg = EmailMessage()
            msg["From"] = self.settings.smtp_from
            msg["To"] = ", ".join(recipients)
            msg["Subject"] = subject
            msg.set_content(body)

            await aiosmtplib.send(
                msg,
                hostname=self.settings.smtp_host,
                port=self.settings.smtp_port,
                username=self.settings.smtp_user,
                password=self.settings.smtp_pass,
                start_tls=self.settings.smtp_use_tls,
            )
            return True
        except Exception as exc:  # pragma: no cover - external SMTP network failure
            logger.warning("Failed to send SMTP email alert to %s: %s", recipients, exc)
            return False

    async def emit_notification(
        self,
        db: Session,
        *,
        tenant_id: str,
        severity: str,
        category: str,
        title: str,
        message: str,
        resource_type: str | None = None,
        resource_id: str | None = None,
        deduplicate: bool = False,
        send_email: bool = False,
        now: datetime | None = None,
    ) -> Notification | None:
        """Persist a notification (with optional cooldown deduplication), send email, and push SSE."""
        ts = now or utcnow()
        if deduplicate and self._is_within_cooldown(
            db,
            tenant_id=tenant_id,
            category=category,
            resource_id=resource_id,
            now=ts,
        ):
            logger.debug(
                "Suppressing duplicate notification tenant=%s category=%s resource=%s",
                tenant_id,
                category,
                resource_id,
            )
            return None

        email_sent = False
        if send_email:
            tenant = db.get(Tenant, tenant_id)
            recipients = list(tenant.notification_emails) if tenant and tenant.notification_emails else []
            email_sent = await self._send_email_alert(
                recipients=recipients,
                subject=f"[Video Detectors - {severity.upper()}] {title}",
                body=message,
            )

        notif = Notification(
            tenant_id=tenant_id,
            severity=severity,
            category=category,
            title=title,
            message=message,
            resource_type=resource_type,
            resource_id=resource_id,
            read=False,
            email_sent=email_sent,
            created_at=ts,
        )
        db.add(notif)
        db.flush()

        self.publish_event(
            tenant_id,
            "notification",
            {
                "id": notif.id,
                "tenant_id": notif.tenant_id,
                "severity": notif.severity,
                "category": notif.category,
                "title": notif.title,
                "message": notif.message,
                "resource_type": notif.resource_type,
                "resource_id": notif.resource_id,
                "read": notif.read,
                "email_sent": notif.email_sent,
                "created_at": notif.created_at.isoformat(),
            },
        )
        return notif


def format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"
