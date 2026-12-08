"""Owner-scoped permanent card replacement. No edit-in-place or bulk deletes.

The journal persists the original binding and one send receipt separately.
Only exact verified bot messages can be removed, after the new binding and
dependent Info link have both been confirmed. Resume never blindly sends.
"""
from __future__ import annotations

import logging
import discord

from services import owner_soft_install as core, d8_panels
from storage import ui_bindings_store

log = logging.getLogger(__name__)
ORDER = ("profile_hub", "shop_hub", "ticket_panel", "info", "roles", "social")
PREFIX = "panel:recreate_v2:"


def required_ids(guild_id, slot):
    hub = f"rz3:hub:v2:{guild_id}:"
    return {
        "profile_hub": {hub + "bots:profile", hub + "bots:stats"},
        "shop_hub": {hub + "bots:shop", hub + "bots:wallet", hub + "bots:inventory"},
        "ticket_panel": {"rz3:ticket:v1:create"},
        "info": {hub + "info:faq"},
        "roles": {f"rz3:roles:{guild_id}:color", f"rz3:roles:{guild_id}:notif"},
        "social": {hub + "social:rep", hub + "social:birthdays", hub + "social:relationships"},
    }[slot]


def verify_identity(bot, guild, slot, msg, expected_id):
    ids = {getattr(c, "custom_id", None) for c in core.panel_component_walk(msg)}
    if slot == "ratings_rep":
        import re
        controls_ok = len({v for v in ids if isinstance(v, str)
                           and re.fullmatch(r"rz3:rt:rep:-?\d+", v)}) >= 2
    else:
        controls_ok = required_ids(guild.id, slot) <= ids
    if (msg.id != expected_id or msg.author.id != bot.user.id
            or not controls_ok):
        raise core.InstallBlocked("Не подтверждена исходная карточка: " + slot)


def matches(binding, channel_id, message_id, generation):
    return bool(binding and binding.active and binding.channel_id == channel_id
                and binding.message_id == message_id and binding.generation == generation)


async def render(guild, slot, channel_id):
    from cogs import social_panels
    if slot == "social":
        view = social_panels._panel_view(guild_id=guild.id, channel_id=channel_id)
        _, file = social_panels._panel_art()
        files = [file] if file is not None else []
        if not files:
            raise core.InstallBlocked("Иллюстрация отсутствует: social")
    else:
        view, reason = await d8_panels.build_slot_view(slot, guild, channel_id)
        if view is None:
            raise core.InstallBlocked(slot + ": " + str(reason))
        paths = d8_panels._art_paths(slot)
        if len(paths) != len(d8_panels.PANEL_ART.get(slot, ())):
            raise core.InstallBlocked("Иллюстрация отсутствует: " + slot)
        files = [discord.File(str(p), filename=p.name) for p in paths]
    return view, files


async def exact(bot, guild, slot, channel, mid, *, missing=False):
    try:
        msg = await channel.fetch_message(mid)
    except discord.NotFound:
        if missing:
            return None
        raise
    verify_identity(bot, guild, slot, msg, mid)
    return msg


async def stage_slot(bot, guild, journal, slot, channel, ticket_service):
    prefix = PREFIX + slot
    cid = channel.id

    async def snapshot():
        b, _, msg = await core.read_bound_ui(bot, guild, slot)
        verify_identity(bot, guild, slot, msg, b.message_id)
        if b.channel_id != cid:
            raise core.InstallBlocked("Канал карточки изменился: " + slot)
        return {"old_id": b.message_id, "generation": b.generation, "channel_id": cid}

    async def verify_snapshot(r):
        if (r["channel_id"] != cid or not core.channel_routing.valid_id(r["old_id"])
                or type(r["generation"]) is not int or r["generation"] < 1):
            raise core.InstallBlocked("Некорректный снимок карточки: " + slot)

    old = await journal.once(prefix + ":snapshot", snapshot, verify_snapshot, recover=snapshot)

    def old_binding(b):
        return matches(b, cid, old["old_id"], old["generation"])

    async def verify_sent(r):
        if (r["channel_id"] != cid or r["id"] <= old["old_id"]):
            raise core.InstallBlocked("Неверный новый ID: " + slot)
        msg = await exact(bot, guild, slot, channel, r["id"])
        ids = {getattr(c, "custom_id", None) for c in core.panel_component_walk(msg)}
        extras = {
            "roles": {f"rz3:roles:{guild.id}:gender", f"rz3:roles:{guild.id}:boost"},
            "social": {f"rz3:hub:v2:{guild.id}:social:status"},
        }.get(slot, set())
        if not extras <= ids:
            raise core.InstallBlocked("Не все кнопки/меню карточки подтверждены: " + slot)
        await core.verify_ui_message(guild, slot, msg, cid)

    async def send():
        if not old_binding(await ui_bindings_store.get(guild.id, slot)):
            raise core.InstallBlocked("Привязка изменилась перед отправкой: " + slot)
        await exact(bot, guild, slot, channel, old["old_id"])
        view, files = await render(guild, slot, cid)
        try:
            msg = await channel.send(view=view, files=files,
                                     allowed_mentions=discord.AllowedMentions.none())
            return {"id": msg.id, "channel_id": cid}
        finally:
            for file in files:
                file.close()

    sent = await journal.once(prefix + ":send", send, verify_sent, retry_pre_dispatch=True)

    def new_binding(b):
        return matches(b, cid, sent["id"], old["generation"] + 1)

    def sync_ticket():
        if slot != "ticket_panel":
            return
        if (ticket_service.panel_channel_id != cid
                or ticket_service.panel_message_id not in (old["old_id"], sent["id"])):
            raise core.InstallBlocked("Привязка сервиса тикетов изменилась.")
        ticket_service.panel_message_id = sent["id"]

    async def verify_bound(r):
        if r != sent or not new_binding(await ui_bindings_store.get(guild.id, slot)):
            raise core.InstallBlocked("Новая привязка не подтверждена: " + slot)
        await verify_sent(r)
        sync_ticket()

    async def bind():
        await verify_sent(sent)
        current = await ui_bindings_store.get(guild.id, slot)
        if not new_binding(current):
            if not old_binding(current):
                raise core.InstallBlocked("Конфликт привязки: " + slot)
            await ui_bindings_store.bind(guild.id, slot, cid, sent["id"],
                                         expected_generation=old["generation"])
        sync_ticket()
        return sent

    await journal.once(prefix + ":bind", bind, verify_bound, recover=bind)
    log.info("Soft UI replacement bound slot=%s old=%s new=%s", slot, old["old_id"], sent["id"])

    async def cleanup():
        await verify_bound(sent)
        # Info must point to the new ticket before removing its old destination.
        if slot == "ticket_panel":
            info, _, _ = await core.read_bound_ui(bot, guild, "info")
            await core.verify_ui_refresh(bot, guild, "info",
                                         {"id": info.message_id, "channel_id": info.channel_id})
        previous = await exact(bot, guild, slot, channel, old["old_id"], missing=True)
        if previous is not None:
            try:
                await previous.delete()
            except discord.NotFound:
                pass
        return sent

    async def verify_cleanup(r):
        await verify_bound(r)
        if await exact(bot, guild, slot, channel, old["old_id"], missing=True) is not None:
            raise core.InstallBlocked("Старая карточка ещё существует: " + slot)

    async def finish():
        await journal.once(prefix + ":cleanup", cleanup, verify_cleanup, recover=cleanup)

    return sent, finish


async def recreate_all(bot, guild, journal):
    from cogs import social_tickets
    core.require_guild(guild)
    # Preflight every known panel before the first replacement. On resume
    # the authoritative binding may already be the new message.
    channels = {}
    for slot in ORDER:
        b, channel, msg = await core.read_bound_ui(bot, guild, slot)
        verify_identity(bot, guild, slot, msg, b.message_id)
        channels[slot] = channel
    if len({channels[s].id for s in ORDER[:3]}) != 1:
        raise core.InstallBlocked("Профиль, магазин и тикет должны быть в одном канале.")
    config = social_tickets._resolve_config(guild.id)
    if config is None:
        raise core.InstallBlocked("Настройки сервиса тикетов не подтверждены.")
    await social_tickets.ensure_service(bot, guild)
    service = social_tickets._services.get(guild.id)
    ticket, _, _ = await core.read_bound_ui(bot, guild, "ticket_panel")
    if (service is None or service.config != config
            or service.panel_channel_id != ticket.channel_id
            or service.panel_message_id != ticket.message_id):
        raise core.InstallBlocked("Активный сервис тикетов не подтверждён.")
    await service.config_objects(guild)
    voice_cog = bot.get_cog("VoiceControlCog")
    voice_channel = await core.channel_routing.resolve_explicit(guild, 1556605952944513075, send=True)
    if voice_cog is None or voice_channel is None:
        raise core.InstallBlocked("Voice Control недоступен.")
    from services import role_catalog
    self_assign = {a.id for a in role_catalog.load_catalog() if a.self_assign}
    menu = await d8_panels.role_menu_emojis(guild)
    expected = {("badge_" if a.group in role_catalog.COLOR_GROUPS else "role_menu_") + a.id
                for a in role_catalog.load_catalog() if a.self_assign}
    if not expected <= menu.keys() or not self_assign <= role_catalog.configured_keys(guild.id):
        raise core.InstallBlocked("Не подтверждены все настроенные роли и значки.")
    # Preflight renders/attachments, close all temporary file handles.
    for slot in ORDER:
        _, files = await render(guild, slot, channels[slot].id)
        for file in files:
            file.close()
    results, cleanup = {}, []
    for slot in ORDER:
        receipt, finish = await stage_slot(bot, guild, journal, slot, channels[slot], service)
        results[slot] = receipt["id"]
        cleanup.append(finish)
    if not results["profile_hub"] < results["shop_hub"] < results["ticket_panel"]:
        raise core.InstallBlocked("Неверный порядок карточек #боты.")
    # Finish only after all replacements, especially the new Info link.
    for finish in cleanup:
        await finish()
    voice = await core.move_voice_card(bot, guild, journal, voice_cog, voice_channel,
                                       prefix=PREFIX + "voice_control", allow_same_channel=True)
    results["voice_control"] = voice["id"]
    if await core.verify_all_cards(bot, guild, journal) != results:
        raise core.InstallBlocked("Итоговые привязки изменились.")

    # Optional configured surface: never infer a channel or create a second
    # leaderboard from a missing binding. Report the exact blocker separately.
    slot = "ratings_rep"
    binding = await ui_bindings_store.get(guild.id, slot)
    cid = core.channel_routing.configured_id(guild.id, "ratings")
    if not cid or not binding or not binding.active or binding.channel_id != cid:
        results[slot] = "BLOCKED: нет подтверждённого канала или привязки"
    else:
        channel = await core.channel_routing.resolve_explicit(guild, cid, send=True)
        if channel is None:
            results[slot] = "BLOCKED: канал недоступен"
        else:
            try:
                receipt, finish = await stage_slot(bot, guild, journal, slot, channel, service)
                await finish()
                results[slot] = receipt["id"]
            except core.InstallBlocked as exc:
                results[slot] = "BLOCKED: " + str(exc)
    log.info("Soft UI recreated: %s", results)
    return results
