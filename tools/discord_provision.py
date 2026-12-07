"""I9.6/I9.7 — Discord Asset Provisioning: dry-run для 64 назначений.

Покрывает утверждённый состав:
- 20 цветовых ролей (15 regular + 5 booster) — точные HEX-пары
  из assets/roles/catalog.json → Discord color + secondary_color
  (градиент), display_icon ← assets/roles/<id>.png;
- 9 дополнительных ролей (3 notification + 6 functional) — без
  градиента, с иконкой;
- 15 core-эмодзи — assets/emoji/<key>.png;
- 20 коллекционных эмодзи I9.7 — те же assets/roles/<key>.png
  под именами badge_<key> (значки рядом с никнеймом).

Режимы:
- ``--snapshot snap.json`` — полностью offline dry-run по выгрузке
  guild (роли/эмодзи/boost tier). Ничего не меняет.
- ``--live --guild-id ID`` — read-only аудит реального сервера
  (только GET). Никаких create/edit/delete без ``--apply``.
- ``--apply`` — реальные изменения (create_role/create_custom_emoji).
  Запрещено без явного разрешения владельца; по умолчанию выключено.

Идемпотентность: существующая роль/эмодзи с тем же именем
считается "use_existing" и НЕ дублируется; конфликты (несколько
одноимённых, роль выше bot.top_role, нет прав, мало boost-уровня
для градиентов/иконок, переполнены слоты эмодзи) — в отчёт.

Журнал: ``data/provision_journal.jsonl`` (DATA_DIR). Rollback-план
выдаётся в отчёте: какие ID удалить/исключить из discord.role_map.

Использование:
    python tools/discord_provision.py --snapshot guild_snapshot.json
    python tools/discord_provision.py --live --guild-id 123 \
        --token-env DISCORD_TOKEN          # read-only
    python tools/discord_provision.py --live --guild-id 123 \
        --token-env DISCORD_TOKEN --apply  # ТОЛЬКО после разрешения
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services import role_catalog  # noqa: E402

logger = logging.getLogger(__name__)

DATA_DIR = Path(os.getenv("DATA_DIR", str(ROOT / "data")))
JOURNAL_PATH = DATA_DIR / "provision_journal.jsonl"

EMOJI_DIR = ROOT / "assets" / "emoji"
ROLE_ICON_DIR = ROOT / "assets" / "roles"

# Discord: role icons + gradient требуют Server Boost; консервативно
# Level 2 для иконок, Level 3 не требуется (gradient = secondary_color).
MIN_TIER_ROLE_ICONS = 2
BASE_EMOJI_SLOTS = 50
EMOJI_SLOTS_PER_TIER = 50
MAX_EMOJI_SLOTS = 250
MAX_ROLES = 250

COLOR_GROUPS = ("regular", "booster")
EXTRA_GROUPS = ("notification", "functional")


def _hex_to_int(hex_color: str) -> int:
    return int(hex_color.lstrip("#"), 16)


def desired_roles() -> list[dict[str, Any]]:
    """Полный желаемый набор ролей из утверждённого каталога."""
    out = []
    for asset in role_catalog.load_catalog():
        out.append({
            "key": asset.id,
            "name": asset.name,
            "group": asset.group,
            "colors": list(asset.colors),
            "is_color": asset.group in COLOR_GROUPS,
            "self_assign": asset.self_assign,
            "icon_file": str(ROLE_ICON_DIR / Path(asset.file).name),
        })
    return out


def desired_emojis() -> list[dict[str, Any]]:
    """35 эмодзи: 15 core (assets/emoji/*.png) + 20 коллекционных
    значков I9.7 (assets/roles/<key>.png как badge_<key>)."""
    from config import ASSET_EMOJIS, COLLECTION_BADGE_KEYS
    out = []
    for key in ASSET_EMOJIS:
        path = EMOJI_DIR / f"{key}.png"
        out.append({
            "key": key,
            "name": key,
            "file": str(path),
            "exists": path.exists(),
        })
    for key in COLLECTION_BADGE_KEYS:
        path = ROLE_ICON_DIR / f"{key}.png"
        out.append({
            "key": f"badge_{key}",
            "name": f"badge_{key}",
            "file": str(path),
            "exists": path.exists(),
        })
    return out


def desired_role_menu_emojis() -> list[dict[str, Any]]:
    """Five additional self-assign icons; not collectible/shop badges."""
    keys = {"events", "news", "free_fire", "boy", "girl"}
    out = []
    for asset in role_catalog.load_catalog():
        if asset.id in keys and asset.self_assign:
            path = ROLE_ICON_DIR / Path(asset.file).name
            name = f"role_menu_{asset.id}"
            out.append({"key": name, "name": name, "file": str(path),
                        "exists": path.exists()})
    return out


# ------------------------------------------------------------- snapshot


def load_snapshot(path: Path) -> dict[str, Any]:
    """Формат snapshot JSON:
    {"guild_id": int, "premium_tier": int,
     "bot_top_position": int, "bot_can_manage_roles": bool,
     "roles": [{"id":int,"name":str,"position":int,"color":int,
                "has_icon":bool,"managed_by_bot":bool}],
     "emojis": [{"id":str,"name":str}]}
    """
    return json.loads(path.read_text(encoding="utf-8"))


def _audit(entry: dict[str, Any]) -> None:
    entry = {"ts": time.time(), **entry}
    try:
        JOURNAL_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(JOURNAL_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        logger.warning("provision journal write failed")


def audit_snapshot(snap: dict[str, Any]) -> dict[str, Any]:
    """Dry-run аудит против snapshot. Read-only, всегда."""
    roles = snap.get("roles", [])
    emojis = snap.get("emojis", [])
    tier = int(snap.get("premium_tier", 0))
    bot_top = int(snap.get("bot_top_position", 0))
    can_manage = bool(snap.get("bot_can_manage_roles", False))

    by_name: dict[str, list[dict]] = {}
    for r in roles:
        by_name.setdefault(str(r.get("name", "")), []).append(r)

    emoji_names = {str(e.get("name", "")) for e in emojis}
    # Discord: 50 базовых + 50 за каждый уровень буста (приближённо,
    # точный лимит проверяется в staging — зависит от типа эмодзи).
    emoji_slots = min(
        BASE_EMOJI_SLOTS + EMOJI_SLOTS_PER_TIER * max(0, tier),
        MAX_EMOJI_SLOTS)

    role_entries = []
    for want in desired_roles():
        matches = by_name.get(want["name"], [])
        entry = {
            "key": want["key"], "name": want["name"],
            "group": want["group"], "action": None, "reason": None,
            "role_id": None, "checks": [],
        }
        if len(matches) > 1:
            entry["action"] = "conflict"
            entry["reason"] = "duplicate_role_names"
            entry["role_id"] = [m.get("id") for m in matches]
        elif matches:
            m = matches[0]
            entry["action"] = "use_existing"
            entry["role_id"] = m.get("id")
            # Проверки существующей роли
            if want["is_color"] and tier < MIN_TIER_ROLE_ICONS:
                entry["checks"].append(
                    f"WARN: premium_tier={tier} < {MIN_TIER_ROLE_ICONS} "
                    "— gradient/role icon могут не отобразиться")
            if int(m.get("position", 0)) >= bot_top:
                entry["checks"].append(
                    "WARN: роль выше bot.top_role — bot не сможет "
                    "ею управлять")
        else:
            entry["action"] = "create"
            entry["reason"] = "not_found"
            if want["is_color"] and tier < MIN_TIER_ROLE_ICONS:
                entry["checks"].append(
                    f"WARN: premium_tier={tier} — градиент/иконка "
                    "требуют буст уровня 2+")
            if len(roles) + sum(
                    1 for e in role_entries if e["action"] == "create"
            ) >= MAX_ROLES:
                entry["action"] = "skip"
                entry["reason"] = "role_limit_250"
        if not can_manage:
            entry["checks"].append("WARN: у бота нет manage_roles")
        role_entries.append(entry)

    emoji_entries = []
    for want in desired_emojis():
        entry = {
            "key": want["key"], "name": want["name"],
            "action": None, "reason": None, "emoji_id": None,
        }
        if want["name"] in emoji_names:
            match = next(
                e for e in emojis if e.get("name") == want["name"])
            entry["action"] = "use_existing"
            entry["emoji_id"] = match.get("id")
        elif len(emojis) + sum(
                1 for e in emoji_entries if e["action"] == "create"
        ) >= emoji_slots:
            entry["action"] = "skip"
            entry["reason"] = f"emoji_slots_{emoji_slots}"
        else:
            entry["action"] = "create"
            entry["reason"] = "not_found"
            if not want["exists"]:
                entry["action"] = "skip"
                entry["reason"] = "asset_file_missing"
        emoji_entries.append(entry)

    report = {
        "mode": "dry_run",
        "guild_id": snap.get("guild_id"),
        "premium_tier": tier,
        "bot_can_manage_roles": can_manage,
        "bot_top_position": bot_top,
        "roles_total": len(roles),
        "roles_desired": len(role_entries),
        "roles_create": sum(1 for e in role_entries
                            if e["action"] == "create"),
        "roles_use_existing": sum(1 for e in role_entries
                                  if e["action"] == "use_existing"),
        "roles_conflict": sum(1 for e in role_entries
                              if e["action"] == "conflict"),
        "emoji_total": len(emojis),
        "emoji_slots": emoji_slots,
        "emoji_create": sum(1 for e in emoji_entries
                            if e["action"] == "create"),
        "emoji_use_existing": sum(1 for e in emoji_entries
                                  if e["action"] == "use_existing"),
        "role_entries": role_entries,
        "emoji_entries": emoji_entries,
        "role_map_suggestion": {
            e["key"]: e["role_id"]
            for e in role_entries
            if e["action"] == "use_existing"
            and isinstance(e["role_id"], int)
        },
        "rollback_plan": {
            "note": "apply не выполнялся; при реальном apply "
                    "удалить созданные роли/эмодзи и исключить "
                    "ключи из discord.role_map",
            "emoji_names_to_delete": [
                e["name"] for e in emoji_entries
                if e["action"] == "create"],
        },
        "warnings": [
            c for e in role_entries for c in e.get("checks", [])
        ],
    }
    _audit({"event": "audit_snapshot", "guild_id": snap.get("guild_id"),
            "roles_create": report["roles_create"],
            "emoji_create": report["emoji_create"]})
    return report


# ----------------------------------------------------------------- live


async def _live_snapshot(guild) -> dict[str, Any]:
    """Read-only снимок guild для аудита (без единой мутации)."""
    me = guild.me
    bot_top = me.top_role.position if me and me.top_role else 0
    can_manage = bool(
        me and me.guild_permissions.manage_roles)
    roles = []
    async for r in guild.fetch_roles():
        roles.append({
            "id": r.id, "name": r.name, "position": r.position,
            "color": getattr(r.color, "value", 0),
            "has_icon": bool(getattr(r, "icon", None)),
            "managed_by_bot": bool(getattr(r, "managed", False)),
        })
    emojis = [{"id": str(e.id), "name": e.name}
              for e in await guild.fetch_emojis()]
    return {
        "guild_id": guild.id,
        "premium_tier": int(getattr(guild, "premium_tier", 0)),
        "boost_count": int(getattr(guild, "premium_subscription_count", 0)),
        "bot_top_position": bot_top,
        "bot_can_manage_roles": can_manage,
        "roles": roles, "emojis": emojis,
    }


async def _apply(guild, report: dict[str, Any]) -> dict[str, Any]:
    """Реальное создание недостающих ролей/эмодзи. ТОЛЬКО --apply.

    Идемпотентно: повторный запуск видит use_existing и не создаёт
    дубликаты. Каждая операция журналируется; при ошибке — continue.
    """
    results = {"roles_created": [], "emoji_created": [], "errors": []}

    # --- роли ---
    name_to_role = {r.name: r for r in guild.roles}
    for want in desired_roles():
        entry = next(
            e for e in report["role_entries"] if e["key"] == want["key"])
        if entry["action"] != "create":
            continue
        try:
            icon_path = Path(want["icon_file"])
            display_icon = None
            if icon_path.exists():
                display_icon = icon_path.read_bytes()
            color = _hex_to_int(want["colors"][0])
            secondary = (
                _hex_to_int(want["colors"][1])
                if want["is_color"] else None)
            role = await guild.create_role(
                name=want["name"],
                color=color,
                secondary_color=secondary,
                display_icon=display_icon,
                hoist=False,
                mentionable=want["self_assign"],
                reason="I9.6 asset provisioning",
            )
            results["roles_created"].append(
                {"key": want["key"], "role_id": role.id})
            _audit({"event": "role_created", "key": want["key"],
                    "role_id": role.id, "guild_id": guild.id})
        except Exception as exc:  # noqa: BLE001
            results["errors"].append(
                {"key": want["key"], "kind": "role", "error": str(exc)})
            _audit({"event": "role_error", "key": want["key"],
                    "error": str(exc)})

    # --- эмодзи ---
    existing_names = {e.name for e in await guild.fetch_emojis()}
    for want in desired_emojis():
        entry = next(
            e for e in report["emoji_entries"] if e["key"] == want["key"])
        if entry["action"] != "create":
            continue
        path = Path(want["file"])
        try:
            image = path.read_bytes()
            emoji = await guild.create_custom_emoji(
                name=want["name"], image=image,
                reason="I9.6 asset provisioning")
            results["emoji_created"].append(
                {"key": want["key"], "emoji_id": str(emoji.id)})
            _audit({"event": "emoji_created", "key": want["key"],
                    "emoji_id": str(emoji.id), "guild_id": guild.id})
        except Exception as exc:  # noqa: BLE001
            results["errors"].append(
                {"key": want["key"], "kind": "emoji",
                 "error": str(exc)})
            _audit({"event": "emoji_error", "key": want["key"],
                    "error": str(exc)})
    return results


async def _run_live(args) -> int:
    token = os.getenv(args.token_env, "")
    if not token:
        print(f"env {args.token_env} не задан", file=sys.stderr)
        return 2
    import discord

    intents = discord.Intents.none()
    client = discord.Client(intents=intents)

    @client.event
    async def on_ready():
        try:
            guild = client.get_guild(args.guild_id) \
                or await client.fetch_guild(args.guild_id)
            snap = await _live_snapshot(guild)
            report = audit_snapshot(snap)
            print(json.dumps(report, ensure_ascii=False, indent=2,
                             default=str))
            if args.apply:
                applied = await _apply(guild, report)
                print("APPLIED:", json.dumps(
                    applied, ensure_ascii=False, default=str))
        finally:
            await client.close()

    await client.start(token)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--snapshot", type=Path,
                     help="JSON-выгрузка guild для offline dry-run")
    src.add_argument("--live", action="store_true",
                     help="read-only аудит реального сервера")
    ap.add_argument("--guild-id", type=int)
    ap.add_argument("--token-env", default="DISCORD_TOKEN",
                    help="env-переменная с токеном (только --live)")
    ap.add_argument("--apply", action="store_true",
                    help="выполнить создание (по умолчанию dry-run)")
    ap.add_argument("--out", type=Path,
                    help="куда писать JSON-отчёт (default stdout)")
    args = ap.parse_args()

    if args.snapshot:
        snap = load_snapshot(args.snapshot)
        report = audit_snapshot(snap)
        text = json.dumps(report, ensure_ascii=False, indent=2,
                          default=str)
        if args.out:
            args.out.write_text(text, encoding="utf-8")
            print(f"written: {args.out}")
        else:
            print(text)
        return 0

    if args.live:
        if not args.guild_id:
            print("--live требует --guild-id", file=sys.stderr)
            return 2
        return asyncio.run(_run_live(args))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
