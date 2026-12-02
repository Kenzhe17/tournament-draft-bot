"""Player Hub («Игровой центр») — Session 06, Experience 4.0.

Постоянная публичная CV2-панель с навигацией по личным разделам
профиля/экономики/турниров. Все персональные данные и операции —
только ephemeral для нажавшего; публичная карточка не зависит от
конкретного игрока и не изменяется личными действиями.

Контракты:
- custom_id только через ``utils/design/custom_ids.build_custom_id``
  с namespace ``phub:``;
- каждый callback: guild-check → binding/version-check (публичные
  сообщения) → ``ensure_panel_enabled`` (flag + allowlist) → ACK
  ephemeral thinking → бизнес-логика;
- мутации только через существующие authoritative services
  (``claim_daily_bonus``, shop/inventory/profile builders) —
  бизнес-логика и формулы здесь не дублируются;
- PG-ошибки ≠ «нет данных»: показываем unknown/error, не нули.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import discord

from services.response_renderer import (
    FLAG_PLAYER_HUB,
    FLAG_TOURNAMENT_HUB,
    UiAction,
    UiError,
    capabilities_for,
    ensure_panel_enabled,
    error_result,
    panel_enabled,
    render_result,
    respond,
)
from storage.ui_bindings_store import ui_bindings_store
from utils.design.components import btn
from utils.design.custom_ids import build_custom_id
from utils.design.formatters import dt, money, muted, plural, truncate
from utils.design.layouts import DesignView

logger = logging.getLogger(__name__)

HUB_KIND = "player_hub"
TOURNAMENT_HUB_KIND = "tournament_hub"

# ---------------------------------------------------------------------------
# Разделы публичной панели
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Section:
    key: str
    label: str
    style: str = "secondary"


SECTIONS: tuple[Section, ...] = (
    Section("profile", "Профиль", "primary"),
    Section("team", "Моя команда"),
    Section("tournaments", "Турниры"),
    Section("balance", "Баланс"),
    Section("daily", "Награда", "success"),
    Section("shop", "Магазин"),
    Section("rating", "Рейтинг"),
    Section("inventory", "Инвентарь"),
    Section("games", "Развлечения"),
)

_SECTION_KEYS = frozenset(s.key for s in SECTIONS)

# custom_id шаблон для persistent dispatch (views/player_hub.py).
PHUB_CUSTOM_ID_RE = re.compile(
    r"^phub:(?P<section>[a-z_]+):(?P<action>[a-z_]+)$"
)


def section_custom_id(section: str, action: str = "open") -> str:
    return build_custom_id("phub", section, action)


def _menu_custom_id() -> str:
    return build_custom_id("phub", "menu", "open")


def _allowed_guilds() -> set[int] | None:
    """Allowlist guild'ов как у config.guild_allowed: пустой env →
    все гильдии (None = без ограничения)."""
    import config

    return set(config.ALLOWED_GUILD_IDS) or None


async def hub_enabled(guild_id: int | None) -> bool:
    """Player Hub включён для guild'а (flag + allowlist, fail-closed)."""
    return await panel_enabled(
        guild_id, FLAG_PLAYER_HUB, allowed_guild_ids=_allowed_guilds()
    )


# ---------------------------------------------------------------------------
# Публичная панель и ephemeral-меню
# ---------------------------------------------------------------------------


def _section_buttons() -> list[discord.ui.Button]:
    return [
        btn(s.label, style=s.style, custom_id=section_custom_id(s.key, "open"))
        for s in SECTIONS
    ]


def build_panel_view() -> DesignView:
    """Публичная карточка «Игровой центр» — нейтральная, без
    персональных данных. timeout=None — persistent panel."""
    buttons = _section_buttons()
    view = DesignView(title="r!z3 • Игровой центр", timeout=None)
    view.text(
        "Твой профиль, турниры и награды — в одном месте.\n"
        "-# Нажми раздел — откроется твоё личное меню."
    )
    view.sep()
    for i in range(0, len(buttons), 5):
        view.row(*buttons[i : i + 5])
    return view


def build_menu_view() -> DesignView:
    """Ephemeral-меню разделов для одного игрока («Назад»)."""
    buttons = _section_buttons()
    view = DesignView(title="Игровой центр", timeout=180)
    view.text("Выбери раздел — всё ниже видно только тебе.")
    view.sep()
    for i in range(0, len(buttons), 5):
        view.row(*buttons[i : i + 5])
    return view


def _back_button() -> discord.ui.Button:
    return btn("Назад", style="secondary", custom_id=_menu_custom_id())


def _append_back_row(view: discord.ui.View) -> None:
    """Добавить «Назад» в конец LayoutView. Лимиты компонентов
    могут не позволить — тогда раздел остаётся без кнопки назад."""
    if not isinstance(view, discord.ui.LayoutView):
        return
    try:
        view.row(_back_button())
    except Exception:
        logger.debug("player_hub: back row did not fit", exc_info=True)


# ---------------------------------------------------------------------------
# Ежедневная награда — read-only статус (claim — отдельная кнопка)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DailyStatus:
    """Read-only статус /daily. claimable — можно ли получить
    награду прямо сейчас (по тем же правилам, что у
    claim_daily_bonus: кулдаун 12ч)."""

    claimable: bool
    streak: int
    next_available_ts: int


async def get_daily_status(
    guild_id: int, user_id: int, *, now: datetime | None = None
) -> DailyStatus | None:
    """Статус кулдауна ежедневной награды БЕЗ начисления.

    Возвращает None, если PostgreSQL недоступен/не настроен —
    «неизвестно» не маскируется под «можно получить».
    """
    from config import DATABASE_URL
    from storage.daily_bonus import COOLDOWN_HOURS
    from storage.db import get_pool

    if not DATABASE_URL:
        return None
    now = now or datetime.now()
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT last_claim, streak FROM bonus_cooldowns "
            "WHERE guild_id = $1 AND user_id = $2",
            int(guild_id), int(user_id),
        )
    if row is None or row["last_claim"] is None:
        return DailyStatus(claimable=True, streak=0, next_available_ts=0)
    last_claim = row["last_claim"]
    if not isinstance(last_claim, datetime):
        last_claim = datetime.fromisoformat(str(last_claim))
    cooldown = timedelta(hours=COOLDOWN_HOURS)
    remaining = cooldown - (now - last_claim)
    return DailyStatus(
        claimable=remaining.total_seconds() <= 0,
        streak=int(row["streak"] or 0),
        next_available_ts=int((last_claim + cooldown).timestamp()),
    )


# ---------------------------------------------------------------------------
# Сборка разделов (все — ephemeral для нажавшего)
# ---------------------------------------------------------------------------


class HubSectionError(Exception):
    """Ожидаемая ошибка раздела: код + player-facing текст."""

    def __init__(self, code: str, text: str, *, severity: str = "error",
                 retryable: bool = False):
        super().__init__(text)
        self.code = code
        self.text = text
        self.severity = severity
        self.retryable = retryable


def _esc(text: object) -> str:
    return discord.utils.escape_markdown(str(text))


def _member_name(guild: discord.Guild | None, user_id: int) -> str:
    """Отображаемое имя без ping-упоминаний."""
    if guild is not None:
        m = guild.get_member(int(user_id))
        if m is not None:
            return _esc(m.display_name)
    return f"id {user_id}"


async def _section_profile(interaction: discord.Interaction):
    """Профиль 3.0 — существующий renderer, не переделываем."""
    from views.profile_view import build_profile_layout

    guild = interaction.guild
    if guild is None:
        raise HubSectionError(
            "no_guild", "Профиль доступен только на сервере.")
    return await build_profile_layout(guild, interaction.user)


async def _section_team(interaction: discord.Interaction):
    """Моя команда — authoritative membership (PG), без автодействий."""
    from models.team import JOIN_MODE_LABELS, PURPOSE_LABELS
    from services import squad_service
    from storage.team_store import TeamStoreError, team_store

    guild_id = interaction.guild_id
    user_id = interaction.user.id
    try:
        team = await team_store.get_membership(guild_id, user_id)
    except TeamStoreError as exc:
        code = getattr(exc, "code", "")
        if code == "membership_conflict":
            raise HubSectionError(
                "membership_conflict",
                "Обнаружено дублирующее членство в командах — "
                "нужен разбор администратором. Команда не показана "
                "намеренно.",
                severity="warning",
            ) from exc
        raise HubSectionError(
            "membership_unknown",
            "Не удалось проверить членство в команде. Попробуй позже.",
            retryable=True,
        ) from exc

    if team is None:
        lines = [
            "Ты пока не состоишь в команде.",
            (
                "Найди состав или собери свой в Squad Hub — там же "
                "доступно управление командой."
            ),
        ]
        hub_cid = squad_service.hub_channel_id(guild_id)
        if hub_cid:
            lines.append(f"Squad Hub: <#{hub_cid}>")
        result = render_result(
            title="Моя команда",
            body=lines,
            kind="info",
            ephemeral=True,
        )
        return result.view

    members = list(team.members or [])
    member_lines = []
    for uid in members[:TEAM_MEMBERS_MAX]:
        prefix = "👑 " if uid == team.captain_id else "• "
        member_lines.append(prefix + _member_name(interaction.guild, uid))
    try:
        avg_sr = await squad_service.team_avg_sr(
            guild_id, members, interaction.guild
        )
    except Exception:  # noqa: BLE001 — деградация до «—»
        avg_sr = None

    body = [
        f"**{_esc(team.team_name)}**",
        "",
        f"Состав: **{len(members)}**/{TEAM_MEMBERS_MAX}",
        (
            f"Режим: {JOIN_MODE_LABELS.get(team.join_mode, team.join_mode)} · "
            f"Набор: {'идёт' if team.recruiting else 'закрыт'}"
        ),
        f"Цель: {PURPOSE_LABELS.get(team.purpose, team.purpose)}",
        f"Средний SR: {squad_service.fmt_sr(avg_sr)}",
    ]
    if team.description:
        body += ["", _esc(truncate(team.description, 150))]
    if member_lines:
        body += ["", "**Участники**", *member_lines]

    result = render_result(
        title="Моя команда",
        body=body,
        kind="info",
        ephemeral=True,
        footer=(
            "Управление командой — через Squad Hub и /team команды."
        ),
    )
    return result.view


TEAM_MEMBERS_MAX = 4

_PHASE_LABELS = {
    "setup": "Подготовка",
    "rules_voting": "Голосование за правила",
    "draft": "Драфт",
    "teams": "Формирование команд",
    "qualifiers": "Квалификация",
    "semifinals": "Плей-офф",
    "final": "Финал",
    "complete": "Завершён",
}


async def _section_tournaments(interaction: discord.Interaction):
    """Турниры: ссылка на Tournament Hub (если включён и опубликован),
    активные турниры и последние матчи игрока — read-only."""
    guild_id = interaction.guild_id
    user_id = interaction.user.id
    caps = await capabilities_for(guild_id)

    body: list[str] = []
    actions: list[UiAction] = []

    # 1) Tournament Hub — только если флаг включён и панель реально
    #    опубликована (binding). Иначе — fallback на каналы.
    try:
        th_enabled = await panel_enabled(
            guild_id,
            FLAG_TOURNAMENT_HUB,
            allowed_guild_ids=_allowed_guilds(),
        )
    except Exception:  # noqa: BLE001 — fail closed
        th_enabled = False
    if th_enabled:
        try:
            binding = await ui_bindings_store.latest(guild_id, TOURNAMENT_HUB_KIND)
        except Exception:  # noqa: BLE001 — без binding нет кнопки
            binding = None
        if binding:
            url = (
                "https://discord.com/channels/"
                f"{guild_id}/{binding['channel_id']}/{binding['message_id']}"
            )
            actions.append(
                UiAction(
                    label="Турнирный хаб",
                    url=url,
                    style="link",
                )
            )

    # 2) Активные турниры из json_store (источник истины).
    try:
        from models.tournament import TournamentPhase
        from storage.json_store import store as json_store

        active = [
            t
            for t in json_store.get_by_guild(guild_id)
            if getattr(t.phase, "value", t.phase) != TournamentPhase.COMPLETE.value
        ]
    except Exception:
        logger.debug("player_hub: active tournaments read failed",
                     exc_info=True)
        active = None
    if active:
        body.append("**Активные турниры**")
        for t in active[:5]:
            phase = getattr(t.phase, "value", str(t.phase))
            label = _PHASE_LABELS.get(phase, phase)
            body.append(f"• <#{t.channel_id}> — {label}")
        if len(active) > 5:
            body.append(f"-# …и ещё {len(active) - 5}")
    elif active is not None:
        body.append("Сейчас активных турниров нет.")
    else:
        body.append(muted("Не удалось загрузить список турниров."))

    # 3) Каналы турниров — fallback-навигация.
    try:
        from config import TOURNAMENT_CHANNELS
        from services.discord_cfg import channel_ids

        cids = channel_ids(
            guild_id, "discord.tournament_channels", TOURNAMENT_CHANNELS
        )
    except Exception:  # noqa: BLE001 — fallback без каналов
        cids = []
    if cids:
        body += ["", "**Каналы турниров**"]
        body.extend(f"• <#{cid}>" for cid in cids[:6])

    # 4) «Мои матчи» — последние записи истории.
    try:
        from storage.match_history_store import match_history_store

        matches = await match_history_store.get_user_history(
            guild_id, user_id, limit=5
        )
    except Exception:
        logger.debug("player_hub: match history read failed",
                     exc_info=True)
        matches = None
    if matches:
        body += ["", "**Последние матчи**"]
        for m in matches:
            when = ""
            try:
                when = m.date.strftime("%d.%m %H:%M") + " "
            except Exception:  # noqa: BLE001, S110 — дата может быть str
                pass
            res = "победа" if m.result == "win" else "поражение"
            delta = f" ({m.elo_change:+d} ELO)" if m.elo_change else ""
            opp = _esc(truncate(m.opponent_team_name or "?", 30))
            body.append(f"• {when}vs {opp} — {res}{delta}")
    elif matches is not None:
        body += ["", muted("Матчей пока нет — сыграй первый!")]

    result = render_result(
        title="Турниры",
        body=body or "Нет данных.",
        kind="info",
        actions=actions,
        ephemeral=True,
        capabilities=caps,
        footer="Составы и запись — через /team и карточки турниров.",
    )
    return result.view


async def _section_balance(interaction: discord.Interaction):
    """Баланс: наличные + сейф + итого. DB-сбой → unknown."""
    from storage.user_balance_store import user_balance_store
    from storage.user_bank_store import user_bank_store

    guild_id = interaction.guild_id
    user_id = interaction.user.id
    try:
        cash = await user_balance_store.get_balance(guild_id, user_id)
        safe = await user_bank_store.get_bank_balance(guild_id, user_id)
    except Exception:
        logger.exception(
            "player_hub balance read failed guild=%s user=%s",
            guild_id, user_id,
        )
        raise HubSectionError(
            "balance_read_failed",
            "Не удалось загрузить баланс. Попробуй ещё раз.",
            retryable=True,
        )
    caps = await capabilities_for(guild_id)
    result = render_result(
        title="Баланс",
        body=[
            f"Наличные: {money(cash)}",
            f"В сейфе: {money(safe)}",
            f"Всего: {money(cash + safe)}",
        ],
        kind="info",
        ephemeral=True,
        capabilities=caps,
        footer="Переводы и сейф — /economy, магазин — /shop.",
    )
    return result.view


async def _section_daily(interaction: discord.Interaction):
    """Награда: read-only статус + явная кнопка «Получить».

    Открытие раздела НИЧЕГО не начисляет — claim только по
    ``phub:daily:claim`` через тот же атомарный
    ``claim_daily_bonus``, что и /daily. Результат — ephemeral:
    Hub не создаёт второй публичный reward post."""
    guild_id = interaction.guild_id
    user_id = interaction.user.id
    caps = await capabilities_for(guild_id)

    try:
        status = await get_daily_status(guild_id, user_id)
    except Exception:
        logger.exception(
            "player_hub daily status failed guild=%s user=%s",
            guild_id, user_id,
        )
        status = None

    if status is None:
        result = render_result(
            title="Ежедневная награда",
            body="Не удалось проверить статус награды. Попробуй позже.",
            kind="warning",
            ephemeral=True,
            capabilities=caps,
        )
        return result.view

    if status.claimable:
        body = [
            "Награда доступна — получи её сейчас.",
            (
                f"Текущая серия: **{status.streak}** "
                f"{plural(status.streak, 'день', 'дня', 'дней')}"
            ),
        ]
        actions = [
            UiAction(
                label="Получить награду",
                custom_id=section_custom_id("daily", "claim"),
                style="success",
            )
        ]
        kind = "success"
        footer = "Начисление — одной транзакцией, как у /daily."
    else:
        body = [
            "Награда уже получена.",
            (
                f"Серия: **{status.streak}** "
                f"{plural(status.streak, 'день', 'дня', 'дней')}"
            ),
            f"Следующая — {dt(status.next_available_ts)}",
        ]
        actions = [
            UiAction(
                label="Получить награду",
                custom_id=section_custom_id("daily", "claim"),
                style="success",
                disabled=True,
                reason="кулдаун 12 часов",
            )
        ]
        kind = "info"
        footer = None

    result = render_result(
        title="Ежедневная награда",
        body=body,
        kind=kind,
        actions=actions,
        footer=footer,
        ephemeral=True,
        capabilities=caps,
    )
    return result.view


async def _section_rating(interaction: discord.Interaction):
    """Рейтинг: топ-5 ELO + свои показатели. Полная таблица — /top."""
    from storage.player_stats_store import player_stats_store

    guild_id = interaction.guild_id
    user_id = interaction.user.id
    caps = await capabilities_for(guild_id)

    try:
        top = await player_stats_store.get_leaderboard(guild_id, 1, 5)
    except Exception:
        logger.exception("player_hub rating read failed guild=%s",
                         guild_id)
        raise HubSectionError(
            "rating_read_failed",
            "Не удалось загрузить рейтинг. Попробуй позже.",
            retryable=True,
        )

    body: list[str] = ["**Топ-5 по ELO**"] if top else ["Пока никто не сыграл матчей."]
    medals = ("🥇", "🥈", "🥉", "4.", "5.")
    for i, p in enumerate(top):
        body.append(
            f"{medals[i]} {_esc(truncate(p.name or '—', 24))} — "
            f"**{p.elo}** ELO"
        )

    try:
        stats = await player_stats_store.get(guild_id, user_id)
    except Exception:  # noqa: BLE001 — личная статистика опциональна
        stats = None
    if stats is not None and stats.games > 0:
        body += [
            "",
            (
                f"Твой ELO: **{stats.elo}** · Матчей: {stats.games} · "
                f"Побед: {stats.wins}"
            ),
        ]
    elif stats is not None:
        body += ["", muted("У тебя пока нет сыгранных матчей.")]

    result = render_result(
        title="Рейтинг",
        body=body,
        kind="info",
        ephemeral=True,
        capabilities=caps,
        footer="Полный рейтинг и пагинация — команда /top.",
    )
    return result.view


async def _section_shop(interaction: discord.Interaction):
    """Магазин — существующий Shop 2.0 (каталог, REP/coins, цены из
    source; покупки — по существующим transaction/confirmation)."""
    from views.shop2_view import build_main_view

    return await build_main_view(interaction.guild_id, interaction.user.id)


async def _section_inventory(interaction: discord.Interaction):
    """Инвентарь — существующий Inventory 2.0."""
    from views.inventory2_view import build_inventory_view

    return await build_inventory_view(
        interaction.guild_id, interaction.user.id
    )


async def _section_games(interaction: discord.Interaction):
    """Развлечения — существующее меню мини-игр (только реально
    доступные игры; скрытые/disabled не показываются самим меню)."""
    from views.games_view import GamesMainView

    return GamesMainView(interaction.user.id, interaction.guild_id)


_SECTION_BUILDERS: dict[
    str, Callable[[discord.Interaction], Awaitable[object]]
] = {
    "profile": _section_profile,
    "team": _section_team,
    "tournaments": _section_tournaments,
    "balance": _section_balance,
    "daily": _section_daily,
    "shop": _section_shop,
    "rating": _section_rating,
    "inventory": _section_inventory,
    "games": _section_games,
}


# ---------------------------------------------------------------------------
# Действия callback'ов
# ---------------------------------------------------------------------------


def _is_ephemeral_message(message) -> bool:
    flags = getattr(message, "flags", None)
    return bool(getattr(flags, "ephemeral", False))


async def _ephemeral_text(interaction: discord.Interaction,
                          text: str) -> None:
    kwargs = {"ephemeral": True,
              "allowed_mentions": discord.AllowedMentions.none()}
    if interaction.response.is_done():
        await interaction.followup.send(text, **kwargs)
    else:
        await interaction.response.send_message(text, **kwargs)


async def _send_menu(interaction: discord.Interaction) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    await interaction.followup.send(
        view=build_menu_view(),
        ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none(),
    )


async def _open_section(interaction: discord.Interaction,
                        section: str) -> None:
    builder = _SECTION_BUILDERS.get(section)
    if builder is None:
        await _ephemeral_text(interaction, "Неизвестный раздел.")
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        view = await builder(interaction)
    except HubSectionError as exc:
        await respond(
            interaction,
            error_result(
                UiError(
                    code=exc.code,
                    text=exc.text,
                    severity=exc.severity,
                    retryable=exc.retryable,
                )
            ),
        )
        return
    except Exception:
        logger.exception(
            "player_hub section %s failed guild=%s user=%s",
            section, interaction.guild_id, interaction.user.id,
        )
        await respond(
            interaction,
            error_result(
                UiError(
                    code="section_failed",
                    text="Не удалось открыть раздел. Попробуй ещё раз.",
                    retryable=True,
                )
            ),
        )
        return
    _append_back_row(view)
    try:
        await interaction.followup.send(
            view=view,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except Exception:
        logger.exception("player_hub section send failed %s", section)


async def _claim_daily(interaction: discord.Interaction) -> None:
    """«Получить награду»: существующая атомарная транзакция
    ``claim_daily_bonus``. Результат — только ephemeral."""
    from storage.daily_bonus import claim_daily_bonus

    guild_id = interaction.guild_id
    user_id = interaction.user.id
    await interaction.response.defer(ephemeral=True, thinking=True)

    try:
        claim = await claim_daily_bonus(guild_id, user_id)
    except Exception:
        logger.exception(
            "player_hub daily claim failed guild=%s user=%s",
            guild_id, user_id,
        )
        await respond(
            interaction,
            error_result(
                UiError(
                    code="daily_failed",
                    text=(
                        "Не удалось подтвердить получение награды. "
                        "Проверь баланс через раздел «Баланс» — повторная "
                        "попытка безопасна: кулдаун не позволит получить "
                        "награду дважды."
                    ),
                    retryable=False,
                )
            ),
        )
        return

    if not claim.granted:
        await respond(
            interaction,
            error_result(
                UiError(
                    code="daily_cooldown",
                    text=(
                        "Награда уже получена.\n"
                        f"Следующая — {dt(claim.next_available_ts)}"
                    ),
                    severity="info",
                ),
                ephemeral=True,
            ),
        )
        return

    fire = " 🔥" if claim.streak >= 3 else ""
    await respond(
        interaction,
        render_result(
            title="Награда получена",
            body=[
                f"Получено: {money(claim.reward)}",
                (
                    f"Серия: **{claim.streak}** "
                    f"{plural(claim.streak, 'день', 'дня', 'дней')}{fire}"
                ),
                f"Баланс: {money(claim.balance)}",
            ],
            kind="success",
            footer=(
                "Следующая награда — "
                f"{dt(claim.next_available_ts)}"
            ),
            ephemeral=True,
        ),
    )


async def handle_action(
    interaction: discord.Interaction, section: str, action: str
) -> None:
    """Единый dispatch для всех ``phub:*`` кнопок.

    Порядок проверок (каждый callback — авторитетная точка):
    1. guild context + allowlist;
    2. публичное сообщение → binding + version (stale panel reject);
    3. ``ensure_panel_enabled`` — feature flag + allowlist,
       деактивация опубликованной карточки при OFF (F-4);
    4. ACK ephemeral thinking → секция/действие.
    """
    guild_id = interaction.guild_id
    if guild_id is None:
        await _ephemeral_text(
            interaction, "Игровой центр работает только на сервере.")
        return
    import config

    if not config.guild_allowed(guild_id):
        await _ephemeral_text(
            interaction, "Игровой центр недоступен на этом сервере.")
        return

    message = interaction.message
    public = message is not None and not _is_ephemeral_message(message)

    if public:
        # Публичная карточка обязана быть актуальной привязкой:
        # stale/чужая/не-bound панель не выполняет действий.
        try:
            binding = await ui_bindings_store.get_by_message(
                guild_id,
                message.channel.id,
                message.id,
            )
            current = await ui_bindings_store.current_version(
                guild_id, HUB_KIND
            )
        except Exception:
            logger.exception("player_hub binding check failed")
            binding, current = None, -1
        if (
            binding is None
            or binding.get("kind") != HUB_KIND
            or int(binding.get("version", -1)) != int(current)
        ):
            await _ephemeral_text(
                interaction,
                "Эта панель устарела — используй актуальную карточку "
                "«Игровой центр».",
            )
            return

    # F-2/F-4: флаг проверяется в каждом callback; публичная
    # карточка при OFF переходит в disabled-state (edit),
    # ephemeral — ephemeral-ответ.
    if not await ensure_panel_enabled(
        interaction, FLAG_PLAYER_HUB, mode="edit"
    ):
        return

    if action == "open" and section == "menu":
        await _send_menu(interaction)
        return
    if action == "claim" and section == "daily":
        await _claim_daily(interaction)
        return
    if action == "open" and section in _SECTION_KEYS:
        await _open_section(interaction, section)
        return

    await _ephemeral_text(interaction, "Неизвестное действие панели.")


# ---------------------------------------------------------------------------
# Публикация / статус / repair (вызывается admin-командами;
# live Discord-операции — только после разрешения владельца)
# ---------------------------------------------------------------------------


async def _fetch_bound_message(
    bot: discord.Client, guild: discord.Guild, binding: dict
):
    """Найти сообщение привязанной панели. Возвращает
    (message|None, status): status = ok|missing|forbidden|unknown."""
    try:
        channel = guild.get_channel(int(binding["channel_id"]))
        if channel is None:
            channel = await guild.fetch_channel(int(binding["channel_id"]))
        message = await channel.fetch_message(int(binding["message_id"]))
        return message, "ok"
    except discord.NotFound:
        return None, "missing"
    except discord.Forbidden:
        return None, "forbidden"
    except Exception:
        logger.exception("player_hub bound message fetch failed")
        return None, "unknown"


async def publish_panel(
    bot: discord.Client,
    guild: discord.Guild,
    channel: discord.TextChannel,
) -> dict:
    """Опубликовать/обновить публичную карточку в канале.

    Идемпотентно: если binding существует и сообщение живо —
    редактируется на месте (без новой публикации). Если сообщение
    удалено — отправляется новое и binding обновляется (version++),
    старые копии панели становятся stale.

    Требует включённый флаг и разрешённый guild — иначе отказ без
    побочных эффектов.
    """
    if not await hub_enabled(guild.id):
        return {"ok": False, "error": "flag_off"}
    if not config_guild_allowed(guild.id):
        return {"ok": False, "error": "guild_not_allowed"}

    view = build_panel_view()
    binding = await ui_bindings_store.latest(guild.id, HUB_KIND)

    if binding is not None:
        message, status = await _fetch_bound_message(bot, guild, binding)
        if status == "ok" and message is not None:
            try:
                await message.edit(
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException as exc:
                return {"ok": False, "error": f"edit_failed:{exc.status}"}
            return {
                "ok": True,
                "action": "updated",
                "message_id": message.id,
                "channel_id": message.channel.id,
                "version": binding.get("version"),
            }
        if status in ("forbidden", "unknown"):
            # 403/429/timeout ≠ NotFound: не публикуем дубль.
            return {"ok": False, "error": f"fetch_{status}"}
        # missing → старая карточка удалена: шлём новую ниже.

    try:
        message = await channel.send(
            view=view,
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except discord.HTTPException as exc:
        return {"ok": False, "error": f"send_failed:{exc.status}"}
    version = await ui_bindings_store.upsert(
        guild.id, HUB_KIND, channel.id, message.id
    )
    return {
        "ok": True,
        "action": "published",
        "message_id": message.id,
        "channel_id": channel.id,
        "version": version,
    }


def config_guild_allowed(guild_id: int | None) -> bool:
    import config

    return bool(config.guild_allowed(guild_id))


async def check_panel_message(
    bot: discord.Client, guild: discord.Guild
) -> dict:
    """Полный статус: binding + реальное сообщение."""
    binding = await ui_bindings_store.latest(guild.id, HUB_KIND)
    if binding is None:
        return {"bound": False, "message": "none"}
    _message, status = await _fetch_bound_message(bot, guild, binding)
    return {
        "bound": True,
        "binding": binding,
        "message_status": status,
        "message_id": binding.get("message_id"),
        "channel_id": binding.get("channel_id"),
        "version": binding.get("version"),
    }


async def repair_panel(
    bot: discord.Client, guild: discord.Guild
) -> dict:
    """Восстановить панель по binding registry.

    - сообщение живо → редактируется (refresh);
    - сообщение удалено (NotFound) → отправляется новое в тот же
      канал + upsert (version++), старые копии → stale;
    - binding отсутствует → published через publish_panel в
      настроенный/переданный канал не входит — вернуть no_binding.
    """
    binding = await ui_bindings_store.latest(guild.id, HUB_KIND)
    if binding is None:
        return {"ok": False, "error": "no_binding"}
    message, status = await _fetch_bound_message(bot, guild, binding)
    if status == "ok" and message is not None:
        view = build_panel_view()
        try:
            await message.edit(
                view=view,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException as exc:
            return {"ok": False, "error": f"edit_failed:{exc.status}"}
        return {"ok": True, "action": "refreshed",
                "message_id": message.id}
    if status in ("forbidden", "unknown"):
        return {"ok": False, "error": f"fetch_{status}"}
    # missing → перепубликация в привязанный канал.
    channel = None
    try:
        channel = guild.get_channel(int(binding["channel_id"]))
        if channel is None:
            channel = await guild.fetch_channel(int(binding["channel_id"]))
    except Exception:  # noqa: BLE001 — канал недоступен → ошибка выше
        channel = None
    if channel is None or not hasattr(channel, "send"):
        return {"ok": False, "error": "channel_unavailable"}
    return await publish_panel(bot, guild, channel)


async def resolve_panel_channel(
    interaction: discord.Interaction,
    channel: discord.TextChannel | None = None,
) -> discord.TextChannel | None:
    """Канал для публикации: явный параметр → привязанный канал →
    discord.player_hub_channel_id (если зарегистрирован) → None."""
    if channel is not None:
        return channel
    guild = interaction.guild
    if guild is None:
        return None
    binding = await ui_bindings_store.latest(guild.id, HUB_KIND)
    if binding is not None:
        ch = guild.get_channel(int(binding["channel_id"]))
        if ch is not None:
            return ch
    from services.discord_cfg import channel_id as _cid

    cid = _cid(guild.id, "discord.player_hub_channel_id", 0)
    if cid:
        ch = guild.get_channel(int(cid))
        if ch is not None:
            return ch
    return None
