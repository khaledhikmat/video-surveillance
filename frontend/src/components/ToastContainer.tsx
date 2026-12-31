import React from 'react';
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Info,
  ShieldAlert,
  X,
} from 'lucide-react';
import { useApp } from '../context/AppContext';

export const ToastContainer: React.FC = () => {
  const { toasts, dismissToast, setActivePage } = useApp();

  if (toasts.length === 0) return null;

  return (
    <div className="pointer-events-none fixed right-4 bottom-4 z-50 flex w-full max-w-sm flex-col gap-2.5">
      {toasts.map((toast) => {
        const styleMap = {
          critical: {
            border: 'border-red-500/50 bg-slate-900/95',
            icon: <ShieldAlert className="h-5 w-5 shrink-0 text-red-400" />,
          },
          warning: {
            border: 'border-amber-500/50 bg-slate-900/95',
            icon: <AlertTriangle className="h-5 w-5 shrink-0 text-amber-400" />,
          },
          success: {
            border: 'border-emerald-500/50 bg-slate-900/95',
            icon: <CheckCircle2 className="h-5 w-5 shrink-0 text-emerald-400" />,
          },
          info: {
            border: 'border-sky-500/50 bg-slate-900/95',
            icon: <Info className="h-5 w-5 shrink-0 text-sky-400" />,
          },
        }[toast.severity];

        return (
          <div
            key={toast.id}
            className={`animate-toast-in pointer-events-auto flex items-start gap-3 rounded-xl border p-3.5 shadow-xl shadow-black/50 backdrop-blur ${styleMap.border}`}
          >
            <div className="mt-0.5">{styleMap.icon}</div>
            <div className="min-w-0 flex-1">
              <p className="text-sm font-semibold text-slate-100">{toast.title}</p>
              <p className="mt-0.5 text-xs leading-relaxed text-slate-300">
                {toast.message}
              </p>
              {toast.actionLabel && toast.actionPage && (
                <button
                  type="button"
                  onClick={() => {
                    setActivePage(toast.actionPage!);
                    dismissToast(toast.id);
                  }}
                  className="mt-2 inline-flex items-center gap-1 text-xs font-semibold text-indigo-400 hover:text-indigo-300"
                >
                  {toast.actionLabel}
                  <ArrowRight className="h-3 w-3" />
                </button>
              )}
            </div>
            <button
              type="button"
              onClick={() => dismissToast(toast.id)}
              className="rounded p-1 text-slate-500 hover:bg-slate-800 hover:text-slate-200"
              aria-label="Dismiss notification"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        );
      })}
    </div>
  );
};
