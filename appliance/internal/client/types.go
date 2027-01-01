package client

import (
	"encoding/json"
	"fmt"
	"strings"
	"time"
)

// FlexibleTime parses RFC3339 timestamps as well as naive ISO-8601 timestamps
// emitted by Python/SQLite (treated as UTC).
type FlexibleTime struct {
	time.Time
}

var flexibleTimeLayouts = []string{
	time.RFC3339Nano,
	time.RFC3339,
	"2006-01-02T15:04:05.999999999",
	"2006-01-02T15:04:05",
	"2006-01-02 15:04:05.999999999",
	"2006-01-02 15:04:05",
}

func (ft *FlexibleTime) UnmarshalJSON(data []byte) error {
	raw := strings.TrimSpace(string(data))
	if raw == "" || raw == "null" {
		ft.Time = time.Time{}
		return nil
	}
	var s string
	if err := json.Unmarshal(data, &s); err != nil {
		return err
	}
	s = strings.TrimSpace(s)
	if s == "" {
		ft.Time = time.Time{}
		return nil
	}
	for _, layout := range flexibleTimeLayouts {
		if parsed, err := time.Parse(layout, s); err == nil {
			ft.Time = parsed.UTC()
			return nil
		}
	}
	return fmt.Errorf("unable to parse timestamp %q", s)
}

func (ft FlexibleTime) MarshalJSON() ([]byte, error) {
	if ft.Time.IsZero() {
		return []byte("null"), nil
	}
	return json.Marshal(ft.Time.UTC().Format(time.RFC3339Nano))
}

// RegisterRequest is sent to POST /api/v1/appliances/register.
type RegisterRequest struct {
	ID         string `json:"id,omitempty"`
	TenantID   string `json:"tenant_id"`
	Name       string `json:"name"`
	Role       string `json:"role"`
	MaxCameras int    `json:"max_cameras"`
}

// ApplianceResponse represents an appliance resource returned by configuration-backend.
type ApplianceResponse struct {
	ID         string `json:"id"`
	TenantID   string `json:"tenant_id"`
	Name       string `json:"name"`
	Role       string `json:"role"`
	MaxCameras int    `json:"max_cameras"`
	Status     string `json:"status"`
}

// CameraStatusReport is reported per camera in HeartbeatPayload.
type CameraStatusReport struct {
	CameraID            string  `json:"camera_id"`
	Status              string  `json:"status"`
	ConsecutiveFailures int     `json:"consecutive_failures"`
	LastError           *string `json:"last_error"`
}

// HeartbeatPayload is sent to POST /api/v1/appliances/{id}/heartbeat.
type HeartbeatPayload struct {
	TenantID       string               `json:"tenant_id"`
	Role           string               `json:"role"`
	CameraStatuses []CameraStatusReport `json:"camera_statuses"`
}

// DetectorConfig describes a detector attached to a camera.
type DetectorConfig struct {
	ID                 string  `json:"id,omitempty"`
	Key                string  `json:"key"`
	DisplayName        string  `json:"display_name,omitempty"`
	Threshold          float64 `json:"threshold"`
	PromptInstructions string  `json:"prompt_instructions,omitempty"`
	AbortOnDetect      bool    `json:"abort_on_detect,omitempty"`
}

// CameraConfig describes a single camera assigned to an appliance.
type CameraConfig struct {
	ID                   string           `json:"id"`
	Name                 string           `json:"name"`
	Location             string           `json:"location,omitempty"`
	RTSPURL              string           `json:"rtsp_url"`
	Enabled              bool             `json:"enabled"`
	PausedUntil          *FlexibleTime    `json:"paused_until"`
	MotionThreshold      float64          `json:"motion_threshold"`
	KeepaliveIntervalSec int              `json:"keepalive_interval_sec"`
	Detectors            []DetectorConfig `json:"detectors"`
}

// ApplianceConfigResponse is returned by GET /api/v1/appliances/{id}/config.
type ApplianceConfigResponse struct {
	Revision    string         `json:"revision"`
	ApplianceID string         `json:"appliance_id"`
	TenantID    string         `json:"tenant_id"`
	Cameras     []CameraConfig `json:"cameras"`
}

// ReassignedCamera describes a camera assigned to an appliance during reconciliation.
type ReassignedCamera struct {
	CameraID    string `json:"camera_id"`
	ApplianceID string `json:"appliance_id"`
}

// ReconcileResponse is returned by POST /api/v1/appliances/{id}/reconcile.
type ReconcileResponse struct {
	OfflineAppliances []json.RawMessage  `json:"offline_appliances"`
	ReassignedCameras []ReassignedCamera `json:"reassigned_cameras"`
}

// DiscoverCameraRequest is sent to POST /api/v1/appliances/{id}/discover-camera.
type DiscoverCameraRequest struct {
	TenantID     string   `json:"tenant_id"`
	Name         string   `json:"name"`
	RTSPURL      string   `json:"rtsp_url"`
	Location     string   `json:"location,omitempty"`
	DetectorKeys []string `json:"detector_keys,omitempty"`
}

// DiscoverCameraResponse is returned by POST /api/v1/appliances/{id}/discover-camera.
type DiscoverCameraResponse struct {
	ID          string  `json:"id"`
	TenantID    string  `json:"tenant_id"`
	ApplianceID *string `json:"appliance_id"`
	Name        string  `json:"name"`
	RTSPURL     string  `json:"rtsp_url"`
	Status      string  `json:"status"`
}

// SignedUploadRequest is sent to POST /api/v1/uploads/sign to obtain a GCS V4 signed PUT URL.
type SignedUploadRequest struct {
	TenantID    string `json:"tenant_id"`
	CameraID    string `json:"camera_id"`
	ApplianceID string `json:"appliance_id"`
	Filename    string `json:"filename"`
	ContentType string `json:"content_type"`
}

// SignedUploadResponse is returned by POST /api/v1/uploads/sign.
type SignedUploadResponse struct {
	UploadURL    string `json:"upload_url"`
	GCSURI       string `json:"gcs_uri"`
	Bucket       string `json:"bucket"`
	BlobName     string `json:"blob_name"`
	Method       string `json:"method"`
	ContentType  string `json:"content_type"`
	ExpiresInSec int    `json:"expires_in_sec"`
}

// UploadMetricsPayload carries client-measured edge upload latency telemetry.
type UploadMetricsPayload struct {
	UploadMode         string   `json:"upload_mode"`
	InferMode          string   `json:"infer_mode"`
	Status             string   `json:"status"`
	SignDurationMs     *float64 `json:"sign_duration_ms,omitempty"`
	TransferDurationMs *float64 `json:"transfer_duration_ms,omitempty"`
	TriggerDurationMs  *float64 `json:"trigger_duration_ms,omitempty"`
	TotalDurationMs    *float64 `json:"total_duration_ms,omitempty"`
	ClipBytes          *int64   `json:"clip_bytes,omitempty"`
}

// UploadMetricsReportRequest is sent to POST /api/v1/metrics/upload.
type UploadMetricsReportRequest struct {
	TenantID string `json:"tenant_id"`
	UploadMetricsPayload
}

// InferUriRequest is sent to POST /api/v1/infer/uri after uploading directly to GCS.
type InferUriRequest struct {
	TenantID      string                `json:"tenant_id"`
	CameraID      string                `json:"camera_id"`
	ApplianceID   string                `json:"appliance_id"`
	GCSURI        string                `json:"gcs_uri"`
	CapturedAt    string                `json:"captured_at,omitempty"`
	Mode          string                `json:"mode,omitempty"`
	UploadMetrics *UploadMetricsPayload `json:"upload_metrics,omitempty"`
}

// InferResponse is returned by POST /api/v1/infer and POST /api/v1/infer/uri on inference-backend.
type InferResponse struct {
	Status       string  `json:"status"`
	JobID        string  `json:"job_id,omitempty"`
	StatusURL    string  `json:"status_url,omitempty"`
	DetectionID  string  `json:"detection_id,omitempty"`
	DetectorKey  string  `json:"detector_key,omitempty"`
	Confidence   float64 `json:"confidence,omitempty"`
	AbortedEarly bool    `json:"aborted_early,omitempty"`
	FrameURL     string  `json:"frame_url,omitempty"`
	ClipGCSURI   string  `json:"clip_gcs_uri,omitempty"`
}
