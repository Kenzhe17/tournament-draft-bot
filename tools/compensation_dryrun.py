#!/usr/bin/env python3
"""Compensation dry-run report — READ-ONLY (SESSION 10 hardening).

Собирает фактический отчёт об активах удалённых систем для решения
владельца о компенсациях. НИЧЕГО не записывает: только SELECT и
чтение JSON-файлов.

Использование:
    DATABASE_URL=postgres://... python tools/compensation_dryrun.py
    python tools/compensation_dryrun.py --json-only   # без PG, только JSON

Секции отчёта:
  1. pets — владельцы, питомцы, защищённые предметы (protected_item_id).
  2. wardrobe — купленные FF-предметы из data/wardrobes.json.
  3. removed shop items — user_inventory × shop_items по удалённым
     категориям/типам (текущая цена каталога помечается отдельно от
     исторической).
  4. purchase history — shop_operations kind/item → исторические
     затраты (Единственный источник исторических цен).
  5. pending ops — незавершённые операции удалённых систем.
  6. pet safes — защищённые предметы питомцев (coins в сейфах
     питомцев в схеме отсутствуют — подтверждено по DDL).

Историческая цена НЕИЗВЕСТНА, если нет записи в shop_operations —
текущая цена каталога не подменяет её.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from services.collection_policy import (  # noqa: E402
    REMOVED_CATEGORIES, REMOVED_COSMETIC_TYPES, REMOVED_ITEM_TYPES,
)

DATA_DIR = ROOT / "data"

REMOVED_SQL_CATS = "(" + ",".join(
    f"'{c}'" for c in sorted(REMOVED_CATEGORIES)
) + ")"
REMOVED_SQL_TYPES = "(" + ",".join(
    f"'{c}'" for c in sorted(REMOVED_ITEM_TYPES | REMOVED_COSMETIC_TYPES)
) + ")"


async def _pg_section(name: str, sql: str, pool) -> list[dict]:
    try:
        rows = await pool.fetch(sql)
        return [dict(r) for r in rows]
    except Exception as exc:  # noqa: BLE001
        print(f"  [{name}] query failed: {exc}")
        return []


async def pg_report() -> dict:
    import asyncpg
    dsn = os.getenv("DATABASE_URL", "")
    if not dsn:
        print("DATABASE_URL not set — PG sections skipped")
        return {}
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2)
    try:
        out: dict = {}
        out["pets"] = await _pg_section(
            "pets", """
            SELECT pet_id, owner_1_id, owner_2_id, pet_type, rarity,
                   pet_name, level, protected_item_id, created_at
            FROM pets ORDER BY created_at
            """, pool)
        out["pet_invites_pending"] = await _pg_section(
            "pet_invites",
            "SELECT COUNT(*) AS n FROM pet_invitations "
            "WHERE status='pending' AND expires_at > now()", pool)
        out["removed_inventory"] = await _pg_section(
            "removed_inventory", f"""
            SELECT ui.guild_id, ui.user_id, ui.item_id, si.name,
                   si.category, si.cosmetic_type, si.item_type,
                   si.price AS catalog_price_now
            FROM user_inventory ui
            JOIN shop_items si ON si.item_id = ui.item_id
            WHERE si.category IN {REMOVED_SQL_CATS}
               OR si.item_type IN {REMOVED_SQL_TYPES}
               OR si.cosmetic_type IN ('color','frame')
            ORDER BY si.category, ui.user_id
            """, pool)
        out["purchase_history"] = await _pg_section(
            "purchase_history", """
            SELECT so.kind, so.item_id, si.category, si.cosmetic_type,
                   si.name, COUNT(*) AS ops,
                   SUM(so.price) AS spent_coins,
                   COUNT(*) FILTER (WHERE so.status='done') AS done_ops,
                   COUNT(*) FILTER (WHERE so.status IN
                       ('reserved','charged','unknown')) AS pending_ops
            FROM shop_operations so
            LEFT JOIN shop_items si ON si.item_id = so.item_id
            WHERE so.kind IN ('pet','egg','wardrobe','purchase','case')
            GROUP BY so.kind, so.item_id, si.category,
                     si.cosmetic_type, si.name
            ORDER BY spent_coins DESC NULLS LAST
            """, pool)
        out["pending_removed_ops"] = await _pg_section(
            "pending_removed_ops", """
            SELECT kind, status, COUNT(*) AS n, SUM(price) AS coins_held
            FROM shop_operations
            WHERE kind IN ('pet','egg','wardrobe')
              AND status IN ('reserved','charged','unknown')
            GROUP BY kind, status
            """, pool)
        out["all_pending_ops"] = await _pg_section(
            "all_pending_ops", """
            SELECT kind, status, COUNT(*) AS n
            FROM shop_operations
            WHERE status IN ('reserved','charged','unknown')
            GROUP BY kind, status
            """, pool)
        out["pet_safe_items"] = await _pg_section(
            "pet_safe_items", """
            SELECT pet_id, owner_1_id, owner_2_id, protected_item_id
            FROM pets WHERE protected_item_id IS NOT NULL
            """, pool)
        out["mm_queues"] = await _pg_section(
            "mm_queues",
            "SELECT state, queue_type, COUNT(*) AS n FROM mm_queues "
            "GROUP BY state, queue_type", pool)
        out["ready_checks_open"] = await _pg_section(
            "ready_checks_open",
            "SELECT status, COUNT(*) AS n FROM ready_checks "
            "GROUP BY status", pool)
        out["minigame_sessions_open"] = await _pg_section(
            "minigame_sessions_open", """
            SELECT game_id, status, COUNT(*) AS n,
                   SUM(player1_bet + COALESCE(player2_bet,0)) AS coins_held
            FROM minigame_sessions
            WHERE status IN ('waiting','active')
            GROUP BY game_id, status
            """, pool)
        out["moderation_counts"] = await _pg_section(
            "moderation_counts", """
            SELECT (SELECT COUNT(*) FROM moderation_cases) AS cases,
                   (SELECT COUNT(*) FROM moderation_reports) AS reports,
                   (SELECT COUNT(*) FROM moderation_appeals) AS appeals
            """, pool)
        return out
    finally:
        await pool.close()


def json_report() -> dict:
    out: dict = {}
    wpath = DATA_DIR / "wardrobes.json"
    if wpath.exists():
        try:
            data = json.loads(wpath.read_text(encoding="utf-8"))
            owners = {}
            total_items = 0
            for key, wardrobe in data.items():
                gid, _, uid = key.partition(":")
                owners[key] = len(wardrobe)
                total_items += len(wardrobe)
            out["wardrobes"] = {
                "file": str(wpath), "owners": len(owners),
                "items_total": total_items, "per_owner": owners,
            }
        except Exception as exc:  # noqa: BLE001
            out["wardrobes"] = {"error": str(exc)}
    else:
        out["wardrobes"] = {"file": str(wpath), "note": "absent"}
    # JSON fallback ops
    opath = DATA_DIR / "shop_purchase_ops.json"
    if opath.exists():
        try:
            ops = json.loads(opath.read_text(encoding="utf-8"))
            pending = [
                o for o in (ops.values() if isinstance(ops, dict)
                            else ops)
                if isinstance(o, dict)
                and o.get("status") in ("reserved", "charged", "unknown")
            ]
            out["json_pending_ops"] = len(pending)
        except Exception as exc:  # noqa: BLE001
            out["json_pending_ops"] = {"error": str(exc)}
    return out


def summarize(rep: dict) -> None:
    pets = rep.get("pets") or []
    owners = {p["owner_1_id"] for p in pets} | {
        p["owner_2_id"] for p in pets if p.get("owner_2_id")}
    print("=" * 60)
    print("COMPENSATION DRY-RUN (read-only)")
    print("=" * 60)
    print(f"pets: {len(pets)} head, {len(owners)} distinct owners, "
          f"{len(rep.get('pet_safe_items') or [])} protected items")
    inv = rep.get("removed_inventory") or []
    print(f"removed-category inventory items: {len(inv)} rows, "
          f"{len({(r['guild_id'], r['user_id']) for r in inv})} owners")
    hist = rep.get("purchase_history") or []
    coins = sum(int(r.get("spent_coins") or 0) for r in hist
                if r.get("kind") in ("pet", "egg", "wardrobe"))
    print(f"historical spend pet/egg/wardrobe: {coins} coins "
          f"(historical prices — from shop_operations only)")
    pend = rep.get("pending_removed_ops") or []
    print(f"pending removed-system ops: {sum(int(r['n']) for r in pend)}")
    print("NOTE: historical prices unknown where no shop_operations "
          "row exists — catalog price is NOT substituted.")
    print("=" * 60)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json-only", action="store_true")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    rep: dict = {}
    if not args.json_only:
        rep.update(await pg_report())
    rep["json_stores"] = json_report()

    if args.out:
        Path(args.out).write_text(
            json.dumps(rep, indent=2, default=str), encoding="utf-8")
        print(f"report written to {args.out}")
    else:
        print(json.dumps(rep, indent=2, default=str)[:20000])
    summarize(rep)


if __name__ == "__main__":
    asyncio.run(main())
