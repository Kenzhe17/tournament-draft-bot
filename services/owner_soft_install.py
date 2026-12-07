"""Explicit owner-only Soft install phases. No startup writes or destructive cleanup.

The journal records intent before a Discord create/send. An uncertain result
is never retried automatically; the operator must reconcile it against Discord.
"""
from __future__ import annotations

import json
from pathlib import Path

import discord

from services import channel_routing, role_catalog, settings_service
from storage import ui_bindings_store

ROOT = Path(__file__).resolve().parents[1]
GUILD_ID = 1196165488565289012
SOCIAL_CATEGORY = 1563617333216415814
VERSION = "soft-20261207-v1"
REASON = "Owner-approved r!z3 Soft migration"
STATIC_ROUTES = {
    "info": 1468250268041871525,
    "roles": 1563621362919276605,
}
SLOTS = ("info", "roles", "social", "profile_hub", "shop_hub", "ticket_panel")


def manifest():
    return json.loads((ROOT / "docs/owner_server_layout_manifest.json").read_text(encoding="utf-8"))


class InstallBlocked(RuntimeError):
    pass


class Journal:
    """Dedicated PG journal, separate from economy and user data."""
    def __init__(self, conn, guild_id):
        self.conn, self.guild_id = conn, guild_id

    async def install(self):
        await self.conn.execute("""CREATE TABLE IF NOT EXISTS owner_soft_install (
            guild_id bigint NOT NULL, version text NOT NULL, step text NOT NULL,
            state text NOT NULL CHECK (state IN ('intent','done')),
            result jsonb, updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (guild_id,version,step))""")

    async def once(self, step, action, verify):
        row = await self.conn.fetchrow(
            "SELECT state,result FROM owner_soft_install WHERE guild_id=$1 AND version=$2 AND step=$3",
            self.guild_id, VERSION, step)
        if row:
            if row["state"] != "done":
                raise InstallBlocked("Неопределённый результат: " + step + ". Нужна сверка.")
            result = row["result"]
            if isinstance(result, str):
                result = json.loads(result)
            await verify(result)
            return result
        await self.conn.execute(
            "INSERT INTO owner_soft_install(guild_id,version,step,state) VALUES($1,$2,$3,'intent')",
            self.guild_id, VERSION, step)
        result = await action()
        await verify(result)
        await self.conn.execute(
            """UPDATE owner_soft_install SET state='done', result=$4::jsonb, updated_at=now()
               WHERE guild_id=$1 AND version=$2 AND step=$3 AND state='intent'""",
            self.guild_id, VERSION, step, json.dumps(result))
        return result

    async def status(self):
        return await self.conn.fetch(
            "SELECT step,state FROM owner_soft_install WHERE guild_id=$1 AND version=$2 ORDER BY step",
            self.guild_id, VERSION)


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


async def prepare_channels(guild, journal, actor_id):
    require_guild(guild)
    category = await guild.fetch_channel(SOCIAL_CATEGORY)
    if not isinstance(category, discord.CategoryChannel):
        raise InstallBlocked("Категория social не найдена.")
    route_ids = dict(STATIC_ROUTES)
    for route, key in (("social", "social_panel"), ("bots", "bot_panel")):
        spec = next(c for c in manifest()["create_channels"] if c["key"] == key)
        marker = f"rz3-owner-soft:{VERSION}:{key}"

        async def verify(r):
            ch = await guild.fetch_channel(r["id"])
            if (not isinstance(ch, discord.TextChannel) or ch.guild.id != guild.id
                    or ch.category_id != category.id or ch.topic != marker):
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

        result = await journal.once("channel:" + key, action, verify)
        route_ids[route] = result["id"]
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
    from tools.discord_provision import desired_emojis
    want = desired_emojis()
    live = await guild.fetch_emojis()
    missing = [x for x in want if not any(e.name == x["name"] for e in live)]
    if sum(not e.animated for e in live) + len(missing) > guild.emoji_limit:
        raise InstallBlocked("Недостаточно свободных слотов эмодзи.")
    if any(not Path(x["file"]).is_file() for x in want):
        raise InstallBlocked("Отсутствует утверждённый PNG.")
    mapping = {}
    for spec in want:
        name = spec["name"]

        async def verify(r):
            matching = [e for e in await guild.fetch_emojis() if e.name == name]
            if len(matching) != 1 or matching[0].id != r["id"] or matching[0].animated or matching[0].roles:
                raise InstallBlocked("Конфликт эмодзи: " + name)

        async def action():
            matching = [e for e in await guild.fetch_emojis() if e.name == name]
            if len(matching) > 1:
                raise InstallBlocked("Дублированное имя эмодзи: " + name)
            if matching:
                return {"id": matching[0].id}
            e = await guild.create_custom_emoji(
                name=name, image=Path(spec["file"]).read_bytes(), reason=REASON)
            return {"id": e.id}

        result = await journal.once("emoji:" + name, action, verify)
        mapping[name] = str(result["id"])
    # Keep binding persistent across restarts. No Railway env changes needed.
    await settings_service.settings_service.set(
        guild.id, "discord.asset_emoji_map", mapping, correlation_id=VERSION)
    apply_emoji_map(mapping)
    return mapping


def apply_emoji_map(mapping):
    from config import ASSET_EMOJIS, BADGE_EMOJIS
    if not isinstance(mapping, dict):
        return
    for target in (ASSET_EMOJIS, BADGE_EMOJIS):
        for name in target:
            value = mapping.get(name)
            if isinstance(value, str) and value.isdecimal() and int(value) > 0:
                target[name] = value


async def publish_cards(bot, guild, journal):
    require_guild(guild)
    from services import d8_panels
    from cogs import social_panels, social_tickets

    routes = {s: ("social" if s == "social" else d8_panels.PANEL_BUILDERS[s]["route"]) for s in SLOTS}
    results = {}
    for slot in SLOTS:
        route = routes[slot]
        cid = channel_routing.configured_id(guild.id, route)
        channel = await channel_routing.resolve_explicit(guild, cid, send=True)
        if channel is None:
            raise InstallBlocked("Канал панели недоступен: " + slot)

        async def verify(result):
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

        results[slot] = await journal.once("panel:" + slot, action, verify)
    return results
