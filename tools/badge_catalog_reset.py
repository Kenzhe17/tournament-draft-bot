"""I9.7 — Badge Catalog Reset: миграция старых значков → новый каталог.

Что делает (без компенсации, финансовая история сохраняется):

1. Каталог (shop_items.json / PG shop_items):
   - удаляет ВСЕ предметы category="icons", кроме 20 утверждённых
     badge_<key> (старые значки и любые админские иконки);
   - досеивает отсутствующие badge_* предметы (upsert только
     для новых id — правки существующих badge-строк не трогаем).
2. Коллекции участников (player_inventory.json / PG user_inventory):
   - удаляет записи старых значков — экипированные тоже
     (отдельного хранилища экипировки нет, equipped живёт в записи).
3. Наборы (bundle): из ``bundle``-списков оставшихся товаров
   вычищаются id удалённых значков; опустевший набор
   деактивируется (is_active=False) — «повреждённый набор»
   не должен продаваться.
4. Избранное (shop_ops.json → favorites): вычищает id старых
   значков. Журнал операций (ops) НЕ трогаем — финансовая
   история, балансы и кейс-история сохраняются.
5. Кейсы (cases.json): четырём стандартным кейсам
   (basic/premium/elite/special) проставляет новые drop_rates
   из storage.case_store.DEFAULT_CASE_DROP_RATES. Кастомные
   кейсы не изменяются. Содержимое кейсов задано на уровне
   редкости (item_<rarity>), ссылок на конкретные id нет.
   Кастомные кейсы с неизвестными ключами drop_rates
   (не item_<4 редкости>/coins_<N>/nothing — в т.ч. ссылки
   на удалённые icon_*) попадают в отчёт custom_case_warnings;
   при открытии они дают «ничего».

Режимы:
- по умолчанию — dry-run: отчёт без единой записи (он же
  post-verify: повторный dry-run после apply показывает
  ``clean: true`` в post_check);
- ``--apply`` — реальное применение. Production-сброс только
  в согласованное окно обслуживания при ОСТАНОВЛЕННЫХ
  экономических операциях (бот выключен / ког с shop
  недоступен): JSON-план строится по snapshot файлов,
  конкурентные правки каталога между plan и apply не
  учитываются. Каждый файл пишется атомарно (tmp+replace),
  PG-ветка — одной транзакцией; прерывание между шагами
  безопасно — повторный ``--apply`` доводит миграцию до конца
  (post_check покажет остатки). Сам инструмент ничего в
  Discord не создаёт и не деплоит.

Резервная копия: перед apply копируются затрагиваемые файлы в
``data/backups/badge_reset_<utc-ts>/``. Сбой на любом шаге
останавливает запись (apply не идемпотентен «наполовину» —
повторный запуск безопасен: удалённого уже нет, остальное
досевается).

PG: при доступном DATABASE_URL дополнительно чистит
shop_items/user_inventory в PostgreSQL и досеивает badge_*.
JSON остаётся источником для режима без БД.

Использование:
    python tools/badge_catalog_reset.py                 # dry-run
    python tools/badge_catalog_reset.py --apply         # применить
    python tools/badge_catalog_reset.py --apply --data-dir PATH
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import shutil
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

logger = logging.getLogger(__name__)

from config import DATA_DIR  # noqa: E402
from services.badge_catalog import badge_shop_items  # noqa: E402

FILES = ("shop_items.json", "player_inventory.json",
         "shop_ops.json", "cases.json")


# ------------------------------------------------------------ plan (pure)


def _badge_dicts() -> dict[str, dict[str, Any]]:
    return {it.id: it.to_dict() for it in badge_shop_items()}


def plan_reset(
    shop_items: dict[str, Any],
    inventory: dict[str, Any],
    ops: dict[str, Any],
    cases: dict[str, Any],
) -> dict[str, Any]:
    """Чистый расчёт миграции над уже загруженными JSON-структурами.

    Возвращает план: какие id удаляются, что досеивается, какие
    кейсы обновляются. Ничего не пишет.
    """
    badges = _badge_dicts()
    badge_ids = set(badges)

    legacy_ids = sorted(
        iid for iid, it in shop_items.items()
        if isinstance(it, dict)
        and it.get("category") == "icons"
        and iid not in badge_ids
    )
    legacy_set = set(legacy_ids)

    # Инвентарь: записи, ссылающиеся на удаляемые id.
    inv_removed: dict[str, int] = {}
    for key, cosmetics in inventory.items():
        if not isinstance(cosmetics, list):
            continue
        n = sum(
            1 for c in cosmetics
            if isinstance(c, dict) and c.get("item_id") in legacy_set
        )
        if n:
            inv_removed[key] = n

    # Избранное.
    fav_removed: dict[str, int] = {}
    favorites = ops.get("favorites") if isinstance(ops, dict) else None
    if isinstance(favorites, dict):
        for key, ids in favorites.items():
            if not isinstance(ids, list):
                continue
            n = sum(1 for iid in ids if iid in legacy_set)
            if n:
                fav_removed[key] = n

    # Кейсы: только четыре стандартных.
    from storage.case_store import DEFAULT_CASE_DROP_RATES as rates
    cases_update: dict[str, dict[str, float]] = {}
    if isinstance(cases, dict):
        for cid, rates_new in rates.items():
            case = cases.get(cid)
            if not isinstance(case, dict):
                continue
            if case.get("drop_rates") != rates_new:
                cases_update[cid] = rates_new

    # Кастомные кейсы: drop_rates не должны ссылаться на
    # конкретные id предметов — механика знает только
    # item_<rarity>/coins_<N>/nothing. Неизвестные ключи
    # (в т.ч. удалённые icon_*/badge_*) при открытии дают
    # «ничего» — фиксируем в отчёте, кейс не трогаем.
    import re as _re
    known = set(rates)
    case_warnings: dict[str, list[str]] = {}
    if isinstance(cases, dict):
        for cid, case in cases.items():
            if cid in known or not isinstance(case, dict):
                continue
            dr = case.get("drop_rates")
            if not isinstance(dr, dict):
                continue
            bad = []
            for key in dr:
                ok = (
                    key == "nothing"
                    or _re.fullmatch(r"coins_\d+", str(key))
                    or (
                        str(key).startswith("item_")
                        and str(key)[5:] in
                        ("basic", "premium", "elite", "special")
                    )
                )
                if not ok:
                    bad.append(str(key))
            if bad:
                case_warnings[cid] = sorted(bad)

    # Наборы: чистим bundle-списки от удаляемых id.
    bundle_fixes: dict[str, dict[str, Any]] = {}
    for iid, it in shop_items.items():
        if iid in legacy_set or not isinstance(it, dict):
            continue
        bundle = it.get("bundle")
        if not isinstance(bundle, list):
            continue
        kept = [cid for cid in bundle if cid not in legacy_set]
        if kept != bundle:
            entry = {"removed": [c for c in bundle if c in legacy_set],
                     "kept": kept}
            if not kept:
                entry["deactivate"] = True
            bundle_fixes[iid] = entry

    # Досев badge_*: только отсутствующие id.
    badges_to_seed = sorted(iid for iid in badge_ids if iid not in shop_items)

    return {
        "badges_total": len(badges),
        "legacy_badge_ids": legacy_ids,
        "bundle_fixes": bundle_fixes,
        "inventory_entries_removed": inv_removed,
        "inventory_total_removed": sum(inv_removed.values()),
        "favorites_removed": fav_removed,
        "favorites_total_removed": sum(fav_removed.values()),
        "cases_updated": sorted(cases_update),
        "custom_case_warnings": case_warnings,
        "badges_to_seed": badges_to_seed,
        "badge_dicts": badges,
        "case_drop_rates": cases_update,
    }


# ------------------------------------------------------------ json apply


def _read_json(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise RuntimeError(f"cannot read {path}: {exc}") from exc


def _write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8")
    tmp.replace(path)


def backup_files(data_dir: Path) -> Path:
    """Скопировать затрагиваемые файлы в timestamped backup dir."""
    stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    dest = data_dir / "backups" / f"badge_reset_{stamp}"
    dest.mkdir(parents=True, exist_ok=True)
    copied = []
    for name in FILES:
        src = data_dir / name
        if src.exists():
            shutil.copy2(src, dest / name)
            copied.append(name)
    (dest / "manifest.json").write_text(json.dumps({
        "created_at": stamp, "files": copied,
        "reason": "I9.7 badge catalog reset",
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return dest


def apply_json(data_dir: Path, plan: dict[str, Any]) -> dict[str, Any]:
    """Применить план к JSON-файлам DATA_DIR. Возвращает отчёт."""
    legacy_set = set(plan["legacy_badge_ids"])
    report: dict[str, Any] = {}

    # --- каталог ---
    shop_path = data_dir / "shop_items.json"
    shop = _read_json(shop_path)
    if shop is None:
        shop = {}
    if not isinstance(shop, dict):
        raise RuntimeError(f"{shop_path}: root is not an object")
    removed = [iid for iid in legacy_set if iid in shop]
    for iid in removed:
        del shop[iid]
    # Наборы: вычистить удалённые компоненты; пустой → deactivate.
    bundles_fixed = []
    for iid, fix in plan.get("bundle_fixes", {}).items():
        it = shop.get(iid)
        if not isinstance(it, dict):
            continue
        it["bundle"] = list(fix["kept"])
        if fix.get("deactivate"):
            it["is_active"] = False
        bundles_fixed.append(iid)
    seeded = []
    for iid in plan["badges_to_seed"]:
        shop[iid] = plan["badge_dicts"][iid]
        seeded.append(iid)
    _write_json(shop_path, shop)
    report["shop_items"] = {
        "removed": len(removed), "seeded": len(seeded),
        "removed_ids": removed, "bundles_fixed": bundles_fixed,
    }

    # --- инвентарь ---
    inv_path = data_dir / "player_inventory.json"
    inv = _read_json(inv_path)
    if inv is None:
        inv = {}
    if not isinstance(inv, dict):
        raise RuntimeError(f"{inv_path}: root is not an object")
    inv_removed = 0
    for key, cosmetics in list(inv.items()):
        if not isinstance(cosmetics, list):
            continue
        kept = [
            c for c in cosmetics
            if not (isinstance(c, dict) and c.get("item_id") in legacy_set)
        ]
        inv_removed += len(cosmetics) - len(kept)
        if len(kept) != len(cosmetics):
            inv[key] = kept
    _write_json(inv_path, inv)
    report["inventory"] = {"entries_removed": inv_removed}

    # --- избранное ---
    ops_path = data_dir / "shop_ops.json"
    ops = _read_json(ops_path)
    if ops is None:
        ops = {}
    if not isinstance(ops, dict):
        raise RuntimeError(f"{ops_path}: root is not an object")
    fav_removed = 0
    favorites = ops.get("favorites")
    if isinstance(favorites, dict):
        for key, ids in favorites.items():
            if not isinstance(ids, list):
                continue
            kept = [iid for iid in ids if iid not in legacy_set]
            fav_removed += len(ids) - len(kept)
            if len(kept) != len(ids):
                favorites[key] = kept
        # ops-журнал не трогаем — финансовая история сохраняется.
        _write_json(ops_path, ops)
    report["favorites"] = {"entries_removed": fav_removed}

    # --- кейсы ---
    cases_path = data_dir / "cases.json"
    cases = _read_json(cases_path)
    cases_updated = []
    if isinstance(cases, dict):
        for cid, rates in plan["case_drop_rates"].items():
            if cid in cases:
                cases[cid]["drop_rates"] = dict(rates)
                cases_updated.append(cid)
        _write_json(cases_path, cases)
    report["cases"] = {"updated": cases_updated}

    return report


# -------------------------------------------------------------------- pg


async def apply_pg(plan: dict[str, Any]) -> dict[str, Any]:
    """PG-ветка: shop_items + user_inventory. None если нет БД.

    Legacy-id вычисляются по PG-строкам (каталог в PG может
    отличаться от JSON), а не по JSON-плану.
    """
    badge_dicts = [
        plan["badge_dicts"][iid] for iid in sorted(plan["badge_dicts"])
    ]
    badge_ids = sorted(plan["badge_dicts"])
    try:
        from storage.db import get_pool
        from storage import shop_catalog
        pool = await get_pool()
    except Exception as exc:  # noqa: BLE001 — БД недоступна → JSON only
        return {"skipped": f"no_db: {exc}"}

    try:
        await shop_catalog.ensure_schema()
        async with pool.acquire() as conn:
            icon_ids = [
                r["item_id"] for r in await conn.fetch(
                    "SELECT item_id FROM shop_items "
                    "WHERE category='icons'")
            ]
            legacy_ids = sorted(set(icon_ids) - set(badge_ids))
            legacy_set = set(legacy_ids)
            # Bundle-списки: вычистить legacy-компоненты.
            bundle_rows = await conn.fetch(
                "SELECT item_id, bundle, is_active FROM shop_items "
                "WHERE bundle IS NOT NULL")
            bundle_updates = []
            for r in bundle_rows:
                if r["item_id"] in legacy_set:
                    continue
                bundle = r["bundle"]
                if isinstance(bundle, str):
                    try:
                        bundle = json.loads(bundle)
                    except (json.JSONDecodeError, TypeError):
                        continue
                if not isinstance(bundle, list):
                    continue
                kept = [c for c in bundle if c not in legacy_set]
                if kept == bundle:
                    continue
                new_active = bool(kept) and bool(r["is_active"])
                bundle_updates.append(
                    (json.dumps(kept), new_active, r["item_id"]))
            deleted = 0
            async with conn.transaction():
                if legacy_ids:
                    await conn.execute(
                        "DELETE FROM user_inventory "
                        "WHERE item_id = ANY($1::text[])",
                        legacy_ids)
                    res = await conn.execute(
                        "DELETE FROM shop_items "
                        "WHERE category='icons' "
                        "AND item_id <> ALL($1::text[])",
                        badge_ids,
                    )
                    deleted = int(res.split()[-1]) if res else 0
                for bundle_json, active, iid in bundle_updates:
                    await conn.execute(
                        "UPDATE shop_items SET bundle=$2::jsonb, "
                        "is_active=$3, updated_at=now() "
                        "WHERE item_id=$1",
                        iid, bundle_json, active)
        # Досев badge_* — идемпотентно (INSERT ... ON CONFLICT DO NOTHING)
        seeded = await shop_catalog.seed_defaults(badge_dicts)
        return {
            "legacy_ids": legacy_ids,
            "shop_items_deleted": deleted,
            "bundles_fixed": [u[2] for u in bundle_updates],
            "badges_seeded": seeded,
        }
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


# ------------------------------------------------------------------ main


def _load_all(data_dir: Path) -> dict[str, Any]:
    return {
        "shop_items": _read_json(data_dir / "shop_items.json") or {},
        "inventory": _read_json(data_dir / "player_inventory.json") or {},
        "ops": _read_json(data_dir / "shop_ops.json") or {},
        "cases": _read_json(data_dir / "cases.json") or {},
    }


def _report(plan: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    return {
        "data_dir": str(data_dir),
        "badges_total": plan["badges_total"],
        "legacy_badges_found": len(plan["legacy_badge_ids"]),
        "legacy_badge_ids": plan["legacy_badge_ids"],
        "inventory_users_affected": len(plan["inventory_entries_removed"]),
        "inventory_entries_removed": plan["inventory_total_removed"],
        "bundles_fixed": sorted(plan.get("bundle_fixes", {})),
        "favorites_users_affected": len(plan["favorites_removed"]),
        "favorites_entries_removed": plan["favorites_total_removed"],
        "cases_to_update": plan["cases_updated"],
        "custom_case_warnings": plan.get("custom_case_warnings", {}),
        "badges_to_seed": len(plan["badges_to_seed"]),
        "preserved": [
            "balances", "financial history (shop_ops ops, "
            "case_history, ledger)", "tags", "frames", "services",
            "color_roles", "custom non-icon items",
        ],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--apply", action="store_true",
                    help="выполнить сброс (по умолчанию dry-run)")
    ap.add_argument("--data-dir", type=Path, default=DATA_DIR,
                    help="каталог данных (default: config.DATA_DIR)")
    ap.add_argument("--out", type=Path,
                    help="куда писать JSON-отчёт (default stdout)")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)s %(message)s")
    data_dir = args.data_dir

    data = _load_all(data_dir)
    plan = plan_reset(**data)
    report = _report(plan, data_dir)

    if not args.apply:
        report["mode"] = "dry_run"
        report["note"] = (
            "Изменений не выполнялось. Production-сброс — только "
            "с отдельного разрешения владельца (--apply)."
        )
    else:
        backup = backup_files(data_dir)
        applied = apply_json(data_dir, plan)
        pg = asyncio.run(apply_pg(plan))
        # Post-check: перечитываем файлы и пересчитываем план —
        # при прерывании между операциями остатки видны сразу,
        # повторный --apply доводит миграцию до конца.
        post = plan_reset(**_load_all(data_dir))
        report.update({
            "mode": "applied",
            "backup_dir": str(backup),
            "json": applied,
            "pg": pg,
            "post_check": {
                "legacy_remaining": len(post["legacy_badge_ids"]),
                "badges_missing": len(post["badges_to_seed"]),
                "cases_pending": post["cases_updated"],
                "bundles_pending": sorted(post.get("bundle_fixes", {})),
                "clean": (
                    not post["legacy_badge_ids"]
                    and not post["badges_to_seed"]
                    and not post["cases_updated"]
                    and not post.get("bundle_fixes")
                ),
            },
        })

    text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
        print(f"written: {args.out}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
