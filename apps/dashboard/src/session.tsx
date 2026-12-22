import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ApiClient, type Me } from "./api";

// The API key lives in sessionStorage: it survives a reload but is cleared
// when the tab closes, and it is never written to localStorage.
const STORAGE_KEY = "spindlesage.apiKey";

interface Session {
  client: ApiClient;
  me: Me;
  can: (permission: string) => boolean;
  signOut: () => void;
}

const SessionContext = createContext<Session | null>(null);

export function readStoredKey(): string | null {
  try {
    return sessionStorage.getItem(STORAGE_KEY);
  } catch {
    return null;
  }
}

export function storeKey(key: string | null): void {
  try {
    if (key) sessionStorage.setItem(STORAGE_KEY, key);
    else sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    // Storage unavailable (private mode); the session just won't survive a reload.
  }
}

export function SessionProvider({
  client,
  me,
  onSignOut,
  children,
}: {
  client: ApiClient;
  me: Me;
  onSignOut: () => void;
  children: ReactNode;
}) {
  const can = useCallback((permission: string) => me.permissions.includes(permission), [me]);
  const value = useMemo(() => ({ client, me, can, signOut: onSignOut }), [client, me, can, onSignOut]);
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error("useSession must be used inside SessionProvider");
  return session;
}

interface PollState<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
  /** When the request that brought `data` was sent (ms), so `data` is no older than this. */
  updatedAt: number | null;
}

const NOTHING_YET = { data: null, error: null, loading: true, updatedAt: null };

/**
 * Load data now and every `intervalMs` (0 disables refresh). `key` identifies
 * what is being loaded; when it changes the data is reset and loaded again.
 */
export function usePolling<T>(load: () => Promise<T>, key: string, intervalMs = 15000) {
  const [state, setState] = useState<PollState<T>>(NOTHING_YET);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    setState(NOTHING_YET);
  }, [key]);

  useEffect(() => {
    let cancelled = false;
    let newest = 0;
    const run = () => {
      const sent = Date.now();
      load()
        .then((data) => {
          if (cancelled || sent < newest) return; // a slow old reply must not replace a newer one
          newest = sent;
          setState({ data, error: null, loading: false, updatedAt: sent });
        })
        .catch((err: Error) => {
          if (!cancelled) setState((s) => ({ ...s, error: err.message, loading: false }));
        });
    };
    run();
    const timer = intervalMs > 0 ? window.setInterval(run, intervalMs) : undefined;
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearInterval(timer);
    };
    // `load` is recreated each render; `key` and `tick` decide when to refetch.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, tick, intervalMs]);

  return { ...state, reload };
}

/** True once nothing newer than `limitMs` has arrived, also when the first reply never comes. */
export function useStale(updatedAt: number | null, limitMs = 15000): boolean {
  const opened = useRef(Date.now());
  const [stale, setStale] = useState(false);
  useEffect(() => {
    const left = (updatedAt ?? opened.current) + limitMs - Date.now();
    setStale(left <= 0);
    if (left <= 0) return;
    const timer = window.setTimeout(() => setStale(true), left);
    return () => window.clearTimeout(timer);
  }, [updatedAt, limitMs]);
  return stale;
}
