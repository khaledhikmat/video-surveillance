"""SQLAlchemy 2.x ORM models for multi-tenant Video Detectors control plane."""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _new_uuid() -> str:
    return str(uuid.uuid4())


def _new_api_key() -> str:
    return secrets.token_urlsafe(32)


class UTCDateTime(TypeDecorator[datetime]):
    """Store datetimes in UTC and always hydrate timezone-aware UTC datetimes."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_uuid)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), unique=True, index=True, nullable=False)
    api_key: Mapped[str] = mapped_column(
        String(128), unique=True, index=True, nullable=False, default=_new_api_key
    )
    notification_emails: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    appliances: Mapped[list[Appliance]] = relationship(
        back_populates="tenant", cascade="all, delete-orphan"
    )
    cameras: Mapped[list[Camera]] = relationship(
        back_populates="tenant", cascade="all, delete-orphan"
    )
    webhooks: Mapped[list[Webhook]] = relationship(
        back_populates="tenant", cascade="all, delete-orphan"
    )
    detections: Mapped[list[DetectionEvent]] = relationship(
        back_populates="tenant", cascade="all, delete-orphan"
    )
    notifications: Mapped[list[Notification]] = relationship(
        back_populates="tenant", cascade="all, delete-orphan"
    )


class Appliance(Base):
    __tablename__ = "appliances"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_uuid)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="worker")
    max_cameras: Mapped[int] = mapped_column(Integer, nullable=False, default=40)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="online")
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    tenant: Mapped[Tenant] = relationship(back_populates="appliances")
    cameras: Mapped[list[Camera]] = relationship(back_populates="appliance")

    __table_args__ = (Index("ix_appliances_tenant_status", "tenant_id", "status"),)


class DetectorDefinition(Base):
    __tablename__ = "detector_definitions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_uuid)
    tenant_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=True
    )
    key: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    prompt_instructions: Mapped[str] = mapped_column(Text, nullable=False)
    default_threshold: Mapped[float] = mapped_column(Float, nullable=False, default=0.70)
    abort_on_detect: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint("tenant_id", "key", name="uq_detector_tenant_key"),
    )


class Camera(Base):
    __tablename__ = "cameras"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_uuid)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    appliance_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("appliances.id", ondelete="SET NULL"), index=True, nullable=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    location: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    rtsp_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    paused_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    motion_threshold: Mapped[float] = mapped_column(Float, nullable=False, default=0.02)
    keepalive_interval_sec: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="unassigned")
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utcnow, onupdate=utcnow
    )

    tenant: Mapped[Tenant] = relationship(back_populates="cameras")
    appliance: Mapped[Appliance | None] = relationship(back_populates="cameras")
    detector_links: Mapped[list[CameraDetector]] = relationship(
        back_populates="camera", cascade="all, delete-orphan"
    )
    detections: Mapped[list[DetectionEvent]] = relationship(
        back_populates="camera", cascade="all, delete-orphan"
    )

    __table_args__ = (Index("ix_cameras_tenant_appliance", "tenant_id", "appliance_id"),)


class CameraDetector(Base):
    __tablename__ = "camera_detectors"

    camera_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("cameras.id", ondelete="CASCADE"), primary_key=True
    )
    detector_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("detector_definitions.id", ondelete="CASCADE"), primary_key=True
    )
    threshold_override: Mapped[float | None] = mapped_column(Float, nullable=True)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    camera: Mapped[Camera] = relationship(back_populates="detector_links")
    detector: Mapped[DetectorDefinition] = relationship()


class Webhook(Base):
    __tablename__ = "webhooks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_uuid)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    secret: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    detector_keys: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    headers_json: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    tenant: Mapped[Tenant] = relationship(back_populates="webhooks")


class DetectionEvent(Base):
    __tablename__ = "detection_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_uuid)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    camera_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("cameras.id", ondelete="CASCADE"), index=True, nullable=False
    )
    appliance_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("appliances.id", ondelete="SET NULL"), nullable=True
    )
    detector_key: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    timestamp_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    bounding_box_json: Mapped[Any] = mapped_column(JSON, nullable=True)
    matched_detections_json: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True, default=None
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    frame_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    clip_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    adk_session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    adk_invocation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    interrupt_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending_review", index=True
    )
    reviewed_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    review_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    tenant: Mapped[Tenant] = relationship(back_populates="detections")
    camera: Mapped[Camera] = relationship(back_populates="detections")
    deliveries: Mapped[list[WebhookDelivery]] = relationship(
        back_populates="detection",
        cascade="all, delete-orphan",
        order_by="WebhookDelivery.created_at.desc()",
    )

    __table_args__ = (Index("ix_detections_tenant_status", "tenant_id", "status"),)


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_uuid)
    detection_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("detection_events.id", ondelete="CASCADE"), index=True, nullable=False
    )
    webhook_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("webhooks.id", ondelete="SET NULL"), nullable=True
    )
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    response_snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    detection: Mapped[DetectionEvent] = relationship(back_populates="deliveries")


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_new_uuid)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    severity: Mapped[str] = mapped_column(String(32), nullable=False, default="info")
    category: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    email_sent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    tenant: Mapped[Tenant] = relationship(back_populates="notifications")

    __table_args__ = (
        Index(
            "ix_notifications_dedup",
            "tenant_id",
            "category",
            "resource_id",
            "created_at",
        ),
    )
