import React from 'react';
import {
  Activity,
  Bell,
  Building2,
  Camera as CameraIcon,
  Cpu,
  LayoutDashboard,
  Radio,
  Server,
  ShieldAlert,
  ShieldCheck,
  Webhook as WebhookIcon,
  WifiOff,
} from 'lucide-react';
import { useApp } from '../context/AppContext';
import type { PageKey } from '../types';
import { ToastContainer } from './ToastContainer';

interface NavItem {
  key: PageKey;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
  badge?: number;
  badgeVariant?: 'critical' | 'amber';
}

export const Layout: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const {
    activePage,
    setActivePage,
    tenants,
    tenantsLoading,
    tenantsError,
    activeTenant,
    setActiveTenantId,
    refreshTenants,
    summary,
    sseState,
  } = useApp();

  const navItems: NavItem[] = [
    { key: 'dashboard', label: 'Dashboard', icon: LayoutDashboard },
    {
      key: 'reviews',
      label: 'Review Queue',
      icon: ShieldAlert,
      badge: summary?.pending_reviews || 0,
      badgeVariant: 'critical',
    },
    { key: 'cameras', label: 'Cameras', icon: CameraIcon },
    { key: 'appliances', label: 'Appliances', icon: Server },
    { key: 'detectors', label: 'Detectors', icon: Cpu },
    { key: 'webhooks', label: 'Webhooks', icon: WebhookIcon },
    {
      key: 'notifications',
      label: 'Notifications',
      icon: Bell,
      badge: summary?.unread_notifications || 0,
      badgeVariant: 'amber',
    },
    { key: 'tenants', label: 'Tenants', icon: Building2 },
  ];

  const sseIndicator = {
    connected: {
      dot: 'bg-emerald-400',
      ring: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300',
      label: 'Live SSE',
      icon: Radio,
    },
    connecting: {
      dot: 'bg-amber-400 animate-pulse',
      ring: 'border-amber-500/30 bg-amber-500/10 text-amber-300',
      label: 'Connecting…',
      icon: Activity,
    },
    disconnected: {
      dot: 'bg-red-400',
      ring: 'border-red-500/30 bg-red-500/10 text-red-300',
      label: 'SSE Offline',
      icon: WifiOff,
    },
  }[sseState];

  const SseIcon = sseIndicator.icon;

  return (
    <div className="flex min-h-screen bg-slate-950 text-slate-100">
      {/* Left Sidebar */}
      <aside className="sticky top-0 flex h-screen w-64 shrink-0 flex-col border-r border-slate-800/90 bg-slate-900/90">
        {/* Brand */}
        <div className="flex items-center gap-3 border-b border-slate-800 px-5 py-4">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-gradient-to-br from-indigo-500 to-cyan-500 shadow-lg shadow-indigo-500/20">
            <ShieldCheck className="h-5 w-5 text-white" />
          </div>
          <div className="min-w-0">
            <div className="truncate text-sm font-bold tracking-tight text-white">
              SentinelVision
            </div>
            <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">
              SOC Control Plane
            </div>
          </div>
        </div>

        {/* Navigation */}
        <nav className="flex-1 space-y-1 overflow-y-auto px-3 py-4">
          {navItems.map((item) => {
            const Icon = item.icon;
            const active = activePage === item.key;
            return (
              <button
                key={item.key}
                type="button"
                onClick={() => setActivePage(item.key)}
                className={`flex w-full items-center justify-between rounded-lg px-3 py-2.5 text-sm font-medium transition ${
                  active
                    ? 'bg-indigo-500/15 text-indigo-200 ring-1 ring-inset ring-indigo-500/40'
                    : 'text-slate-400 hover:bg-slate-800/70 hover:text-slate-100'
                }`}
              >
                <span className="flex items-center gap-3">
                  <Icon
                    className={`h-4 w-4 ${active ? 'text-indigo-400' : 'text-slate-500'}`}
                  />
                  {item.label}
                </span>
                {item.badge && item.badge > 0 ? (
                  <span
                    className={`rounded-full px-2 py-0.5 font-mono text-[11px] font-bold ${
                      item.badgeVariant === 'critical'
                        ? 'bg-red-500 text-white'
                        : 'bg-amber-500/20 text-amber-300 ring-1 ring-amber-500/40'
                    }`}
                  >
                    {item.badge > 99 ? '99+' : item.badge}
                  </span>
                ) : null}
              </button>
            );
          })}
        </nav>

        {/* Bottom Status Footer */}
        <div className="border-t border-slate-800 px-4 py-3 text-[11px] text-slate-500">
          <div className="flex items-center justify-between">
            <span>Tenant Scope</span>
            <span className="truncate font-mono text-slate-300">
              {activeTenant?.slug || 'none'}
            </span>
          </div>
          {summary && (
            <div className="mt-1.5 flex items-center justify-between text-slate-400">
              <span>Fleet Health</span>
              <span className="font-mono">
                {summary.cameras_online}/{summary.cameras_total} cams
              </span>
            </div>
          )}
        </div>
      </aside>

      {/* Main Column */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Top Header Bar */}
        <header className="sticky top-0 z-30 flex h-16 items-center justify-between gap-4 border-b border-slate-800/90 bg-slate-950/90 px-6 backdrop-blur">
          <div className="flex items-center gap-3">
            <label
              htmlFor="tenant-switcher"
              className="text-xs font-semibold uppercase tracking-wider text-slate-400"
            >
              Tenant
            </label>
            <div className="relative">
              <select
                id="tenant-switcher"
                value={activeTenant?.id || ''}
                onChange={(e) => setActiveTenantId(e.target.value)}
                disabled={tenantsLoading || tenants.length === 0}
                className="rounded-lg border border-slate-700 bg-slate-900 py-1.5 pr-8 pl-3 text-sm font-medium text-slate-100 outline-none transition focus:border-indigo-500 focus:ring-2 focus:ring-indigo-500/30 disabled:opacity-50"
              >
                {tenants.length === 0 ? (
                  <option value="">
                    {tenantsLoading ? 'Loading tenants…' : 'No tenants available'}
                  </option>
                ) : (
                  tenants.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name} ({t.slug})
                    </option>
                  ))
                )}
              </select>
            </div>
            {tenantsError && (
              <button
                type="button"
                onClick={() => void refreshTenants()}
                className="rounded-md border border-red-500/40 bg-red-500/10 px-2.5 py-1 text-xs font-medium text-red-300 hover:bg-red-500/20"
              >
                Backend unreachable — Retry
              </button>
            )}
          </div>

          <div className="flex items-center gap-3">
            {/* Live SSE Status Pill */}
            <div
              className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium ${sseIndicator.ring}`}
              title={`Real-time EventSource status: ${sseState}`}
            >
              <span className={`h-2 w-2 rounded-full ${sseIndicator.dot}`} />
              <SseIcon className="h-3.5 w-3.5" />
              <span>{sseIndicator.label}</span>
            </div>

            {/* Notification Bell */}
            <button
              type="button"
              onClick={() => setActivePage('notifications')}
              className="relative flex h-9 w-9 items-center justify-center rounded-lg border border-slate-800 bg-slate-900 text-slate-300 transition hover:border-slate-700 hover:text-white"
              title="View notifications"
              aria-label="Notifications"
            >
              <Bell className="h-4 w-4" />
              {(summary?.unread_notifications || 0) > 0 && (
                <span className="absolute -top-1 -right-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-red-500 px-1 font-mono text-[10px] font-bold text-white shadow">
                  {summary!.unread_notifications > 99
                    ? '99+'
                    : summary!.unread_notifications}
                </span>
              )}
            </button>
          </div>
        </header>

        {/* Page Content */}
        <main className="flex-1 p-6">{children}</main>
      </div>

      <ToastContainer />
    </div>
  );
};
