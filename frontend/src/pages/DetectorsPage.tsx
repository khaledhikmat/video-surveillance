import React, { useCallback, useEffect, useState } from 'react';
import {
  Cpu,
  Edit3,
  Globe,
  Lock,
  Plus,
  RefreshCw,
  Trash2,
  Zap,
} from 'lucide-react';
import { api } from '../api/client';
import { useApp } from '../context/AppContext';
import type { DetectorDefinition } from '../types';
import { DetectorBadge, StatusBadge } from '../components/Badges';
import { Modal } from '../components/Modal';

interface DetectorForm {
  key: string;
  display_name: string;
  description: string;
  prompt_instructions: string;
  default_threshold: number;
  abort_on_detect: boolean;
  enabled: boolean;
}

const EMPTY_FORM: DetectorForm = {
  key: '',
  display_name: '',
  description: '',
  prompt_instructions: '',
  default_threshold: 0.7,
  abort_on_detect: true,
  enabled: true,
};

export const DetectorsPage: React.FC = () => {
  const { activeTenant, addToast } = useApp();

  const [detectors, setDetectors] = useState<DetectorDefinition[]>([]);
  const [loading, setLoading] = useState(true);

  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<DetectorDefinition | null>(null);
  const [form, setForm] = useState<DetectorForm>(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const loadDetectors = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.listDetectors(activeTenant?.id);
      setDetectors(res);
    } catch (err) {
      addToast({
        severity: 'warning',
        title: 'Failed to load detectors',
        message: err instanceof Error ? err.message : 'Unable to fetch detector definitions.',
      });
    } finally {
      setLoading(false);
    }
  }, [activeTenant, addToast]);

  useEffect(() => {
    void loadDetectors();
  }, [loadDetectors]);

  const openCreate = () => {
    setEditing(null);
    setForm(EMPTY_FORM);
    setFormError(null);
    setModalOpen(true);
  };

  const openEdit = (det: DetectorDefinition) => {
    setEditing(det);
    setForm({
      key: det.key,
      display_name: det.display_name,
      description: det.description || '',
      prompt_instructions: det.prompt_instructions || '',
      default_threshold: det.default_threshold,
      abort_on_detect: det.abort_on_detect,
      enabled: det.enabled,
    });
    setFormError(null);
    setModalOpen(true);
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!form.display_name.trim() || !form.prompt_instructions.trim()) {
      setFormError('Display name and Gemini prompt instructions are required.');
      return;
    }
    if (!editing && !form.key.trim()) {
      setFormError('Detector key is required (e.g. "ppe_missing" or "loitering").');
      return;
    }

    setSaving(true);
    setFormError(null);
    try {
      if (editing) {
        await api.updateDetector(editing.id, {
          display_name: form.display_name.trim(),
          description: form.description.trim(),
          prompt_instructions: form.prompt_instructions.trim(),
          default_threshold: Number(form.default_threshold),
          abort_on_detect: form.abort_on_detect,
          enabled: form.enabled,
        });
        addToast({
          severity: 'success',
          title: 'Detector updated',
          message: `Updated "${form.display_name}".`,
        });
      } else {
        const cleanKey = form.key
          .trim()
          .toLowerCase()
          .replace(/[^a-z0-9_-]/g, '_');
        await api.createDetector({
          tenant_id: activeTenant?.id ?? null,
          key: cleanKey,
          display_name: form.display_name.trim(),
          description: form.description.trim(),
          prompt_instructions: form.prompt_instructions.trim(),
          default_threshold: Number(form.default_threshold),
          abort_on_detect: form.abort_on_detect,
          enabled: form.enabled,
        });
        addToast({
          severity: 'success',
          title: 'Custom detector created',
          message: `"${form.display_name}" (${cleanKey}) is now available to attach to cameras.`,
        });
      }
      setModalOpen(false);
      await loadDetectors();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : 'Save failed');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (det: DetectorDefinition) => {
    if (
      !window.confirm(
        `Delete custom detector "${det.display_name}" (${det.key})?`
      )
    ) {
      return;
    }
    try {
      await api.deleteDetector(det.id);
      addToast({
        severity: 'info',
        title: 'Detector deleted',
        message: `Removed "${det.display_name}".`,
      });
      await loadDetectors();
    } catch (err) {
      addToast({
        severity: 'critical',
        title: 'Delete failed',
        message: err instanceof Error ? err.message : 'Unable to delete detector.',
      });
    }
  };

  const builtinDetectors = detectors.filter((d) => !d.tenant_id);
  const customDetectors = detectors.filter((d) => Boolean(d.tenant_id));

  const renderCard = (det: DetectorDefinition) => {
    const isBuiltIn = !det.tenant_id;
    return (
      <div
        key={det.id}
        className="flex flex-col justify-between rounded-xl border border-slate-800 bg-slate-900/80 p-5 transition hover:border-slate-700"
      >
        <div className="space-y-3">
          <div className="flex items-start justify-between gap-2">
            <div className="space-y-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <DetectorBadge detectorKey={det.key} size="md" />
                {isBuiltIn ? (
                  <span className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-800 px-2 py-0.5 text-[10px] font-semibold uppercase text-slate-300">
                    <Globe className="h-3 w-3 text-sky-400" />
                    Built-In
                  </span>
                ) : (
                  <span className="inline-flex items-center gap-1 rounded border border-indigo-500/30 bg-indigo-500/10 px-2 py-0.5 text-[10px] font-semibold uppercase text-indigo-300">
                    <Lock className="h-3 w-3" />
                    Tenant Custom
                  </span>
                )}
              </div>
              <h3 className="text-base font-bold text-white">{det.display_name}</h3>
            </div>
            <StatusBadge status={det.enabled ? 'enabled' : 'disabled'} />
          </div>

          <p className="text-xs leading-relaxed text-slate-400">
            {det.description || 'No description provided.'}
          </p>

          <div className="rounded-lg border border-slate-800 bg-slate-950/80 p-3">
            <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              Gemini Prompt Instructions
            </div>
            <p className="line-clamp-4 font-mono text-[11px] leading-relaxed text-slate-300">
              {det.prompt_instructions}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-3 text-xs text-slate-400">
            <span>
              Default Threshold:{' '}
              <strong className="font-mono text-slate-200">
                {Math.round(det.default_threshold * 100)}%
              </strong>
            </span>
            <span className="inline-flex items-center gap-1">
              <Zap
                className={`h-3.5 w-3.5 ${det.abort_on_detect ? 'text-amber-400' : 'text-slate-600'}`}
              />
              {det.abort_on_detect ? 'Early-Abort ON' : 'Early-Abort OFF'}
            </span>
          </div>
        </div>

        <div className="mt-4 flex items-center justify-end gap-2 border-t border-slate-800 pt-3">
          <button
            type="button"
            onClick={() => openEdit(det)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
          >
            <Edit3 className="h-3.5 w-3.5" />
            Edit
          </button>
          {!isBuiltIn && (
            <button
              type="button"
              onClick={() => void handleDelete(det)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-1.5 text-xs font-medium text-red-400 hover:bg-red-500/20"
            >
              <Trash2 className="h-3.5 w-3.5" />
              Delete
            </button>
          )}
        </div>
      </div>
    );
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-white">
            Threat Detectors
          </h1>
          <p className="mt-0.5 text-sm text-slate-400">
            Built-in multimodal models (Firearm, Fire, Crowd) plus extensible custom Gemini prompt detectors.
          </p>
        </div>

        <div className="flex items-center gap-2.5">
          <button
            type="button"
            onClick={() => void loadDetectors()}
            disabled={loading}
            className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
          >
            <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
          </button>
          <button
            type="button"
            onClick={openCreate}
            className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500"
          >
            <Plus className="h-4 w-4" />
            New Custom Detector
          </button>
        </div>
      </div>

      {/* Built-In Section */}
      <section className="space-y-3">
        <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
          <Cpu className="h-4 w-4 text-sky-400" />
          Built-In Platform Detectors ({builtinDetectors.length})
        </div>
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {builtinDetectors.map(renderCard)}
        </div>
      </section>

      {/* Custom Section */}
      <section className="space-y-3">
        <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
          <Zap className="h-4 w-4 text-indigo-400" />
          Tenant Custom Detectors ({customDetectors.length})
        </div>
        {customDetectors.length === 0 ? (
          <div className="rounded-xl border border-dashed border-slate-800 bg-slate-900/40 px-6 py-10 text-center text-sm text-slate-500">
            No custom detectors created for {activeTenant?.name || 'this tenant'} yet. Click &ldquo;New Custom Detector&rdquo; to define one (e.g. forklift intrusion, PPE violation, package theft).
          </div>
        ) : (
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {customDetectors.map(renderCard)}
          </div>
        )}
      </section>

      {/* Create / Edit Modal */}
      <Modal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        title={editing ? `Edit Detector — ${editing.display_name}` : 'Create Custom Detector'}
        subtitle="Define structured Gemini video-analysis instructions and early-abort threshold."
        maxWidthClass="max-w-xl"
      >
        <form onSubmit={handleSave} className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
                Detector Key *
              </label>
              <input
                type="text"
                required
                disabled={Boolean(editing)}
                value={form.key}
                onChange={(e) => setForm({ ...form, key: e.target.value })}
                placeholder="intrusion_after_hours"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-white outline-none focus:border-indigo-500 disabled:opacity-60"
              />
            </div>

            <div>
              <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
                Display Name *
              </label>
              <input
                type="text"
                required
                value={form.display_name}
                onChange={(e) => setForm({ ...form, display_name: e.target.value })}
                placeholder="After-Hours Intrusion"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
              />
            </div>
          </div>

          <div>
            <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
              Description
            </label>
            <input
              type="text"
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
              placeholder="Detects unauthorized human entry into restricted zones."
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
            />
          </div>

          <div>
            <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
              Gemini Prompt Instructions *
            </label>
            <textarea
              required
              rows={5}
              value={form.prompt_instructions}
              onChange={(e) =>
                setForm({ ...form, prompt_instructions: e.target.value })
              }
              placeholder="Inspect the 5-second video clip carefully. Return detected=true if..."
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100 outline-none focus:border-indigo-500"
            />
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
                Default Confidence Threshold ({Math.round(form.default_threshold * 100)}%)
              </label>
              <input
                type="range"
                min="0.1"
                max="0.99"
                step="0.01"
                value={form.default_threshold}
                onChange={(e) =>
                  setForm({ ...form, default_threshold: Number(e.target.value) })
                }
                className="w-full accent-indigo-500"
              />
            </div>

            <div className="flex flex-col justify-center gap-2 pt-2">
              <label className="flex items-center gap-2 text-xs text-slate-200">
                <input
                  type="checkbox"
                  checked={form.abort_on_detect}
                  onChange={(e) =>
                    setForm({ ...form, abort_on_detect: e.target.checked })
                  }
                  className="h-4 w-4 rounded accent-indigo-500"
                />
                Abort other parallel detectors on hit
              </label>
              <label className="flex items-center gap-2 text-xs text-slate-200">
                <input
                  type="checkbox"
                  checked={form.enabled}
                  onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
                  className="h-4 w-4 rounded accent-indigo-500"
                />
                Detector enabled
              </label>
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
              className="rounded-lg bg-indigo-600 px-5 py-2 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              {saving ? 'Saving…' : editing ? 'Save Detector' : 'Create Detector'}
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
};
