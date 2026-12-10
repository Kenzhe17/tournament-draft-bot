"""Explicit owner-only Soft install phases. No startup writes or destructive cleanup.

The journal records intent before a Discord create/send. An uncertain result
is never retried automatically; the operator must reconcile it against Discord.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import unicodedata
import time
from datetime import datetime, timezone
from pathlib import Path

import discord

from services import channel_routing, role_catalog, settings_service
from storage import ui_bindings_store

ROOT = Path(__file__).resolve().parents[1]
GUILD_ID = 1196165488565289012
SOCIAL_CATEGORY = 1563617333216415814
VERSION = "soft-20261207-v1"
REASON = "Owner-approved r!z3 Soft migration"
log = logging.getLogger(__name__)
STATIC_ROUTES = {
    "info": 1468250268041871525,
    "roles": 1563621362919276605,
}
SLOTS = ("ticket_panel", "info", "roles", "social", "profile_hub", "shop_hub")


def manifest():
    return json.loads((ROOT / "docs/owner_server_layout_manifest.json").read_text(encoding="utf-8"))


class InstallBlocked(RuntimeError):
    pass


def mutation_delay(step: str) -> float:
    """Conservative spacing, not Discord's actual dynamic rate limits."""
    if step.startswith("emoji:"):
        return 10.0
    if step.startswith("role:"):
        return 5.0
    if step.startswith(("channel:", "layout:")):
        return 3.0
    if step.startswith("panel:"):
        return 2.0
    return 0.0


async def verify_receipt(verify, result):
    """Retry bounded READS only; respect rate limits, never retry writes here."""
    for attempt in range(4):
        try:
            await verify(result)
            return
        except discord.RateLimited as exc:
            delay = float(exc.retry_after)
        except discord.HTTPException as exc:
            if exc.status == 429:
                # HTTP Retry-After is in seconds. If missing, stop rather
                # than guessing Discord's resource-specific limit.
                header = exc.response.headers.get("Retry-After")
                if header is None:
                    raise
                delay = float(header)
            elif exc.status in (500, 502, 503, 504):
                delay = 5.0 * (2 ** attempt)
            else:
                raise
        except (OSError, TimeoutError):
            delay = 5.0 * (2 ** attempt)
        if attempt == 3 or not 0 <= delay <= 300:
            raise InstallBlocked("Проверка результата отложена; receipt сохранён, повтори этап позже.")
        await asyncio.sleep(delay + 1.0)


async def retry_idempotent_edit(edit, *, label):
    """Only a same-ID cosmetic PATCH. Never retry create/send on ambiguity."""
    for attempt in range(6):
        try:
            return await edit()
        except discord.RateLimited as exc:
            delay = float(exc.retry_after)
            if attempt == 5 or not 0 <= delay <= 3600:
                raise
            log.warning("Soft install %s rate limited; waiting %.2fs", label, delay + 2)
            await asyncio.sleep(delay + 2)


def pre_dispatch_limit(exc):
    """Only local bucket acquire is evidence of no HTTP dispatch."""
    frames = []
    tb = exc.__traceback__
    while tb is not None:
        code = tb.tb_frame.f_code
        frames.append((code.co_filename.replace(chr(92), "/"), code.co_name))
        tb = tb.tb_next
    return len(frames) >= 3 and all(
        path.endswith("/discord/http.py") and name == expected
        for (path, name), expected in zip(frames[-3:], ("request", "__aenter__", "acquire"))
    )


class Journal:
    """Dedicated PG journal, separate from economy and user data."""
    def __init__(self, conn, guild_id, version=VERSION):
        self.conn, self.guild_id, self.version = conn, guild_id, version

    async def install(self):
        await self.conn.execute("""CREATE TABLE IF NOT EXISTS owner_soft_install (
            guild_id bigint NOT NULL, version text NOT NULL, step text NOT NULL,
            state text NOT NULL CHECK (state IN ('intent','done')),
            result jsonb, updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (guild_id,version,step))""")

    async def _finish(self, step, result, verify):
        # Verification is read-only; transient failures here must never
        # cause an already accepted Discord mutation to be sent again.
        await verify_receipt(verify, result)
        await self.conn.execute(
            """UPDATE owner_soft_install SET state='done', result=$4::jsonb, updated_at=now()
               WHERE guild_id=$1 AND version=$2 AND step=$3 AND state='intent'""",
            self.guild_id, self.version, step, json.dumps(result))
        return result

    async def once(self, step, action, verify, *, recover=None, retry_pre_dispatch=False, prepare_recovery=None):
        row = await self.conn.fetchrow(
            "SELECT state,result FROM owner_soft_install WHERE guild_id=$1 AND version=$2 AND step=$3",
            self.guild_id, self.version, step)
        if row:
            result = row["result"]
            if isinstance(result, str):
                result = json.loads(result)
            if isinstance(result, dict) and "_not_sent_until" in result:
                if not retry_pre_dispatch or row["state"] != "intent":
                    raise InstallBlocked("Не подтверждён режим повторения: " + step)
                await self._wait_not_sent(step, result)
                return await self._run_action(step, action, verify, retry_pre_dispatch=True)
            if result is None:
                if row["state"] != "intent" or (recover is None and prepare_recovery is None):
                    raise InstallBlocked("Неопределённый результат: " + step + ". Нужна сверка.")
                if prepare_recovery is not None:
                    await prepare_recovery()
                return await self._run_action(step, action, verify,
                                              first_action=recover,
                                              retry_pre_dispatch=retry_pre_dispatch)
            if row["state"] == "done":
                await verify_receipt(verify, result)
                return result
            # A persisted Discord receipt survives a restart or failed GET.
            return await self._finish(step, result, verify)
        delay = mutation_delay(step)
        if delay:
            await asyncio.sleep(delay)
        await self.conn.execute(
            "INSERT INTO owner_soft_install(guild_id,version,step,state) VALUES($1,$2,$3,'intent')",
            self.guild_id, self.version, step)
        return await self._run_action(step, action, verify,
                                      retry_pre_dispatch=retry_pre_dispatch)

    async def _wait_not_sent(self, step, receipt):
        until = float(receipt["_not_sent_until"])
        if not math.isfinite(until):
            raise InstallBlocked("Некорректный срок лимита: " + step)
        delay = max(0.0, until - time.time())
        if delay > 3600:
            raise InstallBlocked("Длительный лимит Discord; безопасная пауза записана: " + step)
        if delay:
            log.warning("Soft install %s pre-dispatch rate limit; waiting %.2fs", step, delay)
            await asyncio.sleep(delay)
        await self.conn.execute(
            """UPDATE owner_soft_install SET result=NULL, updated_at=now()
               WHERE guild_id=$1 AND version=$2 AND step=$3 AND state='intent'""",
            self.guild_id, self.version, step)

    async def _run_action(self, step, action, verify, *, retry_pre_dispatch=False, first_action=None):
        for attempt in range(8):
            try:
                result = await (first_action if attempt == 0 and first_action is not None else action)()
            except discord.RateLimited as exc:
                delay = float(exc.retry_after)
                # Never skip a legacy reconciliation that itself was rate-limited.
                if (first_action is not None and attempt == 0) or not retry_pre_dispatch or not pre_dispatch_limit(exc) or not math.isfinite(delay) or delay < 0:
                    raise
                receipt = {"_not_sent_until": time.time() + delay + 2}
                await self.conn.execute(
                    """UPDATE owner_soft_install SET result=$4::jsonb, updated_at=now()
                       WHERE guild_id=$1 AND version=$2 AND step=$3 AND state='intent'""",
                    self.guild_id, self.version, step, json.dumps(receipt))
                if attempt == 7:
                    raise InstallBlocked("Лимит Discord; безопасная пауза записана: " + step)
                await self._wait_not_sent(step, receipt)
                continue
            return await self._save_receipt(step, result, verify)

    async def claim_dawn_incident(self):
        claimed = await self.conn.fetchval(
            """UPDATE owner_soft_install SET updated_at=now()
               WHERE guild_id=$1 AND version=$2 AND step='role:dawn'
                 AND state='intent' AND result IS NULL
                 AND updated_at BETWEEN $3 AND $4 RETURNING step""",
            self.guild_id, self.version,
            datetime(2026, 12, 7, 18, 27, 10, tzinfo=timezone.utc),
            datetime(2026, 12, 7, 18, 27, 20, tzinfo=timezone.utc))
        if claimed != "role:dawn":
            raise InstallBlocked("Не подтверждена исходная операция dawn; повтор запрещён.")

    async def claim_info_preflight_incident(self):
        """Only the logged 2026-12-08 no_rules_channel incident, before send/edit."""
        claimed = await self.conn.fetchval(
            """UPDATE owner_soft_install SET updated_at=now()
               WHERE guild_id=$1 AND version=$2 AND step='panel:info'
                 AND state='intent' AND result IS NULL
                 AND updated_at BETWEEN $3 AND $4 RETURNING step""",
            self.guild_id, self.version,
            datetime(2026, 12, 8, 4, 24, 8, tzinfo=timezone.utc),
            datetime(2026, 12, 8, 4, 24, 11, tzinfo=timezone.utc))
        if claimed != "panel:info":
            raise InstallBlocked("Неопределённый результат: panel:info. Нужна сверка.")
        log.info("Soft install recovering historical no_rules_channel preflight incident")

    async def _save_receipt(self, step, result, verify):
        # Save receipt BEFORE any verification request. Do not repeat a
        # mutation if a subsequent CDN/API GET fails.
        await self.conn.execute(
            """UPDATE owner_soft_install SET result=$4::jsonb, updated_at=now()
               WHERE guild_id=$1 AND version=$2 AND step=$3 AND state='intent'""",
            self.guild_id, self.version, step, json.dumps(result))
        return await self._finish(step, result, verify)

    async def check_manual_binding(self, step, cid):
        """Reject conflicting/ambiguous create receipts before editing ACL."""
        row = await self.conn.fetchrow(
            "SELECT state,result FROM owner_soft_install WHERE guild_id=$1 AND version=$2 AND step=$3",
            self.guild_id, self.version, step)
        if row is None:
            return
        old = row["result"]
        if isinstance(old, str):
            old = json.loads(old)
        if isinstance(old, dict) and old.get("id") == cid:
            return
        if (row["state"] == "intent" and isinstance(old, dict)
                and set(old) == {"_not_sent_until"}
                and isinstance(old["_not_sent_until"], (int, float))
                and math.isfinite(old["_not_sent_until"])):
            return
        raise InstallBlocked("Нельзя заменить существующий или неопределённый результат: " + step)

    async def bind_existing_channel(self, step, receipt, verify):
        """Owner-approved read-only adoption; caller holds the migration lock.

        Never replace an ambiguous delivery or a different Discord receipt.
        A persisted no-dispatch cooldown may be superseded by an existing ID,
        because this path does not issue a Discord create request.
        """
        await verify(receipt)
        row = await self.conn.fetchrow(
            "SELECT state,result FROM owner_soft_install WHERE guild_id=$1 AND version=$2 AND step=$3",
            self.guild_id, self.version, step)
        if row:
            old = row["result"]
            if isinstance(old, str):
                old = json.loads(old)
            if isinstance(old, dict) and old.get("id") == receipt["id"]:
                await verify(old)
                if row["state"] == "done":
                    return old
                return await self._finish(step, old, verify)
            if (row["state"] != "intent" or not isinstance(old, dict)
                    or set(old) != {"_not_sent_until"}
                    or not isinstance(old["_not_sent_until"], (float, int))
                    or not math.isfinite(old["_not_sent_until"])):
                raise InstallBlocked("Нельзя заменить существующий или неопределённый результат: " + step)
            claimed = await self.conn.fetchval(
                """UPDATE owner_soft_install SET state='done', result=$4::jsonb, updated_at=now()
                   WHERE guild_id=$1 AND version=$2 AND step=$3 AND state='intent'
                     AND result=$5::jsonb RETURNING step""",
                self.guild_id, self.version, step, json.dumps(receipt), json.dumps(old))
        else:
            claimed = await self.conn.fetchval(
                """INSERT INTO owner_soft_install(guild_id,version,step,state,result)
                   VALUES($1,$2,$3,'done',$4::jsonb)
                   ON CONFLICT DO NOTHING RETURNING step""",
                self.guild_id, self.version, step, json.dumps(receipt))
        if claimed != step:
            raise InstallBlocked("Журнал изменился; повтори проверку: " + step)
        return receipt

    async def confirmed_result(self, step):
        row = await self.conn.fetchrow(
            "SELECT state,result FROM owner_soft_install WHERE guild_id=$1 AND version=$2 AND step=$3",
            self.guild_id, self.version, step)
        if not row or row["state"] != "done" or row["result"] is None:
            raise InstallBlocked("Не подтверждена резервная копия: " + step)
        value = row["result"]
        return json.loads(value) if isinstance(value, str) else value

    async def completed(self, step):
        return bool(await self.conn.fetchval(
            "SELECT state='done' FROM owner_soft_install WHERE guild_id=$1 AND version=$2 AND step=$3",
            self.guild_id, self.version, step))

    async def status(self):
        return await self.conn.fetch(
            "SELECT step,state,result FROM owner_soft_install WHERE guild_id=$1 AND version=$2 ORDER BY step",
            self.guild_id, self.version)


def require_guild(guild):
    if guild is None or guild.id != GUILD_ID or guild.me is None:
        raise InstallBlocked("Неверный сервер или бот недоступен.")
    if not guild.me.guild_permissions.administrator:
        raise InstallBlocked("Требуются существующие права администратора бота.")


def card_overwrites(category, guild):
    # Preserve visibility restrictions inherited from category; never broaden
    # participant visibility. Deny ordinary writes and slash commands.
    result = {}
    for target, old in category.overwrites.items():
        allow, deny = old.pair()
        result[target] = discord.PermissionOverwrite.from_pair(allow, deny)
    result.setdefault(guild.default_role, discord.PermissionOverwrite())
    for target, ow in result.items():
        if target.id == guild.me.id:
            continue
        ow.send_messages = False
        ow.create_public_threads = False
        ow.create_private_threads = False
        ow.send_messages_in_threads = False
        ow.use_application_commands = False
    result[guild.me] = discord.PermissionOverwrite(
        view_channel=True, send_messages=True, read_message_history=True,
        attach_files=True, embed_links=True)
    return result


def validate_manual_channel_ids(social_channel_id, bot_channel_id):
    if social_channel_id is None and bot_channel_id is None:
        return {}
    ids = (social_channel_id, bot_channel_id)
    if any(not isinstance(x, int) or isinstance(x, bool) or not 0 < x < 2**63 for x in ids):
        raise InstallBlocked("Укажи оба корректных ID каналов.")
    if ids[0] == ids[1]:
        raise InstallBlocked("Каналы должны быть разными.")
    spec = manifest()
    protected = {int(x) for x in spec.get("protected_channel_ids", [])}
    for group in ("categories", "channels", "retire_channels", "historical_hidden_renames"):
        protected.update(int(row["id"]) for row in spec.get(group, []))
    protected.update(STATIC_ROUTES.values())
    protected.update((SOCIAL_CATEGORY, 1200125075156910181))
    if protected.intersection(ids):
        raise InstallBlocked("Нельзя использовать защищённый канал.")
    return dict(zip(("social_panel", "bot_panel"), ids))


def verify_manual_identity(ch, guild, category, spec, marker):
    if (not isinstance(ch, discord.TextChannel) or ch.type != discord.ChannelType.text
            or ch.guild.id != guild.id or ch.category_id != category.id
            or ch.topic not in (None, "", marker)
            or not layout_name_matches(ch.name, spec["name"], ch.type)):
        raise InstallBlocked("Неверное имя, категория, тип или тема канала: " + spec["key"])


def overwrite_acl(overwrites):
    return sorted((target.id, *[p.value for p in ow.pair()])
                  for target, ow in overwrites.items())


def acl_nonwrite_projection(acl, bot_id):
    """Do not modify non-bot permissions other than the five write flags."""
    mask = discord.Permissions(
        send_messages=True, create_public_threads=True, create_private_threads=True,
        send_messages_in_threads=True, use_application_commands=True).value
    return sorted((cid, allow & ~mask, deny & ~mask)
                  for cid, allow, deny in acl
                  if cid != bot_id and ((allow | deny) & ~mask))


def verify_manual_acl_repair(ch, guild, category, spec, marker):
    verify_manual_identity(ch, guild, category, spec, marker)
    expected = overwrite_acl(card_overwrites(category, guild))
    before = channel_acl(ch)
    if acl_nonwrite_projection(before, guild.me.id) != acl_nonwrite_projection(expected, guild.me.id):
        raise InstallBlocked("Отдельные права видимости/чтения или другие нестандартные права; нужна ручная сверка: " + spec["key"])
    return before, expected


def verify_manual_channel(ch, guild, category, spec, marker):
    verify_manual_identity(ch, guild, category, spec, marker)
    expected_acl = overwrite_acl(card_overwrites(category, guild))
    if channel_acl(ch) != expected_acl:
        raise InstallBlocked("Права канала не совпадают с безопасным шаблоном: " + spec["key"])
    perms = ch.permissions_for(guild.me)
    if not all((perms.view_channel, perms.send_messages, perms.read_message_history,
                perms.attach_files, perms.embed_links)):
        raise InstallBlocked("Недостаточно прав бота: " + spec["key"])


async def repair_manual_acl(guild, journal, category, spec, marker, cid):
    """Journal before/after for exactly one owner-selected channel; no create."""
    key = spec["key"]
    step = "channel:acl:" + key
    async def inspect():
        cat = await guild.fetch_channel(category.id)
        if (not isinstance(cat, discord.CategoryChannel) or cat.guild.id != guild.id
                or cat.id != SOCIAL_CATEGORY):
            raise InstallBlocked("Категория social изменилась.")
        ch = await guild.fetch_channel(cid)
        if ch.id != cid:
            raise InstallBlocked("Неверный ID канала: " + key)
        before, expected = verify_manual_acl_repair(ch, guild, cat, spec, marker)
        return ch, cat, before, expected

    ch, cat, before, expected = await inspect()
    # Already-correct manual channels require no additional write or backup.
    if before == expected and not await journal.completed(step + ":backup"):
        verify_manual_channel(ch, guild, cat, spec, marker)
        return

    async def snapshot():
        return {"id": cid, "before": before, "expected": expected}

    async def verify_snapshot(r):
        _, _, live, target = await inspect()
        if (r["id"] != cid or [tuple(x) for x in r["expected"]] != target
                or live not in ([tuple(x) for x in r["before"]], target)):
            raise InstallBlocked("Права или категория изменились после снимка: " + key)

    saved = await journal.once(step + ":backup", snapshot, verify_snapshot)

    async def verify(r):
        ch, cat, live, target = await inspect()
        if r["id"] != cid or [tuple(x) for x in saved["expected"]] != target:
            raise InstallBlocked("Шаблон прав изменился: " + key)
        verify_manual_channel(ch, guild, cat, spec, marker)

    async def action():
        ch, cat, live, target = await inspect()
        if target != [tuple(x) for x in saved["expected"]]:
            raise InstallBlocked("Шаблон прав изменился: " + key)
        if live != target:
            if live != [tuple(x) for x in saved["before"]]:
                raise InstallBlocked("Исходные права изменились: " + key)
            await ch.edit(overwrites=card_overwrites(cat, guild), reason=REASON)
        return {"id": cid}

    async def recover():
        # Unknown PATCH: accept only if a read proves the complete target ACL.
        await verify({"id": cid})
        return {"id": cid}

    await journal.once(step, action, verify, recover=recover, retry_pre_dispatch=True)
    log.info("Soft install confirmed ACL %s id=%s", key, cid)


async def prepare_channels(guild, journal, actor_id, *, social_channel_id=None, bot_channel_id=None):
    require_guild(guild)
    category = await guild.fetch_channel(SOCIAL_CATEGORY)
    if not isinstance(category, discord.CategoryChannel):
        raise InstallBlocked("Категория social не найдена.")
    manual = validate_manual_channel_ids(social_channel_id, bot_channel_id)
    # Validate both selected channels before changing any binding.
    if manual:
        fresh = await guild.fetch_channels()
        for key, cid in manual.items():
            spec = next(c for c in manifest()["create_channels"] if c["key"] == key)
            marker = f"rz3-owner-soft:{VERSION}:{key}"
            ch = await guild.fetch_channel(cid)
            if ch.id != cid:
                raise InstallBlocked("Неверный ID канала: " + key)
            verify_manual_acl_repair(ch, guild, category, spec, marker)
            await journal.check_manual_binding("channel:" + key, cid)
            if any(other.id != cid and getattr(other, "topic", None) == marker for other in fresh):
                raise InstallBlocked("Другой канал уже имеет маркер: " + key)
        # Both channels are preflighted before any ACL modification.
        for key, cid in manual.items():
            spec = next(c for c in manifest()["create_channels"] if c["key"] == key)
            marker = f"rz3-owner-soft:{VERSION}:{key}"
            await repair_manual_acl(guild, journal, category, spec, marker, cid)
    route_ids = dict(STATIC_ROUTES)
    for route, key in (("social", "social_panel"), ("bots", "bot_panel")):
        spec = next(c for c in manifest()["create_channels"] if c["key"] == key)
        marker = f"rz3-owner-soft:{VERSION}:{key}"

        async def verify(r):
            ch = await guild.fetch_channel(r["id"])
            if r.get("adopted") is True:
                if ch.id != r["id"]:
                    raise InstallBlocked("Неверный ID канала: " + key)
                verify_manual_channel(ch, guild, category, spec, marker)
                return
            if (not isinstance(ch, discord.TextChannel) or ch.guild.id != guild.id
                    or ch.category_id != category.id or ch.topic != marker
                    or not layout_name_matches(ch.name, spec["name"], ch.type)):
                raise InstallBlocked("Неверная привязка нового канала: " + key)
            if not ch.permissions_for(guild.me).send_messages:
                raise InstallBlocked("Бот не может публиковать: " + key)

        async def action():
            # Marker only identifies our migration-created channel. An existing
            # same-name unmarked channel is a conflict, never silently adopted.
            fresh = await guild.fetch_channels()
            marked = [ch for ch in fresh if getattr(ch, "topic", None) == marker]
            if len(marked) == 1:
                return {"id": marked[0].id}
            if marked or any(ch.name == spec["name"] and getattr(ch, "category_id", None) == category.id for ch in fresh):
                raise InstallBlocked("Конфликт имени/маркера: " + key)
            ch = await guild.create_text_channel(
                spec["name"], category=category, topic=marker,
                overwrites=card_overwrites(category, guild), reason=REASON)
            return {"id": ch.id}

        if manual:
            result = await journal.bind_existing_channel(
                "channel:" + key, {"id": manual[key], "adopted": True}, verify)
        else:
            result = await journal.once("channel:" + key, action, verify, retry_pre_dispatch=True)
        route_ids[route] = result["id"]
        log.info("Soft install confirmed channel:%s id=%s", key, result["id"])
    route_ids["tickets"] = route_ids["bots"]
    route_ids["chat"] = 1200125075156910181
    service = settings_service.settings_service
    if not service.available:
        raise InstallBlocked("Runtime settings unavailable")
    for route, cid in route_ids.items():
        channel = await guild.fetch_channel(cid)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
            raise InstallBlocked("Неверный канал: " + route)
        key = channel_routing.ROUTE_SETTINGS[route]
        if await service.get(guild.id, key) != cid:
            await service.set(guild.id, key, cid, actor_id=actor_id,
                              correlation_id=VERSION)
        if channel_routing.configured_id(guild.id, route) != cid:
            raise InstallBlocked("Настройка не подтверждена: " + route)
    return route_ids


async def upload_emojis(guild, journal):
    require_guild(guild)
    from services.owner_emoji_assets import desired_emojis, desired_role_menu_emojis
    want = desired_emojis() + desired_role_menu_emojis()
    if len(want) != 40:
        raise InstallBlocked("Неполный каталог эмодзи и значков меню.")
    live = await guild.fetch_emojis()
    missing = [x for x in want if not any(e.name == x["name"] for e in live)]
    if sum(not e.animated for e in live) + len(missing) > guild.emoji_limit:
        raise InstallBlocked("Недостаточно свободных слотов эмодзи.")
    for asset in want:
        validate_png(Path(asset["file"]), max_bytes=256 * 1024)
    if len({x["name"] for x in want}) != len(want):
        raise InstallBlocked("Повторяющиеся имена эмодзи в каталоге.")
    for asset in want:
        if sum(e.name == asset["name"] for e in live) > 1:
            raise InstallBlocked("Конфликт имени эмодзи: " + asset["name"])
    mapping = {}
    for spec in want:
        name = spec["name"]

        async def verify(r):
            matching = [e for e in await guild.fetch_emojis() if e.name == name]
            if len(matching) != 1 or matching[0].id != r["id"] or matching[0].animated or matching[0].roles:
                raise InstallBlocked("Конфликт эмодзи: " + name)
            import io
            from PIL import Image, ImageChops
            expected = Image.open(spec["file"]).convert("RGBA")
            actual = Image.open(io.BytesIO(await matching[0].read())).convert("RGBA")
            if expected.size != actual.size or any(b.getbbox() for b in ImageChops.difference(expected, actual).split()):
                raise InstallBlocked("Существующий эмодзи отличается от утвержденного PNG: " + name)

        async def action():
            matching = [e for e in await guild.fetch_emojis() if e.name == name]
            if len(matching) > 1:
                raise InstallBlocked("Дублированное имя эмодзи: " + name)
            if matching:
                return {"id": matching[0].id}
            e = await guild.create_custom_emoji(
                name=name, image=Path(spec["file"]).read_bytes(), reason=REASON)
            return {"id": e.id}

        result = await journal.once("emoji:" + name, action, verify, retry_pre_dispatch=True)
        mapping[name] = str(result["id"])
        log.info("Soft install confirmed emoji:%s id=%s", name, result["id"])
    # Keep binding persistent across restarts. No Railway env changes needed.
    await settings_service.settings_service.set(
        guild.id, "discord.asset_emoji_map", mapping, correlation_id=VERSION)
    apply_emoji_map(mapping)
    return mapping


def validate_png(path: Path, *, max_bytes: int):
    from PIL import Image
    if not path.is_file() or path.stat().st_size > max_bytes:
        raise InstallBlocked("Отсутствует PNG или превышен размер: " + path.name)
    try:
        with Image.open(path) as img:
            if img.format != "PNG" or img.is_animated:
                raise InstallBlocked("Неверный формат PNG: " + path.name)
            img.verify()
    except (OSError, SyntaxError) as exc:
        raise InstallBlocked("Повреждённый PNG: " + path.name) from exc


def apply_emoji_map(mapping):
    from config import ASSET_EMOJIS, BADGE_EMOJIS
    if not isinstance(mapping, dict):
        return
    for target in (ASSET_EMOJIS, BADGE_EMOJIS):
        for name in target:
            value = mapping.get(name)
            if isinstance(value, str) and value.isdecimal() and int(value) > 0:
                target[name] = value


async def configure_card_inputs(bot, guild, actor_id, *, rules_channel=None,
                                ticket_category=None, ticket_log=None, ticket_staff=None):
    """Explicit owner selection only; never guess channels or support roles."""
    from cogs import social_tickets
    from services.social_ticket_policy import Config
    require_guild(guild)
    service = settings_service.settings_service
    changes = {}
    if rules_channel is not None:
        channel = await channel_routing.resolve_explicit(guild, rules_channel.id)
        if channel is None:
            raise InstallBlocked("Канал правил недоступен.")
        changes["discord.rules_channel_id"] = channel.id
    ticket_args = (ticket_category, ticket_log, ticket_staff)
    if any(x is not None for x in ticket_args):
        if not all(x is not None and x.guild.id == guild.id for x in ticket_args):
            raise InstallBlocked("Укажи категорию, закрытый архив и роль поддержки тикетов вместе.")
        if ticket_staff.is_default() or ticket_staff.managed:
            raise InstallBlocked("Недопустимая роль поддержки тикетов.")
        config = Config(guild.id, ticket_category.id, ticket_log.id, (ticket_staff.id,))
        active = social_tickets._resolve_config(guild.id)
        if active is not None and active != config:
            raise InstallBlocked("Тикеты уже настроены иначе; изменение требует отдельной сверки.")
        panel_id = channel_routing.configured_id(guild.id, "tickets")
        if not panel_id or ticket_log.id == panel_id:
            raise InstallBlocked("Архив тикетов должен быть отдельным закрытым каналом.")
        probe = social_tickets.TicketService(bot, None, config,
            panel_channel_id=panel_id, panel_message_id=None)
        try:
            await probe.config_objects(guild)
        except PermissionError as exc:
            raise InstallBlocked(str(exc)) from exc
        changes.update({"discord.ticket_category_id": config.category_id,
                        "discord.ticket_log_channel_id": config.log_channel_id,
                        "discord.ticket_staff_role_ids": list(config.staff_ids)})
    for key, value in changes.items():
        if await service.get(guild.id, key) != value:
            await service.set(guild.id, key, value, actor_id=actor_id,
                              correlation_id=VERSION)
        if await service.get(guild.id, key) != value:
            raise InstallBlocked("Настройка не подтверждена: " + key)


async def preflight_cards(bot, guild):
    """Read-only check before any panel journal intent or message mutation."""
    from services import d8_panels
    from cogs import social_panels, social_tickets
    from services import voice_control as vc
    errors = []
    for slot in SLOTS:
        route = "social" if slot == "social" else d8_panels.PANEL_BUILDERS[slot]["route"]
        cid = channel_routing.configured_id(guild.id, route)
        channel = await channel_routing.resolve_explicit(guild, cid, send=True)
        if channel is None:
            errors.append(slot + ": канал недоступен")
            continue
        if slot == "ticket_panel":
            config = social_tickets._resolve_config(guild.id)
            if config is None:
                errors.append("ticket_panel: укажи ticket_category, ticket_log, ticket_staff")
                continue
            existing = social_tickets._services.get(guild.id)
            if existing is not None and existing.config != config:
                errors.append("ticket_panel: конфигурация активного сервиса отличается")
                continue
            if config.log_channel_id == cid:
                errors.append("ticket_panel: архив не может быть публичной панелью")
                continue
            probe = social_tickets.TicketService(bot, None, config,
                panel_channel_id=cid, panel_message_id=None)
            try:
                await probe.config_objects(guild)
            except PermissionError as exc:
                errors.append("ticket_panel: " + str(exc))
        elif slot == "social":
            social_panels._panel_view(guild_id=guild.id, channel_id=cid)
        else:
            if slot == "info":
                rules_id = channel_routing.configured_id(guild.id, "rules")
                if not rules_id or await channel_routing.resolve_explicit(guild, rules_id) is None:
                    errors.append("info: укажи rules_channel (существующий канал правил)")
                    continue
            view, reason = await d8_panels.build_slot_view(slot, guild, cid)
            if view is None:
                errors.append(slot + ": " + (reason or "not_publishable"))
            if slot == "roles":
                menu = await d8_panels.role_menu_emojis(guild)
                expected = {("badge_" if a.group in role_catalog.COLOR_GROUPS else "role_menu_") + a.id
                            for a in role_catalog.load_catalog() if a.self_assign}
                if len(expected) != 25 or not expected <= menu.keys():
                    errors.append("roles: не подтверждены 25 значков меню")
                keys = {a.id for a in role_catalog.load_catalog() if a.self_assign}
                if not keys <= role_catalog.configured_keys(guild.id):
                    errors.append("roles: неполная привязка ролей")
    voice_id = 1556605952944513075
    if bot.get_cog("VoiceControlCog") is None or await channel_routing.resolve_explicit(guild, voice_id, send=True) is None:
        errors.append("voice_control: канал или сервис недоступен")
    else:
        binding = await vc.db.panel(guild.id)
        if binding and binding["channel_id"] != voice_id:
            try:
                await voice_panel_message(bot, guild, binding["channel_id"], binding["message_id"])
            except InstallBlocked as exc:
                errors.append("voice_control: " + str(exc))
    if errors:
        raise InstallBlocked("Проверка до публикации:\n" + "\n".join(errors))


async def publish_cards(bot, guild, journal):
    require_guild(guild)
    from services import d8_panels
    from cogs import social_panels, social_tickets

    await preflight_cards(bot, guild)
    routes = {s: ("social" if s == "social" else d8_panels.PANEL_BUILDERS[s]["route"]) for s in SLOTS}
    results = {}
    for slot in SLOTS:
        if slot == "roles":
            menu = await d8_panels.role_menu_emojis(guild)
            expected = {("badge_" if a.group in role_catalog.COLOR_GROUPS else "role_menu_") + a.id
                        for a in role_catalog.load_catalog() if a.self_assign}
            if len(expected) != 25 or not expected <= menu.keys():
                raise InstallBlocked("Не подтверждены все 25 значков меню ролей.")
        route = routes[slot]
        cid = channel_routing.configured_id(guild.id, route)
        channel = await channel_routing.resolve_explicit(guild, cid, send=True)
        if channel is None:
            raise InstallBlocked("Канал панели недоступен: " + slot)

        async def verify(result):
            if slot == "ticket_panel" and await journal.completed("panel:ticket_order:cleanup"):
                result = await journal.confirmed_result("panel:ticket_order:cleanup")
            binding = await ui_bindings_store.get(guild.id, slot)
            if not binding or not binding.active or binding.channel_id != cid or binding.message_id != result["id"]:
                raise InstallBlocked("Не подтверждена привязка: " + slot)
            msg = await channel.fetch_message(binding.message_id)
            if msg.author.id != bot.user.id or not msg.components:
                raise InstallBlocked("Карточка не подтверждена: " + slot)

        async def action():
            if slot == "social":
                status = await social_panels.publish_panel(bot, guild)
            elif slot == "ticket_panel":
                status = await social_tickets.publish_for_migration(bot, guild)
            else:
                status = await d8_panels.publish_panel(bot, guild, slot)
            if status not in ("published", "updated"):
                raise InstallBlocked(slot + ": " + status)
            binding = await ui_bindings_store.get(guild.id, slot)
            if not binding:
                raise InstallBlocked("Не записан ID: " + slot)
            return {"id": binding.message_id, "channel_id": cid}

        results[slot] = await journal.once(
            "panel:" + slot, action, verify,
            prepare_recovery=journal.claim_info_preflight_incident if slot == "info" else None)
        if slot == "ticket_panel" and await journal.completed("panel:ticket_order:cleanup"):
            results[slot] = await journal.confirmed_result("panel:ticket_order:cleanup")
        log.info("Soft install confirmed panel:%s id=%s", slot, results[slot]["id"])
    results["voice_control"] = await publish_voice_card(bot, guild, journal)
    return results


def verify_recovery_role(snapshot, guild_id, role, target_name):
    """Match original immutable role ID and the backed-up cosmetic name."""
    if not isinstance(snapshot, dict) or snapshot.get("guild_id") != guild_id:
        raise InstallBlocked("Резервная копия другого сервера.")
    matches = [r for r in snapshot.get("roles", []) if r.get("id") == role.id]
    if len(matches) != 1:
        raise InstallBlocked("Не подтверждена роль в резервной копии.")
    original = matches[0]
    if (original.get("managed") or original.get("permissions") != 0
            or not isinstance(original.get("name"), str)
            or role.name not in (original["name"], target_name)
            or role.managed or role.permissions.value != 0):
        raise InstallBlocked("Роль не соответствует резервной копии.")


async def install_roles(guild, journal, actor_id):
    """Install catalog roles without granting permissions or touching admin roles.

    Reuse explicit owner IDs, not names. New roles get zero permissions.
    Booster replacement leaves legacy roles intact for reviewed cleanup.
    """
    require_guild(guild)
    spec = manifest()
    features = set(guild.features)
    if not {"ROLE_ICONS", "ENHANCED_ROLE_COLORS"} <= features:
        raise InstallBlocked("Сервер не подтверждает иконки и улучшенные цвета ролей.")
    live = {r.id: r for r in await guild.fetch_roles()}
    protected = set(map(int, spec["protected_role_ids"]))
    top = guild.me.top_role
    channels = await guild.fetch_channels()
    acl = {target.id for ch in channels for target in ch.overwrites}
    if not getattr(guild._state._intents, 'members', False):
        raise InstallBlocked("Для проверки бустеров требуется Members intent.")
    members = [m async for m in guild.fetch_members(limit=None)]
    if guild.member_count is None or len({m.id for m in members}) != guild.member_count:
        raise InstallBlocked("Полный список участников не подтверждён.")
    booster = int(spec["booster_role_id"])
    if booster not in live:
        raise InstallBlocked("Системная роль бустера отсутствует.")
    holders = {}
    for member in members:
        for role in member.roles:
            holders.setdefault(role.id, []).append(member)
    mapping = role_catalog.role_map(guild.id)
    result = {}
    candidates = []
    for asset in role_catalog.load_catalog():
        if asset.id in ("admin", "organizer"):
            continue
        old_id = int(spec["role_bindings"].get(asset.id, 0))
        old = live.get(old_id)
        if old is not None and (
            old.id in protected or old.managed or old >= top
            or old.permissions.value != 0
            or (asset.group in role_catalog.COLOR_GROUPS and old.id in acl)
        ):
            raise InstallBlocked("Небезопасная роль для замены: " + asset.id)
        replacement = bool(old and asset.group == "booster" and any(
            booster not in {r.id for r in m.roles} for m in holders.get(old.id, [])
        ))
        prior = mapping.get(asset.id)
        if prior and prior != old_id:
            # A previous provisioned binding is not silently overwritten.
            prior_role = live.get(prior)
            if prior_role is not None:
                if (prior_role.name != asset.name or prior_role.id in protected
                        or prior_role.managed or prior_role >= top
                        or prior_role.permissions.value or prior_role.id in acl):
                    raise InstallBlocked("Конфликт существующего role_map: " + asset.id)
                if asset.group == "booster" and any(
                    booster not in {r.id for r in m.roles} for m in holders.get(prior, [])
                ):
                    raise InstallBlocked("Небезопасный действующий бустерский ID: " + asset.id)
                old, replacement = prior_role, False
        icon_path = ROOT / "assets/roles" / Path(asset.file).name
        validate_png(icon_path, max_bytes=256 * 1024)
        icon = icon_path.read_bytes()
        candidates.append((asset, old, replacement, icon))
    if len(live) + sum(old is None or replacement for _, old, replacement, _ in candidates) > 250:
        raise InstallBlocked("Недостаточно слотов ролей.")
    for asset, old, replacement, icon in candidates:
        primary = int(asset.colors[0][1:], 16)
        secondary = int(asset.colors[1][1:], 16) if asset.group in role_catalog.COLOR_GROUPS else None

        async def verify(record):
            roles = {r.id: r for r in await guild.fetch_roles()}
            role = roles.get(record["id"])
            actual_secondary = getattr(role, "secondary_color", None)
            if (role is None or role.name != asset.name or role.permissions.value != 0
                    or role.managed or role >= guild.me.top_role or role.id in protected
                    or role.color.value != primary or role.icon is None
                    or (secondary is not None and getattr(actual_secondary, "value", actual_secondary) != secondary)):
                raise InstallBlocked("Discord не подтвердил оформление: " + asset.id)

        async def action():
            kwargs = dict(name=asset.name, color=discord.Color(primary),
                          secondary_colour=discord.Color(secondary) if secondary is not None else None,
                          display_icon=icon, reason=REASON)
            if old is not None and not replacement:
                async def edit():
                    fresh = {r.id: r for r in await guild.fetch_roles()}.get(old.id)
                    if (fresh is None or fresh.id in protected or fresh.managed
                            or fresh >= guild.me.top_role or fresh.permissions.value != 0
                            or fresh.name not in (old.name, asset.name)):
                        raise InstallBlocked("Роль изменилась до редактирования: " + asset.id)
                    return await fresh.edit(**kwargs)
                role = await retry_idempotent_edit(edit, label="role:" + asset.id)
            else:
                existing = [r for r in await guild.fetch_roles() if r.name == asset.name]
                if existing:
                    raise InstallBlocked("Конфликт имени роли: " + asset.name)
                role = await guild.create_role(permissions=discord.Permissions.none(),
                                               mentionable=False, hoist=False, **kwargs)
            return {"id": role.id, "legacy_id": old.id if replacement else None}

        # Incident 2026-12-07: yantar PATCH rejected by local rate-limit
        # acquire before delivery (81.14s). Only the explicit original ID
        # may resume this pending intent; no create or journal reset.
        async def recover_yantar():
            if (asset.id != "yantar" or old is None or replacement
                    or old.id != 1390656868254351463
                    or old.id != int(spec["role_bindings"].get("yantar", 0))):
                raise InstallBlocked("Не подтверждён исходный ID yantar.")
            snapshot = await journal.confirmed_result("backup:metadata")
            verify_recovery_role(snapshot, guild.id, old, asset.name)
            log.info("Soft install recovering exact role ID %s", old.id)
            return await action()

        async def recover_dawn():
            if (asset.id != "dawn" or old is None or not replacement
                    or old.id != 1565177498273054777
                    or old.id != int(spec["role_bindings"].get("dawn", 0))):
                raise InstallBlocked("Не подтверждена исходная роль dawn.")
            snapshot = await journal.confirmed_result("backup:metadata")
            verify_recovery_role(snapshot, guild.id, old, asset.name)
            if any(r.name == asset.name for r in await guild.fetch_roles()):
                raise InstallBlocked("Имя dawn уже занято; требуется сверка.")
            await journal.claim_dawn_incident()
            log.info("Soft install recovering historical pre-dispatch role:dawn")

        recovery = recover_yantar if asset.id == "yantar" else None
        record = await journal.once("role:" + asset.id, action, verify, recover=recovery,
                                    retry_pre_dispatch=True,
                                    prepare_recovery=recover_dawn if asset.id == "dawn" else None)
        log.info("Soft install confirmed role:%s id=%s", asset.id, record["id"])
        result[asset.id] = record["id"]
    # No role assignment mutations here. Reused IDs preserve assignments.
    # The journal retains legacy IDs of unsafe booster replacements for cleanup.
    # Retain unrelated bindings only if they do not alias the new IDs.
    merged = {**mapping, **result}
    if len(set(merged.values())) != len(merged):
        raise InstallBlocked("Дублирующиеся ID в role_map.")
    await settings_service.settings_service.set(
        guild.id, "discord.role_map", merged, actor_id=actor_id, correlation_id=VERSION)
    return result


def channel_acl(channel):
    return sorted((target.id, *[p.value for p in ow.pair()])
                  for target, ow in channel.overwrites.items())


def layout_name_matches(actual, expected, kind):
    """Allow only cosmetic Discord text-name normalization, not label changes."""
    if actual == expected:
        return True
    if kind not in (discord.ChannelType.text, discord.ChannelType.news, discord.ChannelType.forum):
        return False

    def canonical(value):
        value = unicodedata.normalize("NFC", value).replace("\ufe0e", "").replace("\ufe0f", "")
        # Only whitespace or a replacement dash directly around the approved
        # separator may vary. Never strip arbitrary words or other punctuation.
        value = re.sub(r"[ \u2800\u3000-]*・[ \u2800\u3000-]*", "・", value)
        if value.endswith("."):
            value = value[:-1]
        return value

    return "・" in expected and canonical(actual) == canonical(expected)


def verify_layout_name(channel, expected, receipt, *, parent):
    """Separate formatting from ACL and category integrity; never mutate ACL."""
    actual_acl = channel_acl(channel)
    expected_acl = sorted(tuple(x) for x in receipt["acl"])
    if channel.id != receipt["id"] or actual_acl != expected_acl:
        log.warning("Soft install channel %s ACL mismatch expected_count=%s actual_count=%s",
                    channel.id, len(expected_acl), len(actual_acl))
        raise InstallBlocked("Права канала не совпадают с журналом: " + str(channel.id))
    actual_parent = getattr(channel, "category_id", None)
    if actual_parent != parent:
        log.warning("Soft install channel %s parent mismatch expected=%s actual=%s",
                    channel.id, parent, actual_parent)
        raise InstallBlocked("Категория канала не совпадает с журналом: " + str(channel.id))
    if not layout_name_matches(channel.name, expected, channel.type):
        log.warning("Soft install channel %s name mismatch expected=%r actual=%r",
                    channel.id, expected, channel.name)
        raise InstallBlocked("Имя канала не совпадает с утверждённым: " + str(channel.id))
    if channel.name != expected:
        log.info("Soft install channel %s accepted cosmetic normalization expected=%r actual=%r",
                 channel.id, expected, channel.name)


def preserve_emoji(current, label, voice=False):
    # Only extract a visibly existing emoji prefix. Never synthesize an
    # emoji for these three owner-protected channels.
    import re
    import unicodedata
    parts = re.split(r"[・︱|│]", current, maxsplit=1)
    if len(parts) != 2:
        raise InstallBlocked("Не удалось определить исходный эмодзи: " + current)
    prefix = parts[0].strip("┌├└─╭╰・ 　⠀")
    if not prefix or not any(unicodedata.category(c) == "So" for c in prefix):
        raise InstallBlocked("Исходный эмодзи не подтвержден: " + current)
    if any(c.isalnum() for c in prefix):
        raise InstallBlocked("Неоднозначный префикс канала: " + current)
    return prefix + (" " if voice else "⠀") + "・" + label + "."


async def apply_layout(guild, journal):
    """Name-only updates and explicit private staff moves, no deletions.

    This phase intentionally excludes unconfirmed historical hidden IDs and
    external voice integration controls until their live dependencies are reviewed.
    """
    require_guild(guild)
    spec = manifest()
    live = {ch.id: ch for ch in await guild.fetch_channels()}
    protected = set(map(int, spec["protected_channel_ids"]))
    special = {1280484483853713489: ("say", True),
               1575106820597358704: ("r!z3", True),
               1556605952944513075: ("управление", False)}
    type_map = {"text": discord.ChannelType.text, "voice": discord.ChannelType.voice,
                "news": discord.ChannelType.news, "forum": discord.ChannelType.forum,
                "category": discord.ChannelType.category}
    planned, skipped = [], []
    for row in spec["categories"] + spec["channels"]:
        cid = int(row["id"])
        ch = live.get(cid)
        if cid in protected:
            skipped.append(cid)
            continue
        if ch is None or ch.type != type_map[row["type"]]:
            skipped.append(cid)
            continue
        name = row["name"]
        if cid in special:
            name = preserve_emoji(ch.name, *special[cid])
        planned.append((cid, name, channel_acl(ch), ch.category_id if hasattr(ch, "category_id") else None))
    for cid, name, acl, parent in planned:
        async def verify(r):
            ch = await guild.fetch_channel(cid)
            expected_parent = r["parent"]
            # Replaying after the separately journalled staff move is valid.
            # The staff move still has its own ACL and target verification.
            if await journal.completed("layout:staff_move:" + str(cid)):
                staff_receipt = await journal.confirmed_result("layout:staff")
                expected_parent = staff_receipt["id"]
            verify_layout_name(ch, name, r, parent=expected_parent)

        async def action():
            ch = await guild.fetch_channel(cid)
            if channel_acl(ch) != acl or getattr(ch, "category_id", None) != parent:
                raise InstallBlocked("ACL изменился до операции: " + str(cid))
            if not layout_name_matches(ch.name, name, ch.type):
                edited = await ch.edit(name=name, reason=REASON)
                if edited is not None:
                    log.info("Soft install channel %s rename response expected=%r actual=%r",
                             cid, name, edited.name)
            return {"id": cid, "acl": acl, "parent": parent}

        await journal.once("layout:name:" + str(cid), action, verify, retry_pre_dispatch=True)
        log.info("Soft install confirmed layout:name:%s", cid)

    # Staff is a new private category. The category itself never grants access
    # to participants. Existing channel ACLs are retained explicitly on move.
    staff_name = spec["create_categories"][0]["name"]
    async def verify_staff(r):
        cat = await guild.fetch_channel(r["id"])
        if (not isinstance(cat, discord.CategoryChannel) or cat.name != staff_name
                or cat.overwrites_for(guild.default_role).view_channel is not False):
            raise InstallBlocked("Staff category is not private")

    async def create_staff():
        if any(ch.name == staff_name for ch in await guild.fetch_channels()):
            raise InstallBlocked("Неподтверждённая существующая staff category.")
        cat = await guild.create_category(staff_name, overwrites={
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True),
        }, reason=REASON)
        return {"id": cat.id}

    staff = await journal.once("layout:staff", create_staff, verify_staff, retry_pre_dispatch=True)
    log.info("Soft install confirmed layout:staff id=%s", staff["id"])
    target = await guild.fetch_channel(staff["id"])
    for row in spec["move_channels"]:
        cid = int(row["id"])
        ch = await guild.fetch_channel(cid)
        if not isinstance(ch, discord.TextChannel):
            raise InstallBlocked("Неподтвержденный staff channel: " + str(cid))
        # Never move a public channel into staff by assumption.
        if ch.overwrites_for(guild.default_role).view_channel is not False:
            raise InstallBlocked("Staff channel lacks explicit everyone deny: " + str(cid))
        acl = channel_acl(ch)

        async def verify_move(r):
            fresh = await guild.fetch_channel(cid)
            if fresh.category_id != target.id or channel_acl(fresh) != [tuple(x) for x in r["acl"]]:
                raise InstallBlocked("Staff move changed ACL: " + str(cid))

        async def move():
            fresh = await guild.fetch_channel(cid)
            if channel_acl(fresh) != acl:
                raise InstallBlocked("ACL changed before staff move")
            if fresh.category_id != target.id:
                await fresh.edit(category=target, sync_permissions=False, reason=REASON)
            return {"id": cid, "acl": acl}

        await journal.once("layout:staff_move:" + str(cid), move, verify_move)
        log.info("Soft install confirmed layout:staff_move:%s", cid)
    return {"renamed": len(planned), "skipped_ids": skipped, "staff": staff["id"]}


async def backup_metadata(guild, journal):
    """Private PostgreSQL metadata backup; not a recoverable message archive."""
    require_guild(guild)
    async def action():
        channels = await guild.fetch_channels()
        roles = await guild.fetch_roles()
        members = [m async for m in guild.fetch_members(limit=None)]
        if guild.member_count is None or len({m.id for m in members}) != guild.member_count:
            raise InstallBlocked("Список участников для резервной копии неполный.")
        service = settings_service.settings_service
        keys = set(channel_routing.ROUTE_SETTINGS.values()) | {
            "discord.role_map", "discord.asset_emoji_map",
            "discord.ticket_category_id", "discord.ticket_log_channel_id",
            "discord.ticket_staff_role_ids"}
        return {
            "guild_id": guild.id,
            "channels": [{"id": c.id, "name": c.name, "type": c.type.value,
                          "parent": getattr(c, "category_id", None),
                          "position": c.position, "overwrites": channel_acl(c)}
                         for c in channels],
            "roles": [{"id": r.id, "name": r.name, "position": r.position,
                       "permissions": r.permissions.value, "color": r.color.value,
                       "secondary_color": getattr(getattr(r, "secondary_color", None), "value", None),
                       "icon": str(r.icon) if r.icon else None,
                       "managed": r.managed, "hoist": r.hoist, "mentionable": r.mentionable}
                      for r in roles],
            "members": [{"id": m.id, "roles": [r.id for r in m.roles]} for m in members],
            "settings": {k: await service.get(guild.id, k) for k in sorted(keys)},
        }

    async def verify(value):
        if value.get("guild_id") != guild.id or not value.get("roles") or not value.get("channels"):
            raise InstallBlocked("Резервная копия метаданных не подтверждена.")

    snapshot = await journal.once("backup:metadata", action, verify)
    return {k: len(snapshot[k]) for k in ("channels", "roles", "members")}


async def verify_all_cards(bot, guild, journal):
    """Verify known canonical bindings; not a substitute for interaction E2E."""
    from services import d8_panels
    results = {}
    for slot in SLOTS:
        route = "social" if slot == "social" else d8_panels.PANEL_BUILDERS[slot]["route"]
        cid = channel_routing.configured_id(guild.id, route)
        binding = await ui_bindings_store.get(guild.id, slot)
        if not binding or not binding.active or binding.channel_id != cid:
            raise InstallBlocked("Не подтверждена привязка: " + slot)
        channel = await channel_routing.resolve_explicit(guild, cid, send=True)
        if channel is None:
            raise InstallBlocked("Канал недоступен: " + slot)
        msg = await channel.fetch_message(binding.message_id)
        if msg.author.id != bot.user.id or not msg.components:
            raise InstallBlocked("Сообщение не подтверждено: " + slot)
        results[slot] = binding.message_id
    from services import voice_control as vc
    binding = await vc.db.panel(guild.id)
    voice_id = 1556605952944513075
    if not binding or binding["channel_id"] != voice_id:
        raise InstallBlocked("Voice Control: не подтверждена привязка.")
    if await voice_panel_message(bot, guild, voice_id, binding["message_id"]) is None:
        raise InstallBlocked("Voice Control: карточка отсутствует.")
    results["voice_control"] = binding["message_id"]
    return results


def voice_panel_components(msg):
    """Match the public Voice Control button, including Components V2 nesting."""
    stack = list(msg.components)
    while stack:
        item = stack.pop()
        if getattr(item, "custom_id", None) == "vc_open_panel":
            return True
        stack.extend(getattr(item, "children", ()) or ())
        accessory = getattr(item, "accessory", None)
        if accessory is not None:
            stack.append(accessory)
        stack.extend(getattr(item, "components", ()) or ())
    return False


async def voice_panel_message(bot, guild, cid, mid):
    """Read exact message only; absence is proven by Discord NotFound."""
    try:
        channel = await guild.fetch_channel(cid)
        if (not isinstance(channel, discord.TextChannel) or channel.id != cid
                or channel.guild.id != guild.id):
            raise InstallBlocked("Неверный исходный канал Voice Control.")
        msg = await channel.fetch_message(mid)
    except discord.NotFound:
        return None
    if msg.id != mid or msg.channel.id != cid or msg.author.id != bot.user.id or not voice_panel_components(msg):
        raise InstallBlocked("Сообщение не подтверждено как карточка Voice Control.")
    return msg


def voice_binding_pair(binding):
    return (binding["channel_id"], binding["message_id"]) if binding else None


async def move_voice_card(bot, guild, journal, cog, channel):
    """Separate durable snapshot, send receipt, CAS bind, and exact-ID cleanup.

    No repeat send after ambiguous delivery. The old message remains usable
    until the new message is verified and the binding is switched.
    """
    from services import voice_control as vc
    from config import VOICE_CONTROL_ENABLED
    if not VOICE_CONTROL_ENABLED:
        raise InstallBlocked("Voice Control отключён.")
    cid = channel.id
    lock = cog._publish_locks.setdefault(guild.id, asyncio.Lock())
    async with lock:
        async def snapshot():
            binding = await vc.db.panel(guild.id)
            if not binding or binding["channel_id"] == cid:
                raise InstallBlocked("Исходная привязка Voice Control изменилась.")
            await voice_panel_message(bot, guild, binding["channel_id"], binding["message_id"])
            return {"old_channel_id": binding["channel_id"],
                    "old_message_id": binding["message_id"], "target_channel_id": cid}

        async def verify_snapshot(r):
            if (r["target_channel_id"] != cid or r["old_channel_id"] == cid
                    or not channel_routing.valid_id(r["old_channel_id"])
                    or not channel_routing.valid_id(r["old_message_id"])):
                raise InstallBlocked("Некорректный снимок Voice Control.")

        old = await journal.once("panel:voice_move:snapshot", snapshot, verify_snapshot,
                                 recover=snapshot)
        old_pair = (old["old_channel_id"], old["old_message_id"])

        async def verify_sent(r):
            if r["channel_id"] != cid or not channel_routing.valid_id(r["id"]):
                raise InstallBlocked("Неверный receipt Voice Control.")
            if await voice_panel_message(bot, guild, cid, r["id"]) is None:
                raise InstallBlocked("Новая карточка Voice Control отсутствует.")

        async def send():
            if voice_binding_pair(await vc.db.panel(guild.id)) != old_pair:
                raise InstallBlocked("Исходная привязка Voice Control изменилась.")
            await voice_panel_message(bot, guild, *old_pair)
            card, _ = await cog._public_dashboard(guild)
            msg = await channel.send(view=card, allowed_mentions=discord.AllowedMentions.none())
            return {"id": msg.id, "channel_id": cid}

        sent = await journal.once("panel:voice_move:send", send, verify_sent,
                                  retry_pre_dispatch=True)
        new_pair = (cid, sent["id"])

        async def verify_bound(r):
            if r != sent or voice_binding_pair(await vc.db.panel(guild.id)) != new_pair:
                raise InstallBlocked("Новая привязка Voice Control не подтверждена.")
            await verify_sent(r)

        async def bind():
            await verify_sent(sent)
            current = voice_binding_pair(await vc.db.panel(guild.id))
            if current != new_pair:
                if current != old_pair:
                    raise InstallBlocked("Конфликт привязки Voice Control.")
                claimed = await journal.conn.fetchval(
                    """UPDATE voice_control_panels SET channel_id=$4, message_id=$5, updated_at=now()
                       WHERE guild_id=$1 AND channel_id=$2 AND message_id=$3 RETURNING guild_id""",
                    guild.id, *old_pair, *new_pair)
                if claimed != guild.id:
                    raise InstallBlocked("CAS Voice Control отклонён.")
            cog._public_sigs.pop(guild.id, None)
            return sent

        await journal.once("panel:voice_move:bind", bind, verify_bound, recover=bind)

        async def verify_cleanup(r):
            await verify_bound(r)
            if await voice_panel_message(bot, guild, *old_pair) is not None:
                raise InstallBlocked("Старая карточка Voice Control ещё существует.")

        async def cleanup():
            await verify_bound(sent)
            msg = await voice_panel_message(bot, guild, *old_pair)
            if msg is not None:
                try:
                    await msg.delete()
                except discord.NotFound:
                    pass
            return sent

        await journal.once("panel:voice_move:cleanup", cleanup, verify_cleanup, recover=cleanup)
        log.info("Soft install Voice Control moved from %s/%s to %s/%s", *old_pair, *new_pair)
        return sent


async def publish_voice_card(bot, guild, journal):
    from services import voice_control as vc
    cog = bot.get_cog("VoiceControlCog")
    cid = 1556605952944513075
    channel = await channel_routing.resolve_explicit(guild, cid, send=True)
    if cog is None or channel is None:
        raise InstallBlocked("Voice Control недоступен.")

    async def verify(result):
        binding = await vc.db.panel(guild.id)
        if not binding or binding["channel_id"] != cid or binding["message_id"] != result["id"]:
            raise InstallBlocked("Voice Control: не подтверждена привязка.")
        msg = await channel.fetch_message(result["id"])
        if msg.author.id != bot.user.id or not msg.components:
            raise InstallBlocked("Voice Control: карточка не подтверждена.")

    binding = await vc.db.panel(guild.id)
    moved = None
    if ((binding and binding["channel_id"] != cid)
            or await journal.completed("panel:voice_move:snapshot")):
        moved = await move_voice_card(bot, guild, journal, cog, channel)

    async def action():
        if moved is not None:
            return moved
        binding = await vc.db.panel(guild.id)
        if binding and binding["channel_id"] != cid:
            raise InstallBlocked("Voice Control: привязка изменилась после проверки.")
        await cog.publish_public_panel_to(guild, channel)
        binding = await vc.db.panel(guild.id)
        if binding is None:
            raise InstallBlocked("Voice Control: не сохранена привязка.")
        return {"id": binding["message_id"], "channel_id": cid}

    return await journal.once("panel:voice_control", action, verify)


def extra_role_invariants(role):
    return {"permissions": role.permissions.value, "managed": role.managed,
            "position": role.position, "color": role.color.value,
            "secondary": getattr(getattr(role, "secondary_color", None), "value", None),
            "tertiary": getattr(getattr(role, "tertiary_color", None), "value", None),
            "icon": str(role.icon) if role.icon else None,
            "emoji": str(role.unicode_emoji) if role.unicode_emoji else None,
            "hoist": role.hoist, "mentionable": role.mentionable}


def panel_component_walk(message):
    stack = list(message.components)
    while stack:
        node = stack.pop()
        yield node
        stack.extend(getattr(node, "children", ()) or ())
        stack.extend(getattr(node, "components", ()) or ())
        if getattr(node, "accessory", None) is not None:
            stack.append(node.accessory)


def panel_texts(message):
    return "\n".join(getattr(c, "content", "") or ""
                     for c in panel_component_walk(message))


def ticket_panel_identity(message):
    return any(getattr(c, "custom_id", None) == "rz3:ticket:v1:create"
               for c in panel_component_walk(message))


async def read_bound_ui(bot, guild, slot):
    from services import d8_panels
    route = "social" if slot == "social" else d8_panels.PANEL_BUILDERS[slot]["route"]
    cid = channel_routing.configured_id(guild.id, route)
    binding = await ui_bindings_store.get(guild.id, slot)
    if not binding or not binding.active or binding.channel_id != cid:
        raise InstallBlocked("Не подтверждена привязка UI: " + slot)
    channel = await channel_routing.resolve_explicit(guild, cid, send=True)
    if channel is None:
        raise InstallBlocked("Канал UI недоступен: " + slot)
    message = await channel.fetch_message(binding.message_id)
    if message.author.id != bot.user.id or message.id != binding.message_id or not message.components:
        raise InstallBlocked("Не подтверждено сообщение UI: " + slot)
    if slot == "ticket_panel" and not ticket_panel_identity(message):
        raise InstallBlocked("Не подтверждена кнопка тикета.")
    return binding, channel, message


def component_art_names(components, channel_id, *, thumbnail_only=False):
    """Discord may return uploaded CV2 media in components, not attachments.

    Require a Discord attachment URL whose channel, attachment ID and filename
    match the returned media metadata. Never accept an arbitrary external image.
    """
    from urllib.parse import urlsplit, unquote

    names = set()
    for c in components:
        kind = getattr(c, "type", None)
        if kind == discord.ComponentType.thumbnail:
            media_items = [getattr(c, "media", None)]
        elif not thumbnail_only and kind == discord.ComponentType.media_gallery:
            media_items = [getattr(item, "media", None)
                           for item in getattr(c, "items", ())]
        else:
            continue
        for media in media_items:
            aid = getattr(media, "attachment_id", None)
            url = getattr(media, "url", None)
            if not aid or not isinstance(url, str):
                continue
            parsed = urlsplit(url)
            parts = parsed.path.split("/")
            if (parsed.scheme == "https"
                    and parsed.hostname in ("cdn.discordapp.com", "media.discordapp.net")
                    and not parsed.username and not parsed.password
                    and len(parts) == 5 and parts[1] == "attachments"
                    and parts[2] == str(channel_id) and parts[3] == str(aid)):
                names.add(unquote(parts[4]))
    return names


async def verify_ui_refresh(bot, guild, slot, receipt):
    from services import d8_panels
    binding, _, msg = await read_bound_ui(bot, guild, slot)
    if receipt != {"id": binding.message_id, "channel_id": binding.channel_id}:
        raise InstallBlocked("Привязка UI изменилась: " + slot)
    components = list(panel_component_walk(msg))
    texts = [getattr(c, "content", "") or "" for c in components]
    joined = "\n".join(texts)
    if any(f"{key}:{guild.id}" in joined for key in
           ("info", "roles", "social", "profile_hub", "shop_hub", "ticket_hub")):
        raise InstallBlocked("Видимая техническая подпись: " + slot)
    required = {"profile_hub": "твоя карточка и статистика",
                "shop_hub": "маленькие вещи для твоего профиля ・ предметы, коллекция и четыре кейса",
                "info": d8_panels.SOFT_INFO_COPY,
                "social": "Оформления активности в профиле",
                "roles": "выбери роли, которые тебе подходят."}
    if slot in required and required[slot] not in joined:
        raise InstallBlocked("Текст UI не подтверждён: " + slot)
    expected_art = {"profile_hub": ("profile.jpg",), "shop_hub": ("shop.png",),
                    "info": ("info.webp",), "roles": ("roles_top.webp", "roles_bottom.webp"),
                    "social": ("social.jpg",), "ticket_panel": ("ticket.png",)}
    names = {a.filename for a in msg.attachments}
    names.update(component_art_names(components, binding.channel_id))
    expected = set(expected_art.get(slot, ()))
    if not expected <= names:
        raise InstallBlocked("Иллюстрация UI не подтверждена: " + slot)
    if slot in ("profile_hub", "shop_hub", "ticket_panel") and not expected <= component_art_names(
            components, binding.channel_id, thumbnail_only=True):
        raise InstallBlocked("Thumbnail UI не подтверждён: " + slot)
    if slot == "ticket_panel" and d8_panels.TICKET_CARD_TEXT not in joined:
        raise InstallBlocked("Оформление тикета не подтверждено.")
    if slot == "info":
        ticket = await ui_bindings_store.get(guild.id, "ticket_panel")
        if not ticket or not ticket.active:
            raise InstallBlocked("Привязка тикета недоступна.")
        target = f"https://discord.com/channels/{guild.id}/{ticket.channel_id}/{ticket.message_id}"
        if not any(getattr(c, "url", None) == target for c in components):
            raise InstallBlocked("Ссылка на актуальный тикет не подтверждена.")


async def refresh_ui_slot(bot, guild, journal, slot):
    from services import d8_panels
    from cogs import social_panels
    binding, _, _ = await read_bound_ui(bot, guild, slot)
    receipt = {"id": binding.message_id, "channel_id": binding.channel_id}

    async def verify(result):
        await verify_ui_refresh(bot, guild, slot, result)

    async def action():
        if slot == "social":
            status = await social_panels.publish_panel(bot, guild, existing_only=True)
        else:
            status = await d8_panels.publish_panel(bot, guild, slot, existing_only=True)
        if status != "updated":
            raise InstallBlocked("UI: " + slot + ": " + status)
        return receipt

    async def recover():
        # An uncertain edit can only be closed by observing the desired state.
        await verify(receipt)
        return receipt

    result = await journal.once("panel:ui_refresh:" + slot, action, verify,
                                recover=recover, retry_pre_dispatch=True)
    log.info("Soft install UI confirmed %s id=%s", slot, result["id"])
    return result


def ticket_is_last(ticket, profile, shop):
    return (ticket.channel_id == profile.channel_id == shop.channel_id
            and ticket.message_id > max(profile.message_id, shop.message_id))


async def move_ticket_to_bottom(bot, guild, journal):
    """Journal one new send, verify it, CAS binding and link, then exact cleanup."""
    from services import d8_panels
    from cogs import social_tickets
    ticket, channel, _ = await read_bound_ui(bot, guild, "ticket_panel")
    profile, _, _ = await read_bound_ui(bot, guild, "profile_hub")
    shop, _, _ = await read_bound_ui(bot, guild, "shop_hub")
    if not (ticket.channel_id == profile.channel_id == shop.channel_id):
        raise InstallBlocked("Тикет и карточки ботов в разных каналах.")
    config = social_tickets._resolve_config(guild.id)
    if config is None:
        raise InstallBlocked("Настройки сервиса тикетов не подтверждены.")
    await social_tickets.ensure_service(bot, guild)
    service = social_tickets._services.get(guild.id)
    if service is None or service.config != config:
        raise InstallBlocked("Активный сервис тикетов не подтверждён.")
    if (service.panel_channel_id != ticket.channel_id
            or service.panel_message_id != ticket.message_id):
        raise InstallBlocked("Привязка активного сервиса тикетов не подтверждена.")
    await service.config_objects(guild)
    if (not await journal.completed("panel:ticket_order:snapshot")
            and ticket_is_last(ticket, profile, shop)):
        await refresh_ui_slot(bot, guild, journal, "ticket_panel")
        return None

    async def exact(mid, *, missing=False):
        try:
            msg = await channel.fetch_message(mid)
        except discord.NotFound:
            if missing:
                return None
            raise
        if msg.id != mid or msg.author.id != bot.user.id or not ticket_panel_identity(msg):
            raise InstallBlocked("Не подтверждено исходное сообщение тикета.")
        return msg

    async def snapshot():
        await exact(ticket.message_id)
        return {"old_id": ticket.message_id, "generation": ticket.generation,
                "channel_id": channel.id, "profile_id": profile.message_id,
                "shop_id": shop.message_id}

    async def verify_snapshot(r):
        if (r["channel_id"] != channel.id or r["profile_id"] != profile.message_id
                or r["shop_id"] != shop.message_id or not channel_routing.valid_id(r["old_id"])
                or type(r["generation"]) is not int or r["generation"] < 1
                or r["old_id"] > max(r["profile_id"], r["shop_id"])):
            raise InstallBlocked("Неверный снимок порядка тикета.")

    old = await journal.once("panel:ticket_order:snapshot", snapshot, verify_snapshot,
                             recover=snapshot)

    async def verify_sent(r):
        if (r["channel_id"] != channel.id or r["id"] <= max(old["profile_id"], old["shop_id"])
                or r["id"] == old["old_id"]):
            raise InstallBlocked("Неверный порядок нового тикета.")
        msg = await exact(r["id"])
        if d8_panels.TICKET_CARD_TEXT not in panel_texts(msg):
            raise InstallBlocked("Новое оформление тикета не подтверждено.")

    def original(b):
        return bool(b and b.active and b.channel_id == channel.id
                    and b.message_id == old["old_id"] and b.generation == old["generation"])

    async def send():
        if not original(await ui_bindings_store.get(guild.id, "ticket_panel")):
            raise InstallBlocked("Исходная привязка тикета изменилась.")
        await exact(old["old_id"])
        view, reason = await d8_panels.build_slot_view("ticket_panel", guild, channel.id)
        if view is None:
            raise InstallBlocked("Тикет: " + str(reason))
        send_kwargs = {}
        art_paths = d8_panels._art_paths("ticket_panel")
        if art_paths:
            files = [discord.File(str(p), filename=p.name) for p in art_paths]
            send_kwargs["files" if len(files) > 1 else "file"] = (
                files if len(files) > 1 else files[0])
        msg = await channel.send(view=view,
                                 allowed_mentions=discord.AllowedMentions.none(),
                                 **send_kwargs)
        return {"id": msg.id, "channel_id": channel.id}

    sent = await journal.once("panel:ticket_order:send", send, verify_sent,
                              retry_pre_dispatch=True)

    def new_binding(b):
        return bool(b and b.active and b.channel_id == channel.id
                    and b.message_id == sent["id"] and b.generation == old["generation"] + 1)

    async def bind():
        await verify_sent(sent)
        current = await ui_bindings_store.get(guild.id, "ticket_panel")
        if not new_binding(current):
            if not original(current):
                raise InstallBlocked("Конфликт привязки тикета.")
            await ui_bindings_store.bind(guild.id, "ticket_panel", channel.id, sent["id"],
                                         expected_generation=old["generation"])
        service.panel_channel_id = channel.id
        service.panel_message_id = sent["id"]
        return sent

    async def verify_bound(r):
        if r != sent or not new_binding(await ui_bindings_store.get(guild.id, "ticket_panel")):
            raise InstallBlocked("Новая привязка тикета не подтверждена.")
        await verify_sent(r)
        service.panel_channel_id = channel.id
        service.panel_message_id = sent["id"]

    await journal.once("panel:ticket_order:bind", bind, verify_bound, recover=bind)
    info = await refresh_ui_slot(bot, guild, journal, "info")

    async def verify_cleanup(r):
        await verify_bound(r)
        await verify_ui_refresh(bot, guild, "info", info)
        if await exact(old["old_id"], missing=True) is not None:
            raise InstallBlocked("Старая карточка тикета ещё существует.")

    async def cleanup():
        await verify_bound(sent)
        await verify_ui_refresh(bot, guild, "info", info)
        previous = await exact(old["old_id"], missing=True)
        if previous is not None:
            try:
                await previous.delete()
            except discord.NotFound:
                pass
        return sent

    await journal.once("panel:ticket_order:cleanup", cleanup, verify_cleanup, recover=cleanup)
    log.info("Soft install ticket moved below shop: %s -> %s", old["old_id"], sent["id"])
    return sent


# ------------------------------------------------------- panel reissue
# Owner rule (2026-12-10): every permanent UI card gets a NEW message_id.
# Safe sequence per slot: snapshot bound message -> send new once ->
# verify actual payload -> CAS binding -> update dependents -> delete
# only the exact verified old bot message. Uncertain sends are never
# retried; resume continues from confirmed journal state.

REISSUE_VERSION = "soft-20261210-v2"
# Порядок #боты: profile → shop → ticket (snowflake order = visual order).
# info пересобирается после ticket — её ссылка «Тикет» берёт новую привязку.
REISSUE_SLOTS = ("profile_hub", "shop_hub", "ticket_panel", "info",
                 "roles", "social", "ratings_rep", "ratings_voice",
                 "ratings_msgs")


async def _panel_content_ok(bot, guild, slot, msg, *, check_ticket_link=True):
    """Post-send payload verification shared by refresh and reissue.

    ``check_ticket_link=False`` skips only the live-binding-dependent
    info→ticket URL check; used when proving that an already-delivered
    message is the card this slot's send produced (historical shape),
    not when validating the canonical binding.
    """
    from services import d8_panels
    if msg.author.id != bot.user.id or not msg.components:
        raise InstallBlocked("Карточка не подтверждена: " + slot)
    components = list(panel_component_walk(msg))
    joined = "\n".join(getattr(c, "content", "") or "" for c in components)
    if any(f"{key}:{guild.id}" in joined for key in
           ("info", "roles", "social", "profile_hub", "shop_hub",
            "ticket_hub", "ticket_panel")):
        raise InstallBlocked("Видимая техническая подпись: " + slot)
    required = {"profile_hub": "твоя карточка и статистика",
                "shop_hub": "маленькие вещи для твоего профиля ・ предметы, коллекция и четыре кейса",
                "info": d8_panels.SOFT_INFO_COPY,
                "social": "Оформления активности в профиле",
                "roles": "выбери роли, которые тебе подходят."}
    if slot in required and required[slot] not in joined:
        raise InstallBlocked("Текст UI не подтверждён: " + slot)
    expected_art = {"profile_hub": ("profile.jpg",), "shop_hub": ("shop.png",),
                    "info": ("info.webp",),
                    "roles": ("roles_top.webp", "roles_bottom.webp"),
                    "social": ("social.jpg",), "ticket_panel": ("ticket.png",)}
    channel_id = msg.channel.id
    names = {a.filename for a in msg.attachments}
    names.update(component_art_names(components, channel_id))
    expected = set(expected_art.get(slot, ()))
    if not expected <= names:
        raise InstallBlocked("Иллюстрация UI не подтверждена: " + slot)
    if slot in ("profile_hub", "shop_hub", "ticket_panel") and not expected <= component_art_names(
            components, channel_id, thumbnail_only=True):
        raise InstallBlocked("Thumbnail UI не подтверждён: " + slot)
    if slot == "ticket_panel":
        if not ticket_panel_identity(msg):
            raise InstallBlocked("Кнопка тикета не подтверждена.")
        if d8_panels.TICKET_CARD_TEXT not in joined:
            raise InstallBlocked("Оформление тикета не подтверждено.")
    if check_ticket_link and slot == "info":
        ticket = await ui_bindings_store.get(guild.id, "ticket_panel")
        if not ticket or not ticket.active:
            raise InstallBlocked("Привязка тикета недоступна.")
        target = (f"https://discord.com/channels/{guild.id}/"
                  f"{ticket.channel_id}/{ticket.message_id}")
        if not any(getattr(c, "url", None) == target for c in components):
            raise InstallBlocked("Ссылка на актуальный тикет не подтверждена.")


async def verify_ui_refresh(bot, guild, slot, receipt):
    binding, _, msg = await read_bound_ui(bot, guild, slot)
    if receipt != {"id": binding.message_id, "channel_id": binding.channel_id}:
        raise InstallBlocked("Привязка UI изменилась: " + slot)
    await _panel_content_ok(bot, guild, slot, msg)


async def _reissue_send_kwargs(bot, guild, slot, channel):
    """Fresh view + approved art files for one send; no edits."""
    from services import d8_panels
    from cogs import social_panels
    if slot == "social":
        view = social_panels._panel_view(
            guild_id=guild.id, channel_id=channel.id)
        _art, art_file = social_panels._panel_art()
        kwargs: dict[str, Any] = {
            "view": view,
            "allowed_mentions": discord.AllowedMentions.none()}
        if art_file is not None:
            kwargs["file"] = art_file
        return kwargs
    view, reason = await d8_panels.build_slot_view(slot, guild, channel.id)
    if view is None:
        raise InstallBlocked(slot + ": " + str(reason))
    kwargs = {"view": view,
              "allowed_mentions": discord.AllowedMentions.none()}
    art_paths = d8_panels._art_paths(slot)
    if art_paths:
        files = [discord.File(str(p), filename=p.name) for p in art_paths]
        kwargs["files" if len(files) > 1 else "file"] = (
            files if len(files) > 1 else files[0])
    return kwargs


async def _reissue_preflight(bot, guild):
    """Read-only: every slot must be buildable before the first send."""
    from services import d8_panels
    from cogs import social_panels, social_tickets
    for slot in REISSUE_SLOTS:
        route = "social" if slot == "social" else d8_panels.PANEL_BUILDERS[slot]["route"]
        cid = channel_routing.configured_id(guild.id, route)
        binding = await ui_bindings_store.get(guild.id, slot)
        if (not binding or not binding.active
                or (cid and binding.channel_id != cid)):
            raise InstallBlocked("Нет активной привязки для переиздания: " + slot)
        channel = await channel_routing.resolve_explicit(guild, cid, send=True)
        if channel is None:
            raise InstallBlocked("Канал панели недоступен: " + slot)
        if slot == "social":
            social_panels._panel_view(guild_id=guild.id, channel_id=cid)
            continue
        view, reason = await d8_panels.build_slot_view(slot, guild, cid)
        if view is None:
            raise InstallBlocked(slot + ": " + str(reason))
        for name in d8_panels.PANEL_ART.get(slot, ()):
            if not (d8_panels.PANEL_ART_DIR / name).is_file():
                raise InstallBlocked("Отсутствует утверждённая иллюстрация: " + slot)
        if slot == "ticket_panel":
            try:
                status = await social_tickets.ensure_service(bot, guild)
            except PermissionError as exc:
                raise InstallBlocked("ticket_panel: " + str(exc)) from exc
            service = social_tickets._services.get(guild.id)
            if (status not in ("enabled", "exists") or service is None
                    or service.config != social_tickets._resolve_config(guild.id)):
                raise InstallBlocked("Активный сервис тикетов не подтверждён.")


async def reissue_panel(bot, guild, journal, slot):
    """One permanent card: new message_id via journaled send/bind/delete."""
    from services import d8_panels
    from cogs import social_tickets
    # Completed slot is confirmed state, not a reason to send again.
    if await journal.completed(f"panel:reissue:{slot}:cleanup"):
        return await journal.confirmed_result(
            f"panel:reissue:{slot}:cleanup")
    binding, channel, _ = await read_bound_ui(bot, guild, slot)
    old_receipt = {"id": binding.message_id,
                   "channel_id": binding.channel_id,
                   "generation": binding.generation}

    async def verify_snapshot(r):
        # Shape-only: the snapshot is historical fact. Live binding drift
        # is re-checked inside send/bind actions, never assumed here.
        if (r["channel_id"] != channel.id
                or not channel_routing.valid_id(r["id"])
                or type(r["generation"]) is not int or r["generation"] < 1):
            raise InstallBlocked("Неверный снимок переиздания: " + slot)

    async def snapshot():
        msg = await channel.fetch_message(binding.message_id)
        if msg.author.id != bot.user.id or not msg.components:
            raise InstallBlocked("Исходная карточка не подтверждена: " + slot)
        return dict(old_receipt)

    old = await journal.once(
        f"panel:reissue:{slot}:snapshot", snapshot, verify_snapshot,
        recover=snapshot)

    async def fetch_old(*, missing=False):
        try:
            return await channel.fetch_message(old["id"])
        except discord.NotFound:
            if missing:
                return None
            raise

    async def verify_old_message(msg):
        if (msg is None or msg.id != old["id"] or msg.author.id != bot.user.id
                or not msg.components):
            raise InstallBlocked("Старая карточка не подтверждена: " + slot)
        if slot == "ticket_panel" and not ticket_panel_identity(msg):
            raise InstallBlocked("Кнопка исходного тикета не подтверждена.")

    async def verify_sent(r):
        if (r["channel_id"] != channel.id or r["id"] == old["id"]
                or not channel_routing.valid_id(r["id"])):
            raise InstallBlocked("Неверный receipt переиздания: " + slot)
        msg = await channel.fetch_message(r["id"])
        await _panel_content_ok(bot, guild, slot, msg)

    async def binding_matches(receipt):
        current = await ui_bindings_store.get(guild.id, slot)
        return bool(current and current.active
                    and current.channel_id == receipt["channel_id"]
                    and current.message_id == receipt["id"]
                    and current.generation == receipt["generation"])

    async def send():
        if not await binding_matches(old):
            raise InstallBlocked("Привязка изменилась до отправки: " + slot)
        await verify_old_message(await fetch_old())
        kwargs = await _reissue_send_kwargs(bot, guild, slot, channel)
        msg = await channel.send(**kwargs)
        return {"id": msg.id, "channel_id": channel.id}

    async def _find_reissue_candidate():
        """Exact proof that an uncertain send was delivered.

        Scan channel history newest→oldest down to the snapshot
        boundary (snowflake ordering). A candidate must be authored by
        this bot, newer than the old card, and pass the static panel
        shape checks — the same identity the send itself produces.
        Exactly one candidate → adopt; none within the proven window →
        safe to send; more than one → ambiguous, stop. A history
        failure is never treated as proof of absence.
        """
        candidates = []
        before = None
        exhausted = True
        for _page in range(50):
            try:
                history = channel.history(limit=100, before=before)
                page = [m async for m in history]
            except discord.HTTPException as exc:
                raise InstallBlocked(
                    "История канала недоступна: " + slot) from exc
            if not page:
                exhausted = False
                break
            for msg in page:
                if msg.id <= old["id"]:
                    exhausted = False
                    break
                if (msg.author.id != bot.user.id
                        or msg.id == old["id"]):
                    continue
                try:
                    await _panel_content_ok(
                        bot, guild, slot, msg, check_ticket_link=False)
                except InstallBlocked:
                    continue
                candidates.append(msg)
            if not exhausted:
                break
            before = page[-1]
        if exhausted:
            raise InstallBlocked(
                "Не удалось доказать результат отправки: " + slot)
        if len(candidates) > 1:
            raise InstallBlocked("Неоднозначная отправка: " + slot)
        return candidates[0] if candidates else None

    async def send_or_adopt():
        """Resume path for an uncertain send: adopt the proven
        delivery, resend only when history proves absence."""
        if not await binding_matches(old):
            raise InstallBlocked("Привязка изменилась до отправки: " + slot)
        await verify_old_message(await fetch_old())
        candidate = await _find_reissue_candidate()
        if candidate is not None:
            return {"id": candidate.id, "channel_id": channel.id}
        return await send()

    sent = await journal.once(
        f"panel:reissue:{slot}:send", send, verify_sent,
        recover=send_or_adopt, retry_pre_dispatch=True)

    new_receipt = {"id": sent["id"], "channel_id": channel.id,
                   "generation": old["generation"] + 1}

    async def verify_bound(r):
        if r != sent or not await binding_matches(new_receipt):
            raise InstallBlocked("Новая привязка не подтверждена: " + slot)
        await verify_sent(r)
        if slot == "ticket_panel":
            service = social_tickets._services.get(guild.id)
            if (service is not None
                    and (service.panel_channel_id != channel.id
                         or service.panel_message_id != sent["id"])):
                raise InstallBlocked("Сервис тикетов не обновлён: " + slot)

    async def bind():
        await verify_sent(sent)
        if not await binding_matches(new_receipt):
            if not await binding_matches(old):
                raise InstallBlocked("Конфликт привязки: " + slot)
            await ui_bindings_store.bind(
                guild.id, slot, channel.id, sent["id"],
                expected_generation=old["generation"])
        if slot == "ticket_panel":
            service = social_tickets._services.get(guild.id)
            if service is not None and service.config == social_tickets._resolve_config(guild.id):
                service.panel_channel_id = channel.id
                service.panel_message_id = sent["id"]
        return sent

    await journal.once(
        f"panel:reissue:{slot}:bind", bind, verify_bound, recover=bind)

    async def verify_cleanup(r):
        await verify_bound(r)
        previous = await fetch_old(missing=True)
        if previous is not None:
            raise InstallBlocked("Старая карточка ещё существует: " + slot)

    async def cleanup():
        await verify_bound(sent)
        previous = await fetch_old(missing=True)
        if previous is not None:
            await verify_old_message(previous)
            try:
                await previous.delete()
            except discord.NotFound:
                pass
        return sent

    await journal.once(
        f"panel:reissue:{slot}:cleanup", cleanup, verify_cleanup,
        recover=cleanup)
    log.info("Soft install reissue confirmed %s: %s -> %s",
             slot, old["id"], sent["id"])
    return sent


async def reissue_panels(bot, guild, journal):
    """Замена всех постоянных карточек новыми message_id (owner phase)."""
    require_guild(guild)
    await verify_all_cards(bot, guild, journal)
    await _reissue_preflight(bot, guild)
    vjournal = Journal(journal.conn, guild.id, REISSUE_VERSION)
    await vjournal.install()
    results = {}
    for slot in REISSUE_SLOTS:
        results[slot] = await reissue_panel(bot, guild, vjournal, slot)
    final = await verify_all_cards(bot, guild, journal)
    log.info("Soft install panel reissue completed: %s", final)
    return {"reissued": results, "verified": final}


async def refresh_soft_ui(bot, guild, journal, actor_id):
    from services import d8_panels
    require_guild(guild)
    await verify_all_cards(bot, guild, journal)
    for slot in ("info", "roles", "profile_hub", "shop_hub"):
        if any(not (d8_panels.PANEL_ART_DIR / name).is_file()
               for name in d8_panels.PANEL_ART.get(slot, ())):
            raise InstallBlocked("Отсутствует утверждённая иллюстрация: " + slot)
    service = settings_service.settings_service
    key = "discord.soft_info_copy"
    if await service.get(guild.id, key) != d8_panels.SOFT_INFO_COPY:
        await service.set(guild.id, key, d8_panels.SOFT_INFO_COPY,
                          actor_id=actor_id, correlation_id=VERSION)
    if service.peek(guild.id, key) != d8_panels.SOFT_INFO_COPY:
        raise InstallBlocked("Текст Info не подтверждён в настройках.")
    for slot in ("profile_hub", "shop_hub", "roles", "social"):
        await refresh_ui_slot(bot, guild, journal, slot)
    moved = await move_ticket_to_bottom(bot, guild, journal)
    if moved is None:
        await refresh_ui_slot(bot, guild, journal, "info")
    result = await verify_all_cards(bot, guild, journal)
    log.info("Soft install UI refresh completed: %s", result)
    return result


async def configure_soft_welcome(guild, actor_id):
    """Independent guild-scoped welcome settings; no message send."""
    require_guild(guild)
    from services.welcome_card import SOFT_WELCOME_SETTING, soft_welcome_config
    welcome_id, commands_id = 1569098034325889144, 1551167853741219880
    welcome_config = {"guild_id": guild.id, "welcome_id": welcome_id,
                      "info_id": channel_routing.configured_id(guild.id, "info"),
                      "roles_id": channel_routing.configured_id(guild.id, "roles"),
                      "commands_id": commands_id}
    for field in ("welcome_id", "info_id", "roles_id", "commands_id"):
        channel = await channel_routing.resolve_explicit(
            guild, welcome_config[field], send=field == "welcome_id")
        if channel is None or (field == "welcome_id" and not channel.permissions_for(guild.me).attach_files):
            raise InstallBlocked("Канал приветствия недоступен: " + field)
    service = settings_service.settings_service
    if await service.get(guild.id, SOFT_WELCOME_SETTING) != welcome_config:
        await service.set(guild.id, SOFT_WELCOME_SETTING, welcome_config,
                          actor_id=actor_id, correlation_id=VERSION)
    if soft_welcome_config(guild.id) != welcome_config:
        raise InstallBlocked("Маршрут приветствия не подтверждён.")

    enabled = bool(await service.get(guild.id, "feature.welcome_enabled"))
    result = {"welcome": welcome_id, "enabled": enabled, "links": 3}
    log.info("Soft install welcome configured guild=%s result=%s", guild.id, result)
    return result


async def reconcile_cosmetic_name(read, matches, receipt, step):
    """An unknown previous edit is only confirmed by a read, never resent."""
    current = await read()
    if not matches(current):
        raise InstallBlocked("Неопределённый результат: " + step + ". Нужна сверка.")
    return receipt


async def final_polish(bot, guild, journal, actor_id):
    """Only explicitly approved, nonprotected names and welcome route.
    No role permissions, member assignments, channel ACL, or deletions.
    """
    require_guild(guild)
    verified = await verify_all_cards(bot, guild, journal)
    welcome = await configure_soft_welcome(guild, actor_id)
    spec = manifest()
    protected_roles = set(map(int, spec["protected_role_ids"]))
    protected_channels = set(map(int, spec["protected_channel_ids"]))
    backup = await journal.confirmed_result("backup:metadata")
    old_roles = {r["id"]: r for r in backup["roles"]}
    old_channels = {r["id"]: r for r in backup["channels"]}
    changed, skipped = [], []
    for row in spec["extra_role_renames"]:
        rid, name = int(row["id"]), row["name"]
        roles = {r.id: r for r in await guild.fetch_roles()}
        role = roles.get(rid)
        if (rid in protected_roles or not role or rid not in old_roles
                or role.managed or role.is_default() or role >= guild.me.top_role
                or role.permissions.value != old_roles[rid]["permissions"]
                or role.name not in (old_roles[rid]["name"], name)):
            skipped.append("role:" + str(rid))
            continue
        signature = extra_role_invariants(role)
        async def read():
            fresh = {r.id: r for r in await guild.fetch_roles()}.get(rid)
            if (fresh is None or fresh >= guild.me.top_role
                    or extra_role_invariants(fresh) != signature
                    or fresh.name not in (old_roles[rid]["name"], name)):
                raise InstallBlocked("Роль изменилась: " + str(rid))
            return fresh
        async def action():
            fresh = await read()
            if fresh.name != name:
                await fresh.edit(name=name, reason=REASON)
            return {"id": rid, "invariants": signature}
        async def verify(r):
            fresh = await read()
            if r["id"] != rid or extra_role_invariants(fresh) != r["invariants"] or fresh.name != name:
                raise InstallBlocked("Не подтверждено имя роли: " + str(rid))
        step = "role:polish:" + str(rid)
        async def recover_role():
            return await reconcile_cosmetic_name(read, lambda r: r.name == name,
                                                 {"id": rid, "invariants": signature}, step)
        try:
            await journal.once(step, action, verify, recover=recover_role, retry_pre_dispatch=True)
        except InstallBlocked as exc:
            if not str(exc).startswith("Неопределённый результат: " + step + "."):
                raise
            log.warning("Soft install skipped unresolved %s; no write", step)
            skipped.append(step)
            continue
        changed.append("role:" + str(rid))
    for row in spec["historical_hidden_renames"]:
        cid, name = int(row["id"]), row["name"]
        if cid in protected_channels or cid not in old_channels:
            skipped.append("channel:" + str(cid))
            continue
        try:
            ch = await guild.fetch_channel(cid)
        except discord.NotFound:
            skipped.append("channel:" + str(cid))
            continue
        if (not isinstance(ch, discord.TextChannel) or ch.guild.id != guild.id
                or ch.overwrites_for(guild.default_role).view_channel is not False
                or channel_acl(ch) != sorted(tuple(x) for x in old_channels[cid]["overwrites"])
                or ch.category_id != old_channels[cid]["parent"]
                or (ch.name != old_channels[cid]["name"] and not layout_name_matches(ch.name, name, ch.type))):
            skipped.append("channel:" + str(cid))
            continue
        acl, parent = channel_acl(ch), ch.category_id
        async def read_channel():
            fresh = await guild.fetch_channel(cid)
            if (not isinstance(fresh, discord.TextChannel) or fresh.guild.id != guild.id
                    or fresh.category_id != parent or channel_acl(fresh) != acl
                    or fresh.overwrites_for(guild.default_role).view_channel is not False
                    or (fresh.name != old_channels[cid]["name"] and not layout_name_matches(fresh.name, name, fresh.type))):
                raise InstallBlocked("Скрытый канал изменился: " + str(cid))
            return fresh
        async def rename():
            fresh = await read_channel()
            if not layout_name_matches(fresh.name, name, fresh.type):
                await fresh.edit(name=name, reason=REASON)
            return {"id": cid, "acl": acl, "parent": parent}
        async def confirm(r):
            verify_layout_name(await read_channel(), name, r, parent=parent)
        step = "layout:polish:" + str(cid)
        async def recover_channel():
            return await reconcile_cosmetic_name(
                read_channel, lambda ch: layout_name_matches(ch.name, name, ch.type),
                {"id": cid, "acl": acl, "parent": parent}, step)
        try:
            await journal.once(step, rename, confirm, recover=recover_channel, retry_pre_dispatch=True)
        except InstallBlocked as exc:
            if not str(exc).startswith("Неопределённый результат: " + step + "."):
                raise
            log.warning("Soft install skipped unresolved %s; no write", step)
            skipped.append(step)
            continue
        changed.append("channel:" + str(cid))
    audit = {}
    for slot, route in (("org", "org"), ("ratings_rep", "ratings")):
        cid = channel_routing.configured_id(guild.id, route)
        binding = await ui_bindings_store.get(guild.id, slot)
        audit[slot] = {"route": cid, "active": bool(binding and binding.active and binding.channel_id == cid)}
    result = {"verified_cards": len(verified), "cosmetic_confirmed": changed,
              "skipped_protected_or_changed": skipped, "welcome": welcome,
              "optional_panels": audit, "retirement_pending": len(spec["retire_channels"]) + len(spec["retire_roles"])}
    log.info("Soft install final polish: %s", result)
    return result


async def require_no_active_tournaments(guild):
    from storage.json_store import store
    from storage.br_store import br_store
    from ultimatum.store import ultimatum_store
    from ultimatum.bracket import Format
    from models.tournament import TournamentPhase
    from models.br_tournament import BRTournamentPhase
    if any(t.phase != TournamentPhase.COMPLETE for t in store.get_by_guild(guild.id)):
        raise InstallBlocked("Есть незавершённый турнир 4×4.")
    if any(t.phase not in (BRTournamentPhase.COMPLETE, BRTournamentPhase.CANCELLED)
           for t in br_store.get_by_guild(guild.id)):
        raise InstallBlocked("Есть незавершённый BR.")
    for fmt in Format:
        if await ultimatum_store.get_active_tournament(guild.id, fmt):
            raise InstallBlocked("Есть незавершённый Ultimatum.")
