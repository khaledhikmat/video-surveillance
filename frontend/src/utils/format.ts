import type { Camera, CameraDetectorAttachment, DetectionEvent } from '../types';

export function timeAgo(isoString: string | null | undefined): string {
  if (!isoString) return 'Never';
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return 'Unknown';
  const diffSec = Math.floor((Date.now() - date.getTime()) / 1000);
  if (diffSec < 5) return 'Just now';
  if (diffSec < 60) return `${diffSec}s ago`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  const diffDay = Math.floor(diffHr / 24);
  return `${diffDay}d ago`;
}

export function formatDateTime(isoString: string | null | undefined): string {
  if (!isoString) return '—';
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return isoString;
  return date.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

export function isCameraPaused(camera: Pick<Camera, 'paused_until' | 'status'>): boolean {
  if (camera.paused_until) {
    const until = new Date(camera.paused_until).getTime();
    if (!Number.isNaN(until) && until > Date.now()) {
      return true;
    }
  }
  return camera.status === 'paused';
}

export function formatPauseCountdown(pausedUntil: string | null | undefined, nowMs = Date.now()): string | null {
  if (!pausedUntil) return null;
  const target = new Date(pausedUntil).getTime();
  if (Number.isNaN(target)) return null;
  const remainingSec = Math.max(0, Math.floor((target - nowMs) / 1000));
  if (remainingSec <= 0) return null;

  const hours = Math.floor(remainingSec / 3600);
  const mins = Math.floor((remainingSec % 3600) / 60);
  const secs = remainingSec % 60;

  if (hours > 0) {
    return `${hours}h ${mins}m left`;
  }
  if (mins > 0) {
    return `${mins}m ${secs}s left`;
  }
  return `${secs}s left`;
}

/**
 * Parses Gemini normalized bounding box `[ymin, xmin, ymax, xmax]` in 0..1000 space.
 */
export function parseBoundingBox(
  detection: Pick<DetectionEvent, 'bounding_box' | 'bounding_box_json'>
): [number, number, number, number] | null {
  const raw = detection.bounding_box ?? detection.bounding_box_json;
  if (!raw) return null;

  let arr: unknown = raw;
  if (typeof raw === 'string') {
    try {
      arr = JSON.parse(raw);
    } catch {
      return null;
    }
  }

  if (!Array.isArray(arr) || arr.length !== 4) return null;
  const nums = arr.map((v) => Number(v));
  if (nums.some((n) => Number.isNaN(n))) return null;

  const [ymin, xmin, ymax, xmax] = nums;
  if (ymax <= ymin || xmax <= xmin) return null;
  return [
    Math.max(0, Math.min(1000, ymin)),
    Math.max(0, Math.min(1000, xmin)),
    Math.max(0, Math.min(1000, ymax)),
    Math.max(0, Math.min(1000, xmax)),
  ];
}

export function getDetectorAttachmentKey(att: CameraDetectorAttachment): string {
  return att.detector_key || att.key || '';
}

export function getDetectorAttachmentThreshold(att: CameraDetectorAttachment): number | null {
  if (typeof att.threshold_override === 'number') return att.threshold_override;
  if (typeof att.threshold === 'number') return att.threshold;
  return null;
}

export function formatDetectorLabel(key: string): string {
  if (!key) return 'Unknown';
  return key
    .split(/[_-]+/)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ');
}

export function resolveMediaUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  if (url.startsWith('http://') || url.startsWith('https://') || url.startsWith('/')) {
    return url;
  }
  return `/${url}`;
}
