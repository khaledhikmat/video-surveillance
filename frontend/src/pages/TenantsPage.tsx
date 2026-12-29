import React, { useState } from 'react';
import {
  Building2,
  Check,
  Copy,
  Edit3,
  Eye,
  EyeOff,
  KeyRound,
  Mail,
  Plus,
  RefreshCw,
  Trash2,
} from 'lucide-react';
import { api } from '../api/client';
import { useApp } from '../context/AppContext';
import type { Tenant } from '../types';
import { Modal } from '../components/Modal';
import { formatDateTime } from '../utils/format';

export const TenantsPage: React.FC = () => {
  const {
    tenants,
    tenantsLoading,
    activeTenant,
    setActiveTenantId,
    refreshTenants,
    addToast,
  } = useApp();

  const [revealedKeys, setRevealedKeys] = useState<Record<string, boolean>>({});
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<Tenant | null>(null);
  const [name, setName] = useState('');
  const [slug, setSlug] = useState('');
  const [emailsText, setEmailsText] = useState('');
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const openCreate = () => {
    setEditing(null);
    setName('');
    setSlug('');
    setEmailsText('');
    setFormError(null);
    setModalOpen(true);
  };

  const openEdit = (tenant: Tenant) => {
    setEditing(tenant);
    setName(tenant.name);
    setSlug(tenant.slug);
    setEmailsText((tenant.notification_emails || []).join(', '));
    setFormError(null);
    setModalOpen(true);
  };

  const parseEmails = (raw: string): string[] =>
    raw
      .split(/[\n,;]+/)
      .map((s) => s.trim())
      .filter(Boolean);

  const toSlug = (input: string): string =>
    input
      .toLowerCase()
      .trim()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '') || `tenant-${Date.now()}`;

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) {
      setFormError('Tenant name is required.');
      return;
    }

    setSaving(true);
    setFormError(null);
    const notification_emails = parseEmails(emailsText);

    try {
      if (editing) {
        await api.updateTenant(editing.id, {
          name: name.trim(),
          notification_emails,
        });
        addToast({
          severity: 'success',
          title: 'Tenant updated',
          message: `Saved settings for ${name.trim()}.`,
        });
      } else {
        const computedSlug = toSlug(slug.trim() || name);
        const created = await api.createTenant({
          name: name.trim(),
          slug: computedSlug,
          notification_emails,
        });
        addToast({
          severity: 'success',
          title: 'Tenant created',
          message: `Provisioned tenant "${created.name}" (${created.slug}).`,
        });
        setActiveTenantId(created.id);
      }
      setModalOpen(false);
      await refreshTenants();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : 'Unable to save tenant');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (tenant: Tenant) => {
    if (
      !window.confirm(
        `Delete tenant "${tenant.name}" and all its associated resources? This cannot be undone.`
      )
    ) {
      return;
    }
    try {
      await api.deleteTenant(tenant.id);
      addToast({
        severity: 'info',
        title: 'Tenant deleted',
        message: `Removed "${tenant.name}".`,
      });
      await refreshTenants();
    } catch (err) {
      addToast({
        severity: 'critical',
        title: 'Delete failed',
        message: err instanceof Error ? err.message : 'Unable to delete tenant.',
      });
    }
  };

  const handleCopyKey = async (tenant: Tenant) => {
    try {
      await navigator.clipboard.writeText(tenant.api_key);
      setCopiedId(tenant.id);
      window.setTimeout(() => setCopiedId(null), 2000);
      addToast({
        severity: 'info',
        title: 'API key copied',
        message: `Copied X-API-Key for ${tenant.name}.`,
      });
    } catch {
      addToast({
        severity: 'warning',
        title: 'Clipboard unavailable',
        message: 'Reveal the key and copy it manually.',
      });
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-white">Tenants</h1>
          <p className="mt-0.5 text-sm text-slate-400">
            Manage isolated multi-tenant organizations, appliance API keys, and admin notification email lists.
          </p>
        </div>

        <div className="flex items-center gap-2.5">
          <button
            type="button"
            onClick={() => void refreshTenants()}
            disabled={tenantsLoading}
            className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
          >
            <RefreshCw className={`h-4 w-4 ${tenantsLoading ? 'animate-spin' : ''}`} />
          </button>
          <button
            type="button"
            onClick={openCreate}
            className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-500"
          >
            <Plus className="h-4 w-4" />
            New Tenant
          </button>
        </div>
      </div>

      {tenants.length === 0 ? (
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 px-6 py-16 text-center">
          <Building2 className="mx-auto mb-3 h-10 w-10 text-slate-600" />
          <p className="text-sm font-medium text-slate-300">No tenants provisioned</p>
        </div>
      ) : (
        <div className="grid gap-4 md:grid-cols-2">
          {tenants.map((tenant) => {
            const isActive = activeTenant?.id === tenant.id;
            const keyRevealed = Boolean(revealedKeys[tenant.id]);

            return (
              <div
                key={tenant.id}
                className={`flex flex-col justify-between rounded-xl border p-5 transition ${
                  isActive
                    ? 'border-indigo-500/60 bg-indigo-500/[0.06]'
                    : 'border-slate-800 bg-slate-900/80 hover:border-slate-700'
                }`}
              >
                <div className="space-y-4">
                  <div className="flex items-start justify-between gap-3">
                    <div>
                      <div className="flex items-center gap-2">
                        <h3 className="text-lg font-bold text-white">{tenant.name}</h3>
                        {isActive && (
                          <span className="rounded-full border border-indigo-500/40 bg-indigo-500/20 px-2.5 py-0.5 text-[11px] font-semibold text-indigo-200">
                            Active Scope
                          </span>
                        )}
                      </div>
                      <div className="mt-0.5 flex items-center gap-3 font-mono text-xs text-slate-400">
                        <span>{tenant.slug}</span>
                        <span>·</span>
                        <span className="text-slate-500">{tenant.id}</span>
                      </div>
                    </div>

                    {!isActive && (
                      <button
                        type="button"
                        onClick={() => setActiveTenantId(tenant.id)}
                        className="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:bg-slate-700"
                      >
                        Switch To
                      </button>
                    )}
                  </div>

                  {/* API Key Box */}
                  <div className="rounded-lg border border-slate-800 bg-slate-950/80 p-3">
                    <div className="mb-1.5 flex items-center justify-between text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                      <span className="inline-flex items-center gap-1.5">
                        <KeyRound className="h-3.5 w-3.5 text-amber-400" />
                        Tenant API Key (X-API-Key)
                      </span>
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() =>
                            setRevealedKeys((prev) => ({
                              ...prev,
                              [tenant.id]: !keyRevealed,
                            }))
                          }
                          className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-white"
                          title={keyRevealed ? 'Hide API key' : 'Show API key'}
                        >
                          {keyRevealed ? (
                            <EyeOff className="h-3.5 w-3.5" />
                          ) : (
                            <Eye className="h-3.5 w-3.5" />
                          )}
                        </button>
                        <button
                          type="button"
                          onClick={() => void handleCopyKey(tenant)}
                          className="inline-flex items-center gap-1 rounded bg-slate-800 px-2 py-0.5 text-[11px] font-medium text-slate-200 hover:bg-slate-700"
                        >
                          {copiedId === tenant.id ? (
                            <>
                              <Check className="h-3 w-3 text-emerald-400" />
                              Copied
                            </>
                          ) : (
                            <>
                              <Copy className="h-3 w-3" />
                              Copy
                            </>
                          )}
                        </button>
                      </div>
                    </div>
                    <code className="block break-all font-mono text-xs text-emerald-300">
                      {keyRevealed
                        ? tenant.api_key
                        : `${tenant.api_key.slice(0, 6)}${'•'.repeat(16)}`}
                    </code>
                  </div>

                  {/* Notification Emails */}
                  <div>
                    <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                      <Mail className="h-3.5 w-3.5 text-sky-400" />
                      Admin Notification Emails
                    </div>
                    {tenant.notification_emails && tenant.notification_emails.length > 0 ? (
                      <div className="flex flex-wrap gap-1.5">
                        {tenant.notification_emails.map((email) => (
                          <span
                            key={email}
                            className="rounded-md border border-slate-700 bg-slate-800 px-2.5 py-0.5 font-mono text-xs text-slate-200"
                          >
                            {email}
                          </span>
                        ))}
                      </div>
                    ) : (
                      <p className="text-xs italic text-slate-500">
                        No email recipients configured.
                      </p>
                    )}
                  </div>
                </div>

                {/* Footer */}
                <div className="mt-4 flex items-center justify-between border-t border-slate-800 pt-3 text-xs text-slate-500">
                  <span>Created {formatDateTime(tenant.created_at)}</span>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => openEdit(tenant)}
                      className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-700"
                    >
                      <Edit3 className="h-3.5 w-3.5" />
                      Edit
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleDelete(tenant)}
                      className="rounded-lg border border-red-500/30 bg-red-500/10 p-1.5 text-red-400 hover:bg-red-500/20"
                      title="Delete tenant"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Create / Edit Modal */}
      <Modal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        title={editing ? `Edit Tenant — ${editing.name}` : 'Create New Tenant'}
        subtitle="Configure organization metadata and SMTP alert recipient addresses."
        maxWidthClass="max-w-md"
      >
        <form onSubmit={handleSave} className="space-y-4">
          <div>
            <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
              Organization Name *
            </label>
            <input
              type="text"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Globex Security"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
            />
          </div>

          {!editing && (
            <div>
              <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
                Slug (Optional)
              </label>
              <input
                type="text"
                value={slug}
                onChange={(e) => setSlug(e.target.value)}
                placeholder="globex-security"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-white outline-none focus:border-indigo-500"
              />
            </div>
          )}

          <div>
            <label className="mb-1 block text-xs font-semibold uppercase tracking-wider text-slate-400">
              Admin Notification Emails
            </label>
            <textarea
              rows={3}
              value={emailsText}
              onChange={(e) => setEmailsText(e.target.value)}
              placeholder="security@acme.example.com, soc-lead@acme.example.com"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-white outline-none focus:border-indigo-500"
            />
            <p className="mt-1 text-[11px] text-slate-500">
              Separate multiple email addresses with commas or new lines.
            </p>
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
              {saving ? 'Saving…' : editing ? 'Save Tenant' : 'Create Tenant'}
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
};
