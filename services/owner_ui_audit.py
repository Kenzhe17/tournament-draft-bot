"""Read-only owner audit: reference, process registry, Discord registry, panels.

No command is invoked, no Discord message or economy data is mutated.
Missing optional/disabled paths are not reported as required regressions.
"""
from __future__ import annotations

import logging
from collections import Counter
import discord
from services.approved_command_inventory import APPROVED_PATHS, CONDITIONAL, DISABLED, GROUP_CHILDREN
from services import owner_soft_install as core, d8_panels, channel_routing
from storage import ui_bindings_store

log = logging.getLogger(__name__)


def compare_paths(actual):
    actual = set(actual)
    def exists(path):
        children = GROUP_CHILDREN.get(path)
        return all(c in actual for c in children) if children else path in actual
    required = set(APPROVED_PATHS) - CONDITIONAL - DISABLED
    known = set(APPROVED_PATHS) | {c for paths in GROUP_CHILDREN.values() for c in paths}
    return {"expected_required": len(required),
            "missing_required": sorted(p for p in required if not exists(p)),
            "conditional_registered": sorted(p for p in CONDITIONAL if exists(p)),
            "disabled_registered": sorted(p for p in DISABLED if exists(p)),
            "additional_paths": sorted(actual - known),
            "registered_paths": sorted(actual)}


def process_paths(bot, guild=None):
    result = {"/" + c.qualified_name for c in bot.tree.walk_commands()
              if hasattr(c, "callback") and hasattr(c, "qualified_name")}
    if guild is not None:
        result.update("/" + c.qualified_name for c in bot.tree.walk_commands(guild=guild)
                      if hasattr(c, "callback") and hasattr(c, "qualified_name"))
    return result


def remote_paths(commands):
    """REST AppCommand tree leaves, not command parameter names."""
    paths = set()
    def walk(node, prefix):
        path = prefix + " " + node.name if prefix else "/" + node.name
        sub = [o for o in (getattr(node, "options", None) or ())
               if o.type in (discord.AppCommandOptionType.subcommand,
                             discord.AppCommandOptionType.subcommand_group)]
        if sub:
            for child in sub:
                walk(child, path)
        else:
            paths.add(path)
    for cmd in commands:
        if cmd.type == discord.AppCommandType.chat_input:
            walk(cmd, "")
    return paths


async def panel_status(bot, guild, slot):
    route = "social" if slot == "social" else d8_panels.PANEL_BUILDERS[slot]["route"]
    cid = channel_routing.configured_id(guild.id, route)
    b = await ui_bindings_store.get(guild.id, slot)
    result = {"configured_channel": cid or None,
              "binding_active": bool(b and b.active),
              "message_id": b.message_id if b and b.active else None}
    if not cid or not b or not b.active or b.channel_id != cid:
        result["status"] = "missing_route_or_binding"
        return result
    channel = await channel_routing.resolve_explicit(guild, cid)
    if channel is None:
        result["status"] = "channel_unavailable"
        return result
    try:
        msg = await channel.fetch_message(b.message_id)
    except discord.NotFound:
        result["status"] = "message_missing"
        return result
    if msg.author.id != bot.user.id or not msg.components:
        result["status"] = "identity_unverified"
        return result
    result["status"] = "exists_only"
    result["media"] = sorted(core.component_art_names(
        list(core.panel_component_walk(msg)), cid))
    if slot in (*core.SLOTS, "ratings_rep"):
        try:
            from services.owner_ui_recreate import verify_identity
            verify_identity(bot, guild, slot, msg, b.message_id)
            await core.verify_ui_message(guild, slot, msg, cid)
        except core.InstallBlocked as exc:
            result["status"] = "visual_mismatch"
            result["reason"] = str(exc)
        else:
            result["status"] = "copy_and_media_verified"
    return result


def rating_control_pages(ids, kind):
    import re
    if kind not in ("rep", "voice", "msgs"):
        return set()
    pattern = re.compile(rf"rz3:rt:{kind}:(-?\\d+)")
    return {int(match.group(1)) for value in ids if isinstance(value, str)
            for match in [pattern.fullmatch(value)] if match}


async def ratings_status(bot, guild, kind):
    """Read-only audit of the persistent weekly rating cards."""
    from services.ratings_board import SLOT_BY_KIND, TITLE_BY_KIND
    slot = SLOT_BY_KIND[kind]
    route = channel_routing.configured_id(guild.id, "ratings")
    binding = await ui_bindings_store.get(guild.id, slot)
    result = {"slot": slot, "configured_channel": route or None,
              "binding_active": bool(binding and binding.active),
              "message_id": binding.message_id if binding and binding.active else None}
    if not route or not binding or not binding.active or binding.channel_id != route:
        result["status"] = "missing_route_or_binding"
        return result
    channel = await channel_routing.resolve_explicit(guild, route)
    if channel is None:
        result["status"] = "channel_unavailable"
        return result
    try:
        msg = await channel.fetch_message(binding.message_id)
    except discord.NotFound:
        result["status"] = "message_missing"
        return result
    if msg.author.id != bot.user.id:
        result["status"] = "identity_unverified"
        return result
    ids = {getattr(c, "custom_id", None)
           for c in core.panel_component_walk(msg)}
    pages = rating_control_pages(ids, kind)
    texts = [getattr(c, "content", "") or ""
             for c in core.panel_component_walk(msg)]
    joined = " ".join(texts).casefold()
    result["page_controls"] = sorted(pages)
    result["title_present"] = TITLE_BY_KIND[kind].casefold() in joined
    result["status"] = ("controls_and_title_verified"
                        if len(pages) >= 2 and result["title_present"]
                        else "controls_or_title_mismatch")
    return result


async def organizer_status(bot, guild):
    """Read-only verification of the legacy organizer panel and its artwork."""
    from views import org_role_view
    state = org_role_view.load_state()
    result = {"message_id": state.message_id or None,
              "channel_id": state.channel_id or None}
    if state.guild_id != guild.id or not state.channel_id or not state.message_id:
        result["status"] = "missing_binding"
        return result
    channel = await channel_routing.resolve_explicit(
        guild, state.channel_id, send=False)
    if channel is None:
        result["status"] = "channel_unavailable"
        return result
    try:
        msg = await channel.fetch_message(state.message_id)
    except discord.NotFound:
        result["status"] = "message_missing"
        return result
    if msg.author.id != bot.user.id:
        result["status"] = "identity_unverified"
        return result
    ids = {getattr(c, "custom_id", None)
           for c in core.panel_component_walk(msg)}
    required = {"org_panel_role_0", "org_panel_role_1", "org_panel_role_2",
                "org_panel_admin_release", "org_panel_reset"}
    if not required <= ids:
        result["status"] = "controls_mismatch"
        result["missing_controls"] = sorted(required - ids)
        return result
    media = sorted(core.component_art_names(
        list(core.panel_component_walk(msg)), state.channel_id))
    result["media"] = media
    result["status"] = ("controls_and_art_verified" if media
                        else "approved_art_missing")
    result["banner_source_available"] = bool(org_role_view.banner_available())
    return result


async def build_report(bot, guild):
    from services import game_rules, role_catalog, badge_catalog, voice_control
    from services.settings_service import settings_service
    from cogs import social_tickets
    from pathlib import Path
    import json
    core.require_guild(guild)
    process = compare_paths(process_paths(bot, guild))
    report = {"source": "I9.8 native 4x4 approved help inventory",
              "reference_paths": len(APPROVED_PATHS), "process": process,
              "cogs": sorted(bot.cogs),
              "notes": [
                  "Registration is not callback E2E; no gameplay actions invoked.",
                  "Approved organizer artwork was recovered from riz3_final_panels_preview.html (Gojo crop 636x219); repository asset integration and post-recreate verification remain pending.",
                  "Historical SR delta needs authoritative data, not an invented value.",
                  "Exact pixel widths are controlled by Discord client.",
              ]}
    try:
        remote = remote_paths(await bot.tree.fetch_commands())
        remote.update(remote_paths(await bot.tree.fetch_commands(guild=guild)))
        report["discord_registry"] = compare_paths(remote)
        report["process_not_synced"] = sorted(set(process["registered_paths"]) - remote)
        report["remote_not_in_process"] = sorted(remote - set(process["registered_paths"]))
    except Exception as exc:
        report["discord_registry_error"] = type(exc).__name__
    panels = {}
    for slot in ("social", *d8_panels.ALL_SLOTS):
        try:
            panels[slot] = await panel_status(bot, guild, slot)
        except Exception as exc:
            panels[slot] = {"status": "unverified", "error": type(exc).__name__}
    for kind in ("rep", "voice", "msgs"):
        try:
            panels["ratings_" + kind] = await ratings_status(bot, guild, kind)
        except Exception as exc:
            panels["ratings_" + kind] = {"status": "unverified", "error": type(exc).__name__}
    try:
        b = await voice_control.db.panel(guild.id)
        msg = await core.voice_panel_message(bot, guild, b["channel_id"], b["message_id"]) if b else None
        panels["voice_control"] = {"status": "exists_only" if msg is not None else "missing_binding_or_message"}
    except Exception as exc:
        panels["voice_control"] = {"status": "unverified", "error": type(exc).__name__}
    report["panels"] = panels
    try:
        panels["organizer"] = await organizer_status(bot, guild)
    except Exception as exc:
        panels["organizer"] = {"status": "unverified", "error": type(exc).__name__}
    report["active_paid_game_rules"] = {
        "games": list(game_rules.ACTIVE_GAMES), "min_bet": game_rules.MIN_BET,
        "max_net_profit": game_rules.MAX_NET_PROFIT, "rules_version": game_rules.RULES_VERSION}
    report["roles_source_counts"] = dict(Counter(a.group for a in role_catalog.load_catalog()))
    report["configured_role_keys"] = sorted(role_catalog.configured_keys(guild.id))
    report["approved_badge_ids"] = sorted(badge_catalog.badge_ids())
    try:
        path = Path(__file__).resolve().parent.parent / "presence" / "templates.json"
        report["presence_template_count"] = len(json.loads(path.read_text(encoding="utf-8"))["templates"])
    except Exception as exc:
        report["presence_template_error"] = type(exc).__name__
    report["welcome_enabled"] = bool(await settings_service.get(guild.id, "feature.welcome_enabled"))
    report["ticket_service_in_memory"] = guild.id in social_tickets._services
    return report
