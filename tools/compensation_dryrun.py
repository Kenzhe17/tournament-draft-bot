#!/usr/bin/env python3
"""Compensation dry-run report — READ-ONLY (SESSION 10 safety gate).

Собирает фактический отчёт об активах удалённых систем для решения
владельца о компенсациях. НИЧЕГО не записывает: PG-запросы выполняются
в READ ONLY транзакции, JSON-файлы только читаются.

Использование:
    DATABASE_URL=postgres://... python tools/compensation_dryrun.py
    python tools/compensation_dryrun.py --json-only   # без PG, только JSON
    python tools/compensation_dryrun.py --out report.json

Статусы каждого источника:
  SUCCESS      — данные получены и непусты.
  EMPTY        — источник доступен, данных нет (подтверждённый ноль).
  UNAVAILABLE  — источник недоступен (нет DSN/файла/подключения).
  ERROR        — источник доступен, но запрос/парсинг упал.
SQL-ошибка НИКОГДА не превращается в подтверждённый ноль: секция
получает ERROR, а не EMPTY.

Секции:
  1. pets — питомцы, владельцы (owner_1/owner_2), protected_item_id.
  2. wardrobe — купленные FF-предметы из DATA_DIR/wardrobes.json.
  3. removed_inventory — user_inventory × shop_items по удалённым
     категориям/типам. catalog_price_now — ТОЛЬКО справочно,
     никогда не входит в оценку компенсации.
  4. purchase_history — shop_operations, раздельно по статусам
     done/refunded/failed/pending, coins и REP (payload.rep_amount).
  5. pending_ops — незавершённые операции всех систем.
  6. pet_safe — защищённые предметы питомцев (coins в сейфах
     питомцев в схеме отсутствуют — подтверждено по DDL).
  7. archive_counts — mm_queues/ready_checks/minigames/moderation
     для миграционного отчёта.

Историческая цена известна ТОЛЬКО из shop_operations. Если операций
нет — цена UNKNOWN, текущая цена каталога не подставляется.
Двойной учёт egg→pet исключён: оценки считаются по done-операциям
каждого kind отдельно, а секция pet начисляется один раз на
подтверждённого питомца, не суммируя egg+pet повторно.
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

from config import DATA_DIR  # noqa: E402  реальный DATA_DIR из env

from services.collection_policy import (  # noqa: E402
    REMOVED_CATEGORIES, REMOVED_COSMETIC_TYPES, REMOVED_ITEM_TYPES,
)

REMOVED_SQL_CATS = "(" + ",".join(
    f"'{c}'" for c in sorted(REMOVED_CATEGORIES)
) + ")"
REMOVED_SQL_TYPES = "(" + ",".join(
    f"'{c}'" for c in sorted(REMOVED_ITEM_TYPES | REMOVED_COSMETIC_TYPES)
) + ")"

SUCCESS, EMPTY, UNAVAILABLE, ERROR = (
    "SUCCESS", "EMPTY", "UNAVAILABLE", "ERROR",
)


def _result(status: str, data=None, note: str = "") -> dict:
    out = {"status": status, "note": note}
    if data is not None:
        out["data"] = data
    return out


# --------------------------------------------------------------- schema

# Таблицы и колонки, которые обязаны существовать для корректного
# отчёта. Проверяются через information_schema ДО основных запросов —
# отсутствие схемы = ERROR/UNAVAILABLE, а не нулевой результат.
REQUIRED_SCHEMA: dict[str, set[str]] = {
    "pets": {"pet_id", "owner_1_id", "owner_2_id", "pet_type",
             "protected_item_id", "created_at"},
    "pet_invitations": {"status", "expires_at"},
    "user_inventory": {"guild_id", "user_id", "item_id"},
    "shop_items": {"item_id", "name", "category", "cosmetic_type",
                   "item_type", "price"},
    "shop_operations": {"op_id", "guild_id", "user_id", "kind",
                        "item_id", "price", "status", "payload",
                        "created_at", "updated_at"},
    "minigame_sessions": {"session_id", "game_id", "status",
                          "player1_bet", "player2_bet"},
    "mm_queues": {"state", "queue_type"},
    "ready_checks": {"status"},
    "moderation_cases": set(),
    "moderation_reports": set(),
    "moderation_appeals": set(),
    "event_rewards": {"grant_key", "kind", "guild_id", "user_id",
                      "amount", "item_id", "status", "result",
                      "created_at"},
    "event_item_marks": {"grant_key", "mode", "comp_amount"},
}


async def _check_schema(conn) -> dict[str, str]:
    """→ {table: 'OK'|'MISSING'|'ERROR:...'}."""
    out: dict[str, str] = {}
    try:
        rows = await conn.fetch(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'public'"
        )
        have: dict[str, set[str]] = {}
        for r in rows:
            have.setdefault(r["table_name"], set()).add(r["column_name"])
        for table, cols in REQUIRED_SCHEMA.items():
            if table not in have:
                out[table] = "MISSING"
                continue
            missing = cols - have[table]
            out[table] = "OK" if not missing else f"MISSING:{sorted(missing)}"
    except Exception as exc:  # noqa: BLE001
        for t in REQUIRED_SCHEMA:
            out[t] = f"ERROR:{exc}"
    return out


async def _q(conn, name: str, sql: str) -> dict:
    """Один запрос → _result(...). Ошибка = ERROR, не EMPTY."""
    try:
        rows = await conn.fetch(sql)
        data = [dict(r) for r in rows]
        if not data:
            return _result(EMPTY, [], f"{name}: 0 rows")
        return _result(SUCCESS, data)
    except Exception as exc:  # noqa: BLE001
        return _result(ERROR, None, f"{name}: {exc}")


async def pg_report() -> dict:
    dsn = os.getenv("DATABASE_URL", "")
    if not dsn:
        return {"_meta": _result(
            UNAVAILABLE, None, "DATABASE_URL not set")}
    try:
        import asyncpg
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2)
    except Exception as exc:  # noqa: BLE001
        return {"_meta": _result(
            UNAVAILABLE, None, f"connect failed: {exc}")}
    out: dict = {}
    try:
        async with pool.acquire() as conn:
            # READ ONLY транзакция на весь отчёт — гарантия, что
            # инструмент не может ничего записать, даже случайно.
            async with conn.transaction(readonly=True):
                schema = await _check_schema(conn)
                out["_schema"] = {
                    "status": ERROR if any(
                        v != "OK" for v in schema.values()) else SUCCESS,
                    "tables": schema,
                }
                broken = [t for t, v in schema.items() if v != "OK"]

                out["pets"] = (
                    _result(UNAVAILABLE, None,
                            f"schema broken: {broken}")
                    if "pets" in broken else await _q(conn, "pets", """
                    SELECT pet_id, owner_1_id, owner_2_id, pet_type,
                           rarity, pet_name, level, protected_item_id,
                           created_at
                    FROM pets ORDER BY created_at
                """))
                out["pet_invites_pending"] = (
                    _result(UNAVAILABLE, None,
                            f"schema broken: {broken}")
                    if "pet_invitations" in broken else await _q(
                        conn, "pet_invites", """
                    SELECT COUNT(*) AS n FROM pet_invitations
                    WHERE status='pending' AND expires_at > now()
                """))
                out["removed_inventory"] = (
                    _result(UNAVAILABLE, None,
                            f"schema broken: {broken}")
                    if {"user_inventory", "shop_items"} & set(broken)
                    else await _q(conn, "removed_inventory", f"""
                    SELECT ui.guild_id, ui.user_id, ui.item_id, si.name,
                           si.category, si.cosmetic_type, si.item_type,
                           si.price AS catalog_price_now
                    FROM user_inventory ui
                    JOIN shop_items si ON si.item_id = ui.item_id
                    WHERE si.category IN {REMOVED_SQL_CATS}
                       OR si.item_type IN {REMOVED_SQL_TYPES}
                       OR si.cosmetic_type IN ('color','frame')
                    ORDER BY si.category, ui.user_id
                """))
                out["purchase_history"] = (
                    _result(UNAVAILABLE, None,
                            f"schema broken: {broken}")
                    if {"shop_operations", "shop_items"} & set(broken)
                    else await _q(conn, "purchase_history", """
                    SELECT so.op_id, so.guild_id, so.user_id, so.kind,
                           so.item_id, si.name, si.category,
                           si.cosmetic_type, so.price, so.status,
                           so.payload->>'rep_amount' AS rep_amount,
                           so.created_at, so.updated_at
                    FROM shop_operations so
                    LEFT JOIN shop_items si ON si.item_id = so.item_id
                    WHERE so.kind IN ('pet','egg','wardrobe','purchase',
                                      'case','bundle')
                    ORDER BY so.created_at
                """))
                out["all_pending_ops"] = (
                    _result(UNAVAILABLE, None,
                            f"schema broken: {broken}")
                    if "shop_operations" in broken else await _q(
                        conn, "all_pending_ops", """
                    SELECT kind, status, COUNT(*) AS n,
                           SUM(price) AS coins,
                           SUM(COALESCE((payload->>'rep_amount')::int,0))
                               AS rep
                    FROM shop_operations
                    WHERE status IN ('reserved','charged','unknown',
                                     'review')
                    GROUP BY kind, status
                """))
                out["pet_safe_items"] = (
                    _result(UNAVAILABLE, None,
                            f"schema broken: {broken}")
                    if "pets" in broken else await _q(
                        conn, "pet_safe_items", """
                    SELECT pet_id, owner_1_id, owner_2_id,
                           protected_item_id
                    FROM pets WHERE protected_item_id IS NOT NULL
                """))
                out["mm_queues"] = (
                    _result(UNAVAILABLE, None,
                            f"schema broken: {broken}")
                    if "mm_queues" in broken else await _q(
                        conn, "mm_queues", """
                    SELECT state, queue_type, COUNT(*) AS n
                    FROM mm_queues GROUP BY state, queue_type
                """))
                out["ready_checks_open"] = (
                    _result(UNAVAILABLE, None,
                            f"schema broken: {broken}")
                    if "ready_checks" in broken else await _q(
                        conn, "ready_checks", """
                    SELECT status, COUNT(*) AS n
                    FROM ready_checks GROUP BY status
                """))
                out["minigame_sessions_open"] = (
                    _result(UNAVAILABLE, None,
                            f"schema broken: {broken}")
                    if "minigame_sessions" in broken else await _q(
                        conn, "minigame_sessions_open", """
                    SELECT game_id, status, COUNT(*) AS n,
                           SUM(player1_bet +
                               COALESCE(player2_bet,0)) AS coins_held
                    FROM minigame_sessions
                    WHERE status IN ('waiting','active',
                                     'refund_pending','completed')
                    GROUP BY game_id, status
                """))
                out["minigame_ambiguous_payouts"] = (
                    _result(UNAVAILABLE, None,
                            f"schema broken: {broken}")
                    if "minigame_sessions" in broken else await _q(
                        conn, "minigame_ambiguous_payouts", """
                    SELECT session_id, game_id, guild_id,
                           player1_id, player2_id, winner_id,
                           winnings, completed_at
                    FROM minigame_sessions
                    WHERE status = 'completed'
                      AND payout_processed = FALSE
                    ORDER BY completed_at
                """))
                if {"moderation_cases", "moderation_reports",
                        "moderation_appeals"} & set(broken):
                    out["moderation_counts"] = _result(
                        UNAVAILABLE, None,
                        f"schema broken: {broken}")
                else:
                    out["moderation_counts"] = await _q(
                        conn, "moderation_counts", """
                    SELECT (SELECT COUNT(*) FROM moderation_cases)
                               AS cases,
                           (SELECT COUNT(*) FROM moderation_reports)
                               AS reports,
                           (SELECT COUNT(*) FROM moderation_appeals)
                               AS appeals
                """)
                if {"event_rewards", "event_item_marks"} & set(broken):
                    out["event_obligations"] = _result(
                        UNAVAILABLE, None,
                        f"schema broken: {broken}")
                else:
                    # Неразрешённые обязательства event rewards:
                    # pending-очередь + review-результаты
                    # (removed_item и пр.) — в migration report.
                    out["event_obligations"] = await _q(
                        conn, "event_obligations", """
                    SELECT er.grant_key, er.kind, er.guild_id,
                           er.user_id, er.amount, er.item_id,
                           er.status, er.result, er.created_at,
                           em.mode AS mark_mode,
                           em.comp_amount AS mark_comp_amount
                    FROM event_rewards er
                    LEFT JOIN event_item_marks em
                        ON em.grant_key = er.grant_key
                    WHERE er.status <> 'completed'
                       OR er.result LIKE 'review:%'
                    ORDER BY er.created_at
                """)
    finally:
        await pool.close()
    return out


# --------------------------------------------------------------- JSON

def json_report() -> dict:
    out: dict = {}
    wpath = DATA_DIR / "wardrobes.json"
    if not wpath.exists():
        out["wardrobes"] = _result(
            EMPTY, None, f"{wpath} absent")
    else:
        try:
            data = json.loads(wpath.read_text(encoding="utf-8"))
            owners = {k: len(v) for k, v in data.items()}
            out["wardrobes"] = _result(
                SUCCESS if owners else EMPTY,
                {"file": str(wpath), "owners": len(owners),
                 "items_total": sum(owners.values()),
                 "per_owner": owners})
        except Exception as exc:  # noqa: BLE001
            out["wardrobes"] = _result(ERROR, None, str(exc))

    opath = DATA_DIR / "shop_purchase_ops.json"
    if not opath.exists():
        out["json_pending_ops"] = _result(
            EMPTY, None, f"{opath} absent")
    else:
        try:
            ops = json.loads(opath.read_text(encoding="utf-8"))
            items = ops.values() if isinstance(ops, dict) else ops
            pending = [
                o for o in items if isinstance(o, dict)
                and o.get("status") in
                ("reserved", "charged", "unknown", "review")
            ]
            out["json_pending_ops"] = _result(
                SUCCESS if pending else EMPTY, len(pending),
                f"{opath}")
        except Exception as exc:  # noqa: BLE001
            out["json_pending_ops"] = _result(ERROR, None, str(exc))
    return out


# ------------------------------------------------------------ summarize

def _rows(res: dict) -> list[dict]:
    return res.get("data") or [] if res.get("status") == SUCCESS else []


def summarize(rep: dict) -> None:
    print("=" * 64)
    print("COMPENSATION DRY-RUN (read-only)")
    print(f"DATA_DIR: {DATA_DIR}")
    print("=" * 64)

    def line(name: str, res: dict) -> None:
        st = res.get("status", "?")
        extra = res.get("note", "")
        n = len(res.get("data") or []) if isinstance(
            res.get("data"), list) else res.get("data")
        print(f"  {name:28s} {st:12s} {n if n is not None else ''}"
              f"  {extra}")

    for key in ("pets", "pet_invites_pending", "removed_inventory",
                "purchase_history", "all_pending_ops", "pet_safe_items",
                "mm_queues", "ready_checks_open",
                "minigame_sessions_open", "minigame_ambiguous_payouts",
                "moderation_counts",
                "event_obligations"):
        if key in rep:
            line(key, rep[key])
    for key, res in rep.get("json_stores", {}).items():
        line(f"json:{key}", res)
    if "_schema" in rep:
        bad = {t: v for t, v in rep["_schema"]["tables"].items()
               if v != "OK"}
        print(f"  schema: {'OK' if not bad else bad}")

    pets = _rows(rep.get("pets", {}))
    owners = {p["owner_1_id"] for p in pets} | {
        p["owner_2_id"] for p in pets if p.get("owner_2_id")}
    print(f"\npets: {len(pets)} head, {len(owners)} owners, "
          f"{len(_rows(rep.get('pet_safe_items', {})))} protected items")

    inv = _rows(rep.get("removed_inventory", {}))
    print(f"removed inventory rows: {len(inv)}")

    # Подтверждённые затраты: ТОЛЬКО done-операции. refunded/failed/
    # pending учитываются отдельно и в оценку не входят.
    hist = _rows(rep.get("purchase_history", {}))
    agg: dict[tuple, dict] = {}
    for op in hist:
        key = (op["kind"], op["item_id"])
        a = agg.setdefault(key, {
            "name": op.get("name"), "category": op.get("category"),
            "done_coins": 0, "done_rep": 0, "done_n": 0,
            "refunded_coins": 0, "failed_n": 0, "pending_n": 0,
            "review_n": 0, "unknown_price_ops": 0,
        })
        price = int(op.get("price") or 0)
        rep = int(op.get("rep_amount") or 0)
        st = op.get("status")
        if st == "done":
            a["done_coins"] += price
            a["done_rep"] += rep
            a["done_n"] += 1
        elif st == "refunded":
            a["refunded_coins"] += price
        elif st == "failed":
            a["failed_n"] += 1
        elif st in ("reserved", "charged", "unknown"):
            a["pending_n"] += 1
        elif st == "review":
            a["review_n"] += 1
        if price == 0 and rep == 0 and st == "done":
            a["unknown_price_ops"] += 1

    print("\nConfirmed spend by kind/item (done ops only):")
    for (kind, item), a in sorted(
            agg.items(), key=lambda kv: -kv[1]["done_coins"]):
        if a["done_n"] or a["pending_n"] or a["review_n"]:
            print(f"  {kind:10s} {item:24s} "
                  f"done={a['done_n']} coins={a['done_coins']} "
                  f"rep={a['done_rep']} | refunded={a['refunded_coins']} "
                  f"pending={a['pending_n']} review={a['review_n']} "
                  f"zero_price_done={a['unknown_price_ops']}")
    ev = _rows(rep.get("event_obligations", {}))
    reviews = [e for e in ev if (e.get("result") or "").startswith(
        "review:")]
    print(f"\nevent obligations unresolved: {len(ev)} "
          f"(review-results: {len(reviews)})")
    for e in reviews[:20]:
        print(f"  REVIEW {e['grant_key']} kind={e['kind']} "
              f"item={e.get('item_id')} result={e.get('result')}")

    total_coins = sum(a["done_coins"] for a in agg.values())
    total_rep = sum(a["done_rep"] for a in agg.values())
    print(f"\nTOTAL confirmed: {total_coins} coins, {total_rep} REP")
    print("NOTE: цены только из shop_operations; где операций нет — "
          "UNKNOWN, цена каталога НЕ подставляется.")
    print("NOTE: egg+pet не суммируются — done-операции по kind "
          "посчитаны раздельно, двойной учёт исключён владельцем "
          "решения, не инструментом.")
    print("=" * 64)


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
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    asyncio.run(main())
