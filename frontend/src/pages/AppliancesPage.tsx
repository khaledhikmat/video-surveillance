import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  CheckCircle2,
  GitCompareArrows,
  Loader2,
  Plus,
  RefreshCw,
  Server,
  Trash2,
} from 'lucide-react';
import { api } from '../api/client';
import { useApp } from '../context/AppContext';
import type { Appliance, ApplianceRole, Camera, ReconcileResult } from '../types';
import { RoleBadge, StatusBadge } from '../components/Badges';
import { Modal } from '../components/Modal';
import { formatDateTime, timeAgo } from '../utils/format';

export const AppliancesPage: React.FC = () => {
  const { activeTenant, eventTick, refreshSummary, addToast } = useApp();

  const [appliances, setAppliances] = useState<Appliance[]>([]);
  const [cameras, setCameras] = useState<Camera[]>([]);
  const [loading, setLoading] = useState(true);

  const [reconcilingId, setReconcilingId] = useState<string | null>(null);
  const [lastReconcile, setLastReconcile] = useState<{
    applianceName: string;
    result: ReconcileResult;
  } | null>(null);

  // Add Appliance modal
  const [modalOpen, setModalOpen] = useState(false);
  const [name, setName] = useState('');
  const [role, setRole] = useState<ApplianceRole>('worker');
  const [maxCameras, setMaxCameras] = useState(40);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    if (!activeTenant) return;
    setLoading(true);
    try {
      const [appRes, camRes] = await Promise.all([
        api.listAppliances(activeTenant.id),
        api.listCameras(activeTenant.id),
      ]);
      setAppliances(appRes);
      setCameras(camRes);
    } catch (err) {
      addToast({
        severity: 'warning',
        title: 'Failed to load appliances',
        message: err instanceof Error ? err.message : 'Unable to fetch appliances.',
      });
    } finally {
      setLoading(false);
    }
  }, [activeTenant, addToast]);

  useEffect(() => {
    void loadData();
  }, [loadData, eventTick]);

  const cameraCountByAppliance = useMemo(() => {
    const counts = new Map<string, number>();
    for (const c of cameras) {
      if (c.appliance_id) {
        counts.set(c.appliance_id, (counts.get(c.appliance_id) || 0) + 1);
      }
    }
    return counts;
  }, [cameras]);

  const unassignedCameraCount = useMemo(
    () => cameras.filter((c) => !c.appliance_id && c.enabled).length,
    [cameras]
  );

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeTenant) return;
    if (!name.trim()) {
      setFormError('Appliance name is required.');
      return;
    }
    setSaving(true);
    setFormError(null);
    try {
      const created = await api.createAppliance(activeTenant.id, {
        name: name.trim(),
        role,
        max_cameras: Number(maxCameras) || 40,
      });
      addToast({
        severity: 'success',
        title: 'Appliance registered',
        message: `${created.name} (${created.role}) added to fleet.`,
      });
      setModalOpen(false);
      setName('');
      setRole('worker');
      setMaxCameras(40);
      await loadData();
      await refreshSummary();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : 'Failed to create appliance');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (app: Appliance) => {
    if (
      !window.confirm(
        `Remove appliance "${app.name}"? Assigned cameras will become unassigned until reconciled.`
      )
    ) {
      return;
    }
    try {
      await api.deleteAppliance(app.id);
      addToast({
        severity: 'info',
        title: 'Appliance removed',
        message: `${app.name} was removed from this tenant.`,
      });
      await loadData();
      await refreshSummary();
    } catch (err) {
      addToast({
        severity: 'critical',
        title: 'Delete failed',
        message: err instanceof Error ? err.message : 'Unable to delete appliance.',
      });
    }
  };

  const handleReconcile = async (app: Appliance) => {
    setReconcilingId(app.id);
    try {
      const result = await api.reconcileAppliance(app.id);
      setLastReconcile({ applianceName: app.name, result });
      addToast({
        severity: 'success',
        title: 'Reconciliation Complete',
        message: `${result.offline_appliances.length} offline node(s) detected, ${result.reassigned_cameras.length} camera(s) paired.`,
      });
      await loadData();
      await refreshSummary();
    } catch (err) {
      addToast({
        severity: 'critical',
        title: 'Reconciliation failed',
        message: err instanceof Error ? err.message : 'Unable to reconcile fleet.',
      });
    } finally {
      setReconcilingId(null);
    }
  };

  if (!activeTenant) {
    return (
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-12 text-center text-slate-400">
        Select a tenant to view appliances.
      </div>
    );
  }

  return (
    <div className="space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-white">
            Edge Appliances Fleet
          </h1>
          <p className="mt-0.5 text-sm text-slate-400">
            Monitor on-prem Go RTSP workers (up to 40 cameras each) and trigger manager failover reconciliation.
          </p>
        </div>

        <div className="flex items-center gap-2.5">
          {unassignedCameraCount > 0 && (
            <span className="rounded-full border border-violet-500/40 bg-violet-500/15 px-3 py-1 text-xs font-semibold text-violet-300">
              {unassignedCameraCount} unassigned camera
              {unassignedCameraCount === 1 ? '' : 's'} waiting
            </span>
          )}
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
            onClick={() => {
              setFormError(null);
              setModalOpen(true);
            }}
            className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500"
          >
            <Plus className="h-4 w-4" />
            Add Appliance
          </button>
        </div>
      </div>

      {/* Last Reconcile Result Banner */}
      {lastReconcile && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-500/40 bg-emerald-500/10 px-4 py-3 text-sm text-emerald-200">
          <div className="flex items-center gap-2.5">
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
            <span>
              <strong>{lastReconcile.applianceName}</strong> reconciled fleet:{' '}
              <span className="font-mono">
                {lastReconcile.result.offline_appliances.length}
              </span>{' '}
              timed-out appliance(s) marked offline,{' '}
              <span className="font-mono">
                {lastReconcile.result.reassigned_cameras.length}
              </span>{' '}
              camera(s) auto-paired.
            </span>
          </div>
          <button
            type="button"
            onClick={() => setLastReconcile(null)}
            className="text-xs font-medium text-emerald-300 underline hover:text-emerald-100"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* Fleet Grid */}
      {appliances.length === 0 ? (
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 px-6 py-16 text-center">
          <Server className="mx-auto mb-3 h-10 w-10 text-slate-600" />
          <h2 className="text-base font-semibold text-slate-200">
            No Appliances Registered
          </h2>
          <p className="mt-1 text-xs text-slate-500">
            Start a Go appliance pod or add one manually to begin managing RTSP streams.
          </p>
        </div>
      ) : (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {appliances.map((app) => {
            const count =
              typeof app.camera_count === 'number'
                ? app.camera_count
                : cameraCountByAppliance.get(app.id) || 0;
            const max = app.max_cameras || 40;
            const pct = Math.min(100, Math.round((count / Math.max(1, max)) * 100));
            const barColor =
              pct >= 90
                ? 'bg-red-500'
                : pct >= 75
                  ? 'bg-amber-500'
                  : 'bg-emerald-500';
            const isReconciling = reconcilingId === app.id;

            return (
              <div
                key={app.id}
                className="flex flex-col justify-between rounded-xl border border-slate-800 bg-slate-900/80 p-5 shadow-sm transition hover:border-slate-700"
              >
                <div className="space-y-4">
                  {/* Top Row */}
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="truncate text-base font-bold text-white">
                          {app.name}
                        </h3>
                        <RoleBadge role={app.role} />
                      </div>
                      <p className="mt-0.5 truncate font-mono text-[11px] text-slate-500">
                        {app.id}
                      </p>
                    </div>
                    <StatusBadge status={app.status} />
                  </div>

                  {/* Capacity Bar */}
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between text-xs">
                      <span className="text-slate-400">Camera Capacity</span>
                      <span className="font-mono font-semibold text-slate-200">
                        {count} / {max} ({pct}%)
                      </span>
                    </div>
                    <div className="h-2 overflow-hidden rounded-full bg-slate-800">
                      <div
                        className={`h-full rounded-full transition-all ${barColor}`}
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                  </div>

                  {/* Heartbeat */}
                  <div className="flex items-center justify-between rounded-lg border border-slate-800/80 bg-slate-950/70 px-3 py-2 text-xs">
                    <span className="inline-flex items-center gap-1.5 text-slate-400">
                      <Activity className="h-3.5 w-3.5 text-indigo-400" />
                      Last Heartbeat
                    </span>
                    <span
                      title={formatDateTime(app.last_heartbeat_at)}
                      className="font-mono text-slate-200"
                    >
                      {timeAgo(app.last_heartbeat_at)}
                    </span>
                  </div>
                </div>

                {/* Footer Actions */}
                <div className="mt-4 flex items-center justify-between gap-2 border-t border-slate-800 pt-3.5">
                  <button
                    type="button"
                    disabled={isReconciling}
                    onClick={() => void handleReconcile(app)}
                    className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-3 py-1.5 text-xs font-semibold text-indigo-200 transition hover:bg-indigo-500/25 disabled:opacity-50"
                  >
                    {isReconciling ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <GitCompareArrows className="h-3.5 w-3.5" />
                    )}
                    Run Reconcile Now
                  </button>

                  <button
                    type="button"
                    onClick={() => void handleDelete(app)}
                    title="Remove appliance"
                    className="rounded-lg border border-red-500/30 bg-red-500/10 p-1.5 text-red-400 transition hover:bg-red-500/20"
                  >
                    <Trash2 className="h-4 w-4" />
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Add Appliance Modal */}
      <Modal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        title="Register Appliance"
        subtitle="Pre-register a worker, manager, or hybrid edge appliance pod."
        maxWidthClass="max-w-md"
      >
        <form onSubmit={handleCreate} className="space-y-4">
          <div>
            <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
              Appliance Name *
            </label>
            <input
              type="text"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Edge Worker East-01"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
            />
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
                Role
              </label>
              <select
                value={role}
                onChange={(e) => setRole(e.target.value as ApplianceRole)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
              >
                <option value="worker">Worker (RTSP Streams)</option>
                <option value="manager">Manager (Failover / Auto-pair)</option>
                <option value="hybrid">Hybrid (Worker + Manager)</option>
              </select>
            </div>

            <div>
              <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
                Max Cameras
              </label>
              <input
                type="number"
                min={1}
                max={200}
                value={maxCameras}
                onChange={(e) => setMaxCameras(Number(e.target.value))}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-white outline-none focus:border-indigo-500"
              />
            </div>
          </div>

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
              className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              {saving ? 'Adding…' : 'Register Appliance'}
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
};
