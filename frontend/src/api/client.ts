import type {
  Appliance,
  ApplianceRole,
  Camera,
  DetectionEvent,
  DetectionStatus,
  DetectorDefinition,
  InferJobStatus,
  InferResponse,
  NotificationItem,
  ReconcileResult,
  Tenant,
  TenantSummary,
  Webhook,
  WebhookDelivery,
  WebhookTestResult,
} from '../types';

export const DEFAULT_API_KEY =
  (import.meta.env.VITE_API_KEY as string | undefined) || 'dev-internal-key';

let activeApiKey = DEFAULT_API_KEY;
let activeTenantId: string | null = null;

export function configureApiAuth(options: { apiKey?: string; tenantId?: string | null }) {
  if (options.apiKey !== undefined) {
    activeApiKey = options.apiKey || DEFAULT_API_KEY;
  }
  if (options.tenantId !== undefined) {
    activeTenantId = options.tenantId;
  }
}

export function getActiveApiKey(): string {
  return activeApiKey;
}

export class ApiError extends Error {
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

async function request<T>(
  path: string,
  init: RequestInit = {},
  options: { useInternalKey?: boolean; skipTenantHeader?: boolean } = {}
): Promise<T> {
  const headers = new Headers(init.headers);
  const key = options.useInternalKey ? DEFAULT_API_KEY : activeApiKey || DEFAULT_API_KEY;
  if (key) {
    headers.set('X-API-Key', key);
  }
  if (!options.skipTenantHeader && activeTenantId && !headers.has('X-Tenant-Id')) {
    headers.set('X-Tenant-Id', activeTenantId);
  }
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  const res = await fetch(path, {
    ...init,
    headers,
  });

  if (!res.ok) {
    let detail = `HTTP ${res.status} ${res.statusText}`;
    try {
      const text = await res.text();
      if (text) {
        try {
          const parsed = JSON.parse(text) as { detail?: unknown; message?: string };
          if (typeof parsed.detail === 'string') {
            detail = parsed.detail;
          } else if (Array.isArray(parsed.detail)) {
            detail = parsed.detail
              .map((d: { msg?: string; loc?: string[] }) =>
                d.loc ? `${d.loc.join('.')}: ${d.msg}` : d.msg || JSON.stringify(d)
              )
              .join('; ');
          } else if (parsed.message) {
            detail = parsed.message;
          } else {
            detail = text;
          }
        } catch {
          detail = text;
        }
      }
    } catch {
      // ignore body read errors
    }
    throw new ApiError(res.status, detail);
  }

  if (res.status === 204) {
    return undefined as T;
  }

  const contentType = res.headers.get('content-type') || '';
  if (contentType.includes('application/json')) {
    return (await res.json()) as T;
  }
  return (await res.text()) as unknown as T;
}

export const api = {
  // Tenants
  listTenants: () => request<Tenant[]>('/api/v1/tenants', {}, { skipTenantHeader: true }),

  createTenant: (payload: {
    name: string;
    slug: string;
    notification_emails?: string[];
  }) =>
    request<Tenant>(
      '/api/v1/tenants',
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
      { skipTenantHeader: true }
    ),

  updateTenant: (
    tenantId: string,
    payload: { name?: string; notification_emails?: string[] }
  ) =>
    request<Tenant>(
      `/api/v1/tenants/${encodeURIComponent(tenantId)}`,
      {
        method: 'PATCH',
        body: JSON.stringify(payload),
      },
      { skipTenantHeader: true }
    ),

  deleteTenant: (tenantId: string) =>
    request<void>(
      `/api/v1/tenants/${encodeURIComponent(tenantId)}`,
      {
        method: 'DELETE',
      },
      { skipTenantHeader: true }
    ),

  getTenantSummary: (tenantId: string) =>
    request<TenantSummary>(`/api/v1/tenants/${encodeURIComponent(tenantId)}/summary`),

  // Appliances
  listAppliances: (tenantId: string) =>
    request<Appliance[]>(`/api/v1/tenants/${encodeURIComponent(tenantId)}/appliances`),

  createAppliance: (
    tenantId: string,
    payload: { name: string; role: ApplianceRole; max_cameras: number }
  ) =>
    request<Appliance>(`/api/v1/tenants/${encodeURIComponent(tenantId)}/appliances`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  updateAppliance: (
    applianceId: string,
    payload: { name?: string; role?: ApplianceRole; max_cameras?: number }
  ) =>
    request<Appliance>(`/api/v1/appliances/${encodeURIComponent(applianceId)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  deleteAppliance: (applianceId: string) =>
    request<void>(`/api/v1/appliances/${encodeURIComponent(applianceId)}`, {
      method: 'DELETE',
    }),

  reconcileAppliance: (applianceId: string) =>
    request<ReconcileResult>(
      `/api/v1/appliances/${encodeURIComponent(applianceId)}/reconcile`,
      { method: 'POST' }
    ),

  // Cameras
  listCameras: (tenantId: string) =>
    request<Camera[]>(`/api/v1/tenants/${encodeURIComponent(tenantId)}/cameras`),

  createCamera: (
    tenantId: string,
    payload: {
      name: string;
      location: string;
      rtsp_url: string;
      appliance_id?: string | null;
      enabled?: boolean;
      motion_threshold?: number;
      keepalive_interval_sec?: number;
      detector_keys?: string[];
    }
  ) =>
    request<Camera>(`/api/v1/tenants/${encodeURIComponent(tenantId)}/cameras`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  updateCamera: (
    cameraId: string,
    payload: {
      name?: string;
      location?: string;
      rtsp_url?: string;
      appliance_id?: string | null;
      enabled?: boolean;
      motion_threshold?: number;
      keepalive_interval_sec?: number;
    }
  ) =>
    request<Camera>(`/api/v1/cameras/${encodeURIComponent(cameraId)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  deleteCamera: (cameraId: string) =>
    request<void>(`/api/v1/cameras/${encodeURIComponent(cameraId)}`, {
      method: 'DELETE',
    }),

  enableCamera: (cameraId: string) =>
    request<Camera>(`/api/v1/cameras/${encodeURIComponent(cameraId)}/enable`, {
      method: 'POST',
    }),

  disableCamera: (cameraId: string) =>
    request<Camera>(`/api/v1/cameras/${encodeURIComponent(cameraId)}/disable`, {
      method: 'POST',
    }),

  pauseCamera: (
    cameraId: string,
    payload: { duration_minutes?: number; paused_until?: string }
  ) =>
    request<Camera>(`/api/v1/cameras/${encodeURIComponent(cameraId)}/pause`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  resumeCamera: (cameraId: string) =>
    request<Camera>(`/api/v1/cameras/${encodeURIComponent(cameraId)}/resume`, {
      method: 'POST',
    }),

  setCameraDetectors: (
    cameraId: string,
    detectors: Array<{
      detector_key: string;
      threshold_override?: number | null;
      config_json?: Record<string, unknown>;
    }>
  ) =>
    request<Camera>(`/api/v1/cameras/${encodeURIComponent(cameraId)}/detectors`, {
      method: 'PUT',
      body: JSON.stringify({ detectors }),
    }),

  // Detectors
  listDetectors: (tenantId?: string) => {
    const qs = tenantId ? `?tenant_id=${encodeURIComponent(tenantId)}` : '';
    return request<DetectorDefinition[]>(`/api/v1/detectors${qs}`);
  },

  createDetector: (payload: {
    tenant_id?: string | null;
    key: string;
    display_name: string;
    description: string;
    prompt_instructions: string;
    default_threshold: number;
    abort_on_detect: boolean;
    enabled?: boolean;
  }) =>
    request<DetectorDefinition>('/api/v1/detectors', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  updateDetector: (
    detectorId: string,
    payload: Partial<{
      display_name: string;
      description: string;
      prompt_instructions: string;
      default_threshold: number;
      abort_on_detect: boolean;
      enabled: boolean;
    }>
  ) =>
    request<DetectorDefinition>(`/api/v1/detectors/${encodeURIComponent(detectorId)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  deleteDetector: (detectorId: string) =>
    request<void>(`/api/v1/detectors/${encodeURIComponent(detectorId)}`, {
      method: 'DELETE',
    }),

  // Webhooks
  listWebhooks: (tenantId: string) =>
    request<Webhook[]>(`/api/v1/tenants/${encodeURIComponent(tenantId)}/webhooks`),

  createWebhook: (
    tenantId: string,
    payload: {
      name: string;
      url: string;
      secret: string;
      detector_keys: string[];
      enabled: boolean;
    }
  ) =>
    request<Webhook>(`/api/v1/tenants/${encodeURIComponent(tenantId)}/webhooks`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  updateWebhook: (
    webhookId: string,
    payload: Partial<{
      name: string;
      url: string;
      secret: string;
      detector_keys: string[];
      enabled: boolean;
    }>
  ) =>
    request<Webhook>(`/api/v1/webhooks/${encodeURIComponent(webhookId)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  deleteWebhook: (webhookId: string) =>
    request<void>(`/api/v1/webhooks/${encodeURIComponent(webhookId)}`, {
      method: 'DELETE',
    }),

  testWebhook: (webhookId: string) =>
    request<WebhookTestResult>(
      `/api/v1/webhooks/${encodeURIComponent(webhookId)}/test`,
      { method: 'POST' }
    ),

  // Detections & Reviews
  listDetections: (
    tenantId: string,
    filters?: {
      status?: DetectionStatus | '';
      camera_id?: string;
      detector_key?: string;
    }
  ) => {
    const params = new URLSearchParams();
    if (filters?.status) params.set('status', filters.status);
    if (filters?.camera_id) params.set('camera_id', filters.camera_id);
    if (filters?.detector_key) params.set('detector_key', filters.detector_key);
    const qs = params.toString() ? `?${params.toString()}` : '';
    return request<DetectionEvent[]>(
      `/api/v1/tenants/${encodeURIComponent(tenantId)}/detections${qs}`
    );
  },

  getDetection: (detectionId: string) =>
    request<DetectionEvent>(`/api/v1/detections/${encodeURIComponent(detectionId)}`),

  getDetectionDeliveries: (detectionId: string) =>
    request<WebhookDelivery[]>(
      `/api/v1/detections/${encodeURIComponent(detectionId)}/deliveries`
    ),

  reviewDetection: (
    detectionId: string,
    payload: {
      decision: 'confirmed' | 'dismissed';
      reviewer: string;
      notes?: string;
    }
  ) =>
    request<DetectionEvent>(
      `/api/v1/detections/${encodeURIComponent(detectionId)}/review`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      }
    ),

  // Inference Backend direct upload (Test Clip Modal)
  inferClip: (params: {
    file: File;
    tenantId: string;
    cameraId: string;
    applianceId?: string;
    mode?: 'sync' | 'async';
  }) => {
    const form = new FormData();
    form.append('file', params.file);
    form.append('tenant_id', params.tenantId);
    form.append('camera_id', params.cameraId);
    form.append('appliance_id', params.applianceId || 'manual-upload');
    form.append('captured_at', new Date().toISOString());
    if (params.mode) {
      form.append('mode', params.mode);
    }

    return request<InferResponse>(
      '/api/v1/infer',
      {
        method: 'POST',
        body: form,
      },
      { useInternalKey: true }
    );
  },

  getInferJob: (jobId: string) =>
    request<InferJobStatus>(
      `/api/v1/infer/jobs/${encodeURIComponent(jobId)}`,
      {},
      { useInternalKey: true }
    ),

  // Notifications & SSE
  listNotifications: (tenantId: string, unreadOnly = false) =>
    request<NotificationItem[]>(
      `/api/v1/tenants/${encodeURIComponent(tenantId)}/notifications?unread_only=${unreadOnly ? 'true' : 'false'}`
    ),

  markNotificationRead: (notificationId: string) =>
    request<NotificationItem>(
      `/api/v1/notifications/${encodeURIComponent(notificationId)}/read`,
      { method: 'POST' }
    ),

  markAllNotificationsRead: (tenantId: string) =>
    request<void>(
      `/api/v1/tenants/${encodeURIComponent(tenantId)}/notifications/read-all`,
      { method: 'POST' }
    ),

  getEventsUrl: (tenantId: string) => {
    const key = encodeURIComponent(activeApiKey || DEFAULT_API_KEY);
    return `/api/v1/tenants/${encodeURIComponent(tenantId)}/events?api_key=${key}`;
  },
};
