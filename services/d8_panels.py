"""D8 постоянные панели: спецификации, view-строители, publisher.

Тот же протокол, что у cogs/social_panels.py: одна каноническая
карточка на guild+slot в ui_panel_bindings, CAS-bind после
проверенного bot-authored сообщения, persistent dispatcher без
авто-отправки. Каналы — только из настроек (channel_routing),
0/не настроено → publish fail-closed.

Слоты:
  info           — Info Card (build_info_view): описание, VAC без
                   лестницы, ровно три кнопки — Правила и Статус
                   (ephemeral), Роли (ссылка на канал)
  roles          — панель ролей (build_roles_view): селекты каталога
                   ролей (color/boost/notif/gender)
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
from services.social_panel_style import channel_url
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
    "ratings_voice": ("ratings_voice.jpg",),
    "ratings_msgs": ("ratings_msgs.png",),
    "files": ("gojo_organizer_mock.jpg",),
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


# Info Card — только иллюстрация + три кнопки, без текста.
# Опциональный текст может прийти из настройки discord.info_panel_text.


async def build_info_view(guild: discord.Guild, channel_id: int):
    """Info Card: описание + ровно три кнопки — Правила и Статус
    (ephemeral), Роли (ссылка на настроенный канал ролей).

    Возвращает (view, reason|None). reason — почему нельзя публиковать.
    """
    gid = guild.id
    rules_id = channel_routing.configured_id(gid, "rules")
    roles_id = channel_routing.configured_id(gid, "roles")
    status_id = channel_routing.configured_id(gid, "status")
    if not rules_id:
        return None, "no_rules_channel"
    if not roles_id:
        return None, "no_roles_channel"
    if not status_id:
        return None, "no_status_channel"

    from services.settings_service import settings_service
    try:
        custom = settings_service.peek(gid, "discord.info_panel_text")
    except Exception:  # noqa: BLE001
        custom = None
    description = (custom or "").strip()
    rules_btn = social_private_hub.private_button(
        "Правила", "rules",
        guild_id=gid, channel_id=channel_id,
        surface="info",
        factories=panel_factories.FACTORIES["info"],
        authorize=_authorize("info"),
    )
    status_btn = discord.ui.Button(
        label="Статус", url=channel_url(gid, status_id))
    roles_btn = discord.ui.Button(
        label="Роли", url=channel_url(gid, roles_id))

    view = social_panel_style.build_info(
        rules_btn, roles_btn, status_btn,
        description=description,
        art=_art_ref("info.webp"),
    )
    # Каноническая карточка: без design-meta футера/аватара команды.
    view._rz3_no_footer = True
    return view, None


def _role_options(guild: discord.Guild, guild_id: int, group: str,
                  limit: int = 25):
    """SelectOption для self-assign ролей группы, у которых задан
    Discord role ID в discord.role_map. Без ID — fail-closed.
    Эмодзи опции — кастомный badge_*/role_menu_* гильдии."""
    from services import role_catalog
    rmap = role_catalog.role_map(guild_id)
    opts = []
    for asset in role_catalog.by_group(group):
        if not asset.self_assign:
            continue
        rid = rmap.get(asset.id)
        if rid is None:
            continue
        emoji_name = (
            f"badge_{asset.id}"
            if group in (role_catalog.GROUP_REGULAR,
                         role_catalog.GROUP_BOOSTER)
            else f"role_menu_{asset.id}")
        emoji = None
        guild_emojis = getattr(guild, "emojis", None)
        if guild_emojis is not None:
            emoji = discord.utils.get(guild_emojis, name=emoji_name)
        opts.append(discord.SelectOption(
            label=asset.name[:100], value=asset.id[:100],
            emoji=emoji))
        if len(opts) >= limit:
            break
    return opts


def _placeholder_select(placeholder: str, custom_id: str):
    return discord.ui.Select(
        placeholder=placeholder, custom_id=custom_id,
        options=[discord.SelectOption(
            label="не настроено", value="__none__")],
        min_values=0, max_values=1)


def _with_clear_option(opts: list) -> list:
    """Первой опцией — «Очистить» (снять выбранную роль раздела).

    Лимит Discord — 25 опций; если каталог уже полон, опцию не добавляем.
    """
    if len(opts) >= 25:
        return opts
    return [discord.SelectOption(
        label="Очистить", value="__clear__",
        description="Снять выбранную роль этого раздела",
    )] + list(opts)


def _clear_button(guild_id: int, kind: str, interactive: bool):
    """Persistent кнопка «Очистить» категории ролей."""
    label = {
        "color": "Очистить: цвет",
        "notif": "Очистить: уведомл.",
        "gender": "Очистить: пол",
        "boost": "Очистить: буст",
    }.get(kind, "Очистить")
    return discord.ui.Button(
        label=label, style=discord.ButtonStyle.secondary,
        custom_id=f"rz3:roles:{guild_id}:{kind}:clear",
        disabled=not interactive)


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

    raw_color = _role_options(guild, gid, role_catalog.GROUP_REGULAR)
    color_opts = _with_clear_option(raw_color) if raw_color else []
    if color_opts:
        color_select = discord.ui.Select(
            placeholder="цвет", custom_id=f"rz3:roles:{gid}:color",
            options=color_opts, min_values=0, max_values=1)
    else:
        color_select = _placeholder_select(
            "цвет", f"rz3:roles:{gid}:color")

    raw_notif = _role_options(guild, gid, role_catalog.GROUP_NOTIFICATION)
    notif_opts = _with_clear_option(raw_notif) if raw_notif else []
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
    gender_opts = _role_options(guild, gid, role_catalog.GROUP_FUNCTIONAL)
    gender_opts = [o for o in gender_opts
                   if o.value in role_catalog.GENDER_KEYS]
    gender_select = None
    if gender_opts:
        gender_select = discord.ui.Select(
            placeholder="пол",
            custom_id=f"rz3:roles:{gid}:gender",
            options=_with_clear_option(gender_opts),
            min_values=0, max_values=1)

    # --- бустеры: 5 эксклюзивных цветовых ролей, если бустер-роль есть ---
    booster_select = None
    from config import BOOSTER_ROLE_ID
    booster = guild.get_role(BOOSTER_ROLE_ID)
    boost_opts = _role_options(guild, gid, role_catalog.GROUP_BOOSTER)
    if booster is not None and boost_opts:
        booster_select = discord.ui.Select(
            placeholder="цвет бустера",
            custom_id=f"rz3:roles:{gid}:boost",
            options=_with_clear_option(boost_opts),
            min_values=0, max_values=1)

    interactive = bool(raw_color)
    clears = {
        "color": _clear_button(gid, "color", interactive),
        "notif": _clear_button(gid, "notif", interactive),
    }
    if gender_select is not None:
        clears["gender"] = _clear_button(gid, "gender", interactive)
    if booster_select is not None:
        clears["boost"] = _clear_button(gid, "boost", interactive)
    return social_panel_style.build_roles(
        color_select, notif_select,
        booster_select=booster_select,
        gender_select=gender_select,
        interactive=interactive,
        clears=clears,
        guild_id=gid, chat_id=chat_id,
        top=_art_ref("roles_top.webp"),
        bottom=_art_ref("roles_bottom.webp"),
    )


# Файлы для участников — группы и точные ссылки из ТЗ.
# icon — имя кастомного эмодзи гильдии (исходники
# assets/panels/file_icons/, админ загружает как emoji).
# Без эмодзи в гильдии — строка рендерится просто ссылкой.
_FILES_GROUPS: tuple[tuple[str, tuple[tuple[str, str, str], ...]], ...] = (
    ("ФАЙЛЫ", (
        ("FF V7A", "https://drive.google.com/file/d/"
                   "1lakW1hLvWuw1sWy6U3Jx_RczQEZvoN-C/view?usp=sharing",
         "file_ff"),
        ("BS Cleaner", "https://drive.google.com/file/d/"
                       "1T981us_A2As_cHlLi64G77Eqa36UMSrg/view?usp=sharing",
         "file_bsc"),
    )),
    ("ЭМУЛЯТОРЫ", (
        ("MSI 5.22.75.6322", "https://drive.google.com/file/d/"
                            "1sgOUoBAmQGkLoq-FS_3t_ve_4bYeVEp6/view?usp=sharing",
         "file_msi"),
        ("MSI 5.21.151.6303", "https://drive.google.com/file/d/"
                              "1etrmnqbwp7G6Hm21Y8G3jdbGGkSDh1nj/view?usp=sharing",
         "file_msi"),
        ("MSI 5.12.120.6303", "https://drive.google.com/file/d/"
                              "1C1Dqxn7Ep3FT2MONrbwf-wuIX5YQv0ru/view?usp=sharing",
         "file_msi"),
        ("MSI 5.9.300.6315", "https://drive.google.com/file/d/"
                             "1dYqIhxNjQV6hSh1usfKJMAccn8WXXvsV/view?usp=sharing",
         "file_msi"),
    )),
    ("ДЛЯ ПК", (
        ("Windows 10/11 activation", "https://drive.google.com/file/d/"
                                     "1rgbtMh49NwrvIZ-k9vFV4t3Bnj-8BGkj/view?usp=sharing",
         "file_win"),
    )),
)

# Роль, которую тегает Files Card (уведомление при публикации).
_FILES_PING_ROLE_ID = 1268968155322257549

# Плоский список (name, url) — для тестов и обратной совместимости.
_FILES_ENTRIES: tuple[tuple[str, str | None], ...] = tuple(
    (name, url)
    for _group, items in _FILES_GROUPS
    for name, url, _icon in items
)


async def build_files_view(guild: discord.Guild, channel_id: int):
    """Панель файлов D8: Gojo-баннер + три группы ссылок.

    Иконки приложений — кастомные эмодзи гильдии file_ff/file_bsc/
    file_msi/file_win (~20px инлайн перед названием). Без эмодзи —
    строка остаётся обычной ссылкой.
    """
    guild_emojis = getattr(guild, "emojis", None)
    header = (
        "## 🪽 ) ノライズ // библиотека\n"
        "-# хз какбута нужное чот"
    )
    blocks = []
    for gtitle, items in _FILES_GROUPS:
        rows = []
        for name, url, icon_name in items:
            prefix = ""
            if guild_emojis is not None:
                emoji = discord.utils.get(guild_emojis, name=icon_name)
                if emoji is not None:
                    prefix = f"{emoji} "
            rows.append(
                f"{prefix}[{name}]({url})" if url
                else f"{prefix}**{name}** — _ссылка скоро_")
        blocks.append(f"**// {gtitle}**\n" + "\n\n".join(rows))
    container = discord.ui.Container()
    art = _art_ref("gojo_organizer_mock.jpg")
    if art:
        container.add_item(social_panel_style._gallery(art))
    # Уведомление роли — отдельной строкой в самом низу карточки.
    # Пинг срабатывает только при публикации (allowed_mentions в
    # publish_panel для slot 'files'); правка сообщения не уведомляет.
    content = (header + "\n\n" + "\n\n".join(blocks)
               + f"\n\n<@&{_FILES_PING_ROLE_ID}>")
    container.add_item(discord.ui.TextDisplay(content=content))
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(container)
    return view, None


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
            "profile", buttons, nonce=f"{slot}:{guild_id}")
    if kind == "shop":
        return social_panel_style.build_hub(
            "shop", buttons, nonce=f"{slot}:{guild_id}")
    if kind == "tickets":
        return social_panel_style.build_hub(
            "tickets", buttons, nonce=f"{slot}:{guild_id}")
    raise ValueError(f"unknown hub kind: {kind}")


async def _build_ticket_panel(guild: discord.Guild, channel_id: int):
    """TicketView(panel=True) из активированного TicketService.

    (view, reason|None) — без сервиса «tickets_not_configured»,
    publish_panel вернет его как статус.
    """
    from cogs.social_tickets import ticket_panel_view

    return ticket_panel_view(guild, channel_id)


# slot -> (channel route, builder)
PANEL_BUILDERS: dict[str, dict[str, Any]] = {}


def _register():
    # Минимальная версия: только утверждённые карточки —
    # info, roles, org и два рейтинга активности (voice/msgs).
    PANEL_BUILDERS.update({
        "info": {"route": "info", "build": build_info_view},
        "roles": {"route": "roles", "build": build_roles_view},
        "files": {"route": "files", "build": build_files_view},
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
    bot, guild: discord.Guild, slot: str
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
        return await _publish_org(bot, guild, channel, existing,
                                  expected)

    view, reason = await build_slot_view(slot, guild, channel_id)
    if view is None:
        return reason or "not_publishable"

    # Утверждённые иллюстрации: attachment:// в view + File при
    # send; при edit — только отсутствующие вложения.
    art_paths = _art_paths(slot)

    if existing and existing.active and existing.channel_id == channel_id:
        try:
            msg = await channel.fetch_message(existing.message_id)
            if msg.author.id == bot.user.id:
                edit_kwargs: dict[str, Any] = {}
                missing = [
                    p for p in art_paths if not _has_art(msg, p.name)]
                if missing:
                    edit_kwargs["attachments"] = [
                        discord.File(str(p), filename=p.name)
                        for p in missing
                    ]
                await msg.edit(
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                    **edit_kwargs,
                )
                return "updated"
        except Exception:  # noqa: BLE001
            logger.info("panel %s message %s unavailable; republishing",
                        slot, existing.message_id)

    send_kwargs: dict[str, Any] = {}
    if art_paths:
        files = [
            discord.File(str(p), filename=p.name) for p in art_paths]
        send_kwargs["files" if len(files) > 1 else "file"] = (
            files if len(files) > 1 else files[0])
    # Files Card: пинг роли внизу карточки — только эта роль,
    # без пользователей/@everyone. При edit уведомлений нет.
    send_mentions = discord.AllowedMentions.none()
    if slot == "files":
        send_mentions = discord.AllowedMentions(
            roles=[discord.Object(id=_FILES_PING_ROLE_ID)])
    msg = await channel.send(
        view=view, allowed_mentions=send_mentions,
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
