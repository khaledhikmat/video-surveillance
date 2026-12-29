import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ArrowRight,
  Bell,
  Check,
  CheckCheck,
  Mail,
  RefreshCw,
} from 'lucide-react';
import { api } from '../api/client';
import { useApp } from '../context/AppContext';
import type { NotificationItem, PageKey } from '../types';
import { SeverityBadge } from '../components/Badges';
import { formatDateTime, timeAgo } from '../utils/format';

const CATEGORY_OPTIONS = [
  { value: '', label: 'All Categories' },
  { value: 'detection_pending', label: 'Detection Pending' },
  { value: 'camera_failure', label: 'Camera Failure' },
  { value: 'appliance_failure', label: 'Appliance Failure' },
  { value: 'camera_discovered', label: 'Camera Discovered' },
];

function targetPageForNotification(item: NotificationItem): PageKey | null {
  if (item.category === 'detection_pending') return 'reviews';
  if (item.category === 'camera_failure' || item.category === 'camera_discovered') {
    return 'cameras';
  }
  if (item.category === 'appliance_failure') return 'appliances';
  return null;
}

export const NotificationsPage: React.FC = () => {
  const { activeTenant, eventTick, refreshSummary, setActivePage, addToast } = useApp();

  const [items, setItems] = useState<NotificationItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [categoryFilter, setCategoryFilter] = useState('');
  const [unreadOnly, setUnreadOnly] = useState(false);

  const loadNotifications = useCallback(async () => {
    if (!activeTenant) return;
    setLoading(true);
    try {
      const res = await api.listNotifications(activeTenant.id, unreadOnly);
      setItems(res);
    } catch (err) {
      addToast({
        severity: 'warning',
        title: 'Failed to load notifications',
        message: err instanceof Error ? err.message : 'Unable to fetch notification feed.',
      });
    } finally {
      setLoading(false);
    }
  }, [activeTenant, unreadOnly, addToast]);

  useEffect(() => {
    void loadNotifications();
  }, [loadNotifications, eventTick]);

  const filtered = useMemo(() => {
    return items.filter((n) => {
      if (categoryFilter && n.category !== categoryFilter) return false;
      if (unreadOnly && n.read) return false;
      return true;
    });
  }, [items, categoryFilter, unreadOnly]);

  const unreadCount = useMemo(() => items.filter((i) => !i.read).length, [items]);

  const handleMarkRead = async (id: string) => {
    try {
      await api.markNotificationRead(id);
      setItems((prev) => prev.map((n) => (n.id === id ? { ...n, read: true } : n)));
      await refreshSummary();
    } catch (err) {
      addToast({
        severity: 'warning',
        title: 'Failed to mark read',
        message: err instanceof Error ? err.message : 'Action failed.',
      });
    }
  };

  const handleMarkAllRead = async () => {
    if (!activeTenant) return;
    try {
      await api.markAllNotificationsRead(activeTenant.id);
      setItems((prev) => prev.map((n) => ({ ...n, read: true })));
      await refreshSummary();
      addToast({
        severity: 'success',
        title: 'All notifications marked read',
        message: 'Inbox cleared for this tenant.',
      });
    } catch (err) {
      addToast({
        severity: 'warning',
        title: 'Failed to mark all read',
        message: err instanceof Error ? err.message : 'Action failed.',
      });
    }
  };

  if (!activeTenant) {
    return (
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-12 text-center text-slate-400">
        Select a tenant to view notifications.
      </div>
    );
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-white">
            Notifications Center
          </h1>
          <p className="mt-0.5 text-sm text-slate-400">
            Live incident feed for failing cameras, offline appliances, auto-paired devices, and pending threat reviews.
          </p>
        </div>

        <div className="flex items-center gap-2.5">
          <button
            type="button"
            disabled={unreadCount === 0}
            onClick={() => void handleMarkAllRead()}
            className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900 px-3.5 py-2 text-sm font-semibold text-slate-200 hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40"
          >
            <CheckCheck className="h-4 w-4 text-emerald-400" />
            Mark All Read
          </button>
          <button
            type="button"
            onClick={() => void loadNotifications()}
            disabled={loading}
            className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-50"
          >
            <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
          </button>
        </div>
      </div>

      {/* Filters Bar */}
      <div className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
        <div className="flex flex-wrap items-center gap-1.5">
          {CATEGORY_OPTIONS.map((opt) => (
            <button
              key={opt.value}
              type="button"
              onClick={() => setCategoryFilter(opt.value)}
              className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
                categoryFilter === opt.value
                  ? 'bg-indigo-600 text-white'
                  : 'bg-slate-950 text-slate-400 hover:bg-slate-800 hover:text-slate-200'
              }`}
            >
              {opt.label}
            </button>
          ))}
        </div>

        <label className="ml-auto flex cursor-pointer items-center gap-2 text-xs font-medium text-slate-300">
          <input
            type="checkbox"
            checked={unreadOnly}
            onChange={(e) => setUnreadOnly(e.target.checked)}
            className="h-4 w-4 rounded accent-indigo-500"
          />
          Unread only
        </label>
      </div>

      {/* Feed */}
      <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/70">
        {filtered.length === 0 ? (
          <div className="px-6 py-16 text-center">
            <Bell className="mx-auto mb-3 h-10 w-10 text-slate-600" />
            <p className="text-sm font-medium text-slate-300">
              No notifications match your filters
            </p>
            <p className="mt-1 text-xs text-slate-500">
              All clear for {activeTenant.name}.
            </p>
          </div>
        ) : (
          <div className="divide-y divide-slate-800/80">
            {filtered.map((item) => {
              const destPage = targetPageForNotification(item);
              return (
                <div
                  key={item.id}
                  className={`flex flex-wrap items-start justify-between gap-4 px-5 py-4 transition ${
                    !item.read
                      ? 'bg-indigo-500/[0.06] hover:bg-indigo-500/10'
                      : 'hover:bg-slate-800/30'
                  }`}
                >
                  <div className="flex min-w-0 flex-1 items-start gap-3.5">
                    <div className="mt-0.5 shrink-0">
                      <SeverityBadge severity={item.severity} />
                    </div>
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="text-sm font-semibold text-white">
                          {item.title}
                        </h3>
                        <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[10px] text-slate-400">
                          {item.category}
                        </span>
                        {item.email_sent && (
                          <span className="inline-flex items-center gap-1 rounded bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300">
                            <Mail className="h-3 w-3" />
                            Email sent
                          </span>
                        )}
                        {!item.read && (
                          <span className="h-2 w-2 rounded-full bg-indigo-400" />
                        )}
                      </div>
                      <p className="text-xs leading-relaxed text-slate-300">
                        {item.message}
                      </p>
                      <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-500">
                        <span title={formatDateTime(item.created_at)}>
                          {timeAgo(item.created_at)}
                        </span>
                        {item.resource_id && (
                          <span className="font-mono">
                            {item.resource_type || 'resource'}: {item.resource_id}
                          </span>
                        )}
                      </div>
                    </div>
                  </div>

                  <div className="flex items-center gap-2">
                    {destPage && (
                      <button
                        type="button"
                        onClick={() => setActivePage(destPage)}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
                      >
                        Inspect
                        <ArrowRight className="h-3 w-3" />
                      </button>
                    )}
                    {!item.read && (
                      <button
                        type="button"
                        onClick={() => void handleMarkRead(item.id)}
                        className="inline-flex items-center gap-1 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-1.5 text-xs font-semibold text-indigo-200 hover:bg-indigo-500/25"
                      >
                        <Check className="h-3.5 w-3.5" />
                        Mark Read
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
};
