// Navigation registry — groups, permission gates, deep links.
// me.role: "owner" | "admin" | "viewer" (server-assigned).
// me.permissions: string[] from /api/me.

export interface NavItem {
  id: string;
  labelKey: string;
  /** backend permission required (wildcard "<mod>.*" supported);
      undefined = any authenticated panel user */
  perm?: string;
  /** economy-center items are owner-only regardless */
  ownerOnly?: boolean;
  /** children rendered under this section (tabs) */
  children?: { id: string; labelKey: string; path?: string }[];
}

export interface NavGroup {
  id: string;
  labelKey: string;
  items: NavItem[];
}

/** Frontend mirror of control_center.rbac.has_permission (wildcards). */
export function hasPerm(perms: string[] | undefined, needed?: string): boolean {
  if (!needed) return true;
  const p = perms ?? [];
  if (p.includes("*")) return true;
  return p.some(g => g === needed
    || (g.endsWith(".*") && needed.startsWith(g.slice(0, -1))));
}

let _me: Me | null = null;
export function setPanelMe(m: Me | null) { _me = m; }
export function getPanelMe() { return _me; }
/** Permission check against the currently authenticated panel user. */
export function meHasPerm(needed: string): boolean {
  if (_me?.role === "owner") return true;
  return hasPerm(_me?.permissions, needed);
}

export const NAV_GROUPS: NavGroup[] = [
  {
    id: "home", labelKey: "group.home",
    items: [
      { id: "dashboard", labelKey: "nav.dashboard" },
      { id: "status", labelKey: "nav.status", perm: "panel.view" },
    ],
  },
  {
    id: "players", labelKey: "group.players",
    items: [
      { id: "players", labelKey: "nav.players" },
      { id: "moderation", labelKey: "nav.moderation", perm: "panel.view" },
    ],
  },
  {
    id: "competitive", labelKey: "group.competitive",
    items: [
      { id: "tournaments", labelKey: "nav.tournaments" },
      { id: "matchmaking", labelKey: "nav.matchmaking", perm: "settings.view" },
    ],
  },
  {
    id: "economy", labelKey: "group.economy",
    items: [
      { id: "economy", labelKey: "nav.economy", perm: "panel.view" },
      {
        id: "economy-center", labelKey: "nav.economyCenter", ownerOnly: true,
        children: [
          { id: "overview", labelKey: "Обзор", path: "economy-center/overview" },
          { id: "explorer", labelKey: "Проводник", path: "economy-center/explorer" },
          { id: "analytics", labelKey: "Аналитика", path: "economy-center/analytics" },
          { id: "integrity", labelKey: "Целостность", path: "economy-center/integrity" },
          { id: "alerts", labelKey: "Оповещения", path: "economy-center/alerts" },
          { id: "cases", labelKey: "Дела", path: "economy-center/cases" },
        ],
      },
    ],
  },
  {
    id: "content", labelKey: "group.content",
    items: [
      { id: "shop", labelKey: "nav.shop" },
      { id: "event-content", labelKey: "nav.eventContent" },
      { id: "quiz-library", labelKey: "nav.quizLibrary", perm: "quiz.library" },
      { id: "quiz-review", labelKey: "nav.quizReview", perm: "quiz.library" },
      { id: "games", labelKey: "nav.games", perm: "settings.view" },
    ],
  },
  {
    id: "admin", labelKey: "group.admin",
    items: [
      { id: "settings", labelKey: "nav.settings", perm: "settings.view" },
      { id: "feature-flags", labelKey: "nav.featureFlags", perm: "settings.view" },
      { id: "discord", labelKey: "nav.discord", perm: "settings.view" },
      { id: "design", labelKey: "nav.design", perm: "panel.view" },
      { id: "audit", labelKey: "nav.audit", perm: "audit.view" },
    ],
  },
];

/** Unsupported modules — intentionally not panel-managed. */
export const UNSUPPORTED: Record<string, string> = {
  ocr: "OCR-модуль не входит в данную ветку (нет cog'а в коде) — code-managed, панелью не управляется.",
};

import type { Me } from "./api";
export type { Me };

export function visibleGroups(me: Me | null): NavGroup[] {
  if (!me) return [];
  return NAV_GROUPS.map(g => ({
    ...g,
    items: g.items.filter(it => {
      if (it.ownerOnly && me.role !== "owner") return false;
      return hasPerm(me.permissions, it.perm);
    }),
  })).filter(g => g.items.length > 0);
}

export function isSectionAllowed(section: string, me: Me | null): boolean {
  if (!me) return false;
  for (const g of NAV_GROUPS) {
    for (const it of g.items) {
      if (it.id === section) {
        if (it.ownerOnly && me.role !== "owner") return false;
        return hasPerm(me.permissions, it.perm);
      }
    }
  }
  return false; // unknown sections denied by default
}

/** Parse `#/a/b/c` → {section, rest[]}. Default: dashboard. */
export function parseHash(hash: string): { section: string; rest: string[] } {
  const raw = hash.replace(/^#\/?/, "");
  const parts = raw.split("/").filter(Boolean);
  return { section: parts[0] || "dashboard", rest: parts.slice(1) };
}
