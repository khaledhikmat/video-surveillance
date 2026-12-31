import React from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Flame,
  Info,
  PauseCircle,
  ShieldAlert,
  Users,
  XCircle,
  Zap,
} from 'lucide-react';
import type {
  ApplianceRole,
  DetectionStatus,
  NotificationSeverity,
} from '../types';
import { formatDetectorLabel } from '../utils/format';

export const StatusBadge: React.FC<{ status: string; className?: string }> = ({
  status,
  className = '',
}) => {
  const normalized = status.toLowerCase();
  let styles = 'bg-slate-800 text-slate-300 border-slate-700';
  let dot = 'bg-slate-400';

  if (normalized === 'online' || normalized === 'confirmed' || normalized === 'success' || normalized === 'enabled') {
    styles = 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40';
    dot = 'bg-emerald-400';
  } else if (normalized === 'failing' || normalized === 'offline' || normalized === 'failed' || normalized === 'critical') {
    styles = 'bg-red-500/15 text-red-300 border-red-500/40';
    dot = 'bg-red-400 animate-pulse';
  } else if (normalized === 'degraded' || normalized === 'pending_review' || normalized === 'warning') {
    styles = 'bg-amber-500/15 text-amber-300 border-amber-500/40';
    dot = 'bg-amber-400';
  } else if (normalized === 'paused') {
    styles = 'bg-indigo-500/15 text-indigo-300 border-indigo-500/40';
    dot = 'bg-indigo-400';
  } else if (normalized === 'unassigned') {
    styles = 'bg-violet-500/15 text-violet-300 border-violet-500/40';
    dot = 'bg-violet-400';
  } else if (normalized === 'dismissed' || normalized === 'disabled') {
    styles = 'bg-slate-800/90 text-slate-400 border-slate-700';
    dot = 'bg-slate-500';
  }

  const label = normalized.replace(/_/g, ' ');

  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-semibold capitalize tracking-wide ${styles} ${className}`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${dot}`} />
      {label}
    </span>
  );
};

export const SeverityBadge: React.FC<{ severity: NotificationSeverity }> = ({ severity }) => {
  if (severity === 'critical') {
    return (
      <span className="inline-flex items-center gap-1 rounded-md border border-red-500/40 bg-red-500/15 px-2 py-0.5 text-xs font-semibold uppercase tracking-wider text-red-300">
        <ShieldAlert className="h-3.5 w-3.5" />
        Critical
      </span>
    );
  }
  if (severity === 'warning') {
    return (
      <span className="inline-flex items-center gap-1 rounded-md border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-xs font-semibold uppercase tracking-wider text-amber-300">
        <AlertTriangle className="h-3.5 w-3.5" />
        Warning
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-md border border-sky-500/40 bg-sky-500/15 px-2 py-0.5 text-xs font-semibold uppercase tracking-wider text-sky-300">
      <Info className="h-3.5 w-3.5" />
      Info
    </span>
  );
};

export const DetectorBadge: React.FC<{
  detectorKey: string;
  threshold?: number | null;
  size?: 'sm' | 'md';
}> = ({ detectorKey, threshold, size = 'sm' }) => {
  const key = detectorKey.toLowerCase();
  let styles = 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200';
  let Icon = Zap;

  if (key === 'firearm' || key.includes('weapon') || key.includes('gun')) {
    styles = 'border-red-500/45 bg-red-500/15 text-red-200';
    Icon = ShieldAlert;
  } else if (key === 'fire' || key.includes('smoke') || key.includes('flame')) {
    styles = 'border-amber-500/45 bg-amber-500/15 text-amber-200';
    Icon = Flame;
  } else if (key === 'crowd' || key.includes('person') || key.includes('intrusion')) {
    styles = 'border-indigo-500/45 bg-indigo-500/15 text-indigo-200';
    Icon = Users;
  }

  const padding = size === 'md' ? 'px-3 py-1 text-xs' : 'px-2 py-0.5 text-[11px]';

  return (
    <span
      className={`inline-flex items-center gap-1 rounded-md border font-semibold ${styles} ${padding}`}
    >
      <Icon className={size === 'md' ? 'h-3.5 w-3.5' : 'h-3 w-3'} />
      <span>{formatDetectorLabel(detectorKey)}</span>
      {typeof threshold === 'number' && (
        <span className="ml-0.5 font-mono text-[10px] opacity-75">
          ≥{Math.round(threshold * 100)}%
        </span>
      )}
    </span>
  );
};

export const RoleBadge: React.FC<{ role: ApplianceRole }> = ({ role }) => {
  const styles: Record<ApplianceRole, string> = {
    worker: 'border-sky-500/40 bg-sky-500/15 text-sky-300',
    manager: 'border-violet-500/40 bg-violet-500/15 text-violet-300',
    hybrid: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300',
  };
  return (
    <span
      className={`inline-flex items-center rounded-md border px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wider ${styles[role] || styles.worker}`}
    >
      {role}
    </span>
  );
};

export const DetectionStatusPill: React.FC<{ status: DetectionStatus }> = ({ status }) => {
  if (status === 'confirmed') {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-red-500/40 bg-red-500/15 px-2.5 py-0.5 text-xs font-semibold text-red-300">
        <CheckCircle2 className="h-3.5 w-3.5" />
        Confirmed Alert
      </span>
    );
  }
  if (status === 'dismissed') {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-slate-700 bg-slate-800 px-2.5 py-0.5 text-xs font-semibold text-slate-400">
        <XCircle className="h-3.5 w-3.5" />
        Dismissed
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/40 bg-amber-500/15 px-2.5 py-0.5 text-xs font-semibold text-amber-300">
      <PauseCircle className="h-3.5 w-3.5 animate-pulse" />
      Pending Review
    </span>
  );
};

export const ConfidenceBar: React.FC<{ confidence: number }> = ({ confidence }) => {
  const pct = Math.max(0, Math.min(100, Math.round(confidence * 100)));
  const color =
    pct >= 85
      ? 'bg-red-500'
      : pct >= 70
        ? 'bg-amber-500'
        : 'bg-sky-500';
  return (
    <div className="flex items-center gap-2.5">
      <div className="h-2 flex-1 overflow-hidden rounded-full bg-slate-800">
        <div
          className={`h-full rounded-full transition-all ${color}`}
          style={{ width: `${pct}%` }}
        />
      </div>
      <span className="font-mono text-xs font-semibold text-slate-200">{pct}%</span>
    </div>
  );
};
