"""D8 постоянные панели: спецификации, view-строители, publisher.

Тот же протокол, что у cogs/social_panels.py: одна каноническая
карточка на guild+slot в ui_panel_bindings, CAS-bind после
проверенного bot-authored сообщения, persistent dispatcher без
авто-отправки. Каналы — только из настроек (channel_routing),
0/не настроено → publish fail-closed.

Слоты:
  info           — инфо-панель (build_info): описание, правила,
                   FAQ (ephemeral), VAC без лестницы, ссылки на каналы
  roles          — панель ролей (build_roles): все select disabled
  profile_hub    — карточка «профиль»: Мой профиль / Статистика
  shop_hub       — карточка «магазин»: Магазин / Кошелёк /
                   Инвентарь (R4.4/R4.6)
  ticket_hub     — отдельная карточка тикетов
  ratings_rep    — недельный заработанный REP (10/стр)
  ratings_voice  — голосовая активность за неделю (10/стр)
  ratings_msgs   — сообщения за неделю (10/стр)
  org            — согласованная OrgPanelView (ORG-роли)
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

import discord

from services import (
    channel_routing,
    panel_factories,
    ratings_board,
    social_panel_style,
    social_private_hub,
)
from services.social_panel_style import channel_url, message_url
from storage import ui_bindings_store

logger = logging.getLogger(__name__)

# Утверждённые иллюстрации постоянных карточек (I9.6 handoff).
# Файлы — точные копии owner-ассетов, без перегенерации.
PANEL_ART_DIR = (
    __import__("pathlib").Path(__file__).resolve().parent.parent
    / "assets" / "panels"
)

# slot -> имена файлов (порядок = порядок в карточке).
PANEL_ART: dict[str, tuple[str, ...]] = {
    "info": ("info.webp",),
    "roles": ("roles_top.webp", "roles_bottom.webp"),
    "profile_hub": ("profile.jpg",),
    "shop_hub": ("shop.png",),
    "ratings": tuple(ratings_board.ART_FILE_BY_KIND[k] for k in ratings_board.KINDS),
    "ratings_rep": (ratings_board.ART_FILE_BY_KIND["rep"],),
    "ratings_voice": (ratings_board.ART_FILE_BY_KIND["voice"],),
    "ratings_msgs": (ratings_board.ART_FILE_BY_KIND["msgs"],),
}


def _art_ref(filename: str) -> str | None:
    """attachment:// ref, только если файл реально есть на диске."""
    if (PANEL_ART_DIR / filename).exists():
        return f"attachment://{filename}"
    return None


def _art_paths(slot: str) -> list:
    return [
        PANEL_ART_DIR / name
        for name in PANEL_ART.get(slot, ())
        if (PANEL_ART_DIR / name).exists()
    ]


def _has_art(message, filename: str) -> bool:
    for att in getattr(message, "attachments", None) or []:
        if getattr(att, "filename", "") == filename:
            return True
    return False


# ---------------------------------------------------------------- helpers


def _authorize(slot: str):
    """Fail-closed авторизация взаимодействий слота (R5.5)."""
    async def authorize(interaction: discord.Interaction, route: str) -> bool:
        try:
            if interaction.user.bot:
                return False
            guild = interaction.guild
            if guild is None or guild.id != interaction.guild_id:
                return False
            member = guild.get_member(interaction.user.id)
            if member is None:
                try:
                    member = await guild.fetch_member(interaction.user.id)
                except Exception:  # noqa: BLE001
                    return False
            if member is None:
                return False
            from services import panel_binding_guard
            return await panel_binding_guard.is_current(interaction, slot)
        except Exception:  # noqa: BLE001
            return False
    return authorize


def _buttons_for(slot: str, surface: str, pairs, *, guild_id: int,
                 channel_id: int):
    factories = panel_factories.FACTORIES[surface]
    auth = _authorize(slot)
    return tuple(
        social_private_hub.private_button(
            label, route,
            guild_id=guild_id, channel_id=channel_id,
            surface=surface, factories=factories, authorize=auth,
        )
        for route, label in pairs
    )


# ---------------------------------------------------------------- builders


async def build_info_view(guild: discord.Guild, channel_id: int):
    """Инфо-панель: реальное описание + ссылки на каналы настроек.

    Возвращает (view, reason|None). reason — почему нельзя публиковать.
    """
    gid = guild.id
    rules_id = channel_routing.configured_id(gid, "rules")
    roles_id = channel_routing.configured_id(gid, "roles")
    if not rules_id:
        return None, "no_rules_channel"
    if not roles_id:
        return None, "no_roles_channel"

    from services.settings_service import settings_service
    try:
        custom = settings_service.peek(gid, "discord.info_panel_text")
        soft = settings_service.peek(gid, "discord.soft_info_copy")
    except Exception:  # noqa: BLE001
        custom = None
        soft = None

    # The approved copy is the default. Explicit owner overrides are kept,
    # but the old guild-description/VAC paragraph is not silently appended.
    candidates = (soft, custom, SOFT_INFO_COPY)
    description = next(
        (value.strip() for value in candidates
         if isinstance(value, str) and value.strip()),
        SOFT_INFO_COPY,
    )
    from utils.design.social_style import icon
    description += " " + icon("heart", guild=guild)

    faq_btn = social_private_hub.private_button(
        "FAQ", "faq",
        guild_id=gid, channel_id=channel_id,
        surface="info",
        factories=panel_factories.FACTORIES["info"],
        authorize=_authorize("info"),
    )
    rules_btn = discord.ui.Button(
        label="Правила", url=channel_url(gid, rules_id))

    # «Тикет» ведёт к карточке Ticket в #боты — только по
    # подтверждённой привязке ticket_hub, без выдуманных message ID.
    ticket_ids = None
    try:
        tb = await ui_bindings_store.get(gid, "ticket_hub")
        if tb and tb.active and tb.channel_id == channel_routing.configured_id(gid, "bots"):
            ticket_ids = (tb.channel_id, tb.message_id)
    except Exception:  # noqa: BLE001
        ticket_ids = None

    nonce = f"info:{gid}"
    return (
        social_panel_style.build_info(
            rules_btn, faq_btn,
            guild_id=gid, roles_id=roles_id,
            description=description,
            art=_art_ref("info.webp"), nonce=nonce,
            ticket_channel_id=(
                ticket_ids[0] if ticket_ids else None),
            ticket_message_id=(
                ticket_ids[1] if ticket_ids else None),
        ),
        None,
    )


async def role_menu_emojis(guild) -> dict[str, discord.PartialEmoji]:
    """Use only configured, existing guild emojis; no arbitrary name adoption."""
    from config import BADGE_EMOJIS
    from services.settings_service import settings_service
    mapping = dict(BADGE_EMOJIS)
    persisted = settings_service.peek(guild.id, "discord.asset_emoji_map")
    if isinstance(persisted, dict):
        mapping.update(persisted)
    wanted = {}
    for key, raw in mapping.items():
        if (key.startswith("badge_") or key in {
                "role_menu_events", "role_menu_news", "role_menu_free_fire",
                "role_menu_boy", "role_menu_girl"}) and str(raw).isdecimal() and int(raw) > 0:
            wanted[key] = int(raw)
    if not wanted:
        return {}
    fetch = getattr(guild, "fetch_emojis", None)
    if fetch is None:
        return {}
    live = {e.id: e for e in await fetch()}
    result = {}
    for name, eid in wanted.items():
        e = live.get(eid)
        if (e is not None and e.name == name and not e.animated
                and e.available and not e.roles):
            result[name] = discord.PartialEmoji(name=name, id=eid, animated=False)
    return result


def _role_options(guild_id: int, group: str, limit: int = 25, *, emojis=None):
    """SelectOption для self-assign ролей группы, у которых задан
    Discord role ID в discord.role_map. Без ID — fail-closed."""
    from services import role_catalog
    rmap = role_catalog.role_map(guild_id)
    opts = []
    for asset in role_catalog.by_group(group):
        if not asset.self_assign:
            continue
        rid = rmap.get(asset.id)
        if rid is None:
            continue
        prefix = "badge_" if asset.group in role_catalog.COLOR_GROUPS else "role_menu_"
        opts.append(discord.SelectOption(
            label=asset.name[:100], value=asset.id[:100],
            emoji=(emojis or {}).get(prefix + asset.id)))
        if len(opts) >= limit:
            break
    return opts


def _placeholder_select(placeholder: str, custom_id: str):
    return discord.ui.Select(
        placeholder=placeholder, custom_id=custom_id,
        options=[discord.SelectOption(
            label="не настроено", value="__none__")],
        min_values=0, max_values=1)


async def build_roles_view(guild: discord.Guild, channel_id: int):
    """Панель ролей I8.8: селекты из утверждённого каталога ролей.

    Опции — только роли с подтверждённым Discord ID
    (``discord.role_map`` / env DISCORD_ROLE_MAP). Интерактивность
    включается только когда есть хотя бы одна настроенная цветовая
    роль; иначе сохраняется owner freeze (disabled). Назначение —
    persistent dispatcher services/role_catalog с проверкой прав
    при каждом клике (бустер-гейт, иерархия, взаимоисключение).
    """
    gid = guild.id
    chat_id = channel_routing.configured_id(gid, "chat") or None

    from services import role_catalog
    configured = role_catalog.configured_keys(gid)
    emojis = await role_menu_emojis(guild)

    color_opts = _role_options(gid, role_catalog.GROUP_REGULAR, emojis=emojis)
    if color_opts:
        color_select = discord.ui.Select(
            placeholder="цвет", custom_id=f"rz3:roles:{gid}:color",
            options=color_opts, min_values=1, max_values=1)
    else:
        color_select = _placeholder_select(
            "цвет", f"rz3:roles:{gid}:color")

    notif_opts = _role_options(gid, role_catalog.GROUP_NOTIFICATION, emojis=emojis)
    if notif_opts:
        notif_select = discord.ui.Select(
            placeholder="уведомления",
            custom_id=f"rz3:roles:{gid}:notif",
            options=notif_opts, min_values=0,
            max_values=len(notif_opts))
    else:
        notif_select = _placeholder_select(
            "уведомления", f"rz3:roles:{gid}:notif")

    # пол — взаимоисключающая пара boy/girl (functional, self-assign)
    gender_opts = _role_options(gid, role_catalog.GROUP_FUNCTIONAL, emojis=emojis)
    gender_opts = [o for o in gender_opts
                   if o.value in role_catalog.GENDER_KEYS]
    gender_select = None
    if gender_opts:
        gender_select = discord.ui.Select(
            placeholder="пол",
            custom_id=f"rz3:roles:{gid}:gender",
            options=gender_opts, min_values=0, max_values=1)

    # --- бустеры: 5 эксклюзивных цветовых ролей, если бустер-роль есть ---
    booster_select = None
    from config import BOOSTER_ROLE_ID
    booster = guild.get_role(BOOSTER_ROLE_ID)
    boost_opts = _role_options(gid, role_catalog.GROUP_BOOSTER, emojis=emojis)
    if booster is not None and boost_opts:
        booster_select = discord.ui.Select(
            placeholder="цвет бустера",
            custom_id=f"rz3:roles:{gid}:boost",
            options=boost_opts, min_values=1, max_values=1)

    interactive = bool(color_opts)
    return social_panel_style.build_roles(
        color_select, notif_select,
        booster_select=booster_select,
        gender_select=gender_select,
        interactive=interactive,
        guild_id=gid, chat_id=chat_id,
        top=_art_ref("roles_top.webp"),
        bottom=_art_ref("roles_bottom.webp"),
        nonce=f"roles:{gid}",
    )


def _hub_view(slot: str, surface: str, kind: str, pairs,
              guild_id: int, channel_id: int):
    buttons = _buttons_for(slot, surface, pairs,
                           guild_id=guild_id, channel_id=channel_id)
    status_button = None
    if surface == "social":
        status_button = buttons[-1]
        buttons = buttons[:-1]
    if kind == "social":
        return social_panel_style.build_social_guide(
            buttons, nonce=f"{slot}:{guild_id}",
            status_button=status_button)
    if kind == "profile":
        return social_panel_style.build_hub(
            "profile", buttons, thumb=_art_ref("profile.jpg"), nonce=f"{slot}:{guild_id}")
    if kind == "shop":
        return social_panel_style.build_hub(
            "shop", buttons, thumb=_art_ref("shop.png"), nonce=f"{slot}:{guild_id}")
    if kind == "tickets":
        return social_panel_style.build_hub(
            "tickets", buttons, nonce=f"{slot}:{guild_id}")
    raise ValueError(f"unknown hub kind: {kind}")


SOFT_INFO_COPY = ("добро пожаловать на наш сервер!\n"
                  "место, где можно найти своих людей, общаться и проводить время вместе.")


def ticket_panel_embed():
    return discord.Embed(description="◜ нужна помощь?\nСоздай тикет, если хочешь обратиться к администрации.",
                         color=0x454545)


async def _build_ticket_panel(guild: discord.Guild, channel_id: int):
    """TicketView(panel=True) из активированного TicketService.

    (view, reason|None) — без сервиса «tickets_not_configured»,
    publish_panel вернет его как статус.
    """
    from cogs.social_tickets import ticket_panel_view

    return ticket_panel_view(guild, channel_id)


# slot -> (channel route, builder)
PANEL_BUILDERS: dict[str, dict[str, Any]] = {}


async def _build_ratings_hub(guild: discord.Guild, channel_id: int):
    return await ratings_board.render_hub_card(guild)


def _register():
    PANEL_BUILDERS.update({
        "info": {"route": "info", "build": build_info_view},
        "roles": {"route": "roles", "build": build_roles_view},
        "profile_hub": {
            "route": "bots",
            "build": lambda g, c: _hub_view(
                "profile_hub", "bots",
                "profile",
                (("profile", "Мой профиль"), ("stats", "Статистика")),
                g.id, c),
        },
        "shop_hub": {
            "route": "bots",
            "build": lambda g, c: _hub_view(
                "shop_hub", "bots",
                "shop",
                (("shop", "Магазин"), ("wallet", "Кошелёк")),
                g.id, c),
        },
        "ticket_hub": {
            # The entry card lives below Profile and Shop in #боты.
            # The private response opens the configured ticket workflow.
            "route": "bots",
            "build": lambda g, c: _hub_view(
                "ticket_hub", "tickets",
                "tickets",
                (("open", "Создать тикет"),),
                g.id, c),
        },
        # Функциональная карточка тикетов (cogs/social_tickets):
        # публикуется только при полностью настроенном TicketService —
        # иначе build вернет reason, publish fail-closed.
        "ratings": {
            "route": "ratings",
            "build": _build_ratings_hub,
        },
        "ticket_panel": {
            "route": "tickets",
            "build": _build_ticket_panel,
        },
    })
    for kind in ratings_board.KINDS:
        PANEL_BUILDERS[f"ratings_{kind}"] = {
            "route": "ratings",
            "build": lambda g, c, _k=kind: ratings_board.render_card(
                _k, g, 0),
        }


_register()

ORG_SLOT = "org"
PANEL_BUILDERS[ORG_SLOT] = {"route": "org", "build": None}

ALL_SLOTS = tuple(PANEL_BUILDERS)


async def build_slot_view(
    slot: str, guild: discord.Guild, channel_id: int
):
    """(view, reason|None) — единый контракт строителей слотов."""
    spec = PANEL_BUILDERS.get(slot)
    if spec is None or spec["build"] is None:
        return None, "unknown_slot"
    result = spec["build"](guild, channel_id)
    if hasattr(result, "__await__"):
        result = await result
    if isinstance(result, tuple):
        return result[0], result[1] if len(result) > 1 else None
    return result, None


# ---------------------------------------------------------------- publish


async def publish_panel(
    bot, guild: discord.Guild, slot: str, *,
    existing_only: bool = False, recreate: bool = False,
) -> str:
    """Опубликовать/актуализировать каноническую карточку slot.

    Тот же CAS-протокол, что social_panels.publish_panel.
    """
    spec = PANEL_BUILDERS.get(slot)
    if spec is None:
        return "unknown_slot"
    gid = guild.id
    channel_id = channel_routing.configured_id(gid, spec["route"])
    if not channel_id:
        return "no_channel"
    channel = await channel_routing.resolve_explicit(guild, channel_id,
                                                     send=True)
    if channel is None:
        return "bad_channel"

    existing = await ui_bindings_store.get(gid, slot)
    expected = existing.generation if existing else 0

    if slot == ORG_SLOT:
        if existing_only:
            return "unsupported_existing_only"
        return await _publish_org(bot, guild, channel, existing,
                                  expected)

    # Build and validate the replacement before deleting the currently
    # published card. A temporary configuration/asset failure must never
    # erase a working panel.
    view, reason = await build_slot_view(slot, guild, channel_id)
    if view is None:
        return reason or "not_publishable"

    # Explicit rebuild mode is used only by /d8panel bots. Delete the
    # verified bot-owned message first, including a previous channel
    # binding after a route migration. Never delete an unverified message.
    if existing and existing.active and recreate:
        old_channel = await channel_routing.resolve_explicit(
            guild, existing.channel_id, send=False)
        if old_channel is None:
            return "old_channel_unavailable"
        try:
            old_message = await old_channel.fetch_message(existing.message_id)
        except discord.NotFound:
            old_message = None
        except Exception:  # noqa: BLE001
            logger.warning(
                "panel %s old message could not be verified", slot,
                exc_info=True)
            return "old_message_unverified"
        if old_message is not None:
            if getattr(getattr(old_message, "author", None), "id", None) != bot.user.id:
                return "foreign_message"
            try:
                await old_message.delete()
            except discord.NotFound:
                pass
            except Exception:  # noqa: BLE001
                logger.warning("panel %s old message delete failed", slot,
                               exc_info=True)
                return "delete_failed"

    # Утверждённые иллюстрации: attachment:// в view + File при
    # send; при edit — только отсутствующие вложения.
    art_paths = _art_paths(slot)

    if (existing and existing.active and existing.channel_id == channel_id
            and not recreate):
        try:
            msg = await channel.fetch_message(existing.message_id)
            if msg.author.id == bot.user.id:
                edit_kwargs: dict[str, Any] = {}
                if slot == "ticket_panel":
                    edit_kwargs["embed"] = ticket_panel_embed()
                missing = [
                    p for p in art_paths if not _has_art(msg, p.name)]
                if missing:
                    edit_kwargs["attachments"] = list(msg.attachments) + [
                        discord.File(str(p), filename=p.name)
                        for p in missing
                    ]
                await msg.edit(
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                    **edit_kwargs,
                )
                return "updated"
            return "foreign_message"
        except discord.NotFound:
            logger.info("panel %s message %s deleted; republishing",
                        slot, existing.message_id)

    if existing_only:
        return "missing_existing_message"
    send_kwargs: dict[str, Any] = {}
    if slot == "ticket_panel":
        send_kwargs["embed"] = ticket_panel_embed()
    if art_paths:
        files = [
            discord.File(str(p), filename=p.name) for p in art_paths]
        send_kwargs["files" if len(files) > 1 else "file"] = (
            files if len(files) > 1 else files[0])
    msg = await channel.send(
        view=view, allowed_mentions=discord.AllowedMentions.none(),
        **send_kwargs)
    try:
        await ui_bindings_store.bind(
            gid, slot, channel_id, msg.id, expected_generation=expected)
    except ui_bindings_store.BindingConflict:
        try:
            await msg.delete()
        except Exception:  # noqa: BLE001
            pass
        return "conflict"
    except Exception:
        try:
            await msg.delete()
        except Exception:  # noqa: BLE001
            pass
        raise
    return "published"


async def publish_bots_bundle(bot, guild: discord.Guild) -> str:
    """Recreate the three permanent #боты cards in the approved order.

    Each slot keeps its own CAS binding and persistent callbacks. A failed
    slot stops the sequence; a retry is safe because the preceding slots
    are already bound to their replacement messages.
    """
    channel_id = channel_routing.configured_id(guild.id, "bots")
    if not channel_id:
        return "no_channel"

    results = []
    for slot in ("profile_hub", "shop_hub", "ticket_hub"):
        spec = PANEL_BUILDERS.get(slot)
        if spec is None or spec.get("route") != "bots":
            return f"invalid_route:{slot}"
        status = await publish_panel(
            bot, guild, slot, recreate=True)
        results.append(f"{slot}:{status}")
        if status != "published":
            return "partial: " + " | ".join(results)

    # If Info is already published, refresh its real Ticket deep link now
    # that ticket_hub has been rebound in #боты. Never create a missing Info
    # message as a side effect of rebuilding the bots bundle.
    try:
        info_binding = await ui_bindings_store.get(guild.id, "info")
        if info_binding and info_binding.active:
            info_status = await publish_panel(
                bot, guild, "info", existing_only=True)
            if info_status != "updated":
                logger.warning(
                    "bots bundle completed but Info ticket link refresh=%s",
                    info_status)
    except Exception:  # noqa: BLE001
        logger.warning("bots bundle completed; Info refresh unavailable",
                       exc_info=True)

    return "recreated: " + " → ".join(
        ("Профиль", "Магазин", "Тикет"))




async def _cleanup_legacy_rating_panels(
    bot, guild: discord.Guild
) -> str | None:
    """Remove old per-type rating messages only after the unified hub exists.

    Every old message must be fetched and verified as bot-authored first.
    Unknown, foreign or unreachable messages remain untouched and bound.
    """
    bot_id = getattr(getattr(bot, "user", None), "id", None)
    if not bot_id:
        return "legacy_cleanup_skipped:no_bot_identity"

    for slot in ("ratings_rep", "ratings_voice", "ratings_msgs"):
        binding = await ui_bindings_store.get(guild.id, slot)
        if not (binding and binding.active):
            continue
        channel = await channel_routing.resolve_explicit(
            guild, binding.channel_id, send=False)
        if channel is None:
            return f"legacy_cleanup_blocked:{slot}:channel_unavailable"
        try:
            message = await channel.fetch_message(binding.message_id)
        except discord.NotFound:
            message = None
        except Exception:  # noqa: BLE001
            logger.warning(
                "legacy rating message could not be verified slot=%s",
                slot, exc_info=True)
            return f"legacy_cleanup_blocked:{slot}:message_unverified"

        if message is not None:
            if getattr(getattr(message, "author", None), "id", None) != bot_id:
                return f"legacy_cleanup_blocked:{slot}:foreign_message"
            try:
                await message.delete()
            except discord.NotFound:
                pass
            except Exception:  # noqa: BLE001
                logger.warning(
                    "legacy rating message delete failed slot=%s",
                    slot, exc_info=True)
                return f"legacy_cleanup_blocked:{slot}:delete_failed"

        try:
            await ui_bindings_store.deactivate(
                guild.id, slot,
                expected_generation=binding.generation)
        except ui_bindings_store.BindingConflict:
            return f"legacy_cleanup_blocked:{slot}:binding_changed"
        except Exception:  # noqa: BLE001
            logger.warning(
                "legacy rating binding deactivate failed slot=%s",
                slot, exc_info=True)
            return f"legacy_cleanup_blocked:{slot}:deactivate_failed"

    return None


async def publish_ratings_hub(bot, guild: discord.Guild) -> str:
    """Publish unified D6 ratings first, then safely retire old three-card set."""
    status = await publish_panel(bot, guild, "ratings")
    if status not in ("published", "updated"):
        return status
    cleanup = await _cleanup_legacy_rating_panels(bot, guild)
    if cleanup:
        return f"{status}; {cleanup}"
    return status


async def _publish_org(bot, guild, channel, existing, expected) -> str:
    """ORG-панель: согласованная OrgPanelView поверх ui_bindings.

    Существующая механика (org_slot.json, проверка ролей при каждом
    взаимодействии, _PANEL_LOCK) не перерабатывается — меняется только
    канал привязки сообщения на канонический slot 'org'.
    """
    from utils.banner import banner_file
    from views.org_role_view import (
        OrgPanelView, load_state, save_state,
    )

    state = load_state()
    view = OrgPanelView(guild=guild, state=state)

    if (existing and existing.active
            and existing.channel_id == channel.id):
        try:
            msg = await channel.fetch_message(existing.message_id)
            if msg.author.id == bot.user.id:
                await msg.edit(
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                bot.add_view(view)
                return "updated"
        except Exception:  # noqa: BLE001
            logger.info("org panel message %s unavailable; republishing",
                        existing.message_id)

    msg = await channel.send(
        view=view, file=banner_file(),
        allowed_mentions=discord.AllowedMentions.none())
    try:
        await ui_bindings_store.bind(
            guild.id, ORG_SLOT, channel.id, msg.id,
            expected_generation=expected)
    except ui_bindings_store.BindingConflict:
        try:
            await msg.delete()
        except Exception:  # noqa: BLE001
            pass
        return "conflict"
    except Exception:
        try:
            await msg.delete()
        except Exception:  # noqa: BLE001
            pass
        raise

    # org_slot state синхронизируется с канонической привязкой —
    # _refresh_public_panel и startup-restore продолжают работать.
    state.guild_id = guild.id
    state.channel_id = channel.id
    state.message_id = msg.id
    save_state(state)
    bot.add_view(view)
    return "published"


async def org_panel_view_for_binding(guild: discord.Guild,
                                     channel_id: int):
    """Persistent view для cog_load: OrgPanelView по активной привязке."""
    from views.org_role_view import OrgPanelView, load_state

    state = load_state()
    return OrgPanelView(guild=guild, state=state)
