import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Camera as CameraIcon,
  ChevronDown,
  ChevronRight,
  Clock,
  Eye,
  Film,
  History,
  Loader2,
  MapPin,
  RefreshCw,
  Send,
  ShieldAlert,
  ShieldCheck,
  Upload,
  UserCheck,
  XCircle,
} from 'lucide-react';
import { api } from '../api/client';
import { useApp } from '../context/AppContext';
import type {
  Camera,
  DetectionEvent,
  DetectionStatus,
  DetectorDefinition,
  Webhook,
  WebhookDelivery,
} from '../types';
import {
  ConfidenceBar,
  DetectionStatusPill,
  DetectorBadge,
  StatusBadge,
} from '../components/Badges';
import { TestClipModal } from '../components/TestClipModal';
import {
  formatDateTime,
  formatDetectorLabel,
  parseBoundingBox,
  resolveMediaUrl,
  timeAgo,
} from '../utils/format';

type TabKey = 'pending' | 'history';

const REVIEWER_STORAGE_KEY = 'sentinel_reviewer_name';

export const ReviewsPage: React.FC = () => {
  const { activeTenant, eventTick, refreshSummary, addToast } = useApp();

  const [activeTab, setActiveTab] = useState<TabKey>('pending');
  const [detections, setDetections] = useState<DetectionEvent[]>([]);
  const [cameras, setCameras] = useState<Camera[]>([]);
  const [detectors, setDetectors] = useState<DetectorDefinition[]>([]);
  const [webhooks, setWebhooks] = useState<Webhook[]>([]);
  const [loading, setLoading] = useState(true);

  // Selected pending detection in split-pane
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [showOverlay, setShowOverlay] = useState(true);
  const [reviewer, setReviewer] = useState<string>(() => {
    try {
      return localStorage.getItem(REVIEWER_STORAGE_KEY) || 'soc-analyst@acme.com';
    } catch {
      return 'soc-analyst@acme.com';
    }
  });
  const [notes, setNotes] = useState('');
  const [reviewingDecision, setReviewingDecision] = useState<'confirmed' | 'dismissed' | null>(
    null
  );

  // Audit history filters + expandable webhook deliveries
  const [filterStatus, setFilterStatus] = useState<DetectionStatus | ''>('');
  const [filterCamera, setFilterCamera] = useState<string>('');
  const [filterDetector, setFilterDetector] = useState<string>('');
  const [expandedDetectionId, setExpandedDetectionId] = useState<string | null>(null);
  const [deliveriesByDetection, setDeliveriesByDetection] = useState<
    Record<string, WebhookDelivery[]>
  >({});
  const [loadingDeliveriesId, setLoadingDeliveriesId] = useState<string | null>(null);

  const [testModalOpen, setTestModalOpen] = useState(false);

  const loadAll = useCallback(async () => {
    if (!activeTenant) return;
    setLoading(true);
    try {
      const [detRes, camRes, defRes, whRes] = await Promise.all([
        api.listDetections(activeTenant.id),
        api.listCameras(activeTenant.id),
        api.listDetectors(activeTenant.id),
        api.listWebhooks(activeTenant.id),
      ]);
      setDetections(detRes);
      setCameras(camRes);
      setDetectors(defRes);
      setWebhooks(whRes);
    } catch (err) {
      addToast({
        severity: 'warning',
        title: 'Failed to load review queue',
        message: err instanceof Error ? err.message : 'Unable to fetch detections.',
      });
    } finally {
      setLoading(false);
    }
  }, [activeTenant, addToast]);

  useEffect(() => {
    void loadAll();
  }, [loadAll, eventTick]);

  const cameraMap = useMemo(() => {
    const map = new Map<string, Camera>();
    for (const c of cameras) map.set(c.id, c);
    return map;
  }, [cameras]);

  const webhookMap = useMemo(() => {
    const map = new Map<string, Webhook>();
    for (const w of webhooks) map.set(w.id, w);
    return map;
  }, [webhooks]);

  const pendingList = useMemo(
    () => detections.filter((d) => d.status === 'pending_review'),
    [detections]
  );

  const selectedPending = useMemo(() => {
    if (pendingList.length === 0) return null;
    return pendingList.find((d) => d.id === selectedId) || pendingList[0];
  }, [pendingList, selectedId]);

  useEffect(() => {
    if (selectedPending && selectedPending.id !== selectedId) {
      setSelectedId(selectedPending.id);
      setNotes('');
    }
  }, [selectedPending, selectedId]);

  const filteredHistory = useMemo(() => {
    return detections.filter((d) => {
      if (filterStatus && d.status !== filterStatus) return false;
      if (filterCamera && d.camera_id !== filterCamera) return false;
      if (filterDetector && d.detector_key !== filterDetector) return false;
      return true;
    });
  }, [detections, filterStatus, filterCamera, filterDetector]);

  const handleReview = async (decision: 'confirmed' | 'dismissed') => {
    if (!selectedPending) return;
    const trimmedReviewer = reviewer.trim() || 'soc-operator';
    try {
      localStorage.setItem(REVIEWER_STORAGE_KEY, trimmedReviewer);
    } catch {
      // ignore
    }

    setReviewingDecision(decision);
    try {
      const updated = await api.reviewDetection(selectedPending.id, {
        decision,
        reviewer: trimmedReviewer,
        notes: notes.trim() || undefined,
      });

      if (updated.deliveries) {
        setDeliveriesByDetection((prev) => ({
          ...prev,
          [selectedPending.id]: updated.deliveries!,
        }));
      }

      addToast({
        severity: decision === 'confirmed' ? 'success' : 'info',
        title:
          decision === 'confirmed'
            ? 'Alert Confirmed & Webhooks Triggered'
            : 'Detection Dismissed',
        message:
          decision === 'confirmed'
            ? `Resumed ADK workflow for ${formatDetectorLabel(selectedPending.detector_key)} detection.`
            : 'Marked as false positive; no webhooks were dispatched.',
      });

      setNotes('');
      await loadAll();
      await refreshSummary();
    } catch (err) {
      addToast({
        severity: 'critical',
        title: 'Review submission failed',
        message: err instanceof Error ? err.message : 'Unable to submit review decision.',
      });
    } finally {
      setReviewingDecision(null);
    }
  };

  const toggleDeliveriesDrawer = async (detectionId: string) => {
    if (expandedDetectionId === detectionId) {
      setExpandedDetectionId(null);
      return;
    }
    setExpandedDetectionId(detectionId);
    setLoadingDeliveriesId(detectionId);
    try {
      const detail = await api.getDetection(detectionId);
      const deliveries =
        detail.deliveries ?? (await api.getDetectionDeliveries(detectionId));
      setDeliveriesByDetection((prev) => ({ ...prev, [detectionId]: deliveries }));
    } catch (err) {
      addToast({
        severity: 'warning',
        title: 'Failed to load webhook deliveries',
        message: err instanceof Error ? err.message : 'Error loading delivery audit logs.',
      });
    } finally {
      setLoadingDeliveriesId(null);
    }
  };

  if (!activeTenant) {
    return (
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-12 text-center text-slate-400">
        Select a tenant to inspect detections.
      </div>
    );
  }

  const bbox = selectedPending ? parseBoundingBox(selectedPending) : null;
  const selectedCam = selectedPending ? cameraMap.get(selectedPending.camera_id) : null;
  const frameSrc = selectedPending ? resolveMediaUrl(selectedPending.frame_url) : null;
  const clipSrc = selectedPending ? resolveMediaUrl(selectedPending.clip_url) : null;

  return (
    <div className="space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-white">
            Human Review Queue &amp; Audit Trail
          </h1>
          <p className="mt-0.5 text-sm text-slate-400">
            Verify Gemini multimodal detections before ADK resumes webhook dispatch.
          </p>
        </div>

        <div className="flex items-center gap-2.5">
          <button
            type="button"
            onClick={() => setTestModalOpen(true)}
            className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-3.5 py-2 text-sm font-semibold text-white shadow-sm transition hover:bg-indigo-500"
          >
            <Upload className="h-4 w-4" />
            Test Clip Inference
          </button>
          <button
            type="button"
            onClick={() => void loadAll()}
            disabled={loading}
            className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
          >
            <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </button>
        </div>
      </div>

      {/* Tabs */}
      <div className="flex items-center gap-2 border-b border-slate-800">
        <button
          type="button"
          onClick={() => setActiveTab('pending')}
          className={`inline-flex items-center gap-2 border-b-2 px-4 py-2.5 text-sm font-semibold transition ${
            activeTab === 'pending'
              ? 'border-indigo-500 text-white'
              : 'border-transparent text-slate-400 hover:text-slate-200'
          }`}
        >
          <ShieldAlert className="h-4 w-4 text-red-400" />
          Pending Reviews
          <span
            className={`rounded-full px-2 py-0.5 font-mono text-xs ${
              pendingList.length > 0
                ? 'bg-red-500/20 text-red-300 ring-1 ring-red-500/40'
                : 'bg-slate-800 text-slate-400'
            }`}
          >
            {pendingList.length}
          </span>
        </button>

        <button
          type="button"
          onClick={() => setActiveTab('history')}
          className={`inline-flex items-center gap-2 border-b-2 px-4 py-2.5 text-sm font-semibold transition ${
            activeTab === 'history'
              ? 'border-indigo-500 text-white'
              : 'border-transparent text-slate-400 hover:text-slate-200'
          }`}
        >
          <History className="h-4 w-4 text-slate-400" />
          Audit History
          <span className="rounded-full bg-slate-800 px-2 py-0.5 font-mono text-xs text-slate-300">
            {detections.length}
          </span>
        </button>
      </div>

      {/* TAB 1: Pending Reviews Split-Pane */}
      {activeTab === 'pending' && (
        <>
          {pendingList.length === 0 ? (
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 px-6 py-16 text-center">
              <ShieldCheck className="mx-auto mb-3 h-12 w-12 text-emerald-500/80" />
              <h2 className="text-lg font-semibold text-white">
                All Detections Verified
              </h2>
              <p className="mx-auto mt-1 max-w-md text-sm text-slate-400">
                No threats are currently awaiting operator verification. Upload a test clip or wait for live appliance detections.
              </p>
              <button
                type="button"
                onClick={() => setTestModalOpen(true)}
                className="mt-5 inline-flex items-center gap-2 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-4 py-2 text-sm font-semibold text-indigo-200 hover:bg-indigo-500/25"
              >
                <Upload className="h-4 w-4" />
                Upload Test Clip (.mp4)
              </button>
            </div>
          ) : (
            <div className="grid gap-5 lg:grid-cols-12">
              {/* Left Queue List */}
              <div className="space-y-2.5 lg:col-span-4">
                <div className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                  Awaiting Decision ({pendingList.length})
                </div>
                <div className="max-h-[72vh] space-y-2 overflow-y-auto pr-1">
                  {pendingList.map((det) => {
                    const cam = cameraMap.get(det.camera_id);
                    const isSelected = selectedPending?.id === det.id;
                    const thumb = resolveMediaUrl(det.frame_url);
                    return (
                      <button
                        key={det.id}
                        type="button"
                        onClick={() => {
                          setSelectedId(det.id);
                          setNotes('');
                        }}
                        className={`flex w-full items-start gap-3 rounded-xl border p-3 text-left transition ${
                          isSelected
                            ? 'border-indigo-500 bg-indigo-500/10 shadow-md shadow-indigo-950/30'
                            : 'border-slate-800 bg-slate-900/70 hover:border-slate-700 hover:bg-slate-900'
                        }`}
                      >
                        {thumb ? (
                          <img
                            src={thumb}
                            alt={det.detector_key}
                            className="h-14 w-20 shrink-0 rounded-md border border-slate-700 bg-black object-cover"
                          />
                        ) : (
                          <div className="flex h-14 w-20 shrink-0 items-center justify-center rounded-md border border-slate-800 bg-slate-950 text-slate-600">
                            <CameraIcon className="h-5 w-5" />
                          </div>
                        )}
                        <div className="min-w-0 flex-1 space-y-1">
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-1">
                              <DetectorBadge detectorKey={det.detector_key} />
                              {(det.matched_detections_json?.length || 0) > 1 && (
                                <span className="rounded bg-amber-500/20 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-amber-300">
                                  +{det.matched_detections_json!.length - 1}
                                </span>
                              )}
                            </div>
                            <span className="font-mono text-[11px] font-bold text-red-300">
                              {Math.round(det.confidence * 100)}%
                            </span>
                          </div>
                          <div className="truncate text-sm font-semibold text-white">
                            {det.camera_name || cam?.name || det.camera_id}
                          </div>
                          <div className="flex items-center gap-2 text-[11px] text-slate-400">
                            <Clock className="h-3 w-3" />
                            <span>{timeAgo(det.created_at)}</span>
                            {typeof det.timestamp_sec === 'number' && (
                              <span className="font-mono text-slate-500">
                                @{det.timestamp_sec.toFixed(1)}s
                              </span>
                            )}
                          </div>
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* Right Evidence Inspector & Decision Controls */}
              {selectedPending && (
                <div className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/80 p-5 lg:col-span-8">
                  {/* Detection Metadata Banner */}
                  <div className="flex flex-wrap items-start justify-between gap-4 border-b border-slate-800 pb-4">
                    <div className="space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2.5">
                        <DetectorBadge
                          detectorKey={selectedPending.detector_key}
                          size="md"
                        />
                        {(selectedPending.matched_detections_json || [])
                          .filter((m) => m.detector_key !== selectedPending.detector_key)
                          .map((m) => (
                            <span
                              key={m.detector_key}
                              className="inline-flex items-center gap-1 rounded-md border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-xs font-semibold text-amber-200"
                            >
                              + {formatDetectorLabel(m.detector_key)}{' '}
                              <span className="font-mono text-[11px] text-amber-300">
                                {Math.round(m.confidence * 100)}%
                              </span>
                            </span>
                          ))}
                        <DetectionStatusPill status={selectedPending.status} />
                        <span className="font-mono text-xs text-slate-500">
                          {selectedPending.id}
                        </span>
                      </div>
                      <h2 className="text-lg font-bold text-white">
                        {selectedPending.camera_name ||
                          selectedCam?.name ||
                          selectedPending.camera_id}
                      </h2>
                      <div className="flex flex-wrap items-center gap-4 text-xs text-slate-400">
                        <span className="inline-flex items-center gap-1">
                          <MapPin className="h-3.5 w-3.5 text-slate-500" />
                          {selectedPending.camera_location ||
                            selectedCam?.location ||
                            'Unspecified location'}
                        </span>
                        <span className="inline-flex items-center gap-1">
                          <Clock className="h-3.5 w-3.5 text-slate-500" />
                          Captured {formatDateTime(selectedPending.created_at)}
                        </span>
                        {typeof selectedPending.timestamp_sec === 'number' && (
                          <span className="font-mono text-amber-300">
                            Hit @ {selectedPending.timestamp_sec.toFixed(2)}s in 5s clip
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="w-48">
                      <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                        Confidence Score
                      </div>
                      <ConfidenceBar confidence={selectedPending.confidence} />
                    </div>
                  </div>

                  {/* Evidence Media: Frame w/ SVG Bounding Box + 5s MP4 Video Player */}
                  <div className="grid gap-4 xl:grid-cols-2">
                    {/* Captured JPEG Frame + SVG Bounding Box */}
                    <div className="space-y-2">
                      <div className="flex items-center justify-between">
                        <span className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
                          <Eye className="h-3.5 w-3.5 text-indigo-400" />
                          Captured Evidence Frame
                        </span>
                        {bbox && (
                          <button
                            type="button"
                            onClick={() => setShowOverlay((s) => !s)}
                            className="rounded border border-slate-700 bg-slate-800 px-2 py-0.5 text-[11px] font-medium text-slate-300 hover:bg-slate-700"
                          >
                            {showOverlay ? 'Hide BBox' : 'Show BBox'}
                          </button>
                        )}
                      </div>

                      <div className="relative overflow-hidden rounded-lg border border-slate-700 bg-black">
                        {frameSrc ? (
                          <div className="relative w-full">
                            <img
                              src={frameSrc}
                              alt="Evidence frame"
                              className="block max-h-72 w-full object-contain"
                            />
                            {bbox && showOverlay && (
                              <svg
                                viewBox="0 0 1000 1000"
                                preserveAspectRatio="none"
                                className="pointer-events-none absolute inset-0 h-full w-full"
                              >
                                <rect
                                  x={bbox[1]}
                                  y={bbox[0]}
                                  width={bbox[3] - bbox[1]}
                                  height={bbox[2] - bbox[0]}
                                  fill="rgba(239, 68, 68, 0.14)"
                                  stroke="#ef4444"
                                  strokeWidth="6"
                                  vectorEffect="non-scaling-stroke"
                                />
                                <rect
                                  x={bbox[1]}
                                  y={Math.max(0, bbox[0] - 46)}
                                  width={Math.min(1000 - bbox[1], 290)}
                                  height="44"
                                  fill="rgba(220, 38, 38, 0.9)"
                                />
                                <text
                                  x={bbox[1] + 10}
                                  y={Math.max(30, bbox[0] - 14)}
                                  fill="#ffffff"
                                  fontSize="28"
                                  fontWeight="700"
                                  fontFamily="ui-monospace, SFMono-Regular, monospace"
                                >
                                  {`${selectedPending.detector_key.toUpperCase()} ${Math.round(selectedPending.confidence * 100)}%`}
                                </text>
                              </svg>
                            )}
                          </div>
                        ) : (
                          <div className="flex h-56 flex-col items-center justify-center text-xs text-slate-500">
                            <CameraIcon className="mb-2 h-8 w-8 opacity-50" />
                            No evidence frame available
                          </div>
                        )}
                      </div>
                      {bbox && (
                        <div className="font-mono text-[11px] text-slate-500">
                          Normalized BBox [ymin, xmin, ymax, xmax]: [{bbox.join(', ')}]
                        </div>
                      )}
                    </div>

                    {/* Embedded 5-Second MP4 Player */}
                    <div className="space-y-2">
                      <span className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
                        <Film className="h-3.5 w-3.5 text-cyan-400" />
                        5-Second Surveillance Clip
                      </span>
                      <div className="overflow-hidden rounded-lg border border-slate-700 bg-black">
                        {clipSrc ? (
                          <video
                            key={clipSrc}
                            src={clipSrc}
                            controls
                            preload="metadata"
                            className="max-h-72 w-full bg-black"
                          />
                        ) : (
                          <div className="flex h-56 flex-col items-center justify-center text-xs text-slate-500">
                            <Film className="mb-2 h-8 w-8 opacity-50" />
                            No MP4 clip available
                          </div>
                        )}
                      </div>
                      {selectedPending.adk_session_id && (
                        <div className="truncate font-mono text-[11px] text-slate-500">
                          ADK Session: {selectedPending.adk_session_id}
                        </div>
                      )}
                    </div>
                  </div>

                  {/* AI Scene Description & Detector Summary */}
                  <div className="space-y-2.5">
                    {selectedPending.matched_detections_json &&
                      selectedPending.matched_detections_json.length > 1 && (
                        <div className="rounded-lg border border-amber-500/30 bg-amber-950/20 p-3.5">
                          <div className="text-[11px] font-semibold uppercase tracking-wider text-amber-300">
                            All Matched Detectors ({selectedPending.matched_detections_json.length})
                          </div>
                          <div className="mt-2 space-y-1.5">
                            {selectedPending.matched_detections_json.map((m) => (
                              <div
                                key={m.detector_key}
                                className="flex flex-wrap items-baseline justify-between gap-2 rounded border border-slate-800/80 bg-slate-950/60 px-2.5 py-1.5 text-xs"
                              >
                                <div className="flex items-center gap-2">
                                  <DetectorBadge detectorKey={m.detector_key} />
                                  <span className="font-mono font-semibold text-amber-300">
                                    {Math.round(m.confidence * 100)}%
                                  </span>
                                  {typeof m.timestamp_sec === 'number' && (
                                    <span className="font-mono text-[11px] text-slate-500">
                                      @{m.timestamp_sec.toFixed(1)}s
                                    </span>
                                  )}
                                </div>
                                {m.summary && (
                                  <span className="text-slate-300">{m.summary}</span>
                                )}
                              </div>
                            ))}
                          </div>
                        </div>
                      )}

                    {selectedPending.description && (
                      <div className="rounded-lg border border-indigo-500/30 bg-indigo-950/25 p-3.5">
                        <div className="text-[11px] font-semibold uppercase tracking-wider text-indigo-300">
                          Scene Description
                        </div>
                        <p className="mt-1 whitespace-pre-line text-sm leading-relaxed text-slate-100">
                          {selectedPending.description}
                        </p>
                      </div>
                    )}

                    {(!selectedPending.description ||
                      (selectedPending.summary &&
                        selectedPending.summary.trim() !== selectedPending.description.trim())) && (
                      <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3.5">
                        <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                          {selectedPending.description
                            ? 'Initial Detector Summary'
                            : 'AI Reasoning Summary'}
                        </div>
                        <p className="mt-1 text-sm leading-relaxed text-slate-200">
                          {selectedPending.summary ||
                            'No detailed reasoning text provided by detector.'}
                        </p>
                      </div>
                    )}
                  </div>

                  {/* Reviewer Controls */}
                  <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-950/60 p-4">
                    <div className="grid gap-3 sm:grid-cols-2">
                      <div>
                        <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
                          Reviewer Identity
                        </label>
                        <div className="relative">
                          <UserCheck className="pointer-events-none absolute top-2.5 left-3 h-4 w-4 text-slate-500" />
                          <input
                            type="text"
                            value={reviewer}
                            onChange={(e) => setReviewer(e.target.value)}
                            placeholder="operator@acme.com"
                            className="w-full rounded-lg border border-slate-700 bg-slate-900 py-2 pr-3 pl-9 text-sm text-slate-100 outline-none focus:border-indigo-500"
                          />
                        </div>
                      </div>
                      <div>
                        <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
                          Audit Notes (Optional)
                        </label>
                        <input
                          type="text"
                          value={notes}
                          onChange={(e) => setNotes(e.target.value)}
                          placeholder="e.g. Verified security incident, dispatched guard"
                          className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-100 outline-none focus:border-indigo-500"
                        />
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-end gap-3 pt-1">
                      <button
                        type="button"
                        disabled={reviewingDecision !== null}
                        onClick={() => void handleReview('dismissed')}
                        className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-800 px-4 py-2.5 text-sm font-semibold text-slate-200 transition hover:bg-slate-700 disabled:opacity-50"
                      >
                        {reviewingDecision === 'dismissed' ? (
                          <Loader2 className="h-4 w-4 animate-spin" />
                        ) : (
                          <XCircle className="h-4 w-4 text-slate-400" />
                        )}
                        Dismiss False Positive
                      </button>

                      <button
                        type="button"
                        disabled={reviewingDecision !== null}
                        onClick={() => void handleReview('confirmed')}
                        className="inline-flex items-center gap-2 rounded-lg bg-red-600 px-5 py-2.5 text-sm font-semibold text-white shadow-lg shadow-red-900/30 transition hover:bg-red-500 disabled:opacity-50"
                      >
                        {reviewingDecision === 'confirmed' ? (
                          <Loader2 className="h-4 w-4 animate-spin" />
                        ) : (
                          <Send className="h-4 w-4" />
                        )}
                        Confirm Alert &amp; Trigger Webhooks
                      </button>
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}
        </>
      )}

      {/* TAB 2: Audit History + Expandable Webhook Deliveries Drawer */}
      {activeTab === 'history' && (
        <div className="space-y-4">
          {/* Filters */}
          <div className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
            <select
              value={filterStatus}
              onChange={(e) => setFilterStatus(e.target.value as DetectionStatus | '')}
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-sm text-slate-200 outline-none focus:border-indigo-500"
            >
              <option value="">All Statuses</option>
              <option value="pending_review">Pending Review</option>
              <option value="confirmed">Confirmed</option>
              <option value="dismissed">Dismissed</option>
            </select>

            <select
              value={filterCamera}
              onChange={(e) => setFilterCamera(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-sm text-slate-200 outline-none focus:border-indigo-500"
            >
              <option value="">All Cameras</option>
              {cameras.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </select>

            <select
              value={filterDetector}
              onChange={(e) => setFilterDetector(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-sm text-slate-200 outline-none focus:border-indigo-500"
            >
              <option value="">All Detectors</option>
              {detectors.map((d) => (
                <option key={d.id} value={d.key}>
                  {d.display_name} ({d.key})
                </option>
              ))}
            </select>

            {(filterStatus || filterCamera || filterDetector) && (
              <button
                type="button"
                onClick={() => {
                  setFilterStatus('');
                  setFilterCamera('');
                  setFilterDetector('');
                }}
                className="text-xs font-medium text-indigo-400 hover:text-indigo-300"
              >
                Clear filters
              </button>
            )}

            <span className="ml-auto text-xs text-slate-400">
              Showing {filteredHistory.length} of {detections.length} events
            </span>
          </div>

          {/* Audit Table */}
          <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/70">
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="border-b border-slate-800 bg-slate-950/70 text-xs uppercase tracking-wider text-slate-400">
                  <tr>
                    <th className="w-10 px-4 py-3" />
                    <th className="px-4 py-3">Detected</th>
                    <th className="px-4 py-3">Camera</th>
                    <th className="px-4 py-3">Detector</th>
                    <th className="px-4 py-3">Confidence</th>
                    <th className="px-4 py-3">Status</th>
                    <th className="px-4 py-3">Reviewer &amp; Notes</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/80">
                  {filteredHistory.length === 0 ? (
                    <tr>
                      <td colSpan={7} className="px-6 py-12 text-center text-slate-500">
                        No detection events match your current filters.
                      </td>
                    </tr>
                  ) : (
                    filteredHistory.map((det) => {
                      const cam = cameraMap.get(det.camera_id);
                      const isExpanded = expandedDetectionId === det.id;
                      const deliveries = deliveriesByDetection[det.id] || det.deliveries;
                      const isLoadingDel = loadingDeliveriesId === det.id;

                      return (
                        <React.Fragment key={det.id}>
                          <tr
                            onClick={() => void toggleDeliveriesDrawer(det.id)}
                            className="cursor-pointer transition hover:bg-slate-800/40"
                          >
                            <td className="px-4 py-3 text-slate-400">
                              {isExpanded ? (
                                <ChevronDown className="h-4 w-4 text-indigo-400" />
                              ) : (
                                <ChevronRight className="h-4 w-4" />
                              )}
                            </td>
                            <td className="whitespace-nowrap px-4 py-3">
                              <div className="font-medium text-slate-200">
                                {formatDateTime(det.created_at)}
                              </div>
                              <div className="font-mono text-[11px] text-slate-500">
                                {det.id}
                              </div>
                            </td>
                            <td className="px-4 py-3">
                              <div className="font-medium text-slate-100">
                                {det.camera_name || cam?.name || det.camera_id}
                              </div>
                              {cam?.location && (
                                <div className="text-xs text-slate-500">{cam.location}</div>
                              )}
                            </td>
                            <td className="px-4 py-3">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <DetectorBadge detectorKey={det.detector_key} />
                                {(det.matched_detections_json || [])
                                  .filter((m) => m.detector_key !== det.detector_key)
                                  .map((m) => (
                                    <span
                                      key={m.detector_key}
                                      className="rounded border border-amber-500/30 bg-amber-500/10 px-1.5 py-0.5 text-[10px] font-semibold text-amber-200"
                                    >
                                      +{m.detector_key}
                                    </span>
                                  ))}
                              </div>
                            </td>
                            <td className="w-36 px-4 py-3">
                              <ConfidenceBar confidence={det.confidence} />
                            </td>
                            <td className="px-4 py-3">
                              <DetectionStatusPill status={det.status} />
                            </td>
                            <td className="max-w-xs px-4 py-3">
                              {det.reviewed_by ? (
                                <div>
                                  <div className="text-xs font-semibold text-slate-200">
                                    {det.reviewed_by}
                                    {det.reviewed_at && (
                                      <span className="ml-1.5 font-normal text-slate-500">
                                        · {timeAgo(det.reviewed_at)}
                                      </span>
                                    )}
                                  </div>
                                  {det.review_notes && (
                                    <div className="mt-0.5 truncate text-xs text-slate-400">
                                      {det.review_notes}
                                    </div>
                                  )}
                                </div>
                              ) : (
                                <span className="text-xs text-slate-500">—</span>
                              )}
                            </td>
                          </tr>

                          {/* Expandable Webhook Deliveries & Evidence Drawer */}
                          {isExpanded && (
                            <tr className="bg-slate-950/80">
                              <td colSpan={7} className="px-6 py-4">
                                <div className="grid gap-4 lg:grid-cols-3">
                                  {/* Evidence Quick Preview */}
                                  <div className="space-y-2 rounded-lg border border-slate-800 bg-slate-900/60 p-3">
                                    <div className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                                      Evidence &amp; Summary
                                    </div>
                                    {det.frame_url && (
                                      <img
                                        src={resolveMediaUrl(det.frame_url) || undefined}
                                        alt="Evidence thumbnail"
                                        className="max-h-36 w-full rounded border border-slate-800 bg-black object-contain"
                                      />
                                    )}
                                    <p className="whitespace-pre-line text-xs text-slate-200">
                                      {det.description || det.summary || 'No summary recorded.'}
                                    </p>
                                    {det.description &&
                                      det.summary &&
                                      det.summary.trim() !== det.description.trim() && (
                                        <p className="border-t border-slate-800 pt-1.5 text-[11px] text-slate-400">
                                          Detector note: {det.summary}
                                        </p>
                                      )}
                                    {det.clip_url && (
                                      <video
                                        src={resolveMediaUrl(det.clip_url) || undefined}
                                        controls
                                        preload="none"
                                        className="max-h-32 w-full rounded border border-slate-800 bg-black"
                                      />
                                    )}
                                  </div>

                                  {/* Webhook Delivery Receipts */}
                                  <div className="space-y-2 rounded-lg border border-slate-800 bg-slate-900/60 p-3 lg:col-span-2">
                                    <div className="flex items-center justify-between">
                                      <span className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                                        Webhook Deliveries
                                      </span>
                                      {isLoadingDel && (
                                        <span className="inline-flex items-center gap-1 text-xs text-slate-400">
                                          <Loader2 className="h-3 w-3 animate-spin" />
                                          Loading…
                                        </span>
                                      )}
                                    </div>

                                    {!isLoadingDel && (!deliveries || deliveries.length === 0) ? (
                                      <div className="rounded-lg border border-dashed border-slate-800 p-6 text-center text-xs text-slate-500">
                                        {det.status === 'confirmed'
                                          ? 'No webhook delivery attempts recorded for this detection.'
                                          : 'Webhooks are only dispatched after a detection is confirmed.'}
                                      </div>
                                    ) : (
                                      <div className="space-y-2">
                                        {(deliveries || []).map((del) => (
                                          <div
                                            key={del.id}
                                            className="rounded-lg border border-slate-800 bg-slate-950/90 p-3 text-xs"
                                          >
                                            <div className="flex flex-wrap items-center justify-between gap-2">
                                              <div className="flex items-center gap-2">
                                                <StatusBadge status={del.status} />
                                                <span className="font-mono font-semibold text-slate-200">
                                                  HTTP {del.http_status ?? 'ERR'}
                                                </span>
                                                <span className="text-slate-400">
                                                  · {del.attempts} attempt
                                                  {del.attempts === 1 ? '' : 's'}
                                                </span>
                                              </div>
                                              <span className="text-slate-500">
                                                {formatDateTime(del.created_at)}
                                              </span>
                                            </div>
                                            <div className="mt-1.5 font-mono text-[11px] text-indigo-300">
                                              {del.webhook_url ||
                                                del.url ||
                                                webhookMap.get(del.webhook_id)?.url ||
                                                `Webhook ${del.webhook_id}`}
                                            </div>
                                            {del.response_snippet && (
                                              <pre className="mt-2 max-h-24 overflow-auto rounded bg-slate-900 p-2 font-mono text-[11px] text-slate-300">
                                                {del.response_snippet}
                                              </pre>
                                            )}
                                          </div>
                                        ))}
                                      </div>
                                    )}
                                  </div>
                                </div>
                              </td>
                            </tr>
                          )}
                        </React.Fragment>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      <TestClipModal
        open={testModalOpen}
        onClose={() => setTestModalOpen(false)}
        tenantId={activeTenant.id}
        cameras={cameras}
        onCompleted={(res) => {
          void loadAll();
          void refreshSummary();
          if (res.status === 'pending_review') {
            setActiveTab('pending');
            if (res.detection_id) setSelectedId(res.detection_id);
          }
        }}
      />
    </div>
  );
};
