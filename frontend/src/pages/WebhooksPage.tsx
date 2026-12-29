import React, { useCallback, useEffect, useState } from 'react';
import {
  CheckCircle2,
  Edit3,
  Eye,
  EyeOff,
  Loader2,
  Plus,
  RefreshCw,
  Send,
  Trash2,
  Webhook as WebhookIcon,
  XCircle,
} from 'lucide-react';
import { api } from '../api/client';
import { useApp } from '../context/AppContext';
import type { DetectorDefinition, Webhook, WebhookTestResult } from '../types';
import { DetectorBadge, StatusBadge } from '../components/Badges';
import { Modal } from '../components/Modal';

interface WebhookForm {
  name: string;
  url: string;
  secret: string;
  detector_keys: string[];
  enabled: boolean;
}

function generateSecret(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return (
    'whsec_' +
    Array.from(bytes)
      .map((b) => b.toString(16).padStart(2, '0'))
      .join('')
  );
}

export const WebhooksPage: React.FC = () => {
  const { activeTenant, addToast } = useApp();

  const [webhooks, setWebhooks] = useState<Webhook[]>([]);
  const [detectors, setDetectors] = useState<DetectorDefinition[]>([]);
  const [loading, setLoading] = useState(true);

  const [revealedSecrets, setRevealedSecrets] = useState<Record<string, boolean>>({});
  const [testingId, setTestingId] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<Record<string, WebhookTestResult>>({});

  // Modal state
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<Webhook | null>(null);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [form, setForm] = useState<WebhookForm>({
    name: '',
    url: '',
    secret: '',
    detector_keys: [],
    enabled: true,
  });

  const loadData = useCallback(async () => {
    if (!activeTenant) return;
    setLoading(true);
    try {
      const [whRes, detRes] = await Promise.all([
        api.listWebhooks(activeTenant.id),
        api.listDetectors(activeTenant.id),
      ]);
      setWebhooks(whRes);
      setDetectors(detRes);
    } catch (err) {
      addToast({
        severity: 'warning',
        title: 'Failed to load webhooks',
        message: err instanceof Error ? err.message : 'Unable to fetch webhooks.',
      });
    } finally {
      setLoading(false);
    }
  }, [activeTenant, addToast]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const openCreate = () => {
    setEditing(null);
    setFormError(null);
    setForm({
      name: '',
      url: 'http://localhost:8090/webhook',
      secret: generateSecret(),
      detector_keys: [],
      enabled: true,
    });
    setModalOpen(true);
  };

  const openEdit = (wh: Webhook) => {
    setEditing(wh);
    setFormError(null);
    setForm({
      name: wh.name,
      url: wh.url,
      secret: wh.secret || '',
      detector_keys: wh.detector_keys || [],
      enabled: wh.enabled,
    });
    setModalOpen(true);
  };

  const toggleDetectorKey = (key: string) => {
    setForm((prev) => ({
      ...prev,
      detector_keys: prev.detector_keys.includes(key)
        ? prev.detector_keys.filter((k) => k !== key)
        : [...prev.detector_keys, key],
    }));
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeTenant) return;
    if (!form.name.trim() || !form.url.trim()) {
      setFormError('Webhook name and endpoint URL are required.');
      return;
    }

    setSaving(true);
    setFormError(null);
    try {
      const payload = {
        name: form.name.trim(),
        url: form.url.trim(),
        secret: form.secret.trim() || generateSecret(),
        detector_keys: form.detector_keys,
        enabled: form.enabled,
      };
      if (editing) {
        await api.updateWebhook(editing.id, payload);
        addToast({
          severity: 'success',
          title: 'Webhook updated',
          message: `Saved changes to "${payload.name}".`,
        });
      } else {
        await api.createWebhook(activeTenant.id, payload);
        addToast({
          severity: 'success',
          title: 'Webhook created',
          message: `"${payload.name}" will receive confirmed alerts.`,
        });
      }
      setModalOpen(false);
      await loadData();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : 'Unable to save webhook');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (wh: Webhook) => {
    if (!window.confirm(`Delete webhook "${wh.name}"?`)) return;
    try {
      await api.deleteWebhook(wh.id);
      addToast({
        severity: 'info',
        title: 'Webhook deleted',
        message: `Removed "${wh.name}".`,
      });
      await loadData();
    } catch (err) {
      addToast({
        severity: 'critical',
        title: 'Delete failed',
        message: err instanceof Error ? err.message : 'Unable to delete webhook.',
      });
    }
  };

  const handleTest = async (wh: Webhook) => {
    setTestingId(wh.id);
    try {
      const res = await api.testWebhook(wh.id);
      setTestResults((prev) => ({ ...prev, [wh.id]: res }));
      const code = res.http_status ?? res.status_code;
      const isOk =
        res.ok === true ||
        res.success === true ||
        res.status === 'success' ||
        (typeof code === 'number' && code >= 200 && code < 300);

      addToast({
        severity: isOk ? 'success' : 'warning',
        title: isOk ? `Test Webhook Delivered (${code ?? 200})` : 'Test Webhook Failed',
        message: isOk
          ? `Signed test payload accepted by ${wh.url}`
          : res.error || res.response_snippet || `HTTP ${code ?? 'ERR'}`,
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Test request failed';
      setTestResults((prev) => ({
        ...prev,
        [wh.id]: { status: 'failed', ok: false, error: msg },
      }));
      addToast({
        severity: 'critical',
        title: 'Test webhook error',
        message: msg,
      });
    } finally {
      setTestingId(null);
    }
  };

  if (!activeTenant) {
    return (
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-12 text-center text-slate-400">
        Select a tenant to configure webhooks.
      </div>
    );
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-white">Webhooks</h1>
          <p className="mt-0.5 text-sm text-slate-400">
            HMAC-SHA256 signed alert endpoints triggered immediately after human confirmation.
          </p>
        </div>

        <div className="flex items-center gap-2.5">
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
            onClick={openCreate}
            className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500"
          >
            <Plus className="h-4 w-4" />
            Add Webhook
          </button>
        </div>
      </div>

      {webhooks.length === 0 ? (
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 px-6 py-16 text-center">
          <WebhookIcon className="mx-auto mb-3 h-10 w-10 text-slate-600" />
          <h2 className="text-base font-semibold text-slate-200">
            No Webhooks Configured
          </h2>
          <p className="mt-1 text-xs text-slate-500">
            Add an HTTP endpoint (such as the local mock sink at http://localhost:8090/webhook) to receive confirmed threat alerts.
          </p>
        </div>
      ) : (
        <div className="space-y-3">
          {webhooks.map((wh) => {
            const revealed = Boolean(revealedSecrets[wh.id]);
            const testRes = testResults[wh.id];
            const testCode = testRes?.http_status ?? testRes?.status_code;
            const testOk =
              testRes &&
              (testRes.ok === true ||
                testRes.success === true ||
                testRes.status === 'success' ||
                (typeof testCode === 'number' && testCode >= 200 && testCode < 300));

            return (
              <div
                key={wh.id}
                className="rounded-xl border border-slate-800 bg-slate-900/80 p-5 transition hover:border-slate-700"
              >
                <div className="flex flex-wrap items-start justify-between gap-4">
                  <div className="min-w-0 flex-1 space-y-2">
                    <div className="flex flex-wrap items-center gap-2.5">
                      <h3 className="text-base font-bold text-white">{wh.name}</h3>
                      <StatusBadge status={wh.enabled ? 'enabled' : 'disabled'} />
                    </div>
                    <div className="break-all font-mono text-xs text-indigo-300">
                      {wh.url}
                    </div>

                    <div className="flex flex-wrap items-center gap-3 pt-1">
                      <span className="text-xs text-slate-400">Triggers on:</span>
                      {wh.detector_keys && wh.detector_keys.length > 0 ? (
                        wh.detector_keys.map((key) => (
                          <DetectorBadge key={key} detectorKey={key} />
                        ))
                      ) : (
                        <span className="rounded-md border border-slate-700 bg-slate-800 px-2 py-0.5 text-[11px] font-medium text-slate-300">
                          All Detectors
                        </span>
                      )}
                    </div>

                    <div className="flex items-center gap-2 pt-1 text-xs text-slate-400">
                      <span>Signing Secret:</span>
                      <code className="rounded bg-slate-950 px-2 py-0.5 font-mono text-[11px] text-slate-300">
                        {revealed
                          ? wh.secret || '—'
                          : wh.secret
                            ? '•'.repeat(Math.min(20, wh.secret.length))
                            : '—'}
                      </code>
                      {wh.secret && (
                        <button
                          type="button"
                          onClick={() =>
                            setRevealedSecrets((prev) => ({
                              ...prev,
                              [wh.id]: !revealed,
                            }))
                          }
                          className="text-slate-400 hover:text-slate-200"
                          aria-label={revealed ? 'Hide secret' : 'Reveal secret'}
                        >
                          {revealed ? (
                            <EyeOff className="h-3.5 w-3.5" />
                          ) : (
                            <Eye className="h-3.5 w-3.5" />
                          )}
                        </button>
                      )}
                    </div>
                  </div>

                  {/* Actions */}
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      disabled={testingId === wh.id}
                      onClick={() => void handleTest(wh)}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-3 py-1.5 text-xs font-semibold text-indigo-200 hover:bg-indigo-500/25 disabled:opacity-50"
                    >
                      {testingId === wh.id ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Send className="h-3.5 w-3.5" />
                      )}
                      Send Test Webhook
                    </button>
                    <button
                      type="button"
                      onClick={() => openEdit(wh)}
                      className="rounded-lg border border-slate-700 bg-slate-800 p-2 text-slate-300 hover:bg-slate-700 hover:text-white"
                      title="Edit webhook"
                    >
                      <Edit3 className="h-3.5 w-3.5" />
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleDelete(wh)}
                      className="rounded-lg border border-red-500/30 bg-red-500/10 p-2 text-red-400 hover:bg-red-500/20"
                      title="Delete webhook"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>

                {/* Live Test Result Output */}
                {testRes && (
                  <div
                    className={`mt-4 flex flex-wrap items-start gap-2.5 rounded-lg border p-3 text-xs ${
                      testOk
                        ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200'
                        : 'border-red-500/40 bg-red-500/10 text-red-200'
                    }`}
                  >
                    {testOk ? (
                      <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
                    ) : (
                      <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-red-400" />
                    )}
                    <div className="min-w-0 flex-1">
                      <div className="font-semibold">
                        Test Result: HTTP {testCode ?? (testOk ? 200 : 'ERR')}
                      </div>
                      {(testRes.response_snippet || testRes.error) && (
                        <pre className="mt-1 max-h-24 overflow-auto font-mono text-[11px] opacity-90">
                          {testRes.response_snippet || testRes.error}
                        </pre>
                      )}
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* Add / Edit Modal */}
      <Modal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        title={editing ? `Edit Webhook — ${editing.name}` : 'Add Webhook'}
        subtitle="Confirmed alerts are POSTed as JSON with an X-VideoDetector-Signature HMAC-SHA256 header."
      >
        <form onSubmit={handleSave} className="space-y-4">
          <div>
            <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
              Webhook Name *
            </label>
            <input
              type="text"
              required
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="SOC Dispatch SIEM"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
            />
          </div>

          <div>
            <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
              Target Endpoint URL *
            </label>
            <input
              type="url"
              required
              value={form.url}
              onChange={(e) => setForm({ ...form, url: e.target.value })}
              placeholder="http://localhost:8090/webhook"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-white outline-none focus:border-indigo-500"
            />
          </div>

          <div>
            <div className="mb-1 flex items-center justify-between">
              <label className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                HMAC Signing Secret
              </label>
              <button
                type="button"
                onClick={() => setForm({ ...form, secret: generateSecret() })}
                className="text-xs font-medium text-indigo-400 hover:text-indigo-300"
              >
                Regenerate
              </button>
            </div>
            <input
              type="text"
              value={form.secret}
              onChange={(e) => setForm({ ...form, secret: e.target.value })}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-white outline-none focus:border-indigo-500"
            />
          </div>

          <div>
            <label className="mb-1.5 block text-xs font-semibold uppercase tracking-wider text-slate-400">
              Filter by Detectors (leave all unchecked for All Detectors)
            </label>
            <div className="flex flex-wrap gap-2">
              {detectors.map((det) => {
                const active = form.detector_keys.includes(det.key);
                return (
                  <button
                    key={det.id}
                    type="button"
                    onClick={() => toggleDetectorKey(det.key)}
                    className={`rounded-lg border px-3 py-1.5 text-xs font-semibold transition ${
                      active
                        ? 'border-indigo-500 bg-indigo-500/20 text-indigo-200'
                        : 'border-slate-700 bg-slate-950 text-slate-400 hover:border-slate-600 hover:text-slate-200'
                    }`}
                  >
                    {det.display_name} ({det.key})
                  </button>
                );
              })}
            </div>
          </div>

          <label className="flex items-center gap-2 text-sm text-slate-200">
            <input
              type="checkbox"
              checked={form.enabled}
              onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
              className="h-4 w-4 rounded accent-indigo-500"
            />
            Webhook enabled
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
              {saving ? 'Saving…' : editing ? 'Save Webhook' : 'Create Webhook'}
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
};
