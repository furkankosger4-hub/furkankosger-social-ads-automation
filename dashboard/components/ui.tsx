"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";

import { api, ApiError } from "@/lib/api";
import { STATUS_TR } from "@/lib/format";

export function useApi<T>(path: string | null, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const load = useCallback(async () => {
    if (!path) return;
    setLoading(true);
    try {
      setData(await api<T>(path));
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, ...deps]);
  useEffect(() => {
    void load();
  }, [load]);
  return { data, error, loading, reload: load, setData };
}

const TONE: Record<string, string> = {
  active: "ok", executed: "ok", published: "ok", approved: "ok", auto_replied: "ok", resolved: "ok", success: "ok",
  simulated: "info", scheduled: "info", pending: "warn", pending_approval: "warn", paused: "muted",
  escalated: "danger", failed: "danger", execution_failed: "danger", rejected: "muted", expired: "muted",
  blocked: "danger", failure: "danger", high: "danger", critical: "danger", medium: "warn", low: "info",
  hidden: "muted", ignored: "muted", cancelled: "muted", publishing: "info", queued_for_approval: "warn",
};

export function Badge({ value, label }: { value: string; label?: string }) {
  return (
    <span className={`badge badge-${TONE[value] ?? "muted"}`} data-status={value}>
      {label ?? STATUS_TR[value] ?? value}
    </span>
  );
}

export function Card({ title, children, actions }: { title?: ReactNode; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="card">
      {(title || actions) && (
        <header className="card-head">
          {title && <h2>{title}</h2>}
          {actions && <div className="card-actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

export function ErrorBox({ error }: { error: string | null }) {
  if (!error) return null;
  return (
    <div className="error" role="alert">
      {error}
    </div>
  );
}

export function Loading({ show }: { show: boolean }) {
  return show ? <p className="muted">Yükleniyor…</p> : null;
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>;
}

export function Stat({ label, value, hint, tone }: { label: string; value: ReactNode; hint?: ReactNode; tone?: string }) {
  return (
    <div className={`stat ${tone ? `stat-${tone}` : ""}`}>
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value}</div>
      {hint && <div className="stat-hint">{hint}</div>}
    </div>
  );
}

export function Meter({ value, max, label }: { value: number; max: number; label: string }) {
  const pct = max > 0 ? Math.min(100, (value / max) * 100) : 0;
  const tone = pct >= 95 ? "danger" : pct >= 80 ? "warn" : "ok";
  return (
    <div className="meter" aria-label={label}>
      <div className={`meter-fill meter-${tone}`} style={{ width: `${pct}%` }} />
    </div>
  );
}
