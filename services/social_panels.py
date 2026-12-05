"""Social Experience 5.0 — постоянные панели SESSION 21 (финал).

Owner-approved спецификация: ровно 8 participant-facing
перманентных карточек. Info Hub (``info_panel``, #начало) и
Squad Hub (``squad_hub``, #команды) уже существуют и сюда не
входят; здесь — 6 новых/обновлённых kinds поверх ЕДИНОГО
протокола ``services/panel_publish.py`` (PanelPublisher +
ui_bindings, kind per panel):

- ``profile_panel``    — #профиль: «✧ your identity / player
  profile»; действия Мой профиль / Рейтинг / Whoami; реальные
  статистики сообщества + недельные лидеры Classic/Ultimatum/XP.
- ``economy_panel``    — #профиль: «✧ your little fortune /
  economy»; действия Баланс/Банк/Daily/Переводы/Blackjack/
  Ставки/Ограбления (через существующий Economy Hub flow);
  агрегированная статистика экономики + недельный лидер.
- ``social_panel``     — #профиль: «♡ little connections /
  social»; действия Отношения/Репутация/День рождения через
  реальные сервисы (marriages/reputation/birthdays); публичная
  соц-статистика + недельный REP-лидер. НЕ редирект в профиль.
- ``shop_panel``       — #магазин: Каталог/Кейсы → ephemeral
  SHOP 2.0.
- ``collection_panel`` — #магазин: Инвентарь/Коллекция →
  ephemeral inventory 2.0.
- ``role_panel``       — #роли: самовыдача ТОЛЬКО allowlist-ролей
  (services/role_selection.py, fail-closed).

Каждая карточка — свой ui_bindings kind: несколько карточек в
одном канале (#профиль ×3, #магазин ×2) не перезаписывают
привязки друг друга.

Совместимость: ``world_panel`` — устаревший kind, НЕ публикуется
и не синкается. ``legacy_specs()`` отдаёт его для status/retire
(administrative cleanup; live-миграция не выполняется).

Включение — feature-флаги (default OFF, fail-closed). Каналы —
``discord.*_channel_id`` через services/channel_routing.py
(единая routing-матрица S21).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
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

register_prefix("socp")    # social panels selects (#профиль/#магазин)
register_prefix("rself")   # role self-assign buttons (#роли)

_PANEL_PREFIX = "socp"
ROLE_BTN_PREFIX = "rself"


# ---------------------------------------------------------------------------
# Panel specs
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PanelSpec:
    key: str                 # внутренний ключ панели
    kind: str                # ui_bindings kind
    flag: str                # feature.*_enabled
    channel_setting: str     # discord.*_channel_id
    route: str               # services/channel_routing route key
    default_channel: int     # config fallback
    title: str
    subtitle: str
    select_id: str | None    # None — карточка без select (roles)
    options: tuple[tuple[str, str, str], ...] = ()
    accent: int = 0


def _build_specs() -> dict[str, PanelSpec]:
    from utils.design import colors

    specs = {
        "profile": PanelSpec(
            key="profile",
            kind="profile_panel",
            flag="feature.profile_panel_enabled",
            channel_setting="discord.profile_channel_id",
            route="profile",
            default_channel=0,
            title="PLAYER PROFILE",
            subtitle="✧ your identity",
            select_id=build_custom_id(_PANEL_PREFIX, "profile"),
            accent=colors.PROFILE,
            options=(
                ("me", "Мой профиль", "profile"),
                ("rating", "Рейтинг", "podium_gold"),
                ("whoami", "Whoami", "sparkle"),
            ),
        ),
        "economy": PanelSpec(
            key="economy",
            kind="economy_panel",
            flag="feature.economy_panel_enabled",
            channel_setting="discord.profile_channel_id",
            route="profile",
            default_channel=0,
            title="ECONOMY",
            subtitle="✧ your little fortune",
            select_id=build_custom_id(_PANEL_PREFIX, "economy"),
            accent=colors.ECONOMY,
            options=(
                ("balance", "Баланс", "wallet"),
                ("bank", "Банк", "bank"),
                ("daily", "Daily", "daily"),
                ("transfers", "Переводы", "gift"),
                ("blackjack", "Blackjack", "cards"),
                ("bets", "Ставки", "bet"),
                ("robbery", "Ограбления", "skull"),
            ),
        ),
        "social": PanelSpec(
            key="social",
            kind="social_panel",
            flag="feature.social_panel_enabled",
            channel_setting="discord.profile_channel_id",
            route="profile",
            default_channel=0,
            title="SOCIAL",
            subtitle="♡ little connections",
            select_id=build_custom_id(_PANEL_PREFIX, "social"),
            accent=colors.SOCIAL,
            options=(
                ("relationships", "Отношения", "heart"),
                ("reputation", "Репутация", "rep"),
                ("birthday", "День рождения", "cake"),
            ),
        ),
        "shop": PanelSpec(
            key="shop",
            kind="shop_panel",
            flag="feature.shop_panel_enabled",
            channel_setting="discord.shop_channel_id",
            route="shop",
            default_channel=0,
            title="SHOP",
            subtitle="✧ little treats",
            select_id=build_custom_id(_PANEL_PREFIX, "shop"),
            accent=colors.ECONOMY,
            options=(
                ("catalog", "Каталог", "shop"),
                ("cases", "Кейсы", "case"),
            ),
        ),
        "collection": PanelSpec(
            key="collection",
            kind="collection_panel",
            flag="feature.collection_panel_enabled",
            channel_setting="discord.shop_channel_id",
            route="shop",
            default_channel=0,
            title="COLLECTION",
            subtitle="✧ your little museum",
            select_id=build_custom_id(_PANEL_PREFIX, "collection"),
            accent=colors.CASE,
            options=(
                ("inventory", "Инвентарь", "item"),
                ("collection", "Коллекция", "star"),
            ),
        ),
        "role": PanelSpec(
            key="role",
            kind="role_panel",
            flag="feature.role_panel_enabled",
            channel_setting="discord.roles_channel_id",
            route="roles",
            default_channel=0,
            title="ROLES",
            subtitle="✧ pick your vibe",
            select_id=None,
            accent=colors.INFO,
            options=(),
        ),
    }
    return specs


_PANELS: dict[str, PanelSpec] = _build_specs()

# Устаревшие kinds (owner-approved замена): НЕ синкаются и НЕ
# публикуются. Остаются только для admin status/retire —
# live-миграция не выполняется автоматически.
_LEGACY_SPECS: dict[str, PanelSpec] = {
    "world": PanelSpec(
        key="world",
        kind="world_panel",
        flag="feature.world_panel_enabled",
        channel_setting="discord.world_channel_id",
        route="profile",
        default_channel=0,
        title="МОЙ МИР (устарело)",
        subtitle="",
        select_id=None,  # legacy kind не рендерится
        accent=0,
        options=(),
    ),
}


def panel_spec(key: str) -> PanelSpec | None:
    return _PANELS.get(key)


def all_specs() -> list[PanelSpec]:
    return list(_PANELS.values())


def legacy_specs() -> list[PanelSpec]:
    """Устаревшие панели для status/retire (не для publish)."""
    return list(_LEGACY_SPECS.values())


async def panel_enabled(guild_id: int | None, spec: PanelSpec) -> bool:
    from services.response_renderer import panel_enabled as _pe
    return await _pe(guild_id, spec.flag)


async def resolve_channel(guild: discord.Guild,
                          spec: PanelSpec) -> discord.TextChannel | None:
    """Канал панели через единую routing-матрицу (fail closed)."""
    from services.channel_routing import resolve_route
    return await resolve_route(guild, spec.route)


# ---------------------------------------------------------------------------
# Данные карточек — реальные агрегаты и недельные лидеры
# ---------------------------------------------------------------------------

async def _table_exists(conn, name: str) -> bool:
    return bool(await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
        "WHERE table_schema='public' AND table_name=$1)", name))


async def _community_stats(guild_id: int) -> dict[str, int] | None:
    """Реальная статистика сообщества: игроки и матчи."""
    try:
        from storage.db import get_pool
        pool = await get_pool()
        async with pool.acquire() as conn:
            if not await _table_exists(conn, "player_stats"):
                return None
            row = await conn.fetchrow(
                """
                SELECT COUNT(*) FILTER (WHERE games > 0) AS players,
                       COALESCE(SUM(games), 0) AS matches
                FROM player_stats WHERE guild_id = $1
                """,
                int(guild_id),
            )
        if row is None:
            return None
        return {
            "players": int(row["players"] or 0),
            "matches": int(row["matches"] or 0),
        }
    except Exception:
        logger.debug("panel community stats failed", exc_info=True)
        return None


async def _econ_aggregate(guild_id: int) -> dict[str, int] | None:
    """Агрегаты экономики: игроков с балансом и сумма монет."""
    try:
        from storage.db import get_pool
        pool = await get_pool()
        async with pool.acquire() as conn:
            if not await _table_exists(conn, "user_balance"):
                return None
            row = await conn.fetchrow(
                """
                SELECT COUNT(*) AS holders,
                       COALESCE(SUM(balance), 0) AS total
                FROM user_balance
                WHERE guild_id = $1 AND user_id >= 1000000
                """,
                int(guild_id),
            )
        if row is None:
            return None
        return {
            "holders": int(row["holders"] or 0),
            "total": int(row["total"] or 0),
        }
    except Exception:
        logger.debug("panel econ stats failed", exc_info=True)
        return None


async def _social_stats(guild_id: int) -> dict[str, int] | None:
    """Публичная соц-статистика: браки + репутация."""
    out: dict[str, int] = {}
    try:
        from storage.marriage_store import marriage_store
        entries = await marriage_store.list_active(int(guild_id))
        out["marriages"] = len(entries or [])
    except Exception:
        logger.debug("panel marriages stat failed", exc_info=True)
        return None
    try:
        from storage.reputation_store import reputation_store
        stats = await reputation_store.get_guild_rep_stats(
            int(guild_id))
        out["rep_users"] = int(stats.get("users_with_rep") or 0)
    except Exception:
        logger.debug("panel rep stats failed", exc_info=True)
        return None
    return out


async def _catalog_stats() -> dict[str, int] | None:
    """Магазин: активные товары и кейсы (реальный каталог)."""
    try:
        from storage.shop_store import shop_store
        from storage.case_store import case_store
        items = [i for i in shop_store.get_all_items() if i.is_active]
        cases = [c for c in case_store.get_all_cases() if c.is_active]
        prices = [int(i.price or 0) for i in items if int(i.price or 0) > 0]
        return {
            "items": len(items),
            "cases": len(cases),
            "min_price": min(prices) if prices else 0,
            "max_price": max(prices) if prices else 0,
        }
    except Exception:
        logger.debug("panel catalog stats failed", exc_info=True)
        return None


# category -> (weekly metric, value formatter key)
_WEEKLY_PREVIEWS = {
    "elo": "elo",
    "ult_elo": "ult_elo",
    "xp": "xp",
    "coins": "coins",
    "rep": "rep",
}


async def _weekly_top(
    guild_id: int, metric: str, limit: int = 3,
    guild: discord.Guild | None = None,
) -> list[dict[str, Any]]:
    """Топ-N текущей недели (live coverage — не финальный итог)."""
    try:
        from services.hall_of_fame.weekly import (
            current_period_key, weekly_leaderboard,
        )
        board = await weekly_leaderboard(
            int(guild_id), metric, current_period_key(), limit=limit)
    except Exception:
        logger.debug("panel weekly preview failed", exc_info=True)
        return []
    out = []
    for e in board.get("entries") or []:
        uid = int(e.get("user_id") or 0)
        name = str(e.get("name") or "")
        if not name and guild is not None:
            member = guild.get_member(uid)
            if member is not None:
                name = member.display_name
        out.append({
            "rank": int(e.get("rank") or 0),
            "user_id": uid,
            "name": name or f"ID {uid}",
            "metric": int(e.get("metric") or 0),
        })
    return out


def _fmt_weekly(metric: str, value: int) -> str:
    from utils.design.formatters import money, num
    if metric in ("elo", "ult_elo"):
        sign = "+" if value >= 0 else ""
        return f"{sign}{num(value)} ELO"
    if metric == "coins":
        return money(value)
    if metric == "xp":
        return f"{num(value)} XP"
    if metric == "rep":
        sign = "+" if value >= 0 else ""
        return f"{sign}{num(value)} REP"
    return num(value)


_WEEKLY_LABELS = {
    "elo": "Classic · ELO",
    "ult_elo": "Ультиматум",
    "xp": "XP",
    "coins": "Экономика",
    "rep": "Репутация",
}


def _weekly_lines(metric: str, entries: list[dict[str, Any]]) -> list[str]:
    if not entries:
        return [f"**{_WEEKLY_LABELS.get(metric, metric)}** — нет данных"]
    lines = [f"**{_WEEKLY_LABELS.get(metric, metric)}**"]
    for e in entries[:3]:
        lines.append(
            f"`{e['rank']}.` **{e['name']}** — "
            f"{_fmt_weekly(metric, e['metric'])}")
    return lines


async def gather_panel_data(
    guild: discord.Guild, spec: PanelSpec,
) -> dict[str, Any]:
    """Собрать данные карточки (до публикации/обновления)."""
    gid = int(guild.id)
    data: dict[str, Any] = {}
    if spec.key == "profile":
        data["community"] = await _community_stats(gid)
        data["weekly"] = {
            m: await _weekly_top(gid, m, guild=guild)
            for m in ("elo", "ult_elo", "xp")
        }
    elif spec.key == "economy":
        data["econ"] = await _econ_aggregate(gid)
        data["weekly"] = {
            "coins": await _weekly_top(gid, "coins", guild=guild)
        }
    elif spec.key == "social":
        data["social"] = await _social_stats(gid)
        data["weekly"] = {
            "rep": await _weekly_top(gid, "rep", guild=guild)
        }
    elif spec.key == "shop":
        data["catalog"] = await _catalog_stats()
    elif spec.key == "collection":
        data["catalog"] = await _catalog_stats()
    elif spec.key == "role":
        data["roles"] = await _role_button_data(guild)
    return data


# ---------------------------------------------------------------------------
# Role panel — self-assign buttons (DynamicItem, fail-closed)
# ---------------------------------------------------------------------------

ROLE_BUTTON_TEMPLATE = "rself:{gid}:{rid}"


async def _role_button_data(guild: discord.Guild) -> list[dict[str, Any]]:
    """Allowlist-роли для кнопок карточки (label/desc + role)."""
    from services.role_selection import allowlist

    entries = await allowlist(int(guild.id))
    out = []
    for e in entries:
        role = guild.get_role(int(e["role_id"]))
        if role is None:
            continue
        out.append({
            "role_id": int(e["role_id"]),
            "label": e.get("label") or role.name,
            "description": e.get("description") or "",
        })
    return out


class RoleToggleBtn(discord.ui.DynamicItem[discord.ui.Button],
                    template=__import__("re").compile(
                        ROLE_BUTTON_TEMPLATE.replace("{gid}", r"(?P<gid>\d+)")
                        .replace("{rid}", r"(?P<rid>\d+)"))):
    """Кнопка самовыдачи allowlist-роли (persistent, dynamic id)."""

    def __init__(self, custom_id: str, label: str,
                 role_id: int) -> None:
        super().__init__(discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label=label[:80],
            custom_id=custom_id,
        ))
        self._role_id = role_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        custom_id = str(interaction.data.get("custom_id")
                        or item.custom_id)
        rid = int(match["rid"]) if match else 0
        # Label восстанавливаем из allowlist (актуальный конфиг).
        label = "Роль"
        try:
            entries = await _role_button_data(interaction.guild)
            for e in entries:
                if e["role_id"] == rid:
                    label = e["label"]
                    break
        except Exception:
            pass
        return cls(custom_id, label, rid)

    async def callback(self, interaction: discord.Interaction) -> None:
        from services.role_selection import toggle_role
        from utils.design.layouts import DesignView
        from utils.design import colors

        # Binding-авторитет: кнопки на orphan/устаревшей карточке
        # (после republish/retire) отклоняются. Lookup-сбой →
        # отказ (fail closed, is_bound_message уже fail-closed).
        try:
            from services.panel_publish import PanelPublisher
            bound = await PanelPublisher("role_panel").is_bound_message(
                int(interaction.guild_id),
                int(interaction.channel_id),
                int(interaction.message.id),
            )
        except Exception:
            bound = False
        if not bound:
            try:
                await interaction.response.send_message(
                    "Эта карточка устарела — используйте актуальную "
                    "панель ролей.", ephemeral=True)
            except Exception:
                pass
            return

        changed, msg = await toggle_role(interaction, self._role_id)
        view = DesignView(
            title="ROLE SELECTION",
            accent=colors.SUCCESS if changed else colors.WARNING)
        view.text(msg)
        try:
            await interaction.response.send_message(
                view=view, ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            pass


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


def _stat_line(label: str, value: str) -> str:
    return f"**{label}:** {value}"


def _panel_body(spec: PanelSpec, data: dict[str, Any]) -> list[str]:
    """Строки контента карточки (без заголовка/кнопок)."""
    from utils.design.formatters import money, num

    if spec.key == "profile":
        lines = [spec.subtitle, "", "**player profile**", ""]
        comm = data.get("community")
        if comm:
            lines.append(
                _stat_line("Игроков", num(comm["players"]))
                + f" · {_stat_line('Матчей', num(comm['matches']))}")
        else:
            lines.append("Статистика сообщества временно недоступна.")
        lines.append("")
        for metric in ("elo", "ult_elo", "xp"):
            lines.extend(_weekly_lines(metric, data["weekly"][metric]))
            lines.append("")
        return lines

    if spec.key == "economy":
        lines = [spec.subtitle, "", "**economy**", ""]
        econ = data.get("econ")
        if econ:
            lines.append(
                _stat_line("Монет в обращении", money(econ["total"]))
                + f" · {_stat_line('Кошельков', num(econ['holders']))}")
        else:
            lines.append("Статистика экономики временно недоступна.")
        lines.append("")
        lines.extend(_weekly_lines("coins", data["weekly"]["coins"]))
        return lines

    if spec.key == "social":
        lines = [spec.subtitle, "", "**social**", ""]
        soc = data.get("social")
        if soc:
            lines.append(
                _stat_line("Браков", num(soc["marriages"]))
                + f" · {_stat_line('С репутацией', num(soc["rep_users"]))}")
        else:
            lines.append("Социальная статистика временно недоступна.")
        lines.append("")
        lines.extend(_weekly_lines("rep", data["weekly"]["rep"]))
        return lines

    if spec.key in ("shop", "collection"):
        cat = data.get("catalog")
        if cat:
            lines = [
                spec.subtitle, "",
                _stat_line("Товаров", num(cat["items"])),
                _stat_line("Кейсов", num(cat["cases"])),
                _stat_line(
                    "Цены",
                    f"{money(cat['min_price'])} — "
                    f"{money(cat['max_price'])}"),
                "",
            ]
        else:
            lines = [spec.subtitle, "", "Каталог временно недоступен.", ""]
        if spec.key == "shop":
            lines.append("Каталог и кейсы — покупка остаётся приватной.")
        else:
            lines.append("Инвентарь и коллекция — только для тебя.")
        return lines

    if spec.key == "role":
        roles = data.get("roles") or []
        lines = [spec.subtitle, ""]
        if not roles:
            lines.append(
                "Самовыдача ролей не настроена — список ролей "
                "задаётся администратором.")
        else:
            lines.append(
                "Выбери роль ниже — она выдаётся и снимается "
                "одной кнопкой. Орг- и админ-роли здесь "
                "недоступны.")
        return lines

    return [spec.subtitle or spec.title]


# ---------------------------------------------------------------------------
# Guild-aware builder (custom_id кнопок кодирует guild_id)
# ---------------------------------------------------------------------------

def build_panel_view_for_guild(
    guild_id: int,
    spec: PanelSpec,
    data: dict[str, Any] | None = None,
    nonce: str = "",
) -> discord.ui.LayoutView:
    """Карточка панели с guild-bound custom_id (role buttons)."""
    from utils.design.formatters import muted
    from utils.design.layouts import DesignView
    from utils.design.containers import separator

    data = data or {}
    view = DesignView(title=spec.title, timeout=None,
                      accent=spec.accent or None)
    view.text("\n".join(_panel_body(spec, data)))
    view.container.add_item(separator())

    if spec.key == "role":
        roles = data.get("roles") or []
        row = discord.ui.ActionRow()
        for e in roles[:5]:
            row.add_item(RoleToggleBtn(
                custom_id=(
                    f"{ROLE_BUTTON_PREFIX}:{int(guild_id)}:"
                    f"{int(e['role_id'])}"
                ),
                label=e["label"],
                role_id=int(e["role_id"]),
            ).item)
            if len(row.children) >= 5:
                view.container.add_item(row)
                row = discord.ui.ActionRow()
        if row.children:
            view.container.add_item(row)
    elif spec.select_id:
        view.row(_PanelSelect(spec))

    if nonce:
        view.text(muted(f"{spec.kind} · {nonce}"))
    return view


class _PanelSelect(discord.ui.Select):
    """Persistent select: custom_id кодирует panel key."""

    def __init__(self, spec: PanelSpec) -> None:
        self.spec = spec
        super().__init__(
            custom_id=spec.select_id,
            placeholder="Действие…",
            min_values=1,
            max_values=1,
            options=_options(spec),
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await dispatch_action(interaction, self.spec.key, self.values[0])


# ---------------------------------------------------------------------------
# Ephemeral dispatch — все ответы приватные, мутации не здесь
# ---------------------------------------------------------------------------

async def _deny(interaction: discord.Interaction,
                spec: PanelSpec) -> bool:
    if interaction.guild_id is None or not await panel_enabled(
        interaction.guild_id, spec
    ):
        await interaction.response.send_message(
            "Панель временно недоступна.", ephemeral=True)
        return True
    return False


async def dispatch_action(interaction: discord.Interaction,
                          panel_key: str, value: str) -> None:
    spec = panel_spec(panel_key)
    if spec is None:
        return
    if await _deny(interaction, spec):
        return
    try:
        if panel_key == "profile":
            await _profile_action(interaction, value)
        elif panel_key == "economy":
            await _economy_action(interaction, value)
        elif panel_key == "social":
            await _social_action(interaction, value)
        elif panel_key == "shop":
            await _shop_action(interaction, value)
        elif panel_key == "collection":
            await _collection_action(interaction, value)
    except Exception:
        logger.exception("social panel dispatch failed: %s/%s",
                         panel_key, value)
        try:
            await interaction.response.send_message(
                "Не удалось открыть раздел. Попробуйте позже.",
                ephemeral=True)
        except Exception:  # noqa: BLE001
            pass


async def _ephemeral(interaction: discord.Interaction,
                     view: discord.ui.View) -> None:
    await interaction.response.send_message(
        view=view, ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none())


async def _profile_action(interaction: discord.Interaction,
                          value: str) -> None:
    gid = interaction.guild_id
    uid = interaction.user.id
    guild = interaction.guild

    if value == "me":
        from views.profile_hub_view import build_profile_hub
        member = guild.get_member(uid) or interaction.user
        view = await build_profile_hub(
            guild, member, invoker_id=uid, section="main")
        await _ephemeral(interaction, view)
    elif value == "rating":
        from views.top_view import build_top_view
        view = await build_top_view(
            gid, uid, category="elo", page=1, guild=guild)
        await _ephemeral(interaction, view)
    elif value == "whoami":
        from services.whoami import run_whoami
        await run_whoami(interaction)
    else:
        await interaction.response.send_message(
            "Неизвестный раздел.", ephemeral=True)


async def _economy_action(interaction: discord.Interaction,
                          value: str) -> None:
    """Economy-действия через существующий Economy Hub flow
    (те же durable-операции, что и /economy)."""
    gid = interaction.guild_id
    uid = interaction.user.id

    if value == "blackjack":
        from games.blackjack import start_blackjack
        await start_blackjack(interaction)
        return

    act_map = {
        "balance": "home",
        "bank": "bank",
        "daily": "daily",
        "transfers": "pay",
        "bets": "bets",
        "robbery": "rob",
    }
    act = act_map.get(value)
    if act is None:
        await interaction.response.send_message(
            "Неизвестный раздел.", ephemeral=True)
        return
    from views.economy_view import _hub_action
    await _hub_action(interaction, gid, uid, act)


async def _social_action(interaction: discord.Interaction,
                         value: str) -> None:
    """Social-действия через реальные сервисы отношений,
    репутации и дней рождения — не редирект в профиль."""
    gid = interaction.guild_id
    uid = interaction.user.id
    guild = interaction.guild

    if value == "relationships":
        from services.social.marriages import build_marriages_view
        from storage.marriage_store import marriage_store
        entries = await marriage_store.list_active(gid)
        view = build_marriages_view(
            entries, invoker_id=uid, guild_id=gid)
        await _ephemeral(interaction, view)
    elif value == "reputation":
        await _rep_card(interaction)
    elif value == "birthday":
        from views.birthdays_view import collect_entries
        from services.social.birthdays import build_birthdays_view
        entries = await collect_entries(guild)
        view = build_birthdays_view(entries)
        await _ephemeral(interaction, view)
    else:
        await interaction.response.send_message(
            "Неизвестный раздел.", ephemeral=True)


async def _rep_card(interaction: discord.Interaction) -> None:
    """Карточка репутации из реальных репозиториев
    (player_stats + reputation_store + rep_balance)."""
    from utils.design.layouts import DesignView
    from utils.design import colors
    from utils.design.formatters import muted, num

    gid = interaction.guild_id
    uid = interaction.user.id
    user = interaction.user

    stats = None
    try:
        from storage.player_stats_store import player_stats_store
        stats = await player_stats_store.get(gid, uid)
    except Exception:
        pass
    total = int(getattr(stats, "reputation", 0) or 0) if stats else 0

    breakdown: dict[str, int] = {}
    invite_stats = {"rewarded": 0}
    try:
        from storage.reputation_store import reputation_store
        breakdown = await reputation_store.get_source_breakdown(gid, uid)
        invite_stats = await reputation_store.get_user_invite_stats(
            gid, uid)
    except Exception:
        pass

    rep_info = {"balance": 0, "spent_total": 0}
    try:
        from storage.rep_balance_store import rep_balance_store
        rep_info = await rep_balance_store.get_info(gid, uid)
    except Exception:
        pass

    view = DesignView(title="РЕПУТАЦИЯ", accent=colors.SOCIAL)
    view.text(
        f"**{user.display_name}**\n"
        f"Всего репутации: **{num(total)}**\n"
        f"Доступно REP: **{num(rep_info['balance'])}**"
        + (f" (потрачено: {num(rep_info['spent_total'])})"
           if rep_info.get("spent_total") else "")
    )
    parts = []
    if breakdown.get("INVITE"):
        parts.append(f"приглашения +{num(breakdown['INVITE'])}")
    if breakdown.get("MANUAL"):
        parts.append(f"/rep +{num(breakdown['MANUAL'])}")
    if breakdown.get("BOOST"):
        parts.append(f"буст +{num(breakdown['BOOST'])}")
    if parts:
        view.text(" · ".join(parts))
    if invite_stats.get("rewarded"):
        view.text(
            muted(f"Подтверждённых приглашений: "
                  f"{num(invite_stats['rewarded'])}"))
    await _ephemeral(interaction, view)


async def _shop_action(interaction: discord.Interaction,
                       value: str) -> None:
    gid = interaction.guild_id
    uid = interaction.user.id
    if value == "catalog":
        from views.shop2_view import build_main_view
        view = await build_main_view(gid, uid)
    elif value == "cases":
        from views.shop2_view import build_cases_view
        view = await build_cases_view(gid, uid)
    else:
        await interaction.response.send_message(
            "Неизвестный раздел.", ephemeral=True)
        return
    await _ephemeral(interaction, view)


async def _collection_action(interaction: discord.Interaction,
                             value: str) -> None:
    gid = interaction.guild_id
    uid = interaction.user.id
    if value == "inventory":
        from views.inventory2_view import build_inventory_view
        view = await build_inventory_view(gid, uid)
    elif value == "collection":
        from views.inventory2_view import build_collection_view
        view = build_collection_view(gid, uid)
    else:
        await interaction.response.send_message(
            "Неизвестный раздел.", ephemeral=True)
        return
    await _ephemeral(interaction, view)


# ---------------------------------------------------------------------------
# Persistent views — регистрируются один раз при старте бота
# ---------------------------------------------------------------------------

def _persistent_view_cls(spec: PanelSpec):
    class _V(discord.ui.View):
        def __init__(self) -> None:
            super().__init__(timeout=None)
            if spec.select_id:
                self.add_item(_PanelSelect(spec))
    _V.__name__ = f"{spec.key.title()}PanelPersistentView"
    return _V


PERSISTENT_VIEWS = tuple(
    _persistent_view_cls(spec) for spec in all_specs()
    if spec.select_id
)

DYNAMIC_ITEMS = (RoleToggleBtn,)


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
        return f"panel[{spec.key}]: канал не найден (fail-closed)"

    data = await gather_panel_data(guild, spec)
    gid = int(guild.id)

    def _render(nonce: str):
        return build_panel_view_for_guild(
            gid, spec, data=data, nonce=nonce)

    from services.panel_publish import split_items
    pub = _publisher(spec)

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
                        view=_render(nonce),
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
            render=_render,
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


async def retire_legacy_binding(
    guild_id: int, key: str
) -> str:
    """Снять published-запись устаревшей панели (kind).

    Compatibility-план для world_panel: удаляет ТОЛЬКО запись
    ui_bindings — Discord-сообщение не трогается (live-удаление
    остаётся за владельцем). Новые панели имеют другие kinds и
    не конфликтуют."""
    spec = _LEGACY_SPECS.get(key)
    if spec is None:
        return f"legacy[{key}]: неизвестная панель"
    from services.panel_publish import PanelPublisher
    pub = PanelPublisher(spec.kind)
    binding = await pub.published_binding(int(guild_id))
    if binding is None:
        return f"legacy[{key}]: привязки нет"
    await pub.remove_item(
        int(guild_id),
        int(binding["channel_id"]),
        int(binding["message_id"]))
    return (f"legacy[{key}]: привязка снята "
            f"(#{binding['channel_id']}/{binding['message_id']}) — "
            "сообщение удалите вручную при необходимости")
