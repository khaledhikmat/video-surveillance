"""Pydantic v2 request and response schemas matching the frozen API contract."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ORMBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------------------
# Tenants
# ---------------------------------------------------------------------------


class TenantCreate(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    slug: str = Field(min_length=1, max_length=120, pattern=r"^[a-z0-9-]+$")
    api_key: str | None = Field(default=None, min_length=8, max_length=128)
    notification_emails: list[str] = Field(default_factory=list)


class TenantUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    slug: str | None = Field(default=None, min_length=1, max_length=120, pattern=r"^[a-z0-9-]+$")
    api_key: str | None = Field(default=None, min_length=8, max_length=128)
    notification_emails: list[str] | None = None


class TenantResponse(ORMBase):
    id: str
    name: str
    slug: str
    api_key: str
    notification_emails: list[str]
    created_at: datetime


class TenantSummaryResponse(BaseModel):
    appliances_total: int
    appliances_online: int
    appliances_offline: int
    cameras_total: int
    cameras_online: int
    cameras_failing: int
    cameras_paused: int
    pending_reviews: int
    confirmed_alerts: int
    dismissed_alerts: int
    unread_notifications: int


# ---------------------------------------------------------------------------
# Detectors
# ---------------------------------------------------------------------------


class DetectorCreate(BaseModel):
    tenant_id: str | None = None
    key: str = Field(min_length=1, max_length=100, pattern=r"^[a-z0-9_-]+$")
    display_name: str = Field(min_length=1, max_length=200)
    description: str = ""
    prompt_instructions: str = Field(min_length=1)
    default_threshold: float = Field(default=0.70, ge=0.0, le=1.0)
    abort_on_detect: bool = True
    enabled: bool = True


class DetectorUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    prompt_instructions: str | None = Field(default=None, min_length=1)
    default_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    abort_on_detect: bool | None = None
    enabled: bool | None = None


class DetectorResponse(ORMBase):
    id: str
    tenant_id: str | None
    key: str
    display_name: str
    description: str
    prompt_instructions: str
    default_threshold: float
    abort_on_detect: bool
    enabled: bool
    created_at: datetime


# ---------------------------------------------------------------------------
# Appliances
# ---------------------------------------------------------------------------


ApplianceRole = Literal["worker", "manager", "hybrid"]
ApplianceStatus = Literal["online", "degraded", "offline"]


class ApplianceCreate(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    role: ApplianceRole = "worker"
    max_cameras: int = Field(default=40, ge=0, le=1000)
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class ApplianceRegisterRequest(BaseModel):
    id: str | None = None
    tenant_id: str
    name: str = Field(min_length=1, max_length=200)
    role: ApplianceRole = "worker"
    max_cameras: int = Field(default=40, ge=0, le=1000)
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class ApplianceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    role: ApplianceRole | None = None
    max_cameras: int | None = Field(default=None, ge=0, le=1000)
    status: ApplianceStatus | None = None
    metadata_json: dict[str, Any] | None = None


class ApplianceResponse(ORMBase):
    id: str
    tenant_id: str
    name: str
    role: str
    max_cameras: int
    status: str
    last_heartbeat_at: datetime | None
    metadata_json: dict[str, Any]
    created_at: datetime
    camera_count: int = 0


class CameraHeartbeatStatus(BaseModel):
    camera_id: str
    status: Literal["online", "failing", "offline", "paused", "unassigned"]
    consecutive_failures: int = Field(default=0, ge=0)
    last_error: str | None = None


class ApplianceHeartbeatRequest(BaseModel):
    tenant_id: str
    role: ApplianceRole | None = None
    camera_statuses: list[CameraHeartbeatStatus] = Field(default_factory=list)


class ApplianceHeartbeatResponse(BaseModel):
    status: str
    appliance_id: str
    last_heartbeat_at: datetime
    updated_cameras: int
    notifications_emitted: int


class ApplianceConfigDetector(BaseModel):
    id: str
    key: str
    display_name: str
    threshold: float
    prompt_instructions: str
    abort_on_detect: bool


class ApplianceConfigCamera(BaseModel):
    id: str
    name: str
    location: str
    rtsp_url: str
    enabled: bool
    paused_until: datetime | None
    motion_threshold: float
    keepalive_interval_sec: int
    detectors: list[ApplianceConfigDetector]


class ApplianceConfigResponse(BaseModel):
    revision: str
    appliance_id: str
    tenant_id: str
    cameras: list[ApplianceConfigCamera]


class ReassignedCamera(BaseModel):
    camera_id: str
    appliance_id: str


class ReconcileResponse(BaseModel):
    offline_appliances: list[str]
    reassigned_cameras: list[ReassignedCamera]


class DiscoverCameraRequest(BaseModel):
    tenant_id: str
    name: str = Field(min_length=1, max_length=200)
    rtsp_url: str = Field(min_length=1, max_length=1024)
    location: str = ""
    detector_keys: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Cameras
# ---------------------------------------------------------------------------


class CameraDetectorAttachment(BaseModel):
    detector_id: str
    detector_key: str
    display_name: str
    threshold: float
    threshold_override: float | None = None
    abort_on_detect: bool
    config_json: dict[str, Any] = Field(default_factory=dict)


class CameraCreate(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    location: str = ""
    rtsp_url: str = Field(min_length=1, max_length=1024)
    appliance_id: str | None = None
    enabled: bool = True
    motion_threshold: float = Field(default=0.02, ge=0.0, le=1.0)
    keepalive_interval_sec: int = Field(default=60, ge=0)
    detector_keys: list[str] = Field(default_factory=list)


class CameraUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    location: str | None = None
    rtsp_url: str | None = Field(default=None, min_length=1, max_length=1024)
    appliance_id: str | None = None
    enabled: bool | None = None
    motion_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    keepalive_interval_sec: int | None = Field(default=None, ge=0)
    detector_keys: list[str] | None = None


class CameraResponse(ORMBase):
    id: str
    tenant_id: str
    appliance_id: str | None
    name: str
    location: str
    rtsp_url: str
    enabled: bool
    paused_until: datetime | None
    is_paused: bool = False
    motion_threshold: float
    keepalive_interval_sec: int
    status: str
    consecutive_failures: int
    last_seen_at: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime
    detectors: list[CameraDetectorAttachment] = Field(default_factory=list)


class DiscoverCameraResponse(CameraResponse):
    created: bool


class CameraPauseRequest(BaseModel):
    duration_minutes: int | None = Field(default=None, gt=0)
    paused_until: datetime | None = None


class CameraDetectorConfigItem(BaseModel):
    detector_key: str = Field(min_length=1)
    threshold_override: float | None = Field(default=None, ge=0.0, le=1.0)
    config_json: dict[str, Any] = Field(default_factory=dict)


class CameraDetectorsUpdateRequest(BaseModel):
    detectors: list[CameraDetectorConfigItem]


class InferenceDetectorSpec(BaseModel):
    key: str
    display_name: str
    prompt_instructions: str
    threshold: float
    abort_on_detect: bool


class CameraInferenceConfigResponse(BaseModel):
    tenant_id: str
    camera_id: str
    camera_name: str
    camera_location: str = ""
    enabled: bool
    is_paused: bool
    paused_until: datetime | None
    detectors: list[InferenceDetectorSpec]


# ---------------------------------------------------------------------------
# Webhooks
# ---------------------------------------------------------------------------


class WebhookCreate(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=1, max_length=1024)
    secret: str = ""
    detector_keys: list[str] = Field(default_factory=list)
    headers_json: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True


class WebhookUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    url: str | None = Field(default=None, min_length=1, max_length=1024)
    secret: str | None = None
    detector_keys: list[str] | None = None
    headers_json: dict[str, str] | None = None
    enabled: bool | None = None


class WebhookResponse(ORMBase):
    id: str
    tenant_id: str
    name: str
    url: str
    secret: str
    detector_keys: list[str]
    headers_json: dict[str, str]
    enabled: bool
    created_at: datetime


class WebhookTestResponse(BaseModel):
    success: bool
    http_status: int | None
    response_snippet: str
    signature: str


# ---------------------------------------------------------------------------
# Detections, Reviews & Webhook Deliveries
# ---------------------------------------------------------------------------


class WebhookDeliveryCreate(BaseModel):
    webhook_id: str | None = None
    status: Literal["success", "failed"]
    http_status: int | None = None
    attempts: int = Field(default=1, ge=1)
    response_snippet: str | None = None
    payload_json: dict[str, Any] | None = None


class WebhookDeliveryResponse(ORMBase):
    id: str
    detection_id: str
    webhook_id: str | None
    tenant_id: str
    status: str
    http_status: int | None
    attempts: int
    response_snippet: str | None
    payload_json: dict[str, Any] | None
    created_at: datetime


class DetectionCreate(BaseModel):
    id: str | None = None
    tenant_id: str
    camera_id: str
    appliance_id: str | None = None
    detector_key: str = Field(min_length=1, max_length=100)
    confidence: float = Field(ge=0.0, le=1.0)
    timestamp_sec: float | None = Field(default=None, ge=0.0)
    bounding_box_json: Any = None
    matched_detections_json: list[dict[str, Any]] | None = None
    summary: str = ""
    description: str = ""
    frame_url: str | None = None
    clip_url: str | None = None
    adk_session_id: str | None = None
    adk_invocation_id: str | None = None
    interrupt_id: str | None = None


class DetectionReviewRequest(BaseModel):
    decision: Literal["confirmed", "dismissed"]
    reviewer: str = Field(min_length=1, max_length=200)
    notes: str | None = None

    @field_validator("reviewer")
    @classmethod
    def _strip_reviewer(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("reviewer must not be blank")
        return cleaned


class DetectionResponse(ORMBase):
    id: str
    tenant_id: str
    camera_id: str
    camera_name: str | None = None
    appliance_id: str | None
    detector_key: str
    confidence: float
    timestamp_sec: float | None
    bounding_box_json: Any
    matched_detections_json: list[dict[str, Any]] | None = None
    summary: str
    description: str = ""
    frame_url: str | None
    clip_url: str | None
    adk_session_id: str | None
    adk_invocation_id: str | None
    interrupt_id: str | None
    status: str
    reviewed_by: str | None
    reviewed_at: datetime | None
    review_notes: str | None
    created_at: datetime
    deliveries: list[WebhookDeliveryResponse] = Field(default_factory=list)
    inference_resume_status: str | None = None


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------


class NotificationResponse(ORMBase):
    id: str
    tenant_id: str
    severity: str
    category: str
    title: str
    message: str
    resource_type: str | None
    resource_id: str | None
    read: bool
    email_sent: bool
    created_at: datetime


class MarkAllReadResponse(BaseModel):
    updated: int


class DeleteResponse(BaseModel):
    deleted: bool
    id: str
