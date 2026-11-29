"""BR Results 2.0 — компактные публичные итоги и ephemeral-карточки карт.

Публичная карточка итогов — Components V2: блок победителя, компактная
таблица с медалями и одна кнопка «Результаты по картам». Просмотр
результатов карты — отдельная ephemeral-карточка с персональной
навигацией (◀ ▶ / Select); текущая карта хранится в custom_id каждой
кнопки — без глобального индекса, пользователи не влияют друг на друга.

Все компоненты — persistent DynamicItem (custom_id привязан к
guild/channel/tournament_id): работают сразу после публикации, для
архивных турниров, после рестарта и при отсутствии активного BR в
канале. Просмотр строго read-only: используется results_snapshot и
сохранённые результаты карт, состояние турнира не изменяется.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord
from discord.utils import escape_markdown

from models.br_tournament import MAP_NAMES_RU, PLACE_POINTS, BRFormat, BRTournamentPhase
from utils.design.constants import MAX_CONTAINER_CHILDREN
from utils.design.containers import chunk_text

if TYPE_CHECKING:
    from models.br_tournament import BRTournament

logger = logging.getLogger(__name__)

# custom_id шаблоны persistent DynamicItem.
T_MAPRES = r"brmapres:(?P<gid>\d+):(?P<cid>\d+):(?P<tid>[^:]+)"
T_MAPNAV = (r"brmapnav:(?P<gid>\d+):(?P<cid>\d+):(?P<tid>[^:]+)"
            r":(?P<mid>\d+):(?P<delta>-?\d+)")
T_MAPSEL = r"brmapsel:(?P<gid>\d+):(?P<cid>\d+):(?P<tid>[^:]+):(?P<mid>\d+)"

_NO_MENTIONS = discord.AllowedMentions.none()


def _brv():
    """Ленивый импорт br_view — избегаем циклического импорта."""
    from views import br_view
    return br_view


def _esc(text) -> str:
    """Экранирование пользовательских строк (имена команд/ников)."""
    return (
        escape_markdown(str(text))
        .replace("<", "\\<")
        .replace(">", "\\>")
    )


def _td(content: str) -> discord.ui.TextDisplay:
    return discord.ui.TextDisplay(content=content)


def _sep() -> discord.ui.Separator:
    return discord.ui.Separator(
        spacing=discord.SeparatorSpacing.small, visible=True)


def _row(*items) -> discord.ui.ActionRow:
    row = discord.ui.ActionRow()
    for item in items:
        row.add_item(item)
    return row


def _pack_view(title: str, blocks: list) -> discord.ui.LayoutView:
    """LayoutView: заголовок + разделитель, затем blocks, упакованные
    в Container'ы по лимиту Components V2 (<=10 children на контейнер).
    """
    view = discord.ui.LayoutView(timeout=None)
    container = discord.ui.Container()
    container.add_item(_td(f"> ### {title[:80]}"))
    container.add_item(_sep())
    for item in blocks:
        if len(container.children) >= MAX_CONTAINER_CHILDREN:
            view.add_item(container)
            container = discord.ui.Container()
        container.add_item(item)
    view.add_item(container)
    return view


def _mapres_cid(t: BRTournament) -> str:
    return f"brmapres:{t.guild_id}:{t.channel_id}:{t.id}"


def _nav_cid(t: BRTournament, map_idx: int, delta: int) -> str:
    return f"brmapnav:{t.guild_id}:{t.channel_id}:{t.id}:{map_idx}:{delta}"


def _sel_cid(t: BRTournament, map_idx: int) -> str:
    return f"brmapsel:{t.guild_id}:{t.channel_id}:{t.id}:{map_idx}"


def _unit_label(t: BRTournament, n: int) -> str:
    if t.is_solo:
        return f"{n} {_plural(n, 'игрок', 'игрока', 'игроков')}"
    if t.format == BRFormat.DUO:
        return f"{n} {_plural(n, 'пара', 'пары', 'пар')}"
    return f"{n} {_plural(n, 'команда', 'команды', 'команд')}"


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return few
    return many


def _result_name(t: BRTournament, r: dict) -> str:
    """Имя строки итогов: чистка упоминаний + markdown-экранирование."""
    return _esc(_brv()._public_name(r.get("name") or ""))


def build_public_results_layout(t: BRTournament) -> discord.ui.LayoutView:
    """Публичная карточка итогов BR 2.0 (Components V2).

    Структура: статус → блок победителя → таблица → кнопка
    «Результаты по картам». Данные — только calculate_final_results
    (results_snapshot для опубликованных турниров), read-only.
    """
    results = t.calculate_final_results()
    blocks: list = []
    if not results:
        blocks.append(_td("Нет данных по итогам турнира."))
    else:
        blocks.append(_td(f"Турнир завершён · {_unit_label(t, len(results))}"))
        blocks.append(_sep())

        winner = results[0]
        wlines = ["**ПОБЕДИТЕЛЬ ТУРНИРА**", "",
                  f"### {_result_name(t, winner)}"]
        if not t.is_solo:
            slot = t.teams[winner["slot_index"]]
            members = _brv().slot_member_names_list(t, slot)
            if members:
                wlines += ["", " ・ ".join(_esc(m) for m in members)]
        wpts = winner["total_points"]
        wkil = winner["total_kills"]
        wlines += [
            "",
            (f"**{wpts}** {_plural(wpts, 'очко', 'очка', 'очков')} · "
             f"{wkil} {_plural(wkil, 'убийство', 'убийства', 'убийств')} · "
             f"{winner['booyahs']} Booyah"),
        ]
        for chunk in chunk_text("\n".join(wlines)):
            blocks.append(_td(chunk))
        blocks.append(_sep())

        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        rows = ["**Итоговая таблица**", ""]
        for r in results:
            prefix = medals.get(r["rank"], f"{r['rank']:02d}.")
            rows.append(
                f"{prefix} {_result_name(t, r)} — **{r['total_points']}**"
                f" · {r['total_kills']} K · {r['booyahs']} B")
        rows += ["", "-# K — убийства · B — Booyah"]
        for chunk in chunk_text("\n".join(rows)):
            blocks.append(_td(chunk))

    blocks.append(_sep())
    blocks.append(_row(discord.ui.Button(
        style=discord.ButtonStyle.secondary,
        label="Результаты по картам",
        custom_id=_mapres_cid(t),
    )))
    return _pack_view("🏆 BATTLE ROYALE CUP", blocks)


def _snapshot_map_stats(t: BRTournament) -> dict:
    """map_stats опубликованного снимка: slot_index → {stats_key: entry}.

    Для опубликованных/отложенных к публикации турниров карта
    результатов читается из замороженного results_snapshot —
    исторические очки не зависят от текущих PLACE_POINTS.
    """
    snap = t.results_snapshot or t.publish_pending
    out: dict[int, dict] = {}
    if not snap:
        return out
    for r in snap:
        si = r.get("slot_index")
        if isinstance(si, int):
            out[si] = r.get("map_stats") or {}
    return out


def _map_entries(t: BRTournament, map_idx: int) -> tuple[list, list]:
    """(placed, rest) — строки результатов карты.

    placed: команды с реальным placement, по месту. rest: DNS/нет данных
    в исходном порядке слотов.

    Источники по приоритету:
    1. results_snapshot/publish_pending → map_stats[stats_key]:
       place/kills/dns + замороженные points (новые снимки).
    2. Legacy-снимок без points или без snapshot → PLACE_POINTS + kills
       из сохранённых результатов карты (read-only fallback).
    """
    bv = _brv()
    snap_stats = _snapshot_map_stats(t)
    stats_key = t.get_stats_key(map_idx)
    map_name = t.get_map_name_for_index(map_idx)
    placed: list[dict] = []
    rest: list[dict] = []
    for i, slot in enumerate(t.teams):
        name = _esc(bv._public_name(bv.slot_label(slot, i)))
        sentry = (snap_stats.get(i) or {}).get(stats_key) \
            or (snap_stats.get(i) or {}).get(map_name)
        if sentry is not None:
            # историческая запись снимка
            kills = sentry.get("kills") or 0
            if sentry.get("dns"):
                suffix = f" · {kills} K" if kills else ""
                rest.append({"name": name, "place": None, "kills": kills,
                             "points": 0, "booyah": False,
                             "status": f"{bv.absent_label(t)}{suffix}"})
                continue
            place = sentry.get("place")
            if place is None:
                rest.append({"name": name, "place": None, "kills": kills,
                             "points": 0, "booyah": False,
                             "status": "нет данных"})
                continue
            points = sentry.get("points")
            if points is None:
                # legacy-снимок без замороженных очков — совместимый
                # read-only пересчёт по текущей таблице PLACE_POINTS
                points = PLACE_POINTS.get(place, 0) + kills
            placed.append({"name": name, "place": place,
                           "kills": kills, "points": points,
                           "booyah": place == 1, "status": ""})
            continue
        e = t.get_team_stats_for_map(slot, map_idx)
        if e is None:
            rest.append({"name": name, "place": None, "kills": None,
                         "points": None, "booyah": False,
                         "status": "нет данных"})
        elif e["dns"]:
            kills = e["kills"] or 0
            suffix = f" · {kills} K" if kills else ""
            rest.append({"name": name, "place": None, "kills": kills,
                         "points": 0, "booyah": False,
                         "status": f"{bv.absent_label(t)}{suffix}"})
        else:
            points = PLACE_POINTS.get(e["place"], 0) + e["kills"]
            placed.append({"name": name, "place": e["place"],
                           "kills": e["kills"], "points": points,
                           "booyah": e["place"] == 1, "status": ""})
    placed.sort(key=lambda r: (r["place"] is None, r["place"] or 0))
    return placed, rest


def _map_name_ru(t: BRTournament, map_idx: int) -> str:
    key = t.get_map_name_for_index(map_idx)
    return MAP_NAMES_RU.get(key, key)


def build_map_results_layout(t: BRTournament,
                             map_idx: int) -> discord.ui.LayoutView:
    """Ephemeral-карточка результатов одной карты с навигацией."""
    map_idx = max(0, min(int(map_idx), max(0, t.map_count - 1)))
    placed, rest = _map_entries(t, map_idx)
    blocks: list = [
        _td(f"Карта {map_idx + 1} из {t.map_count} · {_map_name_ru(t, map_idx)}"),
        _sep(),
    ]

    winner = next((r for r in placed if r["place"] == 1), None)
    if winner is not None:
        wpts, wkil = winner["points"], winner["kills"]
        wlines = [
            f"**🥇 Победитель карты — {winner['name']}**",
            (f"{wpts} {_plural(wpts, 'очко', 'очка', 'очков')} · "
             f"{wkil} {_plural(wkil, 'убийство', 'убийства', 'убийств')} · "
             "Booyah"),
        ]
        for chunk in chunk_text("\n".join(wlines)):
            blocks.append(_td(chunk))
        blocks.append(_sep())
    elif placed:
        blocks.append(_td("Победитель карты не определён — нет места 1."))
        blocks.append(_sep())

    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    lines = ["**Результаты карты**", ""]
    for r in placed:
        prefix = medals.get(r["place"], f"{r['place']:02d}.")
        line = (f"{prefix} {r['name']} — **{r['points']}**"
                f" · {r['kills']} K")
        if r["booyah"]:
            line += " · Booyah"
        lines.append(line)
    for r in rest:
        lines.append(f"— {r['name']} · {r['status']}")
    if not placed and not rest:
        lines.append("Нет данных по этой карте.")
    for chunk in chunk_text("\n".join(lines)):
        blocks.append(_td(chunk))
    blocks.append(_sep())

    if t.map_count > 1:
        prev_btn = discord.ui.Button(
            style=discord.ButtonStyle.secondary, label="◀",
            custom_id=_nav_cid(t, map_idx, -1), disabled=map_idx == 0)
        center = discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label=f"Карта {map_idx + 1} из {t.map_count}", disabled=True)
        next_btn = discord.ui.Button(
            style=discord.ButtonStyle.secondary, label="▶",
            custom_id=_nav_cid(t, map_idx, 1),
            disabled=map_idx >= t.map_count - 1)
        blocks.append(_row(prev_btn, center, next_btn))

        options = []
        for i in range(t.map_count):
            opt = discord.SelectOption(
                label=f"Карта {i + 1} — {_map_name_ru(t, i)}"[:100],
                value=str(i),
                default=(i == map_idx))
            options.append(opt)
        blocks.append(_row(discord.ui.Select(
            placeholder="Выбрать карту",
            custom_id=_sel_cid(t, map_idx),
            options=options[:25],
        )))
    return _pack_view("🏆 BATTLE ROYALE CUP", blocks)


# ---------------------------------------------------------------------------
# Проверки доступа и резолв турнира
# ---------------------------------------------------------------------------


def _resolve(gid: int, cid: int, tid: str):
    """Турнир по custom_id + проверка guild-контекста.

    Возвращает (tournament, error_text). Турнир ищется и в активных,
    и в архивных — кнопка работает после архивации и рестарта.
    """
    t = _brv().get_bound(gid, cid, tid)
    if t is None:
        return None, "Турнир не найден — результаты недоступны."
    return t, ""


def _check(interaction: discord.Interaction, t) -> str:
    """Права на просмотр: guild совпадает, тестовый BR — только орг."""
    bv = _brv()
    if interaction.guild is None or interaction.guild.id != t.guild_id:
        return "Результаты недоступны на этом сервере."
    if t.phase not in (BRTournamentPhase.RESULTS,
                       BRTournamentPhase.COMPLETE) \
            and not t.is_published:
        return "Результаты ещё не опубликованы."
    if not bv.player_allowed(interaction, t):
        return "Это тестовый турнир — данные только для ведущих."
    return ""


async def open_map_results(interaction: discord.Interaction,
                           gid: int, cid: int, tid: str) -> None:
    """«Результаты по картам» → ephemeral-карточка первой карты."""
    t, err = _resolve(gid, cid, tid)
    if err:
        await _brv()._respond(interaction, err, ephemeral=True)
        return
    await open_map_results_at(interaction, t, 0)


async def open_map_results_at(interaction: discord.Interaction,
                              t: BRTournament, map_idx: int) -> None:
    """Ephemeral-карточка карты для уже резолвленного турнира.

    Используется и legacy-кнопками br_rpage (старые публичные карточки):
    проверка доступа → defer(ephemeral, thinking) → followup с CV2-view.
    Публичное сообщение не изменяется, store не пишется.
    """
    err = _check(interaction, t)
    if err:
        await _brv()._respond(interaction, err, ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    view = build_map_results_layout(t, map_idx)
    try:
        await interaction.followup.send(
            view=view, ephemeral=True, allowed_mentions=_NO_MENTIONS)
    except Exception:
        logger.exception("BR map results send failed tid=%s", t.id)


async def send_public_results_ephemeral(interaction: discord.Interaction,
                                        t: BRTournament) -> None:
    """Legacy-кнопка «Итоги» → приватная сводка итогов (ephemeral).

    Та же CV2-карточка, что и публичная, но видна только нажавшему —
    публичное сообщение и tournament.view_page не изменяются.
    """
    err = _check(interaction, t)
    if err:
        await _brv()._respond(interaction, err, ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        await interaction.followup.send(
            view=build_public_results_layout(t),
            ephemeral=True, allowed_mentions=_NO_MENTIONS)
    except Exception:
        logger.exception("BR public results send failed tid=%s", t.id)


async def _edit_map_page(interaction: discord.Interaction,
                         gid: int, cid: int, tid: str,
                         map_idx: int) -> None:
    """Переключение карты внутри ephemeral-сообщения (edit, не новое)."""
    t, err = _resolve(gid, cid, tid)
    if err:
        await interaction.response.send_message(
            err, ephemeral=True, allowed_mentions=_NO_MENTIONS)
        return
    err = _check(interaction, t)
    if err:
        await interaction.response.send_message(
            err, ephemeral=True, allowed_mentions=_NO_MENTIONS)
        return
    view = build_map_results_layout(t, map_idx)
    try:
        await interaction.response.edit_message(
            view=view, allowed_mentions=_NO_MENTIONS)
    except Exception:
        logger.exception("BR map results edit failed tid=%s", tid)


# ---------------------------------------------------------------------------
# Persistent DynamicItem — dispatch после рестарта по custom_id
# ---------------------------------------------------------------------------


class BRMapResultsBtn(discord.ui.DynamicItem[discord.ui.Button],
                      template=T_MAPRES):
    """Кнопка «Результаты по картам» на публичной карточке итогов."""

    def __init__(self, custom_id: str) -> None:
        super().__init__(discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="Результаты по картам",
            custom_id=custom_id,
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(str(interaction.data.get("custom_id") or item.custom_id))

    async def callback(self, interaction: discord.Interaction) -> None:
        m = self.template.fullmatch(interaction.data.get("custom_id", ""))
        if m is None:
            return
        await open_map_results(
            interaction, int(m["gid"]), int(m["cid"]), m["tid"])


class BRMapNavBtn(discord.ui.DynamicItem[discord.ui.Button],
                  template=T_MAPNAV):
    """◀ ▶ — переключение карты в ephemeral-карточке."""

    def __init__(self, custom_id: str) -> None:
        super().__init__(discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="◀" if custom_id.rsplit(":", 1)[-1] == "-1" else "▶",
            custom_id=custom_id,
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(str(interaction.data.get("custom_id") or item.custom_id))

    async def callback(self, interaction: discord.Interaction) -> None:
        m = self.template.fullmatch(interaction.data.get("custom_id", ""))
        if m is None:
            return
        await _edit_map_page(
            interaction, int(m["gid"]), int(m["cid"]), m["tid"],
            int(m["mid"]) + int(m["delta"]))


class BRMapSelBtn(discord.ui.DynamicItem[discord.ui.Select],
                  template=T_MAPSEL):
    """Select «Выбрать карту» в ephemeral-карточке."""

    def __init__(self, custom_id: str, options: list) -> None:
        super().__init__(discord.ui.Select(
            placeholder="Выбрать карту",
            custom_id=custom_id,
            options=options or [discord.SelectOption(label="Карта 1",
                                                     value="0")],
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        custom_id = str(interaction.data.get("custom_id") or item.custom_id)
        options = []
        try:
            t, _ = _resolve(int(match["gid"]), int(match["cid"]),
                            match["tid"])
            if t is not None:
                for i in range(min(t.map_count, 25)):
                    options.append(discord.SelectOption(
                        label=f"Карта {i + 1} — {_map_name_ru(t, i)}"[:100],
                        value=str(i),
                        default=(i == int(match["mid"]))))
        except Exception:
            logger.debug("BR map select options failed", exc_info=True)
        return cls(custom_id, options)

    async def callback(self, interaction: discord.Interaction) -> None:
        m = self.template.fullmatch(interaction.data.get("custom_id", ""))
        if m is None:
            return
        values = interaction.data.get("values") or []
        if not values:
            return
        try:
            map_idx = int(values[0])
        except (TypeError, ValueError):
            return
        await _edit_map_page(
            interaction, int(m["gid"]), int(m["cid"]), m["tid"], map_idx)
