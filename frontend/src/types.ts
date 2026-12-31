export type PageKey =
  | 'dashboard'
  | 'reviews'
  | 'cameras'
  | 'appliances'
  | 'detectors'
  | 'webhooks'
  | 'notifications'
  | 'tenants';

export interface Tenant {
  id: string;
  name: string;
  slug: string;
  api_key: string;
  notification_emails: string[];
  created_at: string;
}

export interface TenantSummary {
  appliances_total: number;
  appliances_online: number;
  appliances_offline: number;
  cameras_total: number;
  cameras_online: number;
  cameras_failing: number;
  cameras_paused: number;
  pending_reviews: number;
  confirmed_alerts: number;
  dismissed_alerts: number;
  unread_notifications: number;
}

export type ApplianceRole = 'worker' | 'manager' | 'hybrid';
export type ApplianceStatus = 'online' | 'degraded' | 'offline';

export interface Appliance {
  id: string;
  tenant_id: string;
  name: string;
  role: ApplianceRole;
  max_cameras: number;
  status: ApplianceStatus;
  last_heartbeat_at: string | null;
  camera_count?: number;
  metadata_json?: Record<string, unknown> | null;
  created_at: string;
}

export interface ReconcileResult {
  offline_appliances: string[];
  reassigned_cameras: Array<{
    camera_id: string;
    appliance_id: string;
  }>;
}

export type CameraStatus = 'online' | 'failing' | 'offline' | 'paused' | 'unassigned';

export interface CameraDetectorAttachment {
  id?: string;
  detector_id?: string;
  key?: string;
  detector_key?: string;
  display_name?: string;
  threshold?: number | null;
  threshold_override?: number | null;
  default_threshold?: number;
  config_json?: Record<string, unknown> | null;
}

export interface Camera {
  id: string;
  tenant_id: string;
  appliance_id: string | null;
  name: string;
  location: string;
  rtsp_url: string;
  enabled: boolean;
  paused_until: string | null;
  motion_threshold: number;
  keepalive_interval_sec: number;
  status: CameraStatus;
  consecutive_failures: number;
  last_seen_at: string | null;
  last_error: string | null;
  detectors?: CameraDetectorAttachment[];
  created_at: string;
  updated_at?: string;
}

export interface DetectorDefinition {
  id: string;
  tenant_id: string | null;
  key: string;
  display_name: string;
  description: string;
  prompt_instructions: string;
  default_threshold: number;
  abort_on_detect: boolean;
  enabled: boolean;
}

export interface Webhook {
  id: string;
  tenant_id: string;
  name: string;
  url: string;
  secret: string;
  detector_keys: string[];
  headers_json?: Record<string, string> | null;
  enabled: boolean;
  created_at: string;
}

export interface WebhookTestResult {
  status?: string;
  ok?: boolean;
  success?: boolean;
  http_status?: number | null;
  status_code?: number | null;
  response_snippet?: string | null;
  error?: string | null;
}

export interface WebhookDelivery {
  id: string;
  detection_id: string;
  webhook_id: string;
  webhook_name?: string;
  webhook_url?: string;
  url?: string;
  tenant_id: string;
  status: 'success' | 'failed';
  http_status: number | null;
  attempts: number;
  response_snippet: string | null;
  payload_json?: Record<string, unknown> | string | null;
  created_at: string;
}

export type DetectionStatus = 'pending_review' | 'confirmed' | 'dismissed';

export interface MatchedDetection {
  detector_key: string;
  detected?: boolean;
  confidence: number;
  timestamp_sec?: number | null;
  bounding_box?: number[] | null;
  summary?: string;
}

export interface DetectionEvent {
  id: string;
  tenant_id: string;
  camera_id: string;
  camera_name?: string;
  camera_location?: string;
  appliance_id: string | null;
  detector_key: string;
  confidence: number;
  timestamp_sec: number | null;
  bounding_box?: number[] | null;
  bounding_box_json?: number[] | string | null;
  matched_detections_json?: MatchedDetection[] | null;
  summary: string | null;
  description?: string | null;
  frame_url: string | null;
  clip_url: string | null;
  adk_session_id: string | null;
  adk_invocation_id: string | null;
  interrupt_id: string | null;
  status: DetectionStatus;
  reviewed_by: string | null;
  reviewed_at: string | null;
  review_notes: string | null;
  created_at: string;
  deliveries?: WebhookDelivery[];
}

export interface InferResponse {
  status: 'clear' | 'skipped' | 'pending_review' | 'accepted' | string;
  job_id?: string | null;
  status_url?: string | null;
  detection_id?: string | null;
  detector_key?: string | null;
  confidence?: number | null;
  aborted_early?: boolean;
  execution_mode?: string | null;
  matched_detections?: MatchedDetection[];
  frame_url?: string | null;
  clip_url?: string | null;
  clip_gcs_uri?: string | null;
  summary?: string | null;
  description?: string | null;
  description_mode?: string | null;
  reason?: string | null;
}

export interface InferJobStatus {
  job_id: string;
  status: 'queued' | 'processing' | 'completed' | 'failed';
  tenant_id: string;
  camera_id: string;
  appliance_id: string;
  clip_gcs_uri?: string | null;
  queued_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  result?: InferResponse | null;
  error?: string | null;
}

export type NotificationSeverity = 'info' | 'warning' | 'critical';
export type NotificationCategory =
  | 'camera_failure'
  | 'appliance_failure'
  | 'camera_discovered'
  | 'detection_pending'
  | string;

export interface NotificationItem {
  id: string;
  tenant_id: string;
  severity: NotificationSeverity;
  category: NotificationCategory;
  title: string;
  message: string;
  resource_type: string | null;
  resource_id: string | null;
  read: boolean;
  email_sent: boolean;
  created_at: string;
}

export type SSEConnectionState = 'connected' | 'connecting' | 'disconnected';

export interface ToastMessage {
  id: string;
  severity: NotificationSeverity | 'success';
  title: string;
  message: string;
  category?: string;
  actionLabel?: string;
  actionPage?: PageKey;
}
