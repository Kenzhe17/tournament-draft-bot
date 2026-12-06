import { useCallback, useEffect, useMemo, useState } from "react";
import { api, loginUrl, logoutUrl } from "./api";
import {
  NAV_GROUPS, UNSUPPORTED, isSectionAllowed, parseHash,
  setPanelMe, visibleGroups, type Me,
} from "./nav";
import { t } from "./i18n/ru";
import {
  Avatar, Badge, Drawer, LoadingState, AccessDenied,
} from "./components/ui";
import Dashboard from "./pages/Dashboard";
import Settings from "./pages/Settings";
import Shop from "./pages/Shop";
import Games from "./pages/Games";
import Players from "./pages/Players";
import Audit from "./pages/Audit";
import StatusPage from "./pages/Status";
import Tournaments from "./pages/Tournaments";
import Matchmaking from "./pages/Matchmaking";
import Moderation from "./pages/Moderation";
import Economy from "./pages/Economy";
import EconomyCenter from "./pages/EconomyCenter";
import DiscordSettings from "./pages/DiscordSettings";
import Design from "./pages/Design";
import EventContent from "./pages/EventContent";
import QuizLibrary from "./pages/QuizLibrary";
import QuizReview from "./pages/QuizReview";
import "./tokens.css";
import "./style.css";

function hashHref(section: string, rest: string[] = []) {
  return `#/${[section, ...rest].join("/")}`;
}

function useHashRoute() {
  const [hash, setHash] = useState(() => window.location.hash);
  useEffect(() => {
    const on = () => setHash(window.location.hash);
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return parseHash(hash);
}

export default function App() {
  const [me, setMe] = useState<Me | null>(null);
  const [authChecked, setAuthChecked] = useState(false);
  const [collapsed, setCollapsed] = useState(
    () => localStorage.getItem("cc.sidebar") === "0");
  const [mobileOpen, setMobileOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [health, setHealth] = useState<string>("unknown");
  const route = useHashRoute();
  const { section } = route;

  useEffect(() => {
    api.me().then(m => { setPanelMe(m); setMe(m); })
      .catch(() => { setPanelMe(null); setMe(null); })
      .finally(() => setAuthChecked(true));
  }, []);

  // bounded health polling (30s), cancelled on unmount
  useEffect(() => {
    if (!me) return;
    let alive = true;
    const tick = () => api.health()
      .then(h => alive && setHealth(h.status === "ok" ? "ok" : "degraded"))
      .catch(() => alive && setHealth("down"));
    tick();
    const id = setInterval(tick, 30_000);
    return () => { alive = false; clearInterval(id); };
  }, [me]);

  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault(); setPaletteOpen(o => !o);
      }
    };
    document.addEventListener("keydown", h);
    return () => document.removeEventListener("keydown", h);
  }, []);

  const toggleCollapsed = useCallback(() => {
    setCollapsed(c => {
      localStorage.setItem("cc.sidebar", c ? "1" : "0");
      return !c;
    });
  }, []);

  const groups = useMemo(() => visibleGroups(me), [me]);
  const allowed = isSectionAllowed(section, me);
  const crumbs = useMemo(() => {
    const out: { label: string; href?: string }[] = [];
    for (const g of groups) {
      for (const it of g.items) {
        if (it.id === section || section.startsWith(it.id + "/")) {
          out.push({ label: t(it.labelKey) });
          const rest = section.slice(it.id.length + 1);
          if (rest) out.push({ label: decodeURIComponent(rest) });
          return out;
        }
      }
    }
    return [{ label: section }];
  }, [section, groups]);

  if (!authChecked) {
    return <div className="cc-boot"><LoadingState /></div>;
  }

  if (!me) {
    return (
      <div className="cc-login">
        <div className="cc-login-card">
          <div className="cc-login-logo">r!z3</div>
          <h1 className="cc-h1">{t("app.title")}</h1>
          <p className="cc-muted">{t("auth.login")}</p>
          <a className="btn cc-login-btn" href={loginUrl}>{t("auth.login")}</a>
        </div>
      </div>
    );
  }

  const renderSection = () => {
    if (!allowed) return <AccessDenied what={section} />;
    switch (section.split("/")[0]) {
      case "dashboard": return <Dashboard />;
      case "players": return <Players sub={route.rest} />;
      case "tournaments": return <Tournaments />;
      case "matchmaking": return <Matchmaking />;
      case "moderation": return <Moderation />;
      case "economy": return <Economy />;
      case "economy-center": return <EconomyCenter route={route.rest} />;
      case "shop": return <Shop />;
      case "event-content": return <EventContent />;
      case "quiz-library": return <QuizLibrary />;
      case "quiz-review": return <QuizReview />;
      case "games": return <Games />;
      case "settings": return <Settings module={null} />;
      case "feature-flags": return <Settings module="feature" />;
      case "audit": return <Audit />;
      case "discord": return <DiscordSettings />;
      case "design": return <Design />;
      case "status": return <StatusPage title={t("nav.status")}
        description="" health={health} />;
      default:
        return UNSUPPORTED[section]
          ? <StatusPage title={section} description={UNSUPPORTED[section]} health={health} />
          : <AccessDenied what={section} />;
    }
  };

  const sidebar = (
    <nav className={`cc-sidebar ${collapsed ? "cc-sidebar-collapsed" : ""}`}>
      <div className="cc-sidebar-brand">
        <span className="cc-login-logo cc-logo-sm">r!z3</span>
        {!collapsed && <span className="cc-brand-name">Control</span>}
      </div>
      {groups.map(g => (
        <div key={g.id} className="cc-nav-group">
          {!collapsed && <div className="cc-nav-group-label">{t(g.labelKey)}</div>}
          {g.items.map(it => {
            const active = section === it.id || section.startsWith(it.id + "/");
            return (
              <a key={it.id} href={hashHref(it.id)}
                className={`cc-nav-item ${active ? "cc-nav-active" : ""}`}
                title={collapsed ? t(it.labelKey) : undefined}
                onClick={() => setMobileOpen(false)}>
                <span className="cc-nav-dot" />
                {!collapsed && <span>{t(it.labelKey)}</span>}
              </a>
            );
          })}
          {g.items.flatMap(it => (it.children ?? []).map(c => {
            const path = c.path ?? `${it.id}/${c.id}`;
            const parts = path.split("/");
            const active = section === parts.join("/");
            return (
              <a key={path} href={hashHref(parts[0], parts.slice(1))}
                className={`cc-nav-item cc-nav-child ${active ? "cc-nav-active" : ""}`}
                onClick={() => setMobileOpen(false)}>
                <span className="cc-nav-dot" />
                {!collapsed && <span>{t(c.labelKey)}</span>}
              </a>
            );
          }))}
        </div>
      ))}
      <button className="cc-nav-collapse" onClick={toggleCollapsed}>
        {collapsed ? "»" : "«"}
      </button>
    </nav>
  );

  return (
    <div className="cc-shell">
      <aside className="cc-sidebar-desktop">{sidebar}</aside>
      <Drawer open={mobileOpen} onClose={() => setMobileOpen(false)}
        title={t("app.title")} side="left">
        {sidebar}
      </Drawer>
      <div className="cc-body">
        <header className="cc-topbar">
          <div className="cc-row">
            <button className="cc-icon-btn cc-burger" onClick={() => setMobileOpen(true)}>☰</button>
            <nav className="cc-crumbs">
              {crumbs.map((c, i) => (
                <span key={i} className="cc-crumb">
                  {i > 0 && <span className="cc-muted"> / </span>}
                  {c.label}
                </span>
              ))}
            </nav>
          </div>
          <div className="cc-row">
            <Badge tone={health === "ok" ? "ok" : health === "down" ? "err" : "warn"}>
              {health === "ok" ? "online" : health === "down" ? "offline" : "…"}
            </Badge>
            <button className="cc-icon-btn" title="Ctrl+K"
              onClick={() => setPaletteOpen(o => !o)}>⌕</button>
            <span className="cc-user">
              <Avatar src={me.avatar} name={me.username} size={26} />
              <span className="cc-user-name">{me.username}</span>
              <Badge tone={me.role === "owner" ? "accent" : "muted"}>{me.role}</Badge>
            </span>
            <a className="cc-muted cc-small" href={logoutUrl}>{t("common.logout")}</a>
          </div>
        </header>
        <main className="cc-main">
          {renderSection()}
        </main>
      </div>
      {paletteOpen && (
        <CommandPalette groups={groups} onClose={() => setPaletteOpen(false)} />
      )}
    </div>
  );
}

function CommandPalette({ groups, onClose }: {
  groups: ReturnType<typeof visibleGroups>; onClose: () => void;
}) {
  const [q, setQ] = useState("");
  const items = useMemo(() => groups.flatMap(g =>
    g.items.flatMap(it => [
      { id: it.id, label: t(it.labelKey), group: t(g.labelKey) },
      ...(it.children ?? []).map(c => ({
        id: c.path ?? it.id, label: t(c.labelKey), group: t(g.labelKey),
      })),
    ])), [groups]);
  const filtered = items.filter(i =>
    i.label.toLowerCase().includes(q.toLowerCase()));
  return (
    <div className="cc-overlay" onClick={onClose}>
      <div className="cc-palette" onClick={e => e.stopPropagation()}>
        <input autoFocus className="cc-input cc-palette-input"
          placeholder={t("common.search")} value={q}
          onChange={e => setQ(e.target.value)} />
        <div className="cc-palette-list">
          {filtered.map(i => (
            <a key={i.id} className="cc-palette-item"
              href={hashHref(i.id.split("/")[0], i.id.split("/").slice(1))}
              onClick={onClose}>
              <span>{i.label}</span>
              <span className="cc-muted cc-small">{i.group}</span>
            </a>
          ))}
          {!filtered.length && <div className="cc-state cc-muted">{t("state.empty")}</div>}
        </div>
      </div>
    </div>
  );
}
