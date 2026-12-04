import React, { useEffect, useRef, useState } from "react";
import { t } from "../i18n/ru";

/* ---------- primitives ---------- */

export function Badge({ tone = "muted", children }: {
  tone?: "ok" | "warn" | "err" | "info" | "muted" | "accent";
  children: React.ReactNode;
}) {
  return <span className={`cc-badge cc-badge-${tone}`}>{children}</span>;
}

export function PageHeader({ title, subtitle, actions }: {
  title: string; subtitle?: string; actions?: React.ReactNode;
}) {
  return (
    <div className="cc-page-header">
      <div>
        <h1 className="cc-h1">{title}</h1>
        {subtitle && <p className="cc-muted cc-small">{subtitle}</p>}
      </div>
      {actions && <div className="cc-row">{actions}</div>}
    </div>
  );
}

export function SectionCard({ title, subtitle, actions, children,
  padded = true }: {
  title?: React.ReactNode; subtitle?: React.ReactNode;
  actions?: React.ReactNode; children: React.ReactNode; padded?: boolean;
}) {
  return (
    <section className="cc-card">
      {(title || actions) && (
        <header className="cc-card-head">
          <div>
            {title && <h2 className="cc-h2">{title}</h2>}
            {subtitle && <p className="cc-muted cc-small">{subtitle}</p>}
          </div>
          {actions && <div className="cc-row">{actions}</div>}
        </header>
      )}
      <div className={padded ? "cc-card-body" : ""}>{children}</div>
    </section>
  );
}

export function StatCard({ label, value, hint, tone, onClick }: {
  label: string; value: React.ReactNode; hint?: string;
  tone?: "ok" | "warn" | "err" | "info" | "muted"; onClick?: () => void;
}) {
  return (
    <button type="button" className={`cc-stat ${onClick ? "cc-stat-click" : ""}`}
      onClick={onClick} disabled={!onClick}>
      <span className="cc-stat-label">{label}</span>
      <span className={`cc-stat-value ${tone ? `cc-tone-${tone}` : ""}`}>
        {value ?? t("common.unavailable")}
      </span>
      {hint && <span className="cc-muted cc-small">{hint}</span>}
    </button>
  );
}

/* ---------- states ---------- */

export function LoadingState({ label }: { label?: string }) {
  return <div className="cc-state cc-muted" role="status">{label ?? t("state.loading")}</div>;
}

export function EmptyState({ title, hint, action }: {
  title?: string; hint?: string; action?: React.ReactNode;
}) {
  return (
    <div className="cc-state">
      <div className="cc-state-title">{title ?? t("state.empty")}</div>
      {hint && <div className="cc-muted cc-small">{hint}</div>}
      {action}
    </div>
  );
}

export function ErrorState({ message, onRetry }: {
  message?: string; onRetry?: () => void;
}) {
  return (
    <div className="cc-state cc-state-err" role="alert">
      <div className="cc-state-title">{t("state.error")}</div>
      {message && <div className="cc-small">{message}</div>}
      {onRetry && <button className="btn secondary cc-mt" onClick={onRetry}>{t("common.retry")}</button>}
    </div>
  );
}

export function AccessDenied({ what }: { what?: string }) {
  return (
    <div className="cc-state">
      <div className="cc-state-title">{t("auth.denied")}</div>
      <div className="cc-muted cc-small">{t("auth.deniedHint")}</div>
      {what && <div className="cc-muted cc-small mono">{what}</div>}
    </div>
  );
}

export function Skeleton({ rows = 4 }: { rows?: number }) {
  return (
    <div className="cc-skel" aria-hidden>
      {Array.from({ length: rows }, (_, i) => <div key={i} className="cc-skel-row" />)}
    </div>
  );
}

/* ---------- overlay primitives ---------- */

export function Tooltip({ content, children }: {
  content: React.ReactNode; children: React.ReactElement;
}) {
  const [show, setShow] = useState(false);
  return (
    <span className="cc-tip-wrap"
      onMouseEnter={() => setShow(true)} onMouseLeave={() => setShow(false)}
      onFocus={() => setShow(true)} onBlur={() => setShow(false)}>
      {children}
      {show && <span className="cc-tip" role="tooltip">{content}</span>}
    </span>
  );
}

export function Modal({ open, onClose, title, children, footer, wide }: {
  open: boolean; onClose: () => void; title?: React.ReactNode;
  children: React.ReactNode; footer?: React.ReactNode; wide?: boolean;
}) {
  useEffect(() => {
    if (!open) return;
    const h = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("keydown", h);
    return () => document.removeEventListener("keydown", h);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="cc-overlay" onClick={onClose}>
      <div className={`cc-modal ${wide ? "cc-modal-wide" : ""}`}
        role="dialog" aria-modal onClick={e => e.stopPropagation()}>
        {title && <div className="cc-modal-head"><h3 className="cc-h2">{title}</h3>
          <button className="cc-icon-btn" onClick={onClose} aria-label="close">×</button></div>}
        <div className="cc-modal-body">{children}</div>
        {footer && <div className="cc-modal-foot">{footer}</div>}
      </div>
    </div>
  );
}

export function Drawer({ open, onClose, title, children, side = "right" }: {
  open: boolean; onClose: () => void; title?: React.ReactNode;
  children: React.ReactNode; side?: "left" | "right";
}) {
  useEffect(() => {
    if (!open) return;
    const h = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("keydown", h);
    return () => document.removeEventListener("keydown", h);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="cc-overlay" onClick={onClose}>
      <aside className={`cc-drawer cc-drawer-${side}`} role="dialog" aria-modal
        onClick={e => e.stopPropagation()}>
        <header className="cc-card-head">
          <h3 className="cc-h2">{title}</h3>
          <button className="cc-icon-btn" onClick={onClose} aria-label="close">×</button>
        </header>
        <div className="cc-drawer-body">{children}</div>
      </aside>
    </div>
  );
}

export function ConfirmDialog({ open, onClose, onConfirm, title, message,
  confirmLabel, danger }: {
  open: boolean; onClose: () => void; onConfirm: () => void;
  title: string; message?: React.ReactNode;
  confirmLabel?: string; danger?: boolean;
}) {
  return (
    <Modal open={open} onClose={onClose} title={title}
      footer={<>
        <button className="btn secondary" onClick={onClose}>{t("common.cancel")}</button>
        <button className={`btn ${danger ? "danger" : ""}`} onClick={() => { onConfirm(); onClose(); }}>
          {confirmLabel ?? t("common.confirm")}
        </button>
      </>}>
      <div className="cc-small">{message}</div>
    </Modal>
  );
}

/* ---------- data display ---------- */

export function Tabs({ tabs, active, onChange }: {
  tabs: { id: string; label: React.ReactNode }[];
  active: string; onChange: (id: string) => void;
}) {
  return (
    <div className="cc-tabs" role="tablist">
      {tabs.map(tb => (
        <button key={tb.id} role="tab" aria-selected={active === tb.id}
          className={`cc-tab ${active === tb.id ? "cc-tab-active" : ""}`}
          onClick={() => onChange(tb.id)}>{tb.label}</button>
      ))}
    </div>
  );
}

export function DataTable({ columns, rows, keyOf, empty, onRowClick,
  dense }: {
  columns: { key: string; label: React.ReactNode; align?: "right" | "left";
    render?: (row: any) => React.ReactNode }[];
  rows: any[]; keyOf?: (row: any) => string;
  empty?: React.ReactNode; onRowClick?: (row: any) => void;
  dense?: boolean;
}) {
  if (!rows.length) return <>{empty ?? <EmptyState />}</>;
  return (
    <div className="cc-table-wrap">
      <table className={`cc-table ${dense ? "cc-table-dense" : ""}`}>
        <thead><tr>{columns.map(c =>
          <th key={c.key} style={c.align === "right" ? { textAlign: "right" } : undefined}>
            {c.label}</th>)}</tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={keyOf ? keyOf(r) : i}
              className={onRowClick ? "cc-row-click" : undefined}
              onClick={onRowClick ? () => onRowClick(r) : undefined}>
              {columns.map(c => (
                <td key={c.key} style={c.align === "right" ? { textAlign: "right" } : undefined}>
                  {c.render ? c.render(r) : String(r[c.key] ?? "—")}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Pagination({ page, pages, total, onPage, pageSize, onPageSize }: {
  page: number; pages: number; total?: number;
  onPage: (p: number) => void; pageSize?: number; onPageSize?: (n: number) => void;
}) {
  if (pages <= 1 && !onPageSize) return null;
  return (
    <div className="cc-pager">
      <span className="cc-muted cc-small">
        {total != null ? `Всего: ${total}` : `Стр. ${page + 1}/${Math.max(pages, 1)}`}
      </span>
      <div className="cc-row">
        {onPageSize && (
          <select value={pageSize} onChange={e => onPageSize(+e.target.value)}>
            {[10, 25, 50, 100].map(n => <option key={n} value={n}>{n}</option>)}
          </select>
        )}
        <button className="btn secondary" disabled={page <= 0} onClick={() => onPage(page - 1)}>←</button>
        <button className="btn secondary" disabled={page >= pages - 1} onClick={() => onPage(page + 1)}>→</button>
      </div>
    </div>
  );
}

export function SearchInput({ value, onChange, placeholder, onEnter }: {
  value: string; onChange: (v: string) => void;
  placeholder?: string; onEnter?: () => void;
}) {
  return (
    <input className="cc-input cc-search" value={value}
      placeholder={placeholder ?? t("common.search")}
      onChange={e => onChange(e.target.value)}
      onKeyDown={e => { if (e.key === "Enter") onEnter?.(); }} />
  );
}

export function Select({ value, onChange, options, placeholder }: {
  value: string; onChange: (v: string) => void;
  options: { value: string; label: string }[]; placeholder?: string;
}) {
  return (
    <select className="cc-input" value={value} onChange={e => onChange(e.target.value)}>
      {placeholder != null && <option value="">{placeholder}</option>}
      {options.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>
  );
}

export function DateRange({ from, to, onChange }: {
  from: string; to: string; onChange: (f: string, t: string) => void;
}) {
  return (
    <div className="cc-row">
      <input type="date" className="cc-input" value={from}
        onChange={e => onChange(e.target.value, to)} />
      <span className="cc-muted">—</span>
      <input type="date" className="cc-input" value={to}
        onChange={e => onChange(from, e.target.value)} />
    </div>
  );
}

/* ---------- composite ---------- */

export function CopyButton({ value, label }: { value: string; label?: string }) {
  const [ok, setOk] = useState(false);
  return (
    <button type="button" className="cc-copy" title={label ?? value}
      onClick={() => {
        navigator.clipboard?.writeText(value).then(() => {
          setOk(true); setTimeout(() => setOk(false), 1200);
        }).catch(() => {});
      }}>
      {ok ? t("common.copied") : "⧉"}
    </button>
  );
}

export function IdText({ value }: { value: string | number | null | undefined }) {
  if (value == null || value === "") return <span className="cc-muted">—</span>;
  const s = String(value);
  return (
    <span className="cc-id">
      <span className="mono">{s}</span>
      <CopyButton value={s} />
    </span>
  );
}

export function Avatar({ src, name, size = 32 }: {
  src?: string | null; name?: string; size?: number;
}) {
  const [err, setErr] = useState(false);
  const letter = (name || "?").replace(/^./, c => c.toUpperCase());
  if (src && !err) {
    return <img className="cc-avatar" src={src} alt={name ?? ""}
      style={{ width: size, height: size }} onError={() => setErr(true)} />;
  }
  return (
    <span className="cc-avatar cc-avatar-fallback"
      style={{ width: size, height: size, fontSize: size * 0.45 }}>
      {letter}
    </span>
  );
}

export function Timeline({ items }: { items: {
  id: string; title: React.ReactNode; subtitle?: React.ReactNode;
  time?: string; tone?: "ok" | "warn" | "err" | "info" | "muted";
}[] }) {
  if (!items.length) return <EmptyState />;
  return (
    <ol className="cc-timeline">
      {items.map(it => (
        <li key={it.id} className="cc-tl-item">
          <span className={`cc-tl-dot cc-tl-${it.tone ?? "muted"}`} />
          <div className="cc-tl-body">
            <div className="cc-tl-title">{it.title}</div>
            {it.subtitle && <div className="cc-muted cc-small">{it.subtitle}</div>}
          </div>
          {it.time && <span className="cc-muted cc-small cc-tl-time">{it.time}</span>}
        </li>
      ))}
    </ol>
  );
}

export function Toast({ message, tone = "info", onDone }: {
  message: string | null; tone?: "ok" | "warn" | "err" | "info";
  onDone: () => void;
}) {
  useEffect(() => {
    if (!message) return;
    const id = setTimeout(onDone, 3500);
    return () => clearTimeout(id);
  }, [message, onDone]);
  if (!message) return null;
  return <div className={`cc-toast cc-toast-${tone}`} role="status">{message}</div>;
}

export function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const id = setTimeout(() => setV(value), ms);
    return () => clearTimeout(id);
  }, [value, ms]);
  return v;
}

export function useAsync<T>(fn: () => Promise<T>, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const seq = useRef(0);
  const reload = () => {
    const my = ++seq.current;
    setLoading(true); setError(null);
    fn().then(d => { if (my === seq.current) { setData(d); setLoading(false); } })
      .catch(e => { if (my === seq.current) { setError(String(e?.message ?? e)); setLoading(false); } });
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(reload, deps);
  return { data, error, loading, reload };
}
