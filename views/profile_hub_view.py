"""Profile Hub 4.0 — единая точка входа в профиль игрока.

Social First, Competitive Second. Шесть разделов:

1. ``main``       — социальная карточка (аватар, тег, описание,
                    репутация, супруг, ДР, команда, срок на сервере,
                    приглашения, компактный ранг/ELO/SR/уровень);
2. ``stats``      — ELO, SR, победы, матчи, K/D, XP, уровень, серии;
3. ``history``    — пагинированная история матчей (Classic,
                    Ультиматум, BR-участие);
4. ``ff``         — привязанный Free Fire аккаунт и кэш API-статистики;
5. ``collection`` — policy-allowed предметы инвентаря;
6. ``settings``   — редактируемые поля профиля (только владельцу).

Авторизация: публичные разделы видны всем; ``settings`` и любые
FF-действия (привязка/обновление/отвязка) — только владельцу
профиля (``interaction.user.id == user_id``). Проверка выполняется
на каждом callback — посторонний не получит доступ к приватным
данным и не сможет управлять чужой привязкой.

Вью — in-memory LayoutView (как FreeFireProfileView/HallOfFameView):
состояние (раздел/страница/кэши разделов) живёт в объекте View;
custom_id кнопок кодируют guild/user/section/page для диагностики.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import discord
from discord.utils import escape_markdown

from services import profile_hub
from utils.design.components import btn
from utils.design.emojis import emoji_component, rz_em
from utils.design.formatters import muted, num, plural

logger = logging.getLogger(__name__)

VIEW_TIMEOUT: float | None = None  # живёт до рестарта, как HOF/FF views

_UID_RE = re.compile(r"^\d{5,15}$")
_REGIONS = {"ru", "sg", "ind", "br", "bd", "id", "th", "tw", "us"}


def _esc(text) -> str:
    return (
        escape_markdown(str(text))
        .replace("<", "\\<")
        .replace(">", "\\>")
    )


def _fmt_delta(delta) -> str:
    try:
        d = int(delta or 0)
    except (TypeError, ValueError):
        return "0"
    if d > 0:
        return f"+{d}"
    if d < 0:
        return f"−{abs(d)}"
    return "0"


def _fmt_ratio(value) -> str:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return "—"
    if f == int(f):
        return str(int(f))
    return f"{f:.2f}".rstrip("0").rstrip(".")


def _xp_bar(xp, xp_next) -> str:
    try:
        xp_f = float(xp or 0)
        nxt_f = float(xp_next or 0)
    except (TypeError, ValueError):
        xp_f, nxt_f = 0.0, 0.0
    if nxt_f <= 0:
        return "▰" * 10
    frac = min(1.0, max(0.0, xp_f / nxt_f))
    filled = round(frac * 10)
    return "▰" * filled + "▱" * (10 - filled)


def _public_birthday(raw) -> str:
    """Публичный формат ДР: только день.месяц — год и возраст
    не раскрываются на публичной карточке."""
    text = str(raw or "").strip()
    if not text:
        return ""
    # «ДД.ММ.ГГГГ» / «ДД-ММ-ГГГГ» → «ДД.ММ»
    parts = re.split(r"[.\-/]", text)
    if len(parts) >= 3 and all(p.isdigit() for p in parts[:3]):
        return f"{parts[0].zfill(2)}.{parts[1].zfill(2)}"
    # «ДД.ММ» уже публичный формат
    if len(parts) == 2 and all(p.isdigit() for p in parts):
        return f"{parts[0].zfill(2)}.{parts[1].zfill(2)}"
    return ""  # неизвестный формат — не публикуем


def _avatar_url(user) -> str | None:
    try:
        avatar = user.display_avatar
        return avatar.url if avatar else None
    except Exception:
        return None


def _tenure_text(joined_at) -> str:
    if joined_at is None:
        return ""
    try:
        return f"<t:{int(joined_at.timestamp())}:f>"
    except Exception:
        return ""


def _rank_line(data: dict[str, Any]) -> str:
    """Компактный игровой блок: ранг · уровень · ELO · SR."""
    from utils.ranks import rank_emoji_key, rank_name

    try:
        level = int(data.get("level") or 1)
    except (TypeError, ValueError):
        level = 1
    rank = rank_name(level)
    emoji = rz_em(rank_emoji_key(level)) or ""
    return (
        f"{emoji} **{_esc(rank)}** · Ур. {level} · "
        f"**{num(data.get('elo', 0))} ELO** · "
        f"{_fmt_ratio(data.get('skill_rating', 0))} SR"
    )


def _streak(streak: int) -> str:
    try:
        s = int(streak or 0)
    except (TypeError, ValueError):
        return "—"
    if s > 0:
        return f"{s} {plural(s, 'победа', 'победы', 'побед')}"
    if s < 0:
        n = abs(s)
        return f"{n} {plural(n, 'поражение', 'поражения', 'поражений')}"
    return "—"


# ---------------------------------------------------------------------------
# Текстовые блоки разделов
# ---------------------------------------------------------------------------


def _section_main(data: dict[str, Any]) -> list[str]:
    """Социальная карточка: только реально существующие данные."""
    lines: list[str] = [f"## {_esc(data.get('name') or 'Игрок')}"]
    if data.get("server_tag"):
        lines[0] += " · тег r!z3"

    personal: list[str] = []
    description = (data.get("description") or "").strip()
    if description:
        personal.append(_esc(description))
    birthday = _public_birthday(data.get("birthday"))
    if birthday:
        personal.append(f"{rz_em('cake') or '🎂'} {_esc(birthday)}")
    partner = (data.get("partner") or "").strip()
    if partner:
        personal.append(f"{rz_em('ring') or '💍'} {_esc(partner)}")
    team = (data.get("team_name") or "").strip()
    if team:
        personal.append(f"{rz_em('group') or '👪'} {_esc(team)}")
    tenure = _tenure_text(data.get("joined_at"))
    if tenure:
        personal.append(f"{rz_em('online') or '🟢'} на сервере с {tenure}")
    if personal:
        lines.append("")
        lines.extend(personal)

    lines.append("")
    lines.append(_rank_line(data))

    inv = data.get("invites") or {}
    invited = int(inv.get("invited") or 0)
    rewarded = int(inv.get("rewarded") or 0)
    social = [
        f"{rz_em('rep') or '🌟'} Репутация: **{num(data.get('reputation', 0))}**"
    ]
    if invited or rewarded:
        social.append(
            f"{rz_em('invite') or '📩'} Приглашения: **{invited}** · "
            f"подтверждено **{rewarded}**"
        )
    lines.append("")
    lines.append(" · ".join(social))
    return lines


def _section_stats(data: dict[str, Any]) -> list[str]:
    matches = int(data.get("matches") or 0)
    wins = int(data.get("wins") or 0)
    losses = int(data.get("losses") or 0)
    wr = data.get("winrate") or 0.0

    lines = [
        "## Статистика",
        "",
        _rank_line(data),
        "",
        f"**ELO:** {num(data.get('elo', 0))} (`{_fmt_delta(data.get('last_elo_change'))}`)",
        (
            f"**XP:** {num(data.get('xp', 0))} / "
            f"{num(data.get('xp_to_next_level', 0))} · "
            f"{_xp_bar(data.get('xp'), data.get('xp_to_next_level'))}"
        ),
        "",
        (
            f"Матчи: **{num(matches)}** · Победы: **{num(wins)}** · "
            f"Поражения: **{num(losses)}** · WR: **{_fmt_ratio(wr)}%**"
        ),
        (
            f"Убийства: **{num(data.get('kills', 0))}** · "
            f"Смерти: **{num(data.get('deaths', 0))}** · "
            f"K/D: **{_fmt_ratio(data.get('kd', 0))}** · "
            f"AVG Kills: **{_fmt_ratio(data.get('avg_kills', 0))}**"
        ),
        (
            f"Skill Rating: **{_fmt_ratio(data.get('skill_rating', 0))}** · "
            f"Финалы: **{num(data.get('finals', 0))}**"
        ),
        (
            f"Серия: **{_streak(data.get('current_streak', 0))}** · "
            f"Лучшая победная: **{num(data.get('best_win_streak', 0))}** · "
            f"Серия поражений: **{num(data.get('best_loss_streak', 0))}**"
        ),
    ]

    ult_matches = int(data.get("ult_matches") or 0)
    if ult_matches:
        ult_wins = int(data.get("ult_wins") or 0)
        lines += [
            "",
            (
                f"{rz_em('match') or '⚔️'} **Ультиматум (Соло):** "
                f"ELO {num(data.get('ult_elo', 1000))} · "
                f"{num(ult_matches)} {plural(ult_matches, 'дуэль', 'дуэли', 'дуэлей')} · "
                f"побед {num(ult_wins)}"
            ),
        ]
    return lines


def _history_line(e: dict[str, Any]) -> str:
    kind = e.get("kind")
    result = e.get("result")
    icon = "✅" if result == "win" else ("❌" if result == "loss" else "•")
    mtype = _esc(e.get("type") or "Матч")

    date_text = ""
    date = e.get("date")
    if date:
        try:
            if hasattr(date, "timestamp"):
                date_text = f"<t:{int(date.timestamp())}:d>"
            elif isinstance(date, str):
                from datetime import datetime

                ts = datetime.fromisoformat(
                    date.replace("Z", "+00:00")
                ).timestamp()
                date_text = f"<t:{int(ts)}:d>"
        except Exception:
            date_text = ""

    place = e.get("place")
    place_text = f"#{place}" if isinstance(place, int) else ""
    detail = ""
    if kind == "classic":
        detail = (
            f"{_esc(e.get('team') or '?')} vs "
            f"{_esc(e.get('opponent') or '?')} · "
            f"{e.get('kills')}/{e.get('deaths')} K/D"
        )
    elif kind == "br" and place is not None:
        detail = f"место #{place}"

    head = f"{icon} {mtype}"
    parts = [head]
    if date_text:
        parts.append(date_text)
    if place_text:
        parts.append(place_text)
    if detail:
        parts.append(detail)
    if kind != "br":
        delta = e.get("elo_change") or 0
        if delta:
            parts.append(f"ELO {_fmt_delta(delta)}")
    return " · ".join(parts)


def _section_history_text(entries, page: int, pages: int, total: int) -> str:
    if not entries:
        return "## История\n\nМатчей пока нет — сыграй первый турнир!"
    lines = ["## История", ""]
    lines.extend(_history_line(e) for e in entries)
    lines += ["", muted(f"Страница {page}/{pages} · записей: {total}")]
    return "\n".join(lines)


def _section_collection_text(entries, page: int, pages: int,
                             total: int) -> str:
    lines = ["## Коллекция", ""]
    if not entries:
        lines.append("Предметов пока нет — загляни в магазин `/shop`.")
        return "\n".join(lines)
    for e in entries:
        rarity = e.get("rarity") or "basic"
        icon = rz_em(f"shop_{rarity}") or ""
        name = _esc(e.get("name") or e.get("item_id"))
        equipped = " · экипировано" if e.get("equipped") else ""
        lines.append(f"{icon} **{name}**{equipped}")
    lines += ["", muted(f"Страница {page}/{pages} · предметов: {total}")]
    return "\n".join(lines)


def _section_ff(data: dict[str, Any]) -> tuple[str, list[discord.ui.Button]]:
    """Free Fire раздел → (markdown, кнопки действий владельца)."""
    link = data.get("ff_link")
    gid, uid = data.get("guild_id"), data.get("user_id")
    is_owner = bool(data.get("is_owner"))
    buttons: list[discord.ui.Button] = []

    if not link:
        text = (
            "## Free Fire\n\n"
            "Free Fire аккаунт не привязан.\n"
            "Владелец профиля может привязать UID ниже; "
            "также работают команды `/ff info` и `/ff stats`."
        )
        if is_owner:
            buttons.append(
                btn(
                    "Привязать UID",
                    style="primary",
                    custom_id=f"phub:{gid}:{uid}:fflink",
                    emoji=emoji_component("link"),
                )
            )
        return text, buttons

    ff_uid = str(link.get("ff_uid") or "")
    region = str(link.get("region") or "ru")
    summary = profile_hub.ff_snapshot_summary(link)

    lines = ["## Free Fire", "", f"UID `{ff_uid}` · регион {region.upper()}"]
    if summary.get("nickname"):
        lines.append(f"Ник: **{_esc(summary['nickname'])}**")
    rank_bits = []
    if summary.get("cs_rank"):
        rank_bits.append(f"CS: {_esc(summary['cs_rank'])}")
    if summary.get("br_rank"):
        rank_bits.append(f"BR: {_esc(summary['br_rank'])}")
    if rank_bits:
        lines.append(" · ".join(rank_bits))
    stat_bits = []
    if summary.get("br_games") is not None:
        stat_bits.append(f"BR игр: {num(summary['br_games'])}")
    if summary.get("br_wins") is not None:
        stat_bits.append(f"побед: {num(summary['br_wins'])}")
    if summary.get("br_kd") is not None:
        stat_bits.append(f"K/D: {_fmt_ratio(summary['br_kd'])}")
    if stat_bits:
        lines.append(" · ".join(stat_bits))

    fetched = link.get("fetched_at")
    try:
        if fetched:
            lines.append(
                muted(
                    f"обновлено <t:{int(float(fetched))}:R>"
                    + (" · данные устарели" if summary.get("stale") else "")
                )
            )
        elif summary.get("stale"):
            lines.append(muted("данные ещё не загружались"))
    except (TypeError, ValueError):
        pass

    if is_owner:
        buttons.extend(
            [
                btn(
                    "Обновить",
                    style="primary",
                    custom_id=f"phub:{gid}:{uid}:ffrefresh",
                    emoji=emoji_component("time"),
                ),
                btn(
                    "Сменить UID",
                    style="secondary",
                    custom_id=f"phub:{gid}:{uid}:fflink",
                    emoji=emoji_component("link"),
                ),
                btn(
                    "Отвязать",
                    style="danger",
                    custom_id=f"phub:{gid}:{uid}:ffunlink",
                    emoji=emoji_component("cross"),
                ),
            ]
        )
    return "\n".join(lines), buttons


def _section_settings(data: dict[str, Any]) -> str:
    return "\n".join(
        [
            "## Настройки профиля",
            "",
            "Эти поля видны всем в разделе «Основное».",
            "",
            f"**Описание:** {_esc((data.get('description') or '').strip() or '—')}",
            f"**День рождения:** {_esc((data.get('birthday') or '').strip() or '—')}",
            "",
            muted(
                "Изменить: `/player set bio <текст>` и "
                "`/player set birthday <ДД.ММ.ГГГГ>` — раз в 7 дней."
            ),
        ]
    )


def _chunk(text: str, limit: int = 1900) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    while text:
        cut = text.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return chunks or [""]


# ---------------------------------------------------------------------------
# View
# ---------------------------------------------------------------------------


class ProfileHubView(discord.ui.LayoutView):
    """Интерактивный хаб профиля (CV2, in-memory)."""

    def __init__(
        self,
        *,
        guild_id: int,
        user_id: int,
        invoker_id: int,
        section: str = "main",
        page: int = 1,
        data: dict[str, Any],
        user=None,
        timeout: float | None = VIEW_TIMEOUT,
    ) -> None:
        super().__init__(timeout=timeout)
        self.guild_id = guild_id
        self.user_id = user_id
        self.invoker_id = invoker_id
        self.section = section if section in profile_hub.SECTION_KEYS else "main"
        self.page = max(1, int(page or 1))
        self._data = data
        self._user = user
        self._history_cache: tuple[list[dict], int, int] | None = None
        self._collection_cache: tuple[list[dict], int, int] | None = None
        # Сериализует конкурентные callback'и — состояние
        # section/page/caches не должно гоняться между
        # одновременными взаимодействиями.
        self._lock = asyncio.Lock()
        self._render()

    # ------------------------------------------------------------- auth

    def _is_owner(self, interaction: discord.Interaction) -> bool:
        return int(interaction.user.id) == int(self.user_id)

    def _is_invoker(self, interaction: discord.Interaction) -> bool:
        return int(interaction.user.id) == int(self.invoker_id)

    def _guild_ok(self, interaction: discord.Interaction) -> bool:
        """Callback валиден только в том же guild, что и карточка."""
        return int(getattr(interaction, "guild_id", 0) or 0) == int(
            self.guild_id
        )

    async def _deny(self, interaction: discord.Interaction,
                    text: str) -> None:
        try:
            await interaction.response.send_message(text, ephemeral=True)
        except Exception:
            pass

    # ------------------------------------------------------------- render

    def _render(self) -> None:
        data = self._data or {}
        self.clear_items()
        container = discord.ui.Container()

        name = _esc(data.get("name") or "Игрок")
        avatar = _avatar_url(self._user)
        section_items = self._section_items(data)

        items: list[discord.ui.Item] = []
        header = f"> ### {name} · Профиль"
        first = section_items[0] if section_items else None
        if avatar and isinstance(first, discord.ui.TextDisplay):
            items.append(
                discord.ui.Section(
                    discord.ui.TextDisplay(
                        content=header + "\n" + first.content
                    ),
                    accessory=discord.ui.Thumbnail(media=avatar),
                )
            )
            section_items = section_items[1:]
        else:
            items.append(discord.ui.TextDisplay(content=header))
        items.extend(section_items)
        items.append(discord.ui.Separator())

        for item in self._fit(items):
            container.add_item(item)

        # Навигация: select разделов + пагинация (для history/collection)
        # + действия FF (внутри section items уже добавлены кнопки).
        nav_rows = self._nav_rows(data)
        for row in nav_rows:
            container.add_item(row)

        self.add_item(container)

    def _fit(self, items: list[discord.ui.Item]) -> list[discord.ui.Item]:
        """Уложиться в лимит детей Container (≤9 до навигации)."""
        while len(items) > 9:
            merged = False
            for i in range(len(items) - 1):
                a, b = items[i], items[i + 1]
                if (
                    isinstance(a, discord.ui.TextDisplay)
                    and isinstance(b, discord.ui.TextDisplay)
                    and len(a.content) + len(b.content) + 1 <= 2000
                ):
                    items[i : i + 2] = [
                        discord.ui.TextDisplay(
                            content=a.content + "\n" + b.content
                        )
                    ]
                    merged = True
                    break
                if isinstance(a, discord.ui.Separator):
                    items.pop(i)
                    merged = True
                    break
            if not merged:
                for i in range(len(items) - 1, -1, -1):
                    if not isinstance(items[i], discord.ui.ActionRow):
                        items.pop(i)
                        break
                else:
                    break
        return items

    def _section_items(self, data: dict[str, Any]) -> list[discord.ui.Item]:
        sec = self.section
        extra_rows: list[discord.ui.ActionRow] = []

        if sec == "history":
            text = _section_history_text(*self._history_tuple())
        elif sec == "collection":
            text = _section_collection_text(*self._collection_tuple())
        elif sec == "ff":
            text, ff_buttons = _section_ff(data)
            for i in range(0, len(ff_buttons), 5):
                row = discord.ui.ActionRow()
                for b in ff_buttons[i : i + 5]:
                    b.callback = self._on_ff_button
                    row.add_item(b)
                extra_rows.append(row)
        elif sec == "stats":
            text = "\n".join(_section_stats(data))
        elif sec == "settings":
            text = _section_settings(data)
        else:
            text = "\n".join(_section_main(data))

        items: list[discord.ui.Item] = [
            discord.ui.TextDisplay(content=c) for c in _chunk(text)
        ]
        items.extend(extra_rows)
        return items

    def _history_tuple(self):
        if self._history_cache is None:
            return [], self.page, 1, 0
        entries, pages, total = self._history_cache
        return entries, self.page, pages, total

    def _collection_tuple(self):
        if self._collection_cache is None:
            return [], self.page, 1, 0
        entries, pages, total = self._collection_cache
        return entries, self.page, pages, total

    def _nav_rows(self, data: dict[str, Any]) -> list[discord.ui.ActionRow]:
        rows: list[discord.ui.ActionRow] = []

        # Строка 1: пагинация (только для постраничных разделов)
        if self.section in ("history", "collection"):
            if self.section == "history":
                pages = self._history_cache[1] if self._history_cache else 1
            else:
                pages = self._collection_cache[1] if self._collection_cache else 1
            row = discord.ui.ActionRow()
            prev_btn = discord.ui.Button(
                label="Назад",
                style=discord.ButtonStyle.secondary,
                custom_id=(
                    f"phub:{self.guild_id}:{self.user_id}:"
                    f"{self.section}:{self.page - 1}"
                ),
                disabled=self.page <= 1,
                emoji="◀",
            )
            prev_btn.callback = self._on_page
            next_btn = discord.ui.Button(
                label="Вперёд",
                style=discord.ButtonStyle.secondary,
                custom_id=(
                    f"phub:{self.guild_id}:{self.user_id}:"
                    f"{self.section}:{self.page + 1}"
                ),
                disabled=self.page >= pages,
                emoji="▶",
            )
            next_btn.callback = self._on_page
            row.add_item(prev_btn)
            row.add_item(next_btn)
            rows.append(row)

        # Строка 2: переключение разделов — SelectMenu
        select_row = discord.ui.ActionRow()
        select = discord.ui.Select(
            placeholder="Раздел профиля…",
            custom_id=f"phub:{self.guild_id}:{self.user_id}:nav",
            options=[
                discord.SelectOption(
                    label=label,
                    value=key,
                    default=(key == self.section),
                )
                for key, label in profile_hub.SECTIONS
            ],
        )
        select.callback = self._on_section_select
        select_row.add_item(select)
        rows.append(select_row)
        return rows

    # ------------------------------------------------------------- callbacks

    async def _on_section_select(self, interaction: discord.Interaction) -> None:
        # Навигация карточки — только у инициатора и в том же guild.
        if not self._guild_ok(interaction):
            await self._deny(interaction,
                             "Эта карточка принадлежит другому серверу.")
            return
        if not self._is_invoker(interaction):
            await self._deny(
                interaction,
                "Этой карточкой управляет только тот, кто её открыл.")
            return
        value = ""
        try:
            value = interaction.data.get("values", [""])[0]
        except Exception:
            pass
        section = value if value in profile_hub.SECTION_KEYS else "main"
        if section == "settings":
            # Приватный раздел — отдельный ephemeral response,
            # публичная карточка не редактируется.
            if not self._is_owner(interaction):
                await self._deny(
                    interaction,
                    "Настройки профиля доступны только владельцу.")
                return
            await interaction.response.send_message(
                _section_settings(self._data), ephemeral=True)
            return
        async with self._lock:
            self.section = section
            self.page = 1
            await self._load_section(interaction)
            self._render()
            await interaction.response.edit_message(view=self)

    async def _on_page(self, interaction: discord.Interaction) -> None:
        if not self._guild_ok(interaction) or not self._is_invoker(
            interaction
        ):
            await self._deny(interaction,
                             "Этой карточкой управляет только тот, "
                             "кто её открыл.")
            return
        cid = str(interaction.data.get("custom_id") or "")
        try:
            page = int(cid.rsplit(":", 1)[-1])
        except (ValueError, IndexError):
            page = self.page
        async with self._lock:
            self.page = max(1, page)
            await self._load_section(interaction)
            self._render()
            await interaction.response.edit_message(view=self)

    async def _load_section(self, interaction) -> None:
        """Подгрузить данные текущего раздела (history/collection)."""
        if self.section == "history":
            try:
                entries, pages, total = await profile_hub.fetch_history_page(
                    self.guild_id, self.user_id, page=self.page
                )
                self._history_cache = (entries, pages, total)
                self.page = max(1, min(self.page, pages))
            except Exception:
                logger.debug("profile_hub: history load failed",
                             exc_info=True)
                self._history_cache = ([], 1, 0)
                self.page = 1
        elif self.section == "collection":
            try:
                entries, pages, total = (
                    await profile_hub.fetch_collection_entries(
                        self.guild_id, self.user_id, page=self.page
                    )
                )
                self._collection_cache = (entries, pages, total)
                self.page = max(1, min(self.page, pages))
            except Exception:
                logger.debug("profile_hub: collection load failed",
                             exc_info=True)
                self._collection_cache = ([], 1, 0)
                self.page = 1

    async def _load_section_for_build(self) -> None:
        """То же, но без interaction — для первичного рендера."""
        if self.section == "history":
            entries, pages, total = await profile_hub.fetch_history_page(
                self.guild_id, self.user_id, page=self.page
            )
            self._history_cache = (entries, pages, total)
            self.page = max(1, min(self.page, pages))
        elif self.section == "collection":
            entries, pages, total = await profile_hub.fetch_collection_entries(
                self.guild_id, self.user_id, page=self.page
            )
            self._collection_cache = (entries, pages, total)
            self.page = max(1, min(self.page, pages))

    async def _on_ff_button(self, interaction: discord.Interaction) -> None:
        cid = str(interaction.data.get("custom_id") or "")
        action = cid.rsplit(":", 1)[-1]
        await self.handle_ff_action(interaction, action)

    # ------------------------------------------------------------- FF actions

    async def handle_ff_action(
        self, interaction: discord.Interaction, action: str
    ) -> bool:
        """Обработать FF-действие из custom_id ``phub:…:ff*``.

        Возвращает True, если действие распознано (interaction уже
        обработан). Вызывается из views/profile_hub_view.dispatch —
        либо привязывается к кнопкам при рендере.
        """
        if not self._guild_ok(interaction):
            await self._deny(interaction,
                             "Эта карточка принадлежит другому серверу.")
            return True
        if not self._is_owner(interaction):
            await interaction.response.send_message(
                "Эти действия доступны только владельцу профиля.",
                ephemeral=True,
            )
            return True
        if action == "fflink":
            await interaction.response.send_modal(FFLinkModal(self))
            return True
        if action == "ffunlink":
            from storage.ff_links_store import ff_links_store

            try:
                removed = ff_links_store.remove_link(
                    self.guild_id, self.user_id
                )
            except Exception:
                logger.exception("profile_hub: ff unlink failed")
                await self._deny(
                    interaction,
                    "Не удалось удалить привязку — попробуйте позже.")
                return True
            # Карточка должна отразить удаление привязки.
            data = dict(self._data or {})
            data["ff_link"] = None
            async with self._lock:
                self._data = data
                self._render()
                try:
                    await interaction.response.edit_message(view=self)
                except Exception:
                    await interaction.response.send_message(
                        "Привязка Free Fire удалена.", ephemeral=True)
                    return True
            try:
                await interaction.followup.send(
                    "Привязка Free Fire удалена.", ephemeral=True)
            except Exception:
                pass
            return True
        if action == "ffrefresh":
            from storage.ff_cooldowns import (
                ff_info_cooldowns, ff_stats_cooldowns,
            )

            # Те же cooldown'ы, что у /ff info|stats — rate limit API.
            remaining = max(
                ff_info_cooldowns.seconds_left(interaction.user.id),
                ff_stats_cooldowns.seconds_left(interaction.user.id),
            )
            if remaining > 0:
                import time as _time

                ready_at = int(_time.time()) + remaining
                await interaction.response.send_message(
                    f"Обновление доступно через <t:{ready_at}:R>.",
                    ephemeral=True,
                )
                return True
            await interaction.response.defer(ephemeral=True, thinking=True)
            link = await profile_hub.refresh_ff_snapshot(
                self.guild_id, self.user_id
            )
            ff_info_cooldowns.mark_used(interaction.user.id)
            ff_stats_cooldowns.mark_used(interaction.user.id)
            if link is None:
                await interaction.followup.send(
                    "Привязка не найдена.", ephemeral=True
                )
                return True
            # Перерисовать карточку с новыми данными.
            data = dict(self._data or {})
            from storage.ff_links_store import ff_links_store

            fresh = ff_links_store.get_link(self.guild_id, self.user_id)
            if fresh:
                data["ff_link"] = fresh
                data["is_owner"] = True
            self._data = data
            self._render()
            try:
                await interaction.edit_original_response(view=self)
            except Exception:
                logger.debug("profile_hub: ff refresh edit failed",
                             exc_info=True)
            # Честный статус: полный сбой API / частичный сбой /
            # durable-ошибка сохранения не маскируются под
            # «обновлено».
            if link.get("refresh_failed"):
                msg = ("Не удалось обновить данные Free Fire "
                       "(API недоступен) — показан предыдущий кэш.")
            elif link.get("refresh_partial") or link.get("last_errors"):
                msg = ("Данные Free Fire обновлены частично — "
                       "часть запросов к API не удалась.")
            else:
                msg = "Данные Free Fire обновлены."
            await interaction.followup.send(msg, ephemeral=True)
            return True
        return False


# ---------------------------------------------------------------------------
# Построение начального сообщения
# ---------------------------------------------------------------------------


async def build_profile_hub(
    guild: discord.Guild,
    user,
    *,
    invoker_id: int,
    section: str = "main",
    page: int = 1,
) -> ProfileHubView:
    """Собрать хаб профиля: данные + view."""
    data = await profile_hub.collect_hub_data(
        guild, user, viewer_id=invoker_id
    )
    view = ProfileHubView(
        guild_id=guild.id,
        user_id=int(user.id),
        invoker_id=invoker_id,
        section=section,
        page=page,
        data=data,
        user=user,
    )
    if section in ("history", "collection"):
        try:
            await view._load_section_for_build()
        except Exception:
            logger.debug("profile_hub: section preload failed",
                         exc_info=True)
        view._render()
    return view


# ---------------------------------------------------------------------------
# FF привязка — Modal
# ---------------------------------------------------------------------------


class FFLinkModal(discord.ui.Modal, title="Привязка Free Fire UID"):
    """Привязать FF UID к профилю (только владелец профиля)."""

    ff_uid = discord.ui.TextInput(
        label="Free Fire UID (5–15 цифр)",
        placeholder="например, 512345678",
        min_length=5,
        max_length=15,
        required=True,
    )
    region = discord.ui.TextInput(
        label="Регион (ru, sg, ind, br, bd, id, th, tw, us)",
        placeholder="ru",
        min_length=2,
        max_length=3,
        required=False,
        default="ru",
    )

    def __init__(self, hub: ProfileHubView) -> None:
        super().__init__()
        self._hub = hub

    async def on_submit(self, interaction: discord.Interaction) -> None:
        uid = (self.ff_uid.value or "").strip()
        region = (self.region.value or "ru").strip().lower()
        if not _UID_RE.match(uid):
            await interaction.response.send_message(
                "UID должен содержать 5–15 цифр.", ephemeral=True
            )
            return
        if region not in _REGIONS:
            await interaction.response.send_message(
                "Неизвестный регион. Доступны: "
                + ", ".join(sorted(_REGIONS)),
                ephemeral=True,
            )
            return
        # Повторная проверка владельца и guild на submit — modal мог
        # быть открыт до смены прав/переезда на другой сервер.
        if int(getattr(interaction, "guild_id", 0) or 0) != int(
            self._hub.guild_id
        ):
            await interaction.response.send_message(
                "Эта карточка принадлежит другому серверу.",
                ephemeral=True,
            )
            return
        if int(interaction.user.id) != int(self._hub.user_id):
            await interaction.response.send_message(
                "Привязкой может управлять только владелец профиля.",
                ephemeral=True,
            )
            return

        from storage.ff_cooldowns import (
            ff_info_cooldowns, ff_stats_cooldowns,
        )
        from storage.ff_links_store import (
            FFLinksStoreError, ff_links_store,
        )

        # Ошибка durable-записи ≠ успешная привязка.
        try:
            saved = ff_links_store.set_link(
                self._hub.guild_id,
                self._hub.user_id,
                ff_uid=uid,
                region=region,
            )
        except FFLinksStoreError:
            logger.exception("profile_hub: ff link save failed")
            await interaction.response.send_message(
                "Не удалось сохранить привязку — попробуйте позже.",
                ephemeral=True,
            )
            return

        # Тот же API-cooldown, что у кнопки «Обновить» — modal submit
        # не обходит rate limit.
        remaining = max(
            ff_info_cooldowns.seconds_left(interaction.user.id),
            ff_stats_cooldowns.seconds_left(interaction.user.id),
        )
        refreshed = False
        if remaining <= 0:
            try:
                await profile_hub.refresh_ff_snapshot(
                    self._hub.guild_id, self._hub.user_id
                )
                ff_info_cooldowns.mark_used(interaction.user.id)
                ff_stats_cooldowns.mark_used(interaction.user.id)
                refreshed = True
            except Exception:
                logger.debug("profile_hub: ff snapshot refresh failed",
                             exc_info=True)
        fresh = ff_links_store.get_link(
            self._hub.guild_id, self._hub.user_id) or saved
        extra = "" if refreshed or remaining <= 0 else (
            " Данные обновятся позже — API cooldown активен."
        )
        await interaction.response.send_message(
            f"Free Fire UID `{uid}` ({region.upper()}) привязан к профилю."
            + extra,
            ephemeral=True,
        )
