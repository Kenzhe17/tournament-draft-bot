// Navigation registry — groups, permission gates, deep links.
// me.role: "owner" | "admin" | "viewer" (server-assigned).
// me.permissions: string[] from /api/me.

export interface NavItem {
  id: string;
  labelKey: string;
  /** min role required; undefined = any authenticated panel user */
  minRole?: "viewer" | "admin" | "owner";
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

const ROLE_RANK: Record<string, number> = { viewer: 0, admin: 1, owner: 2 };

export function roleAtLeast(role: string | undefined, min?: string): boolean {
  if (!min) return true;
  return (ROLE_RANK[role ?? "viewer"] ?? 0) >= (ROLE_RANK[min] ?? 0);
}

export const NAV_GROUPS: NavGroup[] = [
  {
    id: "home", labelKey: "group.home",
    items: [
      { id: "dashboard", labelKey: "nav.dashboard" },
      { id: "status", labelKey: "nav.status", minRole: "admin" },
    ],
  },
  {
    id: "players", labelKey: "group.players",
    items: [
      { id: "players", labelKey: "nav.players" },
      { id: "moderation", labelKey: "nav.moderation", minRole: "admin" },
    ],
  },
  {
    id: "competitive", labelKey: "group.competitive",
    items: [
      { id: "tournaments", labelKey: "nav.tournaments" },
      { id: "matchmaking", labelKey: "nav.matchmaking", minRole: "admin" },
    ],
  },
  {
    id: "economy", labelKey: "group.economy",
    items: [
      { id: "economy", labelKey: "nav.economy", minRole: "admin" },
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
      { id: "games", labelKey: "nav.games", minRole: "admin" },
    ],
  },
  {
    id: "admin", labelKey: "group.admin",
    items: [
      { id: "settings", labelKey: "nav.settings", minRole: "admin" },
      { id: "feature-flags", labelKey: "nav.featureFlags", minRole: "admin" },
      { id: "discord", labelKey: "nav.discord", minRole: "admin" },
      { id: "design", labelKey: "nav.design", minRole: "admin" },
      { id: "audit", labelKey: "nav.audit", minRole: "admin" },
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
      return roleAtLeast(me.role, it.minRole);
    }),
  })).filter(g => g.items.length > 0);
}

export function isSectionAllowed(section: string, me: Me | null): boolean {
  if (!me) return false;
  for (const g of NAV_GROUPS) {
    for (const it of g.items) {
      if (it.id === section) {
        if (it.ownerOnly && me.role !== "owner") return false;
        return roleAtLeast(me.role, it.minRole);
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
