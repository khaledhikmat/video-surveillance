"""Typed Pydantic schemas for ADK workflow nodes, REST API, and webhooks."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class DetectorSpec(BaseModel):
    """Configuration for a single detector attached to a camera."""

    key: str
    display_name: str = ""
    prompt_instructions: str = ""
    threshold: float = Field(default=0.70, ge=0.0, le=1.0)
    abort_on_detect: bool = True


class CameraInferenceConfig(BaseModel):
    """Camera configuration returned by configuration-backend."""

    tenant_id: str
    camera_id: str
    camera_name: str = ""
    camera_location: str = ""
    enabled: bool = True
    is_paused: bool = False
    paused_until: str | None = None
    detectors: list[DetectorSpec] = Field(default_factory=list)


class InferenceInput(BaseModel):
    """Initial input handed into the ADK video_detection_workflow."""

    tenant_id: str
    camera_id: str
    appliance_id: str = "manual-upload"
    clip_path: str = ""
    clip_filename: str = ""
    clip_gcs_uri: str | None = None
    captured_at: str | None = None
    enqueued_at: str | None = None
    camera_name: str = ""
    camera_location: str = ""
    detectors: list[DetectorSpec] | None = None
    skip_remote_config: bool = False


class ResolvedInferenceContext(BaseModel):
    """Validated context produced by load_config_node and consumed downstream."""

    tenant_id: str
    camera_id: str
    camera_name: str
    camera_location: str = ""
    appliance_id: str
    clip_path: str = ""
    clip_filename: str = ""
    clip_gcs_uri: str | None = None
    captured_at: str
    detectors: list[DetectorSpec] = Field(default_factory=list)
    skip_reason: str | None = None


class DetectorResult(BaseModel):
    """Structured output returned by each parallel video detector."""

    detector_key: str
    detected: bool
    confidence: float = Field(ge=0.0, le=1.0)
    timestamp_sec: float | None = Field(default=None, ge=0.0)
    bounding_box: list[int] | None = Field(
        default=None,
        description="Optional normalized [ymin, xmin, ymax, xmax] coordinates on a 0-1000 scale.",
    )
    summary: str = ""


DescriptionExecutionMode = Literal["frame_only", "frame_and_clip", "disabled", "fallback"]


class SceneDescriptionResponse(BaseModel):
    """Structured triage description returned by Gemini in describe_detection_node."""

    scene_description: str = Field(
        description=(
            "Detailed 2-4 sentence factual description of what is visible, covering subjects, "
            "detected object or hazard characteristics, spatial position, and observed actions."
        )
    )
    false_positive_notes: str = Field(
        default="",
        description=(
            "Concise note on any visual ambiguity, occlusion, or benign lookalike the human "
            "reviewer should check (leave empty if visually unambiguous)."
        ),
    )


class ParallelDetectionOutput(BaseModel):
    """Output emitted by ParallelEarlyAbortDetectorNode."""

    triggered: bool
    aborted_early: bool = False
    execution_mode: str = "respect_detector"
    winning_detection: DetectorResult | None = None
    matched_detections: list[DetectorResult] = Field(default_factory=list)
    all_results: list[DetectorResult] = Field(default_factory=list)
    cancelled_detectors: list[str] = Field(default_factory=list)
    # Carried context for downstream nodes
    tenant_id: str = ""
    camera_id: str = ""
    camera_name: str = ""
    camera_location: str = ""
    appliance_id: str = ""
    clip_path: str = ""
    clip_filename: str = ""
    clip_gcs_uri: str | None = None
    captured_at: str = ""


class ExtractedEvidenceOutput(BaseModel):
    """Output emitted by extract_frame_node after ffmpeg frame capture and GCS upload."""

    detection_id: str
    tenant_id: str
    camera_id: str
    camera_name: str
    camera_location: str = ""
    appliance_id: str
    clip_path: str = ""
    clip_filename: str = ""
    clip_gcs_uri: str | None = None
    frame_path: str
    frame_url: str
    clip_url: str
    captured_at: str
    aborted_early: bool = False
    execution_mode: str = "respect_detector"
    cancelled_detectors: list[str] = Field(default_factory=list)
    detection: DetectorResult
    matched_detections: list[DetectorResult] = Field(default_factory=list)


class DescribedEvidenceOutput(ExtractedEvidenceOutput):
    """Output emitted by describe_detection_node with an operator-facing scene description."""

    description: str = ""
    description_mode: DescriptionExecutionMode = "frame_only"


class EvidenceCaptureOutput(BaseModel):
    """Output emitted by register_review_node after pending_review registration."""

    detection_id: str
    interrupt_id: str
    adk_session_id: str
    adk_invocation_id: str
    tenant_id: str
    camera_id: str
    camera_name: str
    camera_location: str = ""
    appliance_id: str
    frame_path: str
    frame_url: str
    clip_url: str
    captured_at: str
    aborted_early: bool = False
    execution_mode: str = "respect_detector"
    cancelled_detectors: list[str] = Field(default_factory=list)
    detection: DetectorResult
    matched_detections: list[DetectorResult] = Field(default_factory=list)
    description: str = ""
    description_mode: DescriptionExecutionMode = "frame_only"


class HumanReviewDecision(BaseModel):
    """Human-in-the-loop review decision provided to resume the paused workflow."""

    approved: bool
    reviewer: str
    notes: str = ""


class ReviewedDetectionOutput(BaseModel):
    """Output emitted by human_review_node on resume."""

    evidence: EvidenceCaptureOutput
    decision: HumanReviewDecision
    reviewed_at: str


class WebhookDeliveryRecord(BaseModel):
    """Result of dispatching a confirmed detection to one tenant webhook."""

    webhook_id: str
    webhook_name: str = ""
    url: str
    status: Literal["success", "failed"]
    http_status: int | None = None
    attempts: int = 1
    response_snippet: str = ""


class WebhookDispatchSummary(BaseModel):
    """Terminal output emitted after human review completes (confirmed or dismissed)."""

    detection_id: str
    status: Literal["confirmed", "dismissed"]
    reviewer: str = ""
    reviewed_at: str = ""
    deliveries: list[WebhookDeliveryRecord] = Field(default_factory=list)


class ClearOrSkippedOutput(BaseModel):
    """Terminal output emitted when a clip is skipped or has no detections."""

    status: Literal["clear", "skipped"]
    reason: str = ""
    tenant_id: str = ""
    camera_id: str = ""
    aborted_early: bool = False
    all_results: list[DetectorResult] = Field(default_factory=list)


class InferResponse(BaseModel):
    """REST response contract for POST /api/v1/infer and POST /api/v1/infer/uri."""

    status: Literal["clear", "skipped", "pending_review", "accepted"]
    job_id: str | None = None
    status_url: str | None = None
    detection_id: str | None = None
    detector_key: str | None = None
    confidence: float | None = None
    aborted_early: bool = False
    execution_mode: str | None = None
    matched_detections: list[DetectorResult] = Field(default_factory=list)
    frame_url: str | None = None
    clip_url: str | None = None
    clip_gcs_uri: str | None = None
    summary: str | None = None
    description: str | None = None
    description_mode: str | None = None
    adk_session_id: str | None = None
    adk_invocation_id: str | None = None
    interrupt_id: str | None = None
    reason: str | None = None


class SignedUploadRequest(BaseModel):
    """Request to mint a short-lived GCS V4 signed PUT URL for direct appliance upload."""

    tenant_id: str
    camera_id: str
    appliance_id: str = "manual-upload"
    filename: str = "clip.mp4"
    content_type: str = "video/mp4"


class SignedUploadResponse(BaseModel):
    """Response containing a direct GCS signed upload URL and target gs:// URI."""

    upload_url: str
    gcs_uri: str
    bucket: str
    blob_name: str
    method: Literal["PUT"] = "PUT"
    content_type: str = "video/mp4"
    expires_in_sec: int


class UploadMetricsPayload(BaseModel):
    """Client-measured appliance -> inference/GCS upload timing telemetry (low-cardinality)."""

    upload_mode: Literal["http", "gcs_signed_url"] = "http"
    infer_mode: Literal["sync", "async"] = "sync"
    status: Literal["ok", "error"] = "ok"
    sign_duration_ms: float | None = Field(default=None, ge=0.0)
    transfer_duration_ms: float | None = Field(default=None, ge=0.0)
    trigger_duration_ms: float | None = Field(default=None, ge=0.0)
    total_duration_ms: float | None = Field(default=None, ge=0.0)
    clip_bytes: int | None = Field(default=None, ge=0)


class UploadMetricsReportRequest(UploadMetricsPayload):
    """Request body for POST /api/v1/metrics/upload (tenant_id is used only for auth, not as a label)."""

    tenant_id: str


class InferUriRequest(BaseModel):
    """JSON trigger to analyze a 5-second MP4 already uploaded to GCS (gs://...)."""

    tenant_id: str
    camera_id: str
    appliance_id: str = "manual-upload"
    gcs_uri: str
    captured_at: str | None = None
    mode: Literal["sync", "async"] | None = None
    upload_metrics: UploadMetricsPayload | None = None


class InferJobStatusResponse(BaseModel):
    """Status snapshot for an asynchronous 202 Accepted inference job."""

    job_id: str
    status: Literal["queued", "processing", "completed", "failed"]
    tenant_id: str
    camera_id: str
    appliance_id: str
    clip_gcs_uri: str | None = None
    queued_at: str
    started_at: str | None = None
    finished_at: str | None = None
    result: InferResponse | None = None
    error: str | None = None


class ReviewDecisionRequest(BaseModel):
    """REST request contract for POST /api/v1/reviews/{detection_id}/decision."""

    approved: bool
    reviewer: str
    notes: str = ""
    adk_session_id: str
    adk_invocation_id: str | None = None
    interrupt_id: str


class ReviewDecisionResponse(BaseModel):
    """REST response contract for POST /api/v1/reviews/{detection_id}/decision."""

    detection_id: str
    status: Literal["confirmed", "dismissed"]
    deliveries: list[dict[str, Any]] = Field(default_factory=list)
