"""Social Experience 5.0 — постоянные панели #мой-мир / #магазин / #роли.

SESSION 21 §12: три новых read-only hub-panel'а поверх ЕДИНОГО
протокола ``services/panel_publish.py`` (PanelPublisher + ui_bindings,
kind per panel). Отдельного пути публикации нет.

Панели — публичная навигация: все мутации (покупки, выдача ролей,
настройки) остаются ephemeral/command-gated внутри существующих
view. Callback authority — у существующих view-классов.

Kinds:
- ``world_panel``  — #мой-мир: секции Профиль/Экономика/Социальное/
  Развлечения → ephemeral карточки существующих hub'ов.
- ``shop_panel``   — #магазин: Каталог/Кейсы/Инвентарь/Коллекция →
  ephemeral SHOP 2.0 view.
- ``role_panel``   — #роли: навигация к ролям магазина и орг-ролям
  (read-only; выдача — через существующие flow).

Включение — только через feature-флаги (default OFF, fail-closed):
``feature.world_panel_enabled``, ``feature.shop_panel_enabled``,
``feature.role_panel_enabled``. Каналы — ``discord.*_channel_id``
(settings_service → discord_cfg), fallback на config/env.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import discord

from utils.design.custom_ids import (
    build_custom_id, register_prefix,
)
from utils.design.emojis import emoji_component

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# custom_id namespaces (Experience 5.0)
# ---------------------------------------------------------------------------

register_prefix("wld")      # world panel (#мой-мир)
register_prefix("shpnav")   # shop panel (#магазин)
register_prefix("rpanel")   # role panel (#роли)

WORLD_SELECT_ID = build_custom_id("wld", "section")
SHOP_SELECT_ID = build_custom_id("shpnav", "nav")
ROLE_SELECT_ID = build_custom_id("rpanel", "nav")


# ---------------------------------------------------------------------------
# Panel specs
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PanelSpec:
    key: str                 # внутренний ключ панели
    kind: str                # ui_bindings kind
    flag: str                # feature.*_enabled
    channel_setting: str     # discord.*_channel_id
    default_channel: int     # config fallback
    title: str
    select_id: str
    options: tuple[tuple[str, str, str], ...]  # (value, label, emoji_key)


def _cfg_channel_default() -> dict[str, int]:
    from config import ROLES_CHANNEL_ID
    return {"role": int(ROLES_CHANNEL_ID or 0)}


_PANELS: dict[str, PanelSpec] = {}


def _build_specs() -> dict[str, PanelSpec]:
    defaults = _cfg_channel_default()
    specs = {
        "world": PanelSpec(
            key="world",
            kind="world_panel",
            flag="feature.world_panel_enabled",
            channel_setting="discord.world_channel_id",
            default_channel=0,
            title="МОЙ МИР",
            select_id=WORLD_SELECT_ID,
            options=(
                ("profile", "Профиль", "profile"),
                ("economy", "Экономика", "wallet"),
                ("social", "Социальное", "friends"),
                ("entertainment", "Развлечения", "sparkle"),
            ),
        ),
        "shop": PanelSpec(
            key="shop",
            kind="shop_panel",
            flag="feature.shop_panel_enabled",
            channel_setting="discord.shop_channel_id",
            default_channel=0,
            title="МАГАЗИН",
            select_id=SHOP_SELECT_ID,
            options=(
                ("catalog", "Каталог", "shop"),
                ("cases", "Кейсы", "case"),
                ("inventory", "Инвентарь", "item"),
                ("collection", "Коллекция", "star"),
            ),
        ),
        "role": PanelSpec(
            key="role",
            kind="role_panel",
            flag="feature.role_panel_enabled",
            channel_setting="discord.roles_channel_id",
            default_channel=defaults["role"],
            title="РОЛИ",
            select_id=ROLE_SELECT_ID,
            options=(
                ("shop_roles", "Роли магазина", "shop"),
                ("org_roles", "Организационные роли", "shield"),
                ("access", "Доступ к серверу", "lock"),
            ),
        ),
    }
    return specs


_PANELS = _build_specs()


def panel_spec(key: str) -> PanelSpec | None:
    return _PANELS.get(key)


def all_specs() -> list[PanelSpec]:
    return list(_PANELS.values())


async def panel_enabled(guild_id: int | None, spec: PanelSpec) -> bool:
    from services.response_renderer import panel_enabled as _pe
    return await _pe(guild_id, spec.flag)


async def resolve_channel(guild: discord.Guild,
                          spec: PanelSpec) -> discord.TextChannel | None:
    """Канал панели: discord.*_channel_id (settings → discord_cfg)
    → config fallback → поиск по имени."""
    from services import discord_cfg

    cid = discord_cfg.channel_id(
        guild.id, spec.channel_setting, spec.default_channel)
    if cid:
        ch = guild.get_channel(int(cid))
        if ch is None:
            try:
                ch = await guild.fetch_channel(int(cid))
            except Exception:  # noqa: BLE001
                ch = None
        if isinstance(ch, discord.TextChannel):
            return ch
    names = {
        "world": ("мой-мир", "мой мир", "my-world", "profile"),
        "shop": ("магазин", "shop", "store"),
        "role": ("роли", "roles", "role-selection"),
    }.get(spec.key, ())
    for ch in guild.text_channels:
        if ch.name.lower() in names:
            return ch
    return None


# ---------------------------------------------------------------------------
# Hub card builders (persistent message content)
# ---------------------------------------------------------------------------

def _options(spec: PanelSpec) -> list[discord.SelectOption]:
    return [
        discord.SelectOption(
            label=label,
            value=value,
            emoji=emoji_component(emoji_key),
        )
        for value, label, emoji_key in spec.options
    ]


def build_hub_view(spec: PanelSpec, nonce: str = "") -> discord.ui.LayoutView:
    """Публичная карточка-хаб панели (read-only навигация)."""
    from utils.design.formatters import muted
    from utils.design.layouts import DesignView
    from utils.design.containers import separator

    view = DesignView(title=spec.title, timeout=None)
    view.text(
        "Постоянная панель навигации — нажмите раздел ниже.\n"
        "Все действия (покупки, роли, настройки) выполняются "
        "временными ephemeral-окнами и не меняют это сообщение."
    )
    view.container.add_item(separator())
    view.text("\n".join(
        f"• {label}" for _v, label, _e in spec.options))
    if nonce:
        view.text(muted(f"{spec.kind} · {nonce}"))
    sel = _PanelSelect(spec)
    view.row(sel)
    return view


class _PanelSelect(discord.ui.Select):
    """Persistent select: custom_id кодирует panel key."""

    def __init__(self, spec: PanelSpec) -> None:
        self.spec = spec
        super().__init__(
            custom_id=spec.select_id,
            placeholder="Выберите раздел…",
            min_values=1,
            max_values=1,
            options=_options(spec),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await dispatch_section(interaction, self.spec.key, self.values[0])


# ---------------------------------------------------------------------------
# Ephemeral dispatch — все ответы приватные, мутации не здесь
# ---------------------------------------------------------------------------

async def _deny(interaction: discord.Interaction, spec: PanelSpec) -> bool:
    if interaction.guild_id is None or not await panel_enabled(
        interaction.guild_id, spec
    ):
        await interaction.response.send_message(
            "Панель временно недоступна.", ephemeral=True)
        return True
    return False


async def dispatch_section(interaction: discord.Interaction,
                           panel_key: str, value: str) -> None:
    spec = panel_spec(panel_key)
    if spec is None:
        return
    if await _deny(interaction, spec):
        return
    try:
        if panel_key == "world":
            await _world_section(interaction, value)
        elif panel_key == "shop":
            await _shop_section(interaction, value)
        elif panel_key == "role":
            await _role_section(interaction, value)
    except Exception:
        logger.exception("social panel dispatch failed: %s/%s",
                         panel_key, value)
        try:
            await interaction.response.send_message(
                "Не удалось открыть раздел. Попробуйте позже.",
                ephemeral=True)
        except Exception:  # noqa: BLE001
            pass


async def _world_section(interaction: discord.Interaction,
                         value: str) -> None:
    """#мой-мир → ephemeral карточки существующих hub'ов."""
    gid = interaction.guild_id
    uid = interaction.user.id
    guild = interaction.guild

    if value == "profile":
        from views.profile_hub_view import build_profile_hub
        member = guild.get_member(uid) or interaction.user
        view = await build_profile_hub(
            guild, member, invoker_id=uid, section="main")
        await interaction.response.send_message(
            view=view, ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
    elif value == "economy":
        from views.economy_view import hub_view
        await interaction.response.send_message(
            view=await hub_view(gid, uid), ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
    elif value == "social":
        # Социальный раздел = статистика/история профиля.
        from views.profile_hub_view import build_profile_hub
        member = guild.get_member(uid) or interaction.user
        view = await build_profile_hub(
            guild, member, invoker_id=uid, section="stats")
        await interaction.response.send_message(
            view=view, ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
    elif value == "entertainment":
        from views.games_view import GamesMainView, main_embed
        from storage.user_balance_store import user_balance_store
        from utils.design.adapter import compose
        balance = await user_balance_store.get_balance(gid, uid)
        embed = main_embed(interaction.user, balance)
        view = GamesMainView(uid, gid)
        await interaction.response.send_message(
            view=compose(embed, view), ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
    else:
        await interaction.response.send_message(
            "Неизвестный раздел.", ephemeral=True)


async def _shop_section(interaction: discord.Interaction,
                        value: str) -> None:
    """#магазин → ephemeral SHOP 2.0 / инвентарь view."""
    gid = interaction.guild_id
    uid = interaction.user.id

    if value == "catalog":
        from views.shop2_view import build_main_view
        view = await build_main_view(gid, uid)
    elif value == "cases":
        from views.shop2_view import build_cases_view
        view = await build_cases_view(gid, uid)
    elif value == "inventory":
        from views.inventory2_view import build_inventory_view
        view = await build_inventory_view(gid, uid)
    elif value == "collection":
        from views.inventory2_view import build_collection_view
        view = build_collection_view(gid, uid)
    else:
        await interaction.response.send_message(
            "Неизвестный раздел.", ephemeral=True)
        return
    await interaction.response.send_message(
        view=view, ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none())


async def _role_section(interaction: discord.Interaction,
                        value: str) -> None:
    """#роли → read-only навигационные карточки.

    Выдача ролей не выполняется с публичной панели: кнопки ведут
    в существующие ephemeral/command-gated потоки."""
    from utils.design.layouts import DesignView
    from utils.design import colors

    if value == "shop_roles":
        view = DesignView(title="РОЛИ МАГАЗИНА", accent=colors.CASE)
        view.text(
            "Роли выдаются как предметы магазина (kind=role).\n"
            "Откройте `/shop` → каталог → категория «Роли» — "
            "покупка и выдача выполняются там."
        )
    elif value == "org_roles":
        view = DesignView(title="ОРГАНИЗАЦИОННЫЕ РОЛИ",
                          accent=colors.WARNING)
        view.text(
            "Организационные роли выдаются организаторами через "
            "орг-панель (`/org`), а не самовыбором.\n"
            "Если вы организатор — используйте свою панель; "
            "обычным участникам орг-роли не выдаются."
        )
    elif value == "access":
        view = DesignView(title="ДОСТУП К СЕРВЕРУ",
                          accent=colors.SUCCESS)
        view.text(
            "Доступ к закрытым разделам — через ротацию доступа "
            "(`@bot доступ` / панель ротации в канале доступа).\n"
            "Заявки и очередь обслуживаются существующим "
            "access-flow — эта панель только навигация."
        )
    else:
        await interaction.response.send_message(
            "Неизвестный раздел.", ephemeral=True)
        return
    await interaction.response.send_message(
        view=view, ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none())


# ---------------------------------------------------------------------------
# Persistent views — регистрируются один раз при старте бота
# ---------------------------------------------------------------------------

class WorldPanelPersistentView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(_PanelSelect(_PANELS["world"]))


class ShopPanelPersistentView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(_PanelSelect(_PANELS["shop"]))


class RolePanelPersistentView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(_PanelSelect(_PANELS["role"]))


PERSISTENT_VIEWS = (
    WorldPanelPersistentView,
    ShopPanelPersistentView,
    RolePanelPersistentView,
)


# ---------------------------------------------------------------------------
# Публикация через PanelPublisher (intent-first CAS + reconcile)
# ---------------------------------------------------------------------------

def _publisher(spec: PanelSpec):
    from services.panel_publish import PanelPublisher
    return PanelPublisher(spec.kind)


async def sync_panel(guild: discord.Guild, spec: PanelSpec, *,
                     force: bool = False,
                     bot: discord.Client | None = None) -> str:
    """Опубликовать/обновить панель. Протокол — panel_publish."""
    if not await panel_enabled(guild.id, spec):
        return f"panel[{spec.key}]: feature flag выключен — пропущено"

    channel = await resolve_channel(guild, spec)
    if channel is None:
        return f"panel[{spec.key}]: канал не найден"

    from services.panel_publish import split_items
    pub = _publisher(spec)
    gid = int(guild.id)

    for _attempt in range(3):
        snap = await pub.snapshot(gid)
        if snap is None:
            return f"panel[{spec.key}]: bindings store недоступен"
        items, version = snap
        published, intent = split_items(items)

        if intent is not None:
            if bot is None:
                return (f"panel[{spec.key}]: delivery не "
                        "подтверждена — требуется repair")
            status, _payload = await pub.reconcile_intent(
                guild, intent, bot,
                expected_version=version, published=published)
            if status in ("published", "absent", "conflict"):
                continue
            if status == "blocked":
                return (f"panel[{spec.key}]: предыдущая публикация "
                        "ещё завершается — повторите позже")
            return (f"panel[{spec.key}]: состояние предыдущей "
                    "публикации неизвестно — требуется repair")

        if published is not None:
            msg, fstate = await pub.fetch_bound_message(
                guild, published)
            if fstate == "unknown":
                return (f"panel[{spec.key}]: ошибка Discord API — "
                        "повторите позже")
            if msg is not None:
                if not force:
                    return f"panel[{spec.key}]: актуально (#{msg.id})"
                nonce = str(
                    (published.get("payload") or {}).get("nonce") or "")
                try:
                    await msg.edit(
                        view=build_hub_view(spec, nonce=nonce),
                        allowed_mentions=discord.AllowedMentions.none())
                    return f"panel[{spec.key}]: обновлено (#{msg.id})"
                except discord.NotFound:
                    pass
                except Exception as exc:  # noqa: BLE001
                    logger.warning("%s edit failed: %s",
                                   spec.kind, exc)
                    return (f"panel[{spec.key}]: ошибка Discord API — "
                            "повторите позже")
            await pub.remove_item(
                gid, int(published["channel_id"]),
                int(published["message_id"]))
            continue

        msg, outcome = await pub.publish(
            guild, channel, bot,
            render=lambda n: build_hub_view(spec, nonce=n),
            expected_version=version,
            allowed_mentions=discord.AllowedMentions.none())
        if outcome == "bound":
            return f"panel[{spec.key}]: опубликовано (#{msg.id})"
        if outcome == "duplicate":
            return (f"panel[{spec.key}]: обнаружена другая "
                    "авторитетная карточка — обновите её")
        if outcome == "conflict":
            continue
        return (f"panel[{spec.key}]: не удалось подтвердить "
                "публикацию — повторите позже")

    return f"panel[{spec.key}]: конфликт публикации — повторите позже"


async def sync_all_panels(guild: discord.Guild, *,
                          bot: discord.Client | None = None) -> list[str]:
    """Startup-recovery: ensure всех включённых панелей guild'а."""
    results = []
    for spec in all_specs():
        try:
            results.append(await sync_panel(guild, spec, bot=bot))
        except Exception as exc:  # noqa: BLE001
            logger.warning("social panel %s sync failed: %s",
                           spec.key, exc)
            results.append(f"panel[{spec.key}]: ошибка — {exc}")
    return results
