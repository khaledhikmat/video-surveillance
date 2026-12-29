import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { api, configureApiAuth, DEFAULT_API_KEY } from '../api/client';
import type {
  NotificationSeverity,
  PageKey,
  SSEConnectionState,
  Tenant,
  TenantSummary,
  ToastMessage,
} from '../types';

const TENANT_STORAGE_KEY = 'sentinel_active_tenant_id';

interface AppContextValue {
  activePage: PageKey;
  setActivePage: (page: PageKey) => void;
  tenants: Tenant[];
  tenantsLoading: boolean;
  tenantsError: string | null;
  activeTenant: Tenant | null;
  setActiveTenantId: (tenantId: string) => void;
  refreshTenants: () => Promise<void>;
  summary: TenantSummary | null;
  refreshSummary: () => Promise<void>;
  sseState: SSEConnectionState;
  eventTick: number;
  toasts: ToastMessage[];
  addToast: (toast: Omit<ToastMessage, 'id'>) => void;
  dismissToast: (id: string) => void;
}

const AppContext = createContext<AppContextValue | null>(null);

interface ParsedSSEPayload {
  event?: string;
  type?: string;
  category?: string;
  severity?: NotificationSeverity;
  title?: string;
  message?: string;
  detector_key?: string;
  camera_name?: string;
  data?: Record<string, unknown>;
}

function getToastActionForCategory(category?: string): {
  actionLabel?: string;
  actionPage?: PageKey;
} {
  switch (category) {
    case 'detection_pending':
      return { actionLabel: 'Open Review Queue', actionPage: 'reviews' };
    case 'camera_failure':
    case 'camera_discovered':
      return { actionLabel: 'View Cameras', actionPage: 'cameras' };
    case 'appliance_failure':
      return { actionLabel: 'View Appliances', actionPage: 'appliances' };
    default:
      return { actionLabel: 'Notifications', actionPage: 'notifications' };
  }
}

export const AppProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [activePage, setActivePage] = useState<PageKey>('dashboard');
  const [tenants, setTenants] = useState<Tenant[]>([]);
  const [tenantsLoading, setTenantsLoading] = useState(true);
  const [tenantsError, setTenantsError] = useState<string | null>(null);
  const [selectedTenantId, setSelectedTenantId] = useState<string | null>(() => {
    try {
      return localStorage.getItem(TENANT_STORAGE_KEY);
    } catch {
      return null;
    }
  });
  const [summary, setSummary] = useState<TenantSummary | null>(null);
  const [sseState, setSseState] = useState<SSEConnectionState>('disconnected');
  const [eventTick, setEventTick] = useState(0);
  const [toasts, setToasts] = useState<ToastMessage[]>([]);

  const toastTimersRef = useRef<Map<string, number>>(new Map());

  const dismissToast = useCallback((id: string) => {
    const timer = toastTimersRef.current.get(id);
    if (timer) {
      window.clearTimeout(timer);
      toastTimersRef.current.delete(id);
    }
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const addToast = useCallback(
    (toast: Omit<ToastMessage, 'id'>) => {
      const id = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
      setToasts((prev) => [{ ...toast, id }, ...prev].slice(0, 5));
      const duration = toast.severity === 'critical' ? 9000 : 6000;
      const timer = window.setTimeout(() => {
        dismissToast(id);
      }, duration);
      toastTimersRef.current.set(id, timer);
    },
    [dismissToast]
  );

  useEffect(() => {
    const timers = toastTimersRef.current;
    return () => {
      timers.forEach((timer) => window.clearTimeout(timer));
      timers.clear();
    };
  }, []);

  const activeTenant = useMemo(() => {
    if (!tenants.length) return null;
    return tenants.find((t) => t.id === selectedTenantId) || tenants[0];
  }, [tenants, selectedTenantId]);

  const setActiveTenantId = useCallback((tenantId: string) => {
    setSelectedTenantId(tenantId);
    try {
      localStorage.setItem(TENANT_STORAGE_KEY, tenantId);
    } catch {
      // ignore storage errors
    }
  }, []);

  // Keep API auth headers synced with active tenant & configured key
  useEffect(() => {
    configureApiAuth({
      apiKey: DEFAULT_API_KEY,
      tenantId: activeTenant?.id ?? null,
    });
  }, [activeTenant]);

  const refreshTenants = useCallback(async () => {
    setTenantsLoading(true);
    setTenantsError(null);
    try {
      configureApiAuth({ apiKey: DEFAULT_API_KEY });
      const data = await api.listTenants();
      setTenants(data);
      if (data.length > 0) {
        setSelectedTenantId((prev) => {
          const exists = prev && data.some((t) => t.id === prev);
          const next = exists ? prev : data[0].id;
          try {
            localStorage.setItem(TENANT_STORAGE_KEY, next);
          } catch {
            // ignore
          }
          return next;
        });
      }
    } catch (err) {
      setTenantsError(err instanceof Error ? err.message : 'Failed to load tenants');
    } finally {
      setTenantsLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshTenants();
  }, [refreshTenants]);

  const refreshSummary = useCallback(async () => {
    if (!activeTenant) {
      setSummary(null);
      return;
    }
    try {
      const data = await api.getTenantSummary(activeTenant.id);
      setSummary(data);
    } catch {
      // summary endpoint might temporarily fail if backend is restarting
    }
  }, [activeTenant]);

  useEffect(() => {
    void refreshSummary();
    if (!activeTenant) return;
    const interval = window.setInterval(() => {
      void refreshSummary();
    }, 15000);
    return () => window.clearInterval(interval);
  }, [activeTenant, refreshSummary]);

  // Real-time Server-Sent Events subscription per active tenant
  useEffect(() => {
    if (!activeTenant) {
      setSseState('disconnected');
      return;
    }

    let es: EventSource | null = null;
    let reconnectTimer: number | null = null;
    let closed = false;

    const handleIncomingEvent = (eventType: string, rawData: string) => {
      let parsed: ParsedSSEPayload = {};
      try {
        parsed = JSON.parse(rawData) as ParsedSSEPayload;
      } catch {
        // non-JSON ping/keepalive payload
        return;
      }

      const category =
        parsed.category ||
        (eventType !== 'message' ? eventType : parsed.event || parsed.type);

      if (!category || category === 'ping' || category === 'heartbeat' || category === 'connected') {
        return;
      }

      setEventTick((t) => t + 1);
      void refreshSummary();

      const notableCategories = new Set([
        'detection_pending',
        'camera_failure',
        'appliance_failure',
        'camera_discovered',
      ]);

      if (notableCategories.has(category)) {
        const defaultSeverity: NotificationSeverity =
          category === 'detection_pending' ||
          category === 'camera_failure' ||
          category === 'appliance_failure'
            ? 'critical'
            : 'info';

        const defaultTitles: Record<string, string> = {
          detection_pending: 'New Detection Pending Review',
          camera_failure: 'Camera Failure Detected',
          appliance_failure: 'Appliance Offline',
          camera_discovered: 'New Camera Auto-Discovered',
        };

        const action = getToastActionForCategory(category);
        addToast({
          severity: parsed.severity || defaultSeverity,
          category,
          title: parsed.title || defaultTitles[category] || 'System Event',
          message:
            parsed.message ||
            (parsed.detector_key
              ? `Detector "${parsed.detector_key}" triggered on ${parsed.camera_name || 'camera'}.`
              : 'Live event received from control plane.'),
          ...action,
        });
      }
    };

    const connect = () => {
      if (closed) return;
      setSseState('connecting');
      const url = api.getEventsUrl(activeTenant.id);
      es = new EventSource(url);

      es.onopen = () => {
        if (!closed) {
          setSseState('connected');
        }
      };

      es.onmessage = (ev) => {
        handleIncomingEvent('message', ev.data);
      };

      const namedEvents = [
        'notification',
        'detection_pending',
        'camera_failure',
        'appliance_failure',
        'camera_discovered',
        'camera_updated',
        'detection_reviewed',
      ];
      for (const evtName of namedEvents) {
        es.addEventListener(evtName, (ev) => {
          const msgEv = ev as MessageEvent<string>;
          handleIncomingEvent(evtName, msgEv.data);
        });
      }

      es.onerror = () => {
        if (closed) return;
        setSseState('disconnected');
        es?.close();
        reconnectTimer = window.setTimeout(connect, 4000);
      };
    };

    connect();

    return () => {
      closed = true;
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      es?.close();
    };
  }, [activeTenant, addToast, refreshSummary]);

  const value = useMemo<AppContextValue>(
    () => ({
      activePage,
      setActivePage,
      tenants,
      tenantsLoading,
      tenantsError,
      activeTenant,
      setActiveTenantId,
      refreshTenants,
      summary,
      refreshSummary,
      sseState,
      eventTick,
      toasts,
      addToast,
      dismissToast,
    }),
    [
      activePage,
      tenants,
      tenantsLoading,
      tenantsError,
      activeTenant,
      setActiveTenantId,
      refreshTenants,
      summary,
      refreshSummary,
      sseState,
      eventTick,
      toasts,
      addToast,
      dismissToast,
    ]
  );

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
};

export function useApp(): AppContextValue {
  const ctx = useContext(AppContext);
  if (!ctx) {
    throw new Error('useApp must be used inside AppProvider');
  }
  return ctx;
}
