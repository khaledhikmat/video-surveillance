import React, { useEffect, useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  Film,
  Loader2,
  ShieldAlert,
  Upload,
} from 'lucide-react';
import { api } from '../api/client';
import type { Camera, InferResponse } from '../types';
import { Modal } from './Modal';
import { ConfidenceBar, DetectorBadge } from './Badges';
import { resolveMediaUrl } from '../utils/format';

interface TestClipModalProps {
  open: boolean;
  onClose: () => void;
  tenantId: string;
  cameras: Camera[];
  onCompleted: (result: InferResponse) => void;
}

export const TestClipModal: React.FC<TestClipModalProps> = ({
  open,
  onClose,
  tenantId,
  cameras,
  onCompleted,
}) => {
  const [cameraId, setCameraId] = useState<string>('');
  const [file, setFile] = useState<File | null>(null);
  const [asyncMode, setAsyncMode] = useState(false);
  const [jobStatusText, setJobStatusText] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<InferResponse | null>(null);

  // Reset form state only when the modal transitions from closed -> open
  useEffect(() => {
    if (open) {
      setError(null);
      setResult(null);
      setFile(null);
      setJobStatusText(null);
    }
  }, [open]);

  // Keep cameraId valid when cameras load or refresh without clearing inference results
  useEffect(() => {
    if (cameras.length > 0 && !cameras.some((c) => c.id === cameraId)) {
      setCameraId(cameras[0].id);
    }
  }, [cameras, cameraId]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!cameraId) {
      setError('Select a camera in this tenant first.');
      return;
    }
    if (!file) {
      setError('Choose a local .mp4 clip to upload.');
      return;
    }

    setSubmitting(true);
    setError(null);
    setResult(null);
    setJobStatusText(null);

    try {
      const selectedCam = cameras.find((c) => c.id === cameraId);
      const res = await api.inferClip({
        file,
        tenantId,
        cameraId,
        applianceId: selectedCam?.appliance_id || 'manual-upload',
        mode: asyncMode ? 'async' : 'sync',
      });

      if (res.status === 'accepted' && res.job_id) {
        setJobStatusText(`Accepted (202) — Job ${res.job_id} queued…`);
        const deadline = Date.now() + 90_000;
        let finalResult: InferResponse | null = null;
        while (Date.now() < deadline) {
          await new Promise((r) => setTimeout(r, 1000));
          const job = await api.getInferJob(res.job_id);
          setJobStatusText(`Job ${job.job_id}: ${job.status}…`);
          if (job.status === 'completed' && job.result) {
            finalResult = job.result;
            break;
          }
          if (job.status === 'failed') {
            throw new Error(job.error || `Async job ${job.job_id} failed`);
          }
        }
        if (!finalResult) {
          throw new Error(`Timed out waiting for async job ${res.job_id}`);
        }
        setJobStatusText(null);
        setResult(finalResult);
        onCompleted(finalResult);
      } else {
        setResult(res);
        onCompleted(res);
      }
    } catch (err) {
      setJobStatusText(null);
      setError(err instanceof Error ? err.message : 'Inference request failed');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Test Clip Inference"
      subtitle="Upload any local 5-second MP4 clip directly to POST /api/v1/infer to test parallel Gemini detectors and HITL review."
      maxWidthClass="max-w-lg"
    >
      <form onSubmit={handleSubmit} className="space-y-4">
        <div>
          <label className="mb-1.5 block text-xs font-semibold uppercase tracking-wider text-slate-400">
            Target Camera
          </label>
          <select
            value={cameraId}
            onChange={(e) => setCameraId(e.target.value)}
            className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none focus:border-indigo-500"
            disabled={cameras.length === 0 || submitting}
          >
            {cameras.length === 0 ? (
              <option value="">No cameras registered in this tenant</option>
            ) : (
              cameras.map((cam) => (
                <option key={cam.id} value={cam.id}>
                  {cam.name} — {cam.location || 'No location'} ({cam.status})
                </option>
              ))
            )}
          </select>
        </div>

        <div>
          <label className="mb-1.5 block text-xs font-semibold uppercase tracking-wider text-slate-400">
            MP4 Video Clip
          </label>
          <label className="flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed border-slate-700 bg-slate-950/60 px-4 py-6 text-center transition hover:border-indigo-500/70 hover:bg-slate-950">
            <Film className="mb-2 h-8 w-8 text-slate-500" />
            <span className="text-sm font-medium text-slate-200">
              {file ? file.name : 'Click to choose an .mp4 file'}
            </span>
            <span className="mt-1 text-xs text-slate-500">
              {file
                ? `${(file.size / (1024 * 1024)).toFixed(2)} MB`
                : 'Recommended: 5-second H.264 MP4 surveillance clip'}
            </span>
            <input
              type="file"
              accept="video/mp4,.mp4"
              className="hidden"
              disabled={submitting}
              onChange={(e) => setFile(e.target.files?.[0] || null)}
            />
          </label>
        </div>

        <label className="flex cursor-pointer items-center gap-2.5 rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs text-slate-300">
          <input
            type="checkbox"
            checked={asyncMode}
            disabled={submitting}
            onChange={(e) => setAsyncMode(e.target.checked)}
            className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-indigo-600 focus:ring-indigo-500"
          />
          <span>
            <strong className="text-slate-100">Async Queue Mode (202 Accepted)</strong> — enqueue in
            background and poll job status
          </span>
        </label>

        {jobStatusText && (
          <div className="flex items-center gap-2 rounded-lg border border-indigo-500/40 bg-indigo-500/10 p-3 text-xs text-indigo-200">
            <Loader2 className="h-4 w-4 shrink-0 animate-spin text-indigo-400" />
            <span className="font-mono">{jobStatusText}</span>
          </div>
        )}

        {error && (
          <div className="flex items-start gap-2 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-xs text-red-200">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-red-400" />
            <span>{error}</span>
          </div>
        )}

        {result && (
          <div
            className={`space-y-3 rounded-xl border p-4 ${
              result.status === 'pending_review'
                ? 'border-red-500/40 bg-red-500/10'
                : result.status === 'clear'
                  ? 'border-emerald-500/40 bg-emerald-500/10'
                  : 'border-amber-500/40 bg-amber-500/10'
            }`}
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-sm font-semibold">
                {result.status === 'pending_review' ? (
                  <>
                    <ShieldAlert className="h-4 w-4 text-red-400" />
                    <span className="text-red-200">Threat Detected — Queued for Review</span>
                  </>
                ) : result.status === 'clear' ? (
                  <>
                    <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                    <span className="text-emerald-200">Clip Clear — No Threats Detected</span>
                  </>
                ) : (
                  <>
                    <AlertCircle className="h-4 w-4 text-amber-400" />
                    <span className="text-amber-200">
                      Inference Skipped ({result.status})
                    </span>
                  </>
                )}
              </div>
              {result.aborted_early ? (
                <span className="rounded bg-indigo-500/20 px-2 py-0.5 text-[10px] font-semibold uppercase text-indigo-300">
                  Early-Aborted
                </span>
              ) : result.status === 'pending_review' && (result.matched_detections?.length || 0) > 1 ? (
                <span className="rounded bg-amber-500/20 px-2 py-0.5 text-[10px] font-semibold uppercase text-amber-300">
                  {result.matched_detections!.length} Detectors Matched
                </span>
              ) : null}
            </div>

            {result.detector_key && (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2">
                  <DetectorBadge detectorKey={result.detector_key} size="md" />
                  {(result.matched_detections || [])
                    .filter((m) => m.detector_key !== result.detector_key)
                    .map((m) => (
                      <span
                        key={m.detector_key}
                        className="inline-flex items-center gap-1 rounded border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[11px] font-semibold text-amber-200"
                      >
                        +{m.detector_key} ({Math.round(m.confidence * 100)}%)
                      </span>
                    ))}
                  {result.detection_id && (
                    <span className="font-mono text-[11px] text-slate-400">
                      ID: {result.detection_id}
                    </span>
                  )}
                </div>
                {typeof result.confidence === 'number' && (
                  <ConfidenceBar confidence={result.confidence} />
                )}
              </div>
            )}

            {result.description && (
              <div className="rounded-lg border border-indigo-500/30 bg-indigo-950/25 p-2.5">
                <div className="flex items-center justify-between text-[10px] font-semibold uppercase tracking-wider text-indigo-300">
                  <span>Scene Description</span>
                  {result.description_mode && (
                    <span className="font-mono text-indigo-400/80">{result.description_mode}</span>
                  )}
                </div>
                <p className="mt-1 whitespace-pre-line text-xs leading-relaxed text-slate-200">
                  {result.description}
                </p>
              </div>
            )}

            {(result.summary || result.reason) &&
              (!result.description ||
                (result.summary && result.summary.trim() !== result.description.trim())) && (
                <p className="text-xs leading-relaxed text-slate-300">
                  {result.summary || result.reason}
                </p>
              )}

            {result.frame_url && (
              <img
                src={resolveMediaUrl(result.frame_url) || undefined}
                alt="Extracted evidence frame"
                className="max-h-48 w-full rounded-lg border border-slate-700 object-contain bg-black"
              />
            )}
          </div>
        )}

        <div className="flex items-center justify-end gap-2 border-t border-slate-800 pt-4">
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-slate-700 bg-slate-800 px-4 py-2 text-sm font-medium text-slate-200 hover:bg-slate-700"
          >
            Close
          </button>
          <button
            type="submit"
            disabled={submitting || !file || !cameraId}
            className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white transition hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {submitting ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                Running Inference…
              </>
            ) : (
              <>
                <Upload className="h-4 w-4" />
                Run Inference
              </>
            )}
          </button>
        </div>
      </form>
    </Modal>
  );
};
