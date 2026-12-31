import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  Bell,
  Camera as CameraIcon,
  CheckCircle2,
  Clock,
  RefreshCw,
  Server,
  ShieldAlert,
  Upload,
} from 'lucide-react';
import { api } from '../api/client';
import { useApp } from '../context/AppContext';
import type { Camera, DetectionEvent, NotificationItem } from '../types';
import {
  ConfidenceBar,
  DetectorBadge,
  SeverityBadge,
} from '../components/Badges';
import { TestClipModal } from '../components/TestClipModal';
import { resolveMediaUrl, timeAgo } from '../utils/format';

export const DashboardPage: React.FC = () => {
  const { activeTenant, summary, refreshSummary, setActivePage, eventTick, addToast } =
    useApp();

  const [pendingDetections, setPendingDetections] = useState<DetectionEvent[]>([]);
  const [notifications, setNotifications] = useState<NotificationItem[]>([]);
  const [cameras, setCameras] = useState<Camera[]>([]);
  const [loading, setLoading] = useState(true);
  const [testModalOpen, setTestModalOpen] = useState(false);

  const loadData = useCallback(async () => {
    if (!activeTenant) return;
    setLoading(true);
    try {
      const [detRes, notifRes, camRes] = await Promise.all([
        api.listDetections(activeTenant.id, { status: 'pending_review' }),
        api.listNotifications(activeTenant.id, false),
        api.listCameras(activeTenant.id),
      ]);
      setPendingDetections(detRes.slice(0, 6));
      setNotifications(notifRes.slice(0, 8));
      setCameras(camRes);
      void refreshSummary();
    } catch (err) {
      addToast({
        severity: 'warning',
        title: 'Dashboard refresh failed',
        message: err instanceof Error ? err.message : 'Unable to reach configuration backend.',
      });
    } finally {
      setLoading(false);
    }
  }, [activeTenant, refreshSummary, addToast]);

  useEffect(() => {
    void loadData();
  }, [loadData, eventTick]);

  const cameraMap = React.useMemo(() => {
    const map = new Map<string, Camera>();
    for (const c of cameras) map.set(c.id, c);
    return map;
  }, [cameras]);

  if (!activeTenant) {
    return (
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-12 text-center">
        <ShieldAlert className="mx-auto mb-3 h-10 w-10 text-slate-500" />
        <h2 className="text-lg font-semibold text-slate-200">No Tenant Selected</h2>
        <p className="mt-1 text-sm text-slate-400">
          Create or select a tenant to view live surveillance telemetry.
        </p>
      </div>
    );
  }

  const pendingCount = summary?.pending_reviews ?? pendingDetections.length;

  return (
    <div className="space-y-6">
      {/* Page Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-white">
            Operations Overview
          </h1>
          <p className="mt-0.5 text-sm text-slate-400">
            Real-time health and threat triage for{' '}
            <span className="font-semibold text-slate-200">{activeTenant.name}</span>
          </p>
        </div>
        <div className="flex items-center gap-2.5">
          <button
            type="button"
            onClick={() => setTestModalOpen(true)}
            className="inline-flex items-center gap-2 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-3.5 py-2 text-sm font-semibold text-indigo-200 transition hover:bg-indigo-500/25"
          >
            <Upload className="h-4 w-4" />
            Test Clip Inference
          </button>
          <button
            type="button"
            onClick={() => void loadData()}
            disabled={loading}
            className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900 px-3.5 py-2 text-sm font-medium text-slate-200 transition hover:bg-slate-800 disabled:opacity-50"
          >
            <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </button>
        </div>
      </div>

      {/* Prominent Human Review Alert Banner when pending > 0 */}
      {pendingCount > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-red-500/40 bg-gradient-to-r from-red-500/15 via-red-500/10 to-slate-900 p-4 shadow-lg shadow-red-950/30">
          <div className="flex items-center gap-3.5">
            <div className="flex h-11 w-11 items-center justify-center rounded-lg bg-red-500/20 text-red-400 ring-1 ring-red-500/40">
              <ShieldAlert className="h-6 w-6 animate-pulse" />
            </div>
            <div>
              <h2 className="text-base font-bold text-red-200">
                {pendingCount} Threat Detection{pendingCount === 1 ? '' : 's'} Awaiting Human Verification
              </h2>
              <p className="text-xs text-red-200/80">
                ADK inference workflows are paused for operator confirmation before triggering tenant webhooks.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => setActivePage('reviews')}
            className="inline-flex items-center gap-2 rounded-lg bg-red-600 px-4 py-2.5 text-sm font-semibold text-white shadow-md shadow-red-900/40 transition hover:bg-red-500"
          >
            Open Review Queue
            <ArrowRight className="h-4 w-4" />
          </button>
        </div>
      )}

      {/* KPI Cards */}
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-5">
        {/* Appliances */}
        <button
          type="button"
          onClick={() => setActivePage('appliances')}
          className="group rounded-xl border border-slate-800 bg-slate-900/80 p-4 text-left transition hover:border-slate-700 hover:bg-slate-900"
        >
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Appliances
            </span>
            <Server className="h-4 w-4 text-sky-400" />
          </div>
          <div className="mt-3 flex items-baseline gap-2">
            <span className="font-mono text-3xl font-bold text-white">
              {summary?.appliances_online ?? 0}
            </span>
            <span className="text-xs text-slate-400">
              / {summary?.appliances_total ?? 0} online
            </span>
          </div>
          <div className="mt-2 flex items-center gap-2 text-xs">
            {(summary?.appliances_offline ?? 0) > 0 ? (
              <span className="font-medium text-red-400">
                {summary!.appliances_offline} offline
              </span>
            ) : (
              <span className="text-emerald-400">All nodes healthy</span>
            )}
          </div>
        </button>

        {/* Cameras */}
        <button
          type="button"
          onClick={() => setActivePage('cameras')}
          className="group rounded-xl border border-slate-800 bg-slate-900/80 p-4 text-left transition hover:border-slate-700 hover:bg-slate-900"
        >
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Cameras
            </span>
            <CameraIcon className="h-4 w-4 text-emerald-400" />
          </div>
          <div className="mt-3 flex items-baseline gap-2">
            <span className="font-mono text-3xl font-bold text-white">
              {summary?.cameras_online ?? 0}
            </span>
            <span className="text-xs text-slate-400">
              / {summary?.cameras_total ?? 0} online
            </span>
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
            <span
              className={
                (summary?.cameras_failing ?? 0) > 0
                  ? 'font-semibold text-red-400'
                  : 'text-slate-500'
              }
            >
              {summary?.cameras_failing ?? 0} failing
            </span>
            <span
              className={
                (summary?.cameras_paused ?? 0) > 0
                  ? 'font-medium text-indigo-400'
                  : 'text-slate-500'
              }
            >
              {summary?.cameras_paused ?? 0} paused
            </span>
          </div>
        </button>

        {/* Pending Human Reviews */}
        <button
          type="button"
          onClick={() => setActivePage('reviews')}
          className={`group rounded-xl border p-4 text-left transition ${
            pendingCount > 0
              ? 'border-red-500/40 bg-red-500/10 hover:bg-red-500/15'
              : 'border-slate-800 bg-slate-900/80 hover:border-slate-700 hover:bg-slate-900'
          }`}
        >
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Pending Reviews
            </span>
            <ShieldAlert
              className={`h-4 w-4 ${pendingCount > 0 ? 'text-red-400' : 'text-slate-500'}`}
            />
          </div>
          <div className="mt-3 flex items-baseline gap-2">
            <span
              className={`font-mono text-3xl font-bold ${pendingCount > 0 ? 'text-red-300' : 'text-white'}`}
            >
              {pendingCount}
            </span>
            <span className="text-xs text-slate-400">HITL paused</span>
          </div>
          <div className="mt-2 flex items-center gap-1 text-xs font-medium text-indigo-300 group-hover:text-indigo-200">
            Jump to queue <ArrowRight className="h-3 w-3" />
          </div>
        </button>

        {/* Confirmed Alerts */}
        <button
          type="button"
          onClick={() => setActivePage('reviews')}
          className="group rounded-xl border border-slate-800 bg-slate-900/80 p-4 text-left transition hover:border-slate-700 hover:bg-slate-900"
        >
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Confirmed Alerts
            </span>
            <CheckCircle2 className="h-4 w-4 text-amber-400" />
          </div>
          <div className="mt-3 flex items-baseline gap-2">
            <span className="font-mono text-3xl font-bold text-white">
              {summary?.confirmed_alerts ?? 0}
            </span>
            <span className="text-xs text-slate-400">verified</span>
          </div>
          <div className="mt-2 text-xs text-slate-400">
            {summary?.dismissed_alerts ?? 0} false positives dismissed
          </div>
        </button>

        {/* Unread Notifications */}
        <button
          type="button"
          onClick={() => setActivePage('notifications')}
          className="group rounded-xl border border-slate-800 bg-slate-900/80 p-4 text-left transition hover:border-slate-700 hover:bg-slate-900"
        >
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Unread Alerts
            </span>
            <Bell className="h-4 w-4 text-amber-400" />
          </div>
          <div className="mt-3 flex items-baseline gap-2">
            <span className="font-mono text-3xl font-bold text-white">
              {summary?.unread_notifications ?? 0}
            </span>
            <span className="text-xs text-slate-400">unread</span>
          </div>
          <div className="mt-2 text-xs text-slate-400">
            Camera, appliance &amp; detection feed
          </div>
        </button>
      </div>

      {/* Side-by-Side Panels: Recent Pending Detections & Recent System Notifications */}
      <div className="grid gap-6 lg:grid-cols-2">
        {/* Pending Detections Panel */}
        <section className="flex flex-col rounded-xl border border-slate-800 bg-slate-900/70">
          <div className="flex items-center justify-between border-b border-slate-800 px-5 py-3.5">
            <div className="flex items-center gap-2">
              <ShieldAlert className="h-4 w-4 text-red-400" />
              <h2 className="text-sm font-semibold text-white">
                Recent Pending Detections
              </h2>
            </div>
            <button
              type="button"
              onClick={() => setActivePage('reviews')}
              className="inline-flex items-center gap-1 text-xs font-semibold text-indigo-400 hover:text-indigo-300"
            >
              Review all <ArrowRight className="h-3.5 w-3.5" />
            </button>
          </div>

          <div className="divide-y divide-slate-800/80">
            {pendingDetections.length === 0 ? (
              <div className="px-5 py-10 text-center">
                <CheckCircle2 className="mx-auto mb-2 h-8 w-8 text-emerald-500/70" />
                <p className="text-sm font-medium text-slate-300">
                  Review queue is clear
                </p>
                <p className="mt-1 text-xs text-slate-500">
                  New threats detected by Gemini will appear here immediately via SSE.
                </p>
              </div>
            ) : (
              pendingDetections.map((det) => {
                const cam = cameraMap.get(det.camera_id);
                const frameSrc = resolveMediaUrl(det.frame_url);
                return (
                  <div
                    key={det.id}
                    onClick={() => setActivePage('reviews')}
                    className="flex cursor-pointer items-center gap-4 px-5 py-3.5 transition hover:bg-slate-800/50"
                  >
                    {frameSrc ? (
                      <img
                        src={frameSrc}
                        alt={det.detector_key}
                        className="h-14 w-24 shrink-0 rounded-lg border border-slate-700 bg-black object-cover"
                      />
                    ) : (
                      <div className="flex h-14 w-24 shrink-0 items-center justify-center rounded-lg border border-slate-800 bg-slate-950 text-slate-600">
                        <CameraIcon className="h-5 w-5" />
                      </div>
                    )}
                    <div className="min-w-0 flex-1 space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <DetectorBadge detectorKey={det.detector_key} />
                        <span className="truncate text-sm font-semibold text-slate-100">
                          {det.camera_name || cam?.name || det.camera_id}
                        </span>
                        <span className="ml-auto flex items-center gap-1 text-xs text-slate-500">
                          <Clock className="h-3 w-3" />
                          {timeAgo(det.created_at)}
                        </span>
                      </div>
                      <ConfidenceBar confidence={det.confidence} />
                      {det.summary && (
                        <p className="truncate text-xs text-slate-400">{det.summary}</p>
                      )}
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </section>

        {/* System Notifications Panel */}
        <section className="flex flex-col rounded-xl border border-slate-800 bg-slate-900/70">
          <div className="flex items-center justify-between border-b border-slate-800 px-5 py-3.5">
            <div className="flex items-center gap-2">
              <AlertTriangle className="h-4 w-4 text-amber-400" />
              <h2 className="text-sm font-semibold text-white">
                Recent System Notifications
              </h2>
            </div>
            <button
              type="button"
              onClick={() => setActivePage('notifications')}
              className="inline-flex items-center gap-1 text-xs font-semibold text-indigo-400 hover:text-indigo-300"
            >
              View feed <ArrowRight className="h-3.5 w-3.5" />
            </button>
          </div>

          <div className="divide-y divide-slate-800/80">
            {notifications.length === 0 ? (
              <div className="px-5 py-10 text-center">
                <Bell className="mx-auto mb-2 h-8 w-8 text-slate-600" />
                <p className="text-sm font-medium text-slate-300">
                  No system notifications yet
                </p>
                <p className="mt-1 text-xs text-slate-500">
                  Camera failures, offline appliances, and auto-discovered streams will show here.
                </p>
              </div>
            ) : (
              notifications.map((n) => (
                <div
                  key={n.id}
                  onClick={() => setActivePage('notifications')}
                  className={`flex cursor-pointer items-start gap-3 px-5 py-3.5 transition hover:bg-slate-800/50 ${
                    !n.read ? 'bg-slate-800/25' : ''
                  }`}
                >
                  <div className="mt-0.5 shrink-0">
                    <SeverityBadge severity={n.severity} />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center justify-between gap-2">
                      <p className="truncate text-sm font-semibold text-slate-100">
                        {n.title}
                      </p>
                      <span className="shrink-0 text-xs text-slate-500">
                        {timeAgo(n.created_at)}
                      </span>
                    </div>
                    <p className="mt-0.5 line-clamp-2 text-xs text-slate-400">
                      {n.message}
                    </p>
                  </div>
                  {!n.read && (
                    <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-indigo-400" />
                  )}
                </div>
              ))
            )}
          </div>
        </section>
      </div>

      <TestClipModal
        open={testModalOpen}
        onClose={() => setTestModalOpen(false)}
        tenantId={activeTenant.id}
        cameras={cameras}
        onCompleted={() => {
          void loadData();
        }}
      />
    </div>
  );
};
