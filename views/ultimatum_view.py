"""Views «Ультиматума» 2.0 — карточки регистрации, сетки, матчей.

Все кнопки используют custom_id с префиксом ``ult2:`` и
обрабатываются централизованно в cogs/ultimatum.py::on_interaction —
поэтому интерфейс переживает перезапуск бота без регистрации views.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Optional

import discord

from config import get_emoji
from utils.design import DesignView, btn, colors, em, muted
from ultimatum.bracket import Format, entrant_count
from ultimatum.store import (
    DuoInvite, UltEntrant, UltMatch, UltTournament, ultimatum_store,
)

logger = logging.getLogger(__name__)

CID = "ult2"


BRACKET_ORDER = {"W": 0, "L": 1, "GF": 2}


def _key_sort(key: str) -> tuple:
    """Натуральная сортировка ключей: U1-2 < U1-10, GF после LB."""
    m = re.match(r"([A-Z]+)(\d*)-?(\d*)", key)
    if not m:
        return (9, key)
    prefix, bracket_n, sub = m.group(1), m.group(2), m.group(3)
    order = {"U": 0, "L": 1, "GF": 2}.get(prefix, 9)
    return (order, int(bracket_n or 0), int(sub or 0), key)


def match_sort_key(m: UltMatch) -> tuple:
    return _key_sort(m.key)


def entrant_label(e: Optional[UltEntrant]) -> str:
    if e is None:
        return "—"
    rec = f"{e.wins}:{e.losses}"
    place = ""
    if e.final_place:
        place = f" · {e.final_place} место"
    elif e.place_group:
        place = f" · {e.place_group} места"
    return f"{e.label()} ({rec}){place}"


def match_status_label(status: str) -> str:
    return {
        "READY": "Ожидает",
        "IN_PROGRESS": "Идёт",
        "AWAITING_CONFIRMATION": "Подтверждение",
        "DISPUTED": "Спор",
        "COMPLETED": "Завершён",
    }.get(status, status)


async def load_context(tid: str):
    """Загрузить турнир + entrants + matches + invites."""
    t = await ultimatum_store.get_tournament(tid)
    if not t:
        return None
    entrants = await ultimatum_store.get_entrants(tid)
    matches = await ultimatum_store.get_matches(tid)
    invites = await ultimatum_store.list_invites(tid) if t.format is Format.DUO else []
    return t, {e.id: e for e in entrants}, matches, entrants, invites


# ---------------------------------------------------------------------------
# Регистрация
# ---------------------------------------------------------------------------

def build_registration_view(
    tournament: UltTournament,
    entrants: list[UltEntrant],
    invites: list[DuoInvite],
    matches: Optional[list[UltMatch]] = None,
    ent_map: Optional[dict[int, UltEntrant]] = None,
) -> DesignView:
    """Основная карточка турнира на весь жизненный цикл."""
    fmt = tournament.format
    need = entrant_count(fmt)
    is_duo = fmt is Format.DUO
    finished = tournament.status == "COMPLETED"
    cancelled = tournament.status == "CANCELLED"

    view = DesignView(
        title=tournament.name or f"УЛЬТИМАТУМ — {'СОЛО' if not is_duo else 'ДУО'}",
        accent=(
            colors.CHAMPAGNE if finished
            else colors.ROSE if cancelled
            else colors.TOURNAMENT
        ),
        timeout=None,
    )
    status_txt = {
        "REGISTRATION": "Регистрация",
        "IN_PROGRESS": "Турнир идёт",
        "COMPLETED": "Завершён",
        "CANCELLED": "Отменён",
    }.get(tournament.status, tournament.status)

    lines = [
        f"**Формат:** {'Соло · 1×1' if not is_duo else 'Дуо · 2×2'}",
        f"**Участников:** {len(entrants)}/{need}",
        f"**Статус:** {status_txt}",
    ]
    if tournament.status == "REGISTRATION":
        lines.append("**Правило:** два поражения — выбывание; финал — гранд-финал.")
    if finished:
        champ = next(
            (e for e in entrants if e.id == tournament.champion_entrant_id),
            None,
        )
        lines.append(f"**Чемпион:** {champ.label() if champ else '—'}")
    if not tournament.is_open and tournament.status == "REGISTRATION":
        lines.append(f"Закрытый турнир — нужен тег {get_emoji('guild_tag')}r!z3")
    view.text("\n".join(lines))

    if matches:
        done = sum(1 for m in matches if m.status == "COMPLETED")
        view.text(f"**Матчи:** {done}/{len(matches)} завершено")
        if ent_map is None:
            ent_map = {e.id: e for e in entrants}
        active = [
            m for m in sorted(matches, key=match_sort_key)
            if m.status in ("READY", "IN_PROGRESS", "AWAITING_CONFIRMATION", "DISPUTED")
        ][:5]
        if active:
            view.text("**Активные матчи**\n" + "\n".join(
                _match_line(m, ent_map.get(m.entrant_a or -1), ent_map.get(m.entrant_b or -1))
                for m in active
            ))
    view.sep()

    # Список участников
    if entrants:
        ordered_entrants = (
            sorted(
                entrants,
                key=lambda e: (
                    e.final_place or 99,
                    e.place_group or "",
                    -(e.wins or 0),
                ),
            )
            if finished else sorted(entrants, key=lambda x: (x.seed or 999))
        )
        if is_duo:
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc)

            def _alive(i) -> bool:
                if i.status != "pending" or i.expires_at is None:
                    return i.status == "pending"
                exp = i.expires_at
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                return exp > now

            pending = [i for i in invites if _alive(i)]
            roster = [
                f"• #{e.seed or '—'} {entrant_label(e)}"
                for e in ordered_entrants
            ]
            for inv in pending:
                roster.append(
                    f"• ⏳ ожидание: <@{inv.captain_id}> + <@{inv.partner_id}>"
                )
            view.text("**Команды**\n" + "\n".join(roster))
        else:
            roster = [
                f"• #{e.seed or '—'} {entrant_label(e)}" for e in ordered_entrants
            ]
            view.text(
                "**Игроки**\n" + ("\n".join(roster) if roster else "*")
            )
    else:
        view.text(muted("Пока нет участников."))
    view.sep()

    # Кнопки — зависят от формата и статуса
    if tournament.status == "REGISTRATION":
        if is_duo:
            view.row(
                btn("Создать дуэт", style="primary", custom_id=f"{CID}:duo:new:{tournament.id}"),
                btn("Выйти из дуэта", style="secondary", custom_id=f"{CID}:duo:leave:{tournament.id}"),
            )
        else:
            view.row(
                btn("Участвовать", style="primary", custom_id=f"{CID}:join:{tournament.id}"),
                btn("Покинуть", style="secondary", custom_id=f"{CID}:leave:{tournament.id}"),
            )
        view.row(
            btn("Управление", style="secondary", custom_id=f"{CID}:org:{tournament.id}"),
        )
    else:
        view.row(
            btn("Сетка", style="primary", custom_id=f"{CID}:br:open:{tournament.id}"),
            btn("Матчи", style="primary", custom_id=f"{CID}:br:matches:{tournament.id}"),
        )
        view.row(
            btn("Управление", style="secondary", custom_id=f"{CID}:org:{tournament.id}"),
        )
    return view


async def _reconcile_main_repair(bot, channel, t: UltTournament) -> str:
    """Разрешить persisted repair_state через reconciliation.

    "committed" | "released" | "busy" | "ambiguous".
    """
    from services import message_repair as mrep

    rep = await ultimatum_store.get_main_repair(t.id)
    if not rep:
        return "released"
    if mrep.claim_is_fresh(rep):
        return "busy"
    token = rep.get("token")
    known_id = rep.get("known_message_id")
    if known_id:
        try:
            known_msg = await channel.fetch_message(int(known_id))
        except discord.NotFound:
            await ultimatum_store.release_main_repair(t.id, token)
            return "released"
        except discord.HTTPException:
            return "ambiguous"
        # P2: существование ≠ владение — author/guild/channel +
        # attempt marker/payload hash обязательны. Непроверяемая
        # identity → ambiguous, intent сохраняется.
        if not await mrep.verify_known_receipt(
                known_msg, bot_user=bot.user,
                guild_id=int(t.guild_id),
                channel_id=int(channel.id),
                marker=str(rep.get("token") or "") or None,
                payload_sig=str(rep.get("payload_sig") or "") or None):
            return "ambiguous"
        ok = await ultimatum_store.commit_main_repair(
            t.id, token, int(known_id))
        if ok:
            return "committed"
        return await _reconcile_cas_outcome_ult(
            channel, t.id, int(known_id))
    status, msg = await mrep.find_replacement_message(
        channel,
        after_id=int(rep.get("expected_message_id") or 0),
        expected_hash=str(rep.get("payload_sig") or ""),
        bot_user=bot.user,
        exclude_ids={int(t.message_id or 0)},
        guild_id=t.guild_id,
        expected_marker=str(rep.get("token") or ""),
    )
    if status == "found" and msg is not None:
        ok = await ultimatum_store.commit_main_repair(
            t.id, token, msg.id)
        if ok:
            return "committed"
        return await _reconcile_cas_outcome_ult(channel, t.id, msg.id)
    if status == "absent":
        # Recovery-gate: доказанное отсутствие НЕ авторизует
        # повторный send — TTL не доказывает завершение
        # исходного Discord-запроса. Recovery-claim фиксируется;
        # release — только операторской сверкой.
        if rep.get("recovery"):
            return "busy"
        try:
            await ultimatum_store.mark_main_repair_unknown(
                t.id, token, recovery=True)
        except Exception:
            pass
        return "busy"
    return "ambiguous"


async def _reconcile_cas_outcome_ult(
    channel, tid: str, candidate_id: int,
) -> str:
    """Исход после проигранного CAS commit (Ultimatum).

    Перечитывает authoritative binding: наш candidate привязан /
    другой валидный binding / мёртвый binding / недоступно.
    CAS false сам по себе — не доказательство.
    """
    try:
        fresh = await ultimatum_store.get_tournament(tid)
    except Exception:
        return "ambiguous"
    if fresh is None:
        return "released"
    bound = int(getattr(fresh, "message_id", 0) or 0)
    if bound == int(candidate_id):
        return "committed"
    if bound:
        try:
            await channel.fetch_message(bound)
            return "committed"
        except discord.HTTPException:
            return "ambiguous"
    return "ambiguous"


async def _repair_main_card_ult(
    bot, channel, t: UltTournament, view: DesignView,
) -> bool:
    """Замена основной карточки Ultimatum по repair-протоколу.

    Intent резервируется в PG ДО send; исход send фиксируется;
    неизвестная доставка — только reconciliation. Финальный
    результат остаётся в исходном main message.
    """
    import time
    import uuid
    from services import message_repair as mrep

    # Существующий intent?
    rep = await ultimatum_store.get_main_repair(t.id)
    if rep:
        if mrep.claim_is_fresh(rep):
            return False
        outcome = await _reconcile_main_repair(bot, channel, t)
        if outcome == "committed":
            fresh = await ultimatum_store.get_tournament(t.id)
            if fresh:
                t.message_id = fresh.message_id
                t.repair_state = fresh.repair_state
            return True
        if outcome in ("busy", "ambiguous"):
            return False
        # "released" — продолжаем новый claim.

    expected = int(t.message_id or 0)
    token = uuid.uuid4().hex
    attempts = int((rep or {}).get("attempts", 0)) + 1 if rep else 1
    # R1: attempt token — durable identity И marker в сообщении.
    # Маркер встраивается ДО вычисления payload_sig и send.
    mrep.append_repair_marker(view, token)
    try:
        claimed = await ultimatum_store.begin_main_repair(
            t.id,
            expected_message_id=expected,
            payload_sig=mrep.dump_hash(mrep.payload_text_dump(view)),
            token=token,
            marker=mrep.repair_marker_line(token),
            claimed_at=time.time(),
            attempts=attempts,
            created_at=(
                rep.get("created_at")
                if isinstance(rep, dict) else None
            ),
        )
    except Exception as exc:
        logger.warning("ult repair claim failed %s: %s", t.id, exc)
        return False
    if not claimed:
        return False

    try:
        new_msg = await channel.send(view=view)
    except discord.HTTPException as exc:
        status = getattr(getattr(exc, "response", None), "status", None)
        if status is not None and 400 <= status < 500:
            await ultimatum_store.release_main_repair(t.id, token)
        else:
            await ultimatum_store.mark_main_repair_unknown(t.id, token)
        logger.warning("ult repair send failed %s: %s", t.id, exc)
        return False
    except (asyncio.TimeoutError, ConnectionError) as exc:
        await ultimatum_store.mark_main_repair_unknown(t.id, token)
        logger.warning("ult repair send unknown %s: %s", t.id, exc)
        return False

    try:
        ok = await ultimatum_store.commit_main_repair(
            t.id, token, new_msg.id)
    except Exception as exc:
        logger.warning("ult repair commit failed %s: %s", t.id, exc)
        try:
            await ultimatum_store.mark_main_repair_unknown(
                t.id, token, known_message_id=new_msg.id)
        except Exception:
            pass
        return False
    if not ok:
        # CAS проигран — перечитываем authoritative binding прежде
        # чем удалять: наш commit мог пройти (ambiguous write), а
        # чужой binding может быть ещё не подтверждён.
        try:
            fresh = await ultimatum_store.get_tournament(t.id)
        except Exception:
            fresh = None
        bound = int(getattr(fresh, "message_id", 0) or 0) \
            if fresh is not None else 0
        if fresh is not None and bound == new_msg.id:
            t.message_id = new_msg.id
            t.repair_state = None
            return True
        proven_other = False
        if fresh is None:
            proven_other = True  # турнир удалён — точно orphan
        elif bound and bound != new_msg.id:
            try:
                await channel.fetch_message(bound)
                proven_other = True
            except discord.HTTPException:
                proven_other = False
        if proven_other:
            try:
                await new_msg.delete()
            except Exception as exc:
                logger.warning(
                    "ult repair orphan delete failed %s: %s",
                    new_msg.id, exc)
        else:
            # Orphan-статус не доказан — сообщение может быть
            # authoritative; сохраняем и фиксируем unknown.
            logger.warning(
                "ult repair %s: CAS lost, ownership не доказан — "
                "%s сохранён", t.id, new_msg.id)
            try:
                await ultimatum_store.mark_main_repair_unknown(
                    t.id, token, known_message_id=new_msg.id)
            except Exception:
                pass
        return False
    t.message_id = new_msg.id
    t.repair_state = None
    return True


# Сериализация обновлений основной карточки по стабильной
# идентичности турнира (t.id), а не по message_id: message_id
# меняется repair'ом, а фазы не должны откатываться запоздалым
# render/edit. Authoritative state перечитывается из PG внутри
# блокировки.
_REFRESH_LOCKS: dict = {}


def _refresh_lock(tid: str):
    lock = _REFRESH_LOCKS.get(tid)
    if lock is None:
        lock = asyncio.Lock()
        _REFRESH_LOCKS[tid] = lock
    return lock


async def refresh_registration(bot, tournament: UltTournament) -> None:
    """Обновить основную карточку турнира (весь жизненный цикл)."""
    async with _refresh_lock(tournament.id):
        await _refresh_registration_locked(bot, tournament)


async def _refresh_registration_locked(
    bot, tournament: UltTournament,
) -> None:
    if not tournament.message_id or not tournament.channel_id:
        return
    try:
        channel = bot.get_channel(tournament.channel_id)
        if channel is None:
            guild = bot.get_guild(tournament.guild_id)
            channel = await guild.fetch_channel(tournament.channel_id) if guild else None
        if channel is None:
            return
        ctx = await load_context(tournament.id)
        if ctx is None:
            return
        # P0.1/P0.3: authoritative state из PG — не stale snapshot.
        t, ent_map, matches, entrants, invites = ctx
        view = build_registration_view(
            t, entrants, invites, matches=matches, ent_map=ent_map,
        )
        confirmed_missing = False
        try:
            msg = await channel.fetch_message(t.message_id)
        except discord.NotFound:
            msg = None
            confirmed_missing = True
        if msg is not None:
            try:
                await msg.edit(view=view)
            except discord.NotFound:
                confirmed_missing = True
            else:
                return
        if not confirmed_missing:
            return
        # Подтверждённый NotFound. Отменённый турнир не воскрешаем;
        # завершённый — финальная карточка остаётся исторической.
        if t.status == "CANCELLED":
            return
        await _repair_main_card_ult(bot, channel, t, view)
    except Exception as e:
        logger.warning("refresh_registration %s: %s", tournament.id, e)


# ---------------------------------------------------------------------------
# Сетка
# ---------------------------------------------------------------------------

def _match_line(m: UltMatch, ent_a: Optional[UltEntrant], ent_b: Optional[UltEntrant]) -> str:
    if m.status == "COMPLETED" and m.winner_entrant:
        w = ent_a if m.winner_entrant == m.entrant_a else ent_b
        l = ent_b if m.winner_entrant == m.entrant_a else ent_a
        return f"**{m.key}** {w.label() if w else '?'}"
    a_txt = ent_a.label() if ent_a else "?"
    b_txt = ent_b.label() if ent_b else "?"
    rec_a = f"{ent_a.wins}:{ent_a.losses}" if ent_a else ""
    rec_b = f"{ent_b.wins}:{ent_b.losses}" if ent_b else ""
    return (
        f"**{m.key}** {a_txt} `{rec_a}` — {b_txt} `{rec_b}`"
        f" · {match_status_label(m.status)}"
    )


def build_bracket_text(
    tournament: UltTournament,
    matches: list[UltMatch],
    entrants: dict[int, UltEntrant],
) -> str:
    """Текст сетки для Components V2 (chunked снаружи)."""
    matches = sorted(matches, key=match_sort_key)
    sections: dict[str, list[str]] = {}
    for m in matches:
        bracket_name = {
            "W": "Верхняя сетка",
            "L": "Нижняя сетка",
            "GF": "Гранд-финал",
        }.get(m.bracket, m.bracket)
        sections.setdefault(bracket_name, []).append(
            _match_line(m, entrants.get(m.entrant_a or -1), entrants.get(m.entrant_b or -1))
        )

    total = len(matches)
    done = sum(1 for m in matches if m.status == "COMPLETED")
    header = (
        f"**{tournament.name}** · {'Соло' if tournament.format is Format.SOLO else 'Дуо'}\n"
        f"Прогресс: **{done}/{total}** матчей"
    )
    parts = [header]
    for name in ("Верхняя сетка", "Нижняя сетка", "Гранд-финал"):
        if name not in sections:
            continue
        parts.append(f"\n**{name}**")
        parts.extend(sections[name])
    return "\n".join(parts)


def build_bracket_view(
    tournament: UltTournament,
    matches: list[UltMatch],
    entrants: dict[int, UltEntrant],
) -> DesignView:
    text = build_bracket_text(tournament, matches, entrants)
    view = DesignView(
        title=tournament.name,
        accent=colors.TOURNAMENT,
        timeout=None,
    )
    # TextDisplay лимит ~4000 — режем на куски по 3000
    for i in range(0, len(text), 3000):
        view.text(text[i:i + 3000])
        if i + 3000 < len(text):
            view.sep()
    view.row(
        btn("Матчи", style="primary", custom_id=f"{CID}:br:matches:{tournament.id}"),
        btn("Обновить", style="secondary", custom_id=f"{CID}:br:refresh:{tournament.id}"),
        btn("PNG", style="secondary", custom_id=f"{CID}:br:png:{tournament.id}"),
    )
    view.row(
        btn("Управление", style="secondary", custom_id=f"{CID}:org:{tournament.id}"),
    )
    return view


async def post_or_update_bracket(bot, tournament: UltTournament) -> None:
    """Создать/обновить сообщение сетки в канале турнира."""
    ctx = await load_context(tournament.id)
    if ctx is None:
        return
    _, ent_map, matches, _, _ = ctx
    view = build_bracket_view(tournament, matches, ent_map)

    channel = None
    if tournament.channel_id:
        channel = bot.get_channel(tournament.channel_id)
        if channel is None and tournament.guild_id:
            guild = bot.get_guild(tournament.guild_id)
            if guild:
                try:
                    channel = await guild.fetch_channel(tournament.channel_id)
                except Exception:
                    channel = None
    if channel is None:
        return

    old_bracket_id = tournament.bracket_message_id
    if old_bracket_id:
        try:
            msg = await channel.fetch_message(old_bracket_id)
            await msg.edit(view=view)
            return
        except Exception:
            # Сообщение удалено/недоступно — создаём новое,
            # но только если никто не сделал это параллельно.
            pass
    msg = await channel.send(view=view)
    # CAS: если параллельный resume уже записал свой message_id —
    # удаляем дубликат и остаётся чужое (эквивалентное) сообщение.
    claimed = await ultimatum_store.claim_bracket_message(
        tournament.id, msg.id, old_bracket_id
    )
    if not claimed:
        try:
            await msg.delete()
        except Exception:
            pass
        fresh = await ultimatum_store.get_tournament(tournament.id)
        if fresh:
            tournament.bracket_message_id = fresh.bracket_message_id
        return
    tournament.bracket_message_id = msg.id


async def refresh_all_ult_views(bot, tournament: UltTournament) -> None:
    """Обновить все карточки турнира (регистрация + сетка)."""
    await refresh_registration(bot, tournament)
    await post_or_update_bracket(bot, tournament)


# ---------------------------------------------------------------------------
# Панель матчей (ephemeral)
# ---------------------------------------------------------------------------

def build_matches_panel(
    tournament: UltTournament,
    matches: list[UltMatch],
    ent_map: dict[int, UltEntrant],
) -> DesignView:
    """Список активных матчей с кнопкой выбора."""
    active = [
        m for m in matches
        if m.status in ("READY", "IN_PROGRESS", "AWAITING_CONFIRMATION", "DISPUTED")
    ]
    view = DesignView(
        title=f"Активные матчи — {tournament.name}",
        accent=colors.MATCH,
        timeout=180,
    )
    if not active:
        view.text(muted("Нет активных матчей."))
        view.row(btn("К сетке", style="secondary", custom_id=f"{CID}:br:open:{tournament.id}"))
        return view

    lines = []
    for m in sorted(active, key=match_sort_key):
        ea, eb = ent_map.get(m.entrant_a or -1), ent_map.get(m.entrant_b or -1)
        lines.append(
            f"**{m.key}** {ea.label() if ea else '?'} — {eb.label() if eb else '?'}"
        )
    view.text("\n".join(lines))
    view.sep()
    view.text("Выберите матч для голосования или данных комнаты:")
    # Select со списком активных матчей (до 25)
    options = []
    for m in sorted(active, key=match_sort_key)[:25]:
        ea, eb = ent_map.get(m.entrant_a or -1), ent_map.get(m.entrant_b or -1)
        label = f"{m.key}: {(ea.label() if ea else '?')[:30]} vs {(eb.label() if eb else '?')[:30]}"
        options.append(discord.SelectOption(label=label[:100], value=str(m.id)))
    sel = discord.ui.Select(
        placeholder="Матч",
        custom_id=f"{CID}:match:sel:{tournament.id}",
        options=options,
    )
    view.row(sel)
    view.row(
        btn("К сетке", style="secondary", custom_id=f"{CID}:br:open:{tournament.id}"),
    )
    return view


def build_match_detail(
    tournament: UltTournament,
    m: UltMatch,
    ent_map: dict[int, UltEntrant],
    votes: list,
    viewer_id: Optional[int] = None,
    is_org: bool = False,
) -> DesignView:
    """Карточка конкретного матча: стороны, счёт, комната, статус.

    Пароль комнаты и кнопки действий показываются только участникам
    матча и организаторам (viewer_id/is_org).
    """
    ea, eb = ent_map.get(m.entrant_a or -1), ent_map.get(m.entrant_b or -1)
    is_participant = bool(
        viewer_id
        and any(
            e and viewer_id in e.member_ids for e in (ea, eb)
        )
    )
    can_see_room = is_participant or is_org
    can_act = can_see_room and m.status in (
        "READY", "IN_PROGRESS", "AWAITING_CONFIRMATION"
    )
    view = DesignView(
        title=f"Матч {m.key} — {m.round_name}",
        accent=colors.MATCH,
        timeout=180,
    )
    view.text(f"**Статус:** {match_status_label(m.status)}")
    view.sep()

    def side(e: Optional[UltEntrant], tag: str) -> str:
        if e is None:
            return f"**{tag}:** —"
        members = "\n".join(f"  • {n}" for n in e.member_names) or ""
        return (
            f"**{tag}:** {e.label()} — `{e.wins}:{e.losses}`\n{members}"
        )

    view.text(side(ea, "A"))
    view.text("**VS**")
    view.text(side(eb, "B"))
    view.sep()

    if m.room_id:
        if can_see_room:
            room_txt = f"Комната: `{m.room_id}`"
            if m.room_password:
                room_txt += f" · пароль: `{m.room_password}`"
            view.text(room_txt)
        else:
            view.text(muted("Комната указана — данные видны участникам матча."))
    else:
        view.text(muted("Комната ещё не указана."))

    if votes:
        view.sep()
        view.text("**Голоса:**")
        for v in votes:
            voter_ent = ent_map.get(v.voter_entrant or -1)
            voted_ent = ent_map.get(v.voted_entrant)
            view.text(
                f"• <@{v.user_id}> ({voter_ent.label() if voter_ent else '?'}) "
                f"{voted_ent.label() if voted_ent else '?'}"
            )

    view.sep()
    if can_act:
        a_label = (ea.label() if ea else "A")[:60]
        b_label = (eb.label() if eb else "B")[:60]
        view.row(
            btn(f"Победа: {a_label}", style="secondary",
                custom_id=f"{CID}:vote:{m.id}:a"),
            btn(f"Победа: {b_label}", style="secondary",
                custom_id=f"{CID}:vote:{m.id}:b"),
        )
        view.row(
            btn("Комната", style="secondary", custom_id=f"{CID}:room:{m.id}"),
        )
    elif m.status == "DISPUTED":
        view.text("Спор — ожидается решение организатора.")
    elif m.status == "COMPLETED":
        w = ent_map.get(m.winner_entrant or -1)
        view.text(f"**Победитель: **{w.label() if w else '?'}**")
    elif not can_see_room:
        view.text(muted("Действия доступны участникам матча."))
    view.row(
        btn("К матчам", style="secondary", custom_id=f"{CID}:br:matches:{tournament.id}"),
    )
    return view


# ---------------------------------------------------------------------------
# Орг-меню (ephemeral)
# ---------------------------------------------------------------------------

def build_org_menu(tournament: UltTournament) -> DesignView:
    view = DesignView(
        title="Меню организатора",
        accent=colors.DANGER,
        timeout=180,
    )
    view.text(
        f"**Турнир:** {tournament.name}\n"
        f"**Формат:** {'Соло' if tournament.format is Format.SOLO else 'Дуо'}\n"
        f"**Статус:** {tournament.status}"
    )
    view.sep()
    if tournament.status == "REGISTRATION":
        view.row(
            btn("Старт", style="primary", custom_id=f"{CID}:org:start:{tournament.id}"),
            btn("Открыть/Закрыть", style="secondary", custom_id=f"{CID}:org:open:{tournament.id}"),
        )
        view.row(
            btn("Удалить турнир", style="danger", custom_id=f"{CID}:org:delete:{tournament.id}"),
        )
    else:
        view.row(
            btn("Исправить результат", style="secondary",
                custom_id=f"{CID}:org:fix:{tournament.id}"),
        )
        view.row(
            btn("Удалить турнир", style="danger", custom_id=f"{CID}:org:delete:{tournament.id}"),
        )
        view.row(
            btn("Открыть/Закрыть", style="secondary", custom_id=f"{CID}:org:open:{tournament.id}"),
        )
    return view
