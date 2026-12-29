import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  Camera as CameraIcon,
  Clock,
  Edit3,
  Pause,
  Play,
  Plus,
  Power,
  RefreshCw,
  Server,
  Trash2,
  Upload,
} from 'lucide-react';
import { api } from '../api/client';
import { useApp } from '../context/AppContext';
import type { Appliance, Camera, DetectorDefinition } from '../types';
import { DetectorBadge, StatusBadge } from '../components/Badges';
import { Modal } from '../components/Modal';
import { TestClipModal } from '../components/TestClipModal';
import {
  formatPauseCountdown,
  getDetectorAttachmentKey,
  getDetectorAttachmentThreshold,
  isCameraPaused,
  timeAgo,
} from '../utils/format';

interface CameraFormState {
  name: string;
  location: string;
  rtsp_url: string;
  appliance_id: string;
  enabled: boolean;
  motion_threshold: number;
  keepalive_interval_sec: number;
  selectedDetectors: Record<string, { enabled: boolean; thresholdOverride: string }>;
}

const PAUSE_PRESETS = [
  { label: '15 minutes', minutes: 15 },
  { label: '1 hour', minutes: 60 },
  { label: '4 hours', minutes: 240 },
  { label: '24 hours', minutes: 1440 },
];

export const CamerasPage: React.FC = () => {
  const { activeTenant, eventTick, refreshSummary, addToast } = useApp();

  const [cameras, setCameras] = useState<Camera[]>([]);
  const [appliances, setAppliances] = useState<Appliance[]>([]);
  const [detectors, setDetectors] = useState<DetectorDefinition[]>([]);
  const [loading, setLoading] = useState(true);
  const [nowMs, setNowMs] = useState(() => Date.now());

  // Add / Edit modal
  const [modalOpen, setModalOpen] = useState(false);
  const [editingCamera, setEditingCamera] = useState<Camera | null>(null);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [form, setForm] = useState<CameraFormState>({
    name: '',
    location: '',
    rtsp_url: '',
    appliance_id: '',
    enabled: true,
    motion_threshold: 0.02,
    keepalive_interval_sec: 60,
    selectedDetectors: {},
  });

  // Pause menu state
  const [pauseMenuCameraId, setPauseMenuCameraId] = useState<string | null>(null);
  const [customPauseMinutes, setCustomPauseMinutes] = useState('30');

  // Test clip modal
  const [testModalOpen, setTestModalOpen] = useState(false);

  const loadData = useCallback(async () => {
    if (!activeTenant) return;
    setLoading(true);
    try {
      const [camRes, appRes, detRes] = await Promise.all([
        api.listCameras(activeTenant.id),
        api.listAppliances(activeTenant.id),
        api.listDetectors(activeTenant.id),
      ]);
      setCameras(camRes);
      setAppliances(appRes);
      setDetectors(detRes);
    } catch (err) {
      addToast({
        severity: 'warning',
        title: 'Failed to load cameras',
        message: err instanceof Error ? err.message : 'Unable to fetch cameras.',
      });
    } finally {
      setLoading(false);
    }
  }, [activeTenant, addToast]);

  useEffect(() => {
    void loadData();
  }, [loadData, eventTick]);

  // Live 1s countdown ticker whenever any camera is paused
  const hasPausedCamera = useMemo(
    () => cameras.some((c) => isCameraPaused(c)),
    [cameras]
  );

  useEffect(() => {
    if (!hasPausedCamera) return;
    const id = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [hasPausedCamera]);

  const applianceMap = useMemo(() => {
    const map = new Map<string, Appliance>();
    for (const a of appliances) map.set(a.id, a);
    return map;
  }, [appliances]);

  const openCreateModal = () => {
    const initialDetectors: CameraFormState['selectedDetectors'] = {};
    for (const d of detectors) {
      initialDetectors[d.key] = {
        enabled: ['firearm', 'fire', 'crowd'].includes(d.key),
        thresholdOverride: '',
      };
    }
    setEditingCamera(null);
    setFormError(null);
    setForm({
      name: '',
      location: '',
      rtsp_url: 'rtsp://localhost:8554/lobby',
      appliance_id: '',
      enabled: true,
      motion_threshold: 0.02,
      keepalive_interval_sec: 60,
      selectedDetectors: initialDetectors,
    });
    setModalOpen(true);
  };

  const openEditModal = (cam: Camera) => {
    const attachedMap = new Map<string, number | null>();
    for (const att of cam.detectors || []) {
      const key = getDetectorAttachmentKey(att);
      if (key) attachedMap.set(key, getDetectorAttachmentThreshold(att));
    }

    const initialDetectors: CameraFormState['selectedDetectors'] = {};
    for (const d of detectors) {
      const isAttached = attachedMap.has(d.key);
      const override = attachedMap.get(d.key);
      initialDetectors[d.key] = {
        enabled: isAttached,
        thresholdOverride: typeof override === 'number' ? String(override) : '',
      };
    }

    setEditingCamera(cam);
    setFormError(null);
    setForm({
      name: cam.name,
      location: cam.location || '',
      rtsp_url: cam.rtsp_url,
      appliance_id: cam.appliance_id || '',
      enabled: cam.enabled,
      motion_threshold: cam.motion_threshold,
      keepalive_interval_sec: cam.keepalive_interval_sec,
      selectedDetectors: initialDetectors,
    });
    setModalOpen(true);
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeTenant) return;
    if (!form.name.trim() || !form.rtsp_url.trim()) {
      setFormError('Camera name and RTSP URL are required.');
      return;
    }

    setSaving(true);
    setFormError(null);

    try {
      const detectorPayload = Object.entries(form.selectedDetectors)
        .filter(([, cfg]) => cfg.enabled)
        .map(([detector_key, cfg]) => {
          const parsedThreshold =
            cfg.thresholdOverride.trim() !== ''
              ? Number(cfg.thresholdOverride)
              : null;
          return {
            detector_key,
            threshold_override:
              parsedThreshold !== null && !Number.isNaN(parsedThreshold)
                ? parsedThreshold
                : null,
          };
        });

      let savedCamera: Camera;
      if (editingCamera) {
        savedCamera = await api.updateCamera(editingCamera.id, {
          name: form.name.trim(),
          location: form.location.trim(),
          rtsp_url: form.rtsp_url.trim(),
          appliance_id: form.appliance_id || null,
          enabled: form.enabled,
          motion_threshold: Number(form.motion_threshold),
          keepalive_interval_sec: Number(form.keepalive_interval_sec),
        });
      } else {
        savedCamera = await api.createCamera(activeTenant.id, {
          name: form.name.trim(),
          location: form.location.trim(),
          rtsp_url: form.rtsp_url.trim(),
          appliance_id: form.appliance_id || null,
          enabled: form.enabled,
          motion_threshold: Number(form.motion_threshold),
          keepalive_interval_sec: Number(form.keepalive_interval_sec),
          detector_keys: detectorPayload.map((d) => d.detector_key),
        });
      }

      // Sync exact detector attachments + per-camera threshold overrides
      await api.setCameraDetectors(savedCamera.id, detectorPayload);

      addToast({
        severity: 'success',
        title: editingCamera ? 'Camera updated' : 'Camera created',
        message: `${savedCamera.name} saved with ${detectorPayload.length} detector(s).`,
      });

      setModalOpen(false);
      await loadData();
      await refreshSummary();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : 'Failed to save camera');
    } finally {
      setSaving(false);
    }
  };

  const handleToggleEnabled = async (cam: Camera) => {
    try {
      if (cam.enabled) {
        await api.disableCamera(cam.id);
      } else {
        await api.enableCamera(cam.id);
      }
      addToast({
        severity: 'info',
        title: cam.enabled ? 'Camera Disabled' : 'Camera Enabled',
        message: `${cam.name} is now ${cam.enabled ? 'disabled' : 'enabled'}.`,
      });
      await loadData();
      await refreshSummary();
    } catch (err) {
      addToast({
        severity: 'critical',
        title: 'Failed to toggle camera',
        message: err instanceof Error ? err.message : 'Action failed.',
      });
    }
  };

  const handlePause = async (cam: Camera, minutes: number) => {
    if (!Number.isFinite(minutes) || minutes <= 0) return;
    try {
      await api.pauseCamera(cam.id, { duration_minutes: minutes });
      setPauseMenuCameraId(null);
      addToast({
        severity: 'info',
        title: 'Surveillance Paused',
        message: `${cam.name} paused for ${minutes} minute(s).`,
      });
      await loadData();
      await refreshSummary();
    } catch (err) {
      addToast({
        severity: 'critical',
        title: 'Failed to pause camera',
        message: err instanceof Error ? err.message : 'Pause request failed.',
      });
    }
  };

  const handleResume = async (cam: Camera) => {
    try {
      await api.resumeCamera(cam.id);
      addToast({
        severity: 'success',
        title: 'Surveillance Resumed',
        message: `${cam.name} resumed immediately.`,
      });
      await loadData();
      await refreshSummary();
    } catch (err) {
      addToast({
        severity: 'critical',
        title: 'Failed to resume camera',
        message: err instanceof Error ? err.message : 'Resume request failed.',
      });
    }
  };

  const handleDelete = async (cam: Camera) => {
    if (!window.confirm(`Delete camera "${cam.name}"? This cannot be undone.`)) return;
    try {
      await api.deleteCamera(cam.id);
      addToast({
        severity: 'info',
        title: 'Camera deleted',
        message: `${cam.name} has been removed.`,
      });
      await loadData();
      await refreshSummary();
    } catch (err) {
      addToast({
        severity: 'critical',
        title: 'Delete failed',
        message: err instanceof Error ? err.message : 'Unable to delete camera.',
      });
    }
  };

  if (!activeTenant) {
    return (
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-12 text-center text-slate-400">
        Select a tenant to manage cameras.
      </div>
    );
  }

  return (
    <div className="space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-white">Cameras</h1>
          <p className="mt-0.5 text-sm text-slate-400">
            Manage RTSP streams, detector attachments, temporary pauses, and appliance auto-pairing.
          </p>
        </div>

        <div className="flex items-center gap-2.5">
          <button
            type="button"
            onClick={() => setTestModalOpen(true)}
            className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900 px-3.5 py-2 text-sm font-medium text-slate-200 hover:bg-slate-800"
          >
            <Upload className="h-4 w-4 text-indigo-400" />
            Test Clip
          </button>
          <button
            type="button"
            onClick={() => void loadData()}
            disabled={loading}
            className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
          >
            <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
          </button>
          <button
            type="button"
            onClick={openCreateModal}
            className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-indigo-500"
          >
            <Plus className="h-4 w-4" />
            Add Camera
          </button>
        </div>
      </div>

      {/* Camera Table */}
      <div className="overflow-visible rounded-xl border border-slate-800 bg-slate-900/70">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-800 bg-slate-950/70 text-xs uppercase tracking-wider text-slate-400">
              <tr>
                <th className="px-4 py-3">Camera &amp; Stream</th>
                <th className="px-4 py-3">Appliance</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3">Attached Detectors</th>
                <th className="px-4 py-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/80">
              {cameras.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-6 py-14 text-center">
                    <CameraIcon className="mx-auto mb-2.5 h-10 w-10 text-slate-600" />
                    <p className="text-sm font-medium text-slate-300">
                      No cameras registered yet
                    </p>
                    <p className="mt-1 text-xs text-slate-500">
                      Add an RTSP camera manually (or leave unassigned for manager auto-pairing).
                    </p>
                  </td>
                </tr>
              ) : (
                cameras.map((cam) => {
                  const app = cam.appliance_id ? applianceMap.get(cam.appliance_id) : null;
                  const paused = isCameraPaused(cam);
                  const countdown = formatPauseCountdown(cam.paused_until, nowMs);
                  const displayStatus = !cam.enabled
                    ? 'disabled'
                    : paused
                      ? 'paused'
                      : cam.status;

                  return (
                    <tr key={cam.id} className="transition hover:bg-slate-800/35">
                      <td className="px-4 py-3.5">
                        <div className="flex items-center gap-2">
                          <span className="font-semibold text-white">{cam.name}</span>
                          {cam.location && (
                            <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[11px] text-slate-400">
                              {cam.location}
                            </span>
                          )}
                        </div>
                        <div className="mt-0.5 max-w-xs truncate font-mono text-xs text-slate-500">
                          {cam.rtsp_url}
                        </div>
                        <div className="mt-1 flex items-center gap-3 text-[11px] text-slate-500">
                          <span>Motion ≥ {cam.motion_threshold}</span>
                          <span>
                            Keepalive:{' '}
                            {cam.keepalive_interval_sec > 0
                              ? `${cam.keepalive_interval_sec}s`
                              : 'off'}
                          </span>
                          {cam.last_seen_at && (
                            <span>Seen {timeAgo(cam.last_seen_at)}</span>
                          )}
                        </div>
                      </td>

                      <td className="px-4 py-3.5">
                        {app ? (
                          <div className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs font-medium text-slate-200">
                            <Server className="h-3.5 w-3.5 text-sky-400" />
                            <span>{app.name}</span>
                          </div>
                        ) : (
                          <span className="inline-flex items-center gap-1.5 rounded-lg border border-violet-500/30 bg-violet-500/10 px-2.5 py-1 text-xs font-medium text-violet-300">
                            Unassigned / Auto-pair
                          </span>
                        )}
                      </td>

                      <td className="px-4 py-3.5">
                        <div className="flex flex-col items-start gap-1">
                          <StatusBadge status={displayStatus} />
                          {paused && countdown && (
                            <span className="inline-flex items-center gap-1 font-mono text-[11px] text-indigo-300">
                              <Clock className="h-3 w-3" />
                              {countdown}
                            </span>
                          )}
                          {cam.last_error && (
                            <span
                              title={cam.last_error}
                              className="inline-flex max-w-[200px] items-center gap-1 truncate text-[11px] text-red-400"
                            >
                              <AlertCircle className="h-3 w-3 shrink-0" />
                              <span className="truncate">{cam.last_error}</span>
                            </span>
                          )}
                        </div>
                      </td>

                      <td className="px-4 py-3.5">
                        <div className="flex flex-wrap gap-1.5">
                          {cam.detectors && cam.detectors.length > 0 ? (
                            cam.detectors.map((att, idx) => {
                              const key = getDetectorAttachmentKey(att);
                              const threshold = getDetectorAttachmentThreshold(att);
                              return (
                                <DetectorBadge
                                  key={`${key}-${idx}`}
                                  detectorKey={key}
                                  threshold={threshold}
                                />
                              );
                            })
                          ) : (
                            <span className="text-xs italic text-slate-500">
                              No detectors attached
                            </span>
                          )}
                        </div>
                      </td>

                      <td className="px-4 py-3.5 text-right">
                        <div className="relative inline-flex items-center justify-end gap-1.5">
                          {/* Enable / Disable Toggle */}
                          <button
                            type="button"
                            onClick={() => void handleToggleEnabled(cam)}
                            title={cam.enabled ? 'Disable camera' : 'Enable camera'}
                            className={`rounded-lg border px-2.5 py-1.5 text-xs font-medium transition ${
                              cam.enabled
                                ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/20'
                                : 'border-slate-700 bg-slate-800 text-slate-400 hover:text-slate-200'
                            }`}
                          >
                            <Power className="h-3.5 w-3.5" />
                          </button>

                          {/* Pause / Resume */}
                          {paused ? (
                            <button
                              type="button"
                              onClick={() => void handleResume(cam)}
                              className="inline-flex items-center gap-1 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-1.5 text-xs font-semibold text-indigo-200 hover:bg-indigo-500/25"
                            >
                              <Play className="h-3.5 w-3.5" />
                              Resume
                            </button>
                          ) : (
                            <div className="relative">
                              <button
                                type="button"
                                onClick={() =>
                                  setPauseMenuCameraId(
                                    pauseMenuCameraId === cam.id ? null : cam.id
                                  )
                                }
                                className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
                              >
                                <Pause className="h-3.5 w-3.5 text-indigo-400" />
                                Pause
                              </button>

                              {pauseMenuCameraId === cam.id && (
                                <div className="absolute right-0 z-40 mt-1.5 w-56 rounded-xl border border-slate-700 bg-slate-900 p-2 text-left shadow-2xl shadow-black/70">
                                  <div className="px-2 py-1 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                                    Pause Surveillance
                                  </div>
                                  <div className="space-y-0.5">
                                    {PAUSE_PRESETS.map((preset) => (
                                      <button
                                        key={preset.minutes}
                                        type="button"
                                        onClick={() =>
                                          void handlePause(cam, preset.minutes)
                                        }
                                        className="flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-xs text-slate-200 hover:bg-slate-800"
                                      >
                                        <span>{preset.label}</span>
                                        <span className="font-mono text-slate-500">
                                          {preset.minutes}m
                                        </span>
                                      </button>
                                    ))}
                                  </div>
                                  <div className="mt-2 border-t border-slate-800 pt-2">
                                    <div className="flex items-center gap-1.5 px-1">
                                      <input
                                        type="number"
                                        min={1}
                                        value={customPauseMinutes}
                                        onChange={(e) =>
                                          setCustomPauseMinutes(e.target.value)
                                        }
                                        className="w-20 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-white outline-none focus:border-indigo-500"
                                        placeholder="min"
                                      />
                                      <button
                                        type="button"
                                        onClick={() =>
                                          void handlePause(
                                            cam,
                                            Number(customPauseMinutes)
                                          )
                                        }
                                        className="flex-1 rounded bg-indigo-600 px-2 py-1 text-xs font-semibold text-white hover:bg-indigo-500"
                                      >
                                        Pause (m)
                                      </button>
                                    </div>
                                  </div>
                                </div>
                              )}
                            </div>
                          )}

                          {/* Edit */}
                          <button
                            type="button"
                            onClick={() => openEditModal(cam)}
                            title="Edit camera & detectors"
                            className="rounded-lg border border-slate-700 bg-slate-800 p-1.5 text-slate-300 hover:bg-slate-700 hover:text-white"
                          >
                            <Edit3 className="h-3.5 w-3.5" />
                          </button>

                          {/* Delete */}
                          <button
                            type="button"
                            onClick={() => void handleDelete(cam)}
                            title="Delete camera"
                            className="rounded-lg border border-red-500/30 bg-red-500/10 p-1.5 text-red-400 hover:bg-red-500/20"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Add / Edit Camera Modal */}
      <Modal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        title={editingCamera ? `Edit Camera — ${editingCamera.name}` : 'Add Camera'}
        subtitle="Configure RTSP source, appliance pairing, motion filtering, and attached threat detectors."
        maxWidthClass="max-w-2xl"
      >
        <form onSubmit={handleSave} className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
                Camera Name *
              </label>
              <input
                type="text"
                required
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                placeholder="Lobby North"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
              />
            </div>

            <div>
              <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
                Location
              </label>
              <input
                type="text"
                value={form.location}
                onChange={(e) => setForm({ ...form, location: e.target.value })}
                placeholder="Building A · Entrance"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
              />
            </div>
          </div>

          <div>
            <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
              RTSP Stream URL *
            </label>
            <input
              type="text"
              required
              value={form.rtsp_url}
              onChange={(e) => setForm({ ...form, rtsp_url: e.target.value })}
              placeholder="rtsp://192.168.1.40:554/stream1"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-white outline-none focus:border-indigo-500"
            />
          </div>

          <div className="grid gap-4 sm:grid-cols-3">
            <div>
              <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
                Assigned Appliance
              </label>
              <select
                value={form.appliance_id}
                onChange={(e) => setForm({ ...form, appliance_id: e.target.value })}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
              >
                <option value="">Unassigned — Auto-pair</option>
                {appliances
                  .filter((a) => a.role !== 'manager')
                  .map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name} ({a.status})
                    </option>
                  ))}
              </select>
            </div>

            <div>
              <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
                Motion Threshold
              </label>
              <input
                type="number"
                step="0.005"
                min="0"
                max="1"
                value={form.motion_threshold}
                onChange={(e) =>
                  setForm({ ...form, motion_threshold: Number(e.target.value) })
                }
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-white outline-none focus:border-indigo-500"
              />
            </div>

            <div>
              <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
                Keepalive (sec)
              </label>
              <input
                type="number"
                min="0"
                step="5"
                value={form.keepalive_interval_sec}
                onChange={(e) =>
                  setForm({ ...form, keepalive_interval_sec: Number(e.target.value) })
                }
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-white outline-none focus:border-indigo-500"
              />
            </div>
          </div>

          {/* Multi-select Detector Attachment */}
          <div className="space-y-2">
            <label className="block text-xs font-semibold uppercase tracking-wider text-slate-400">
              Attached Threat Detectors
            </label>
            <div className="space-y-2 rounded-xl border border-slate-800 bg-slate-950/70 p-3">
              {detectors.length === 0 ? (
                <p className="text-xs text-slate-500">
                  No detector definitions found.
                </p>
              ) : (
                detectors.map((det) => {
                  const cfg = form.selectedDetectors[det.key] || {
                    enabled: false,
                    thresholdOverride: '',
                  };
                  return (
                    <div
                      key={det.id}
                      className={`flex flex-wrap items-center justify-between gap-3 rounded-lg border px-3 py-2.5 transition ${
                        cfg.enabled
                          ? 'border-indigo-500/40 bg-indigo-500/10'
                          : 'border-slate-800 bg-slate-900/60'
                      }`}
                    >
                      <label className="flex cursor-pointer items-center gap-3">
                        <input
                          type="checkbox"
                          checked={cfg.enabled}
                          onChange={(e) =>
                            setForm({
                              ...form,
                              selectedDetectors: {
                                ...form.selectedDetectors,
                                [det.key]: {
                                  ...cfg,
                                  enabled: e.target.checked,
                                },
                              },
                            })
                          }
                          className="h-4 w-4 rounded border-slate-600 bg-slate-900 accent-indigo-500"
                        />
                        <div>
                          <div className="flex items-center gap-2">
                            <span className="text-sm font-semibold text-slate-100">
                              {det.display_name}
                            </span>
                            <span className="font-mono text-[11px] text-slate-500">
                              {det.key}
                            </span>
                          </div>
                          <p className="text-xs text-slate-400">{det.description}</p>
                        </div>
                      </label>

                      {cfg.enabled && (
                        <div className="flex items-center gap-2">
                          <span className="text-[11px] text-slate-400">
                            Threshold (default {det.default_threshold}):
                          </span>
                          <input
                            type="number"
                            min="0.05"
                            max="1"
                            step="0.05"
                            placeholder={String(det.default_threshold)}
                            value={cfg.thresholdOverride}
                            onChange={(e) =>
                              setForm({
                                ...form,
                                selectedDetectors: {
                                  ...form.selectedDetectors,
                                  [det.key]: {
                                    ...cfg,
                                    thresholdOverride: e.target.value,
                                  },
                                },
                              })
                            }
                            className="w-20 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white outline-none focus:border-indigo-500"
                          />
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          </div>

          <label className="flex items-center gap-2.5 text-sm text-slate-200">
            <input
              type="checkbox"
              checked={form.enabled}
              onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
              className="h-4 w-4 rounded accent-indigo-500"
            />
            Stream enabled immediately
          </label>

          {formError && (
            <div className="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-200">
              {formError}
            </div>
          )}

          <div className="flex justify-end gap-2 border-t border-slate-800 pt-4">
            <button
              type="button"
              onClick={() => setModalOpen(false)}
              className="rounded-lg border border-slate-700 bg-slate-800 px-4 py-2 text-sm font-medium text-slate-200 hover:bg-slate-700"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={saving}
              className="rounded-lg bg-indigo-600 px-5 py-2 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              {saving ? 'Saving…' : editingCamera ? 'Save Changes' : 'Create Camera'}
            </button>
          </div>
        </form>
      </Modal>

      <TestClipModal
        open={testModalOpen}
        onClose={() => setTestModalOpen(false)}
        tenantId={activeTenant.id}
        cameras={cameras}
        onCompleted={() => {
          void refreshSummary();
        }}
      />
    </div>
  );
};
