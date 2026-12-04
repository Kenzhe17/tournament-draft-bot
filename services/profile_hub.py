"""Profile Hub 4.0 — сбор данных для разделов профиля.

Social First, Competitive Second: единая точка сбора для
``views/profile_hub_view.py``. Все чтения — через существующие
интерфейсы (player_stats_store, match_history_store,
ult_elo_store, team_store, reputation_store, inventory_store,
ff_links_store); никаких новых источников истины и никаких
мутаций рейтинга/экономики.

Просмотр профиля НЕ создаёт player_stats: ``get()`` возвращает
None → используются значения по умолчанию без записи.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import discord

from services.profile_card import collect_profile_data

logger = logging.getLogger(__name__)

# Секций в хабе — порядок отображения в навигации.
SECTIONS: tuple[tuple[str, str], ...] = (
    ("main", "Основное"),
    ("stats", "Статистика"),
    ("history", "История"),
    ("ff", "Free Fire"),
    ("collection", "Коллекция"),
    ("settings", "Настройки"),
)

SECTION_KEYS = frozenset(key for key, _ in SECTIONS)

HISTORY_PER_PAGE = 8
COLLECTION_PER_PAGE = 12
FF_SNAPSHOT_TTL = 6 * 3600  # синхронно с ff_*_cooldowns (6 часов)


async def _safe(coro, default, label: str):
    """Терпимый вызов источника данных: сбой → default + debug-лог."""
    try:
        return await coro
    except Exception:
        logger.debug("profile_hub: %s unavailable", label, exc_info=True)
        return default


async def collect_hub_data(
    guild: discord.Guild, user, *, viewer_id: int | None = None
) -> dict[str, Any]:
    """Собрать все данные хаба для пользователя ``user``.

    ``user`` — discord.Member (внутри гильдии) или discord.User
    (покинувший). ``viewer_id`` — кто смотрит (для owner-флагов).
    """
    base = await collect_profile_data(guild, user)
    guild_id = guild.id
    user_id = int(getattr(user, "id", 0) or 0)

    data: dict[str, Any] = dict(base)
    data["guild_id"] = guild_id
    data["user_id"] = user_id
    data["is_member"] = getattr(user, "guild", None) is not None
    data["is_owner"] = viewer_id is not None and viewer_id == user_id

    # --- серверный тег r!z3 (primary_guild) ---
    data["server_tag"] = _has_server_tag(user)

    # --- длительность на сервере (только для member) ---
    joined_at = getattr(user, "joined_at", None)
    data["joined_at"] = joined_at

    # --- команда (PG-авторитет через team_store.get_membership) ---
    team_name = ""
    if user_id > 0:
        try:
            from storage.team_store import team_store

            team = await team_store.get_membership(guild_id, user_id)
            if team is not None:
                team_name = getattr(team, "team_name", "") or ""
        except Exception:
            logger.debug("profile_hub: team lookup failed", exc_info=True)
    data["team_name"] = team_name

    # --- статистика приглашений ---
    invites = {"invited": 0, "rewarded": 0, "pending": 0}
    if user_id > 0:
        try:
            from storage.reputation_store import reputation_store

            invites = await reputation_store.get_user_invite_stats(
                guild_id, user_id
            )
        except Exception:
            logger.debug("profile_hub: invite stats failed", exc_info=True)
    data["invites"] = invites

    # --- привязка Free Fire ---
    ff_link = None
    if user_id > 0:
        try:
            from storage.ff_links_store import ff_links_store

            ff_link = ff_links_store.get_link(guild_id, user_id)
        except Exception:
            logger.debug("profile_hub: ff link lookup failed", exc_info=True)
    data["ff_link"] = ff_link

    return data


def _has_server_tag(user) -> bool:
    """Активный тег сервера r!z3 в профиле Discord (primary_guild)."""
    from config import GUILD_ID

    pg = getattr(user, "primary_guild", None)
    if pg is None or getattr(pg, "id", None) != GUILD_ID:
        return False
    return getattr(pg, "identity_enabled", None) is True


# ---------------------------------------------------------------------------
# Раздел: История (Classic match_history + Ultimatum + BR-участие)
# ---------------------------------------------------------------------------

_MATCH_TYPE_RU = {
    "qualifier": "Отбор",
    "semifinal": "Полуфинал",
    "final": "Финал",
}


def _match_type_text(match_type: str) -> str:
    return _MATCH_TYPE_RU.get(match_type or "", match_type or "Матч")


async def fetch_history_page(
    guild_id: int, user_id: int, *, page: int = 1
) -> tuple[list[dict[str, Any]], int, int]:
    """Страница записей истории + (pages, total).

    Источники: ``match_history`` (турнирные форматы Classic),
    ``ult_elo_history`` (Ультиматум Соло/Дуо), завершённые
    BR-турниры (участие). Записи разных источников объединяются
    в одну ленту по убыванию даты; у записей без даты (ult)
    они идут после датированных.
    """
    from storage.match_history_store import match_history_store

    matches = await _safe(
        match_history_store.get(guild_id, user_id), [], "match_history"
    )

    entries: list[dict[str, Any]] = []
    for m in matches:
        entries.append(
            {
                "kind": "classic",
                "sort_ts": _entry_ts(m.date),
                "date": m.date,
                "type": _match_type_text(m.match_type),
                "result": m.result,
                "team": m.team_name,
                "opponent": m.opponent_team_name,
                "kills": m.kills,
                "deaths": m.deaths,
                "elo_change": m.elo_change,
            }
        )

    # Ultimatum Соло/Дуо — последние записи рейтинговой истории.
    ult = await _ult_history_entries(user_id)
    entries.extend(ult)

    # Battle Royale — участие в завершённых турнирах.
    br = await _br_history_entries(guild_id, user_id)
    entries.extend(br)

    # Стабильная сортировка: по убыванию ts; без даты — в конец,
    # сохраняя порядок источников.
    entries.sort(key=lambda e: (e["sort_ts"] is not None, e["sort_ts"] or 0),
                 reverse=True)

    total = len(entries)
    pages = max(1, (total + HISTORY_PER_PAGE - 1) // HISTORY_PER_PAGE)
    page = max(1, min(page, pages))
    start = (page - 1) * HISTORY_PER_PAGE
    return entries[start : start + HISTORY_PER_PAGE], pages, total


def _entry_ts(date) -> float | None:
    try:
        if hasattr(date, "timestamp"):
            return float(date.timestamp())
        if isinstance(date, str):
            from datetime import datetime

            return datetime.fromisoformat(
                date.replace("Z", "+00:00")
            ).timestamp()
    except Exception:
        return None
    return None


async def _ult_history_entries(user_id: int) -> list[dict[str, Any]]:
    """Последние записи ult_elo_history (Соло + Дуо)."""
    try:
        from ultimatum.elo import ult_elo_store

        out: list[dict[str, Any]] = []
        for fmt, label in (("solo", "Ультиматум · Соло"),
                           ("duo", "Ультиматум · Дуо")):
            rows = await ult_elo_store.get_history(user_id, fmt, 10)
            for r in rows:
                out.append(
                    {
                        "kind": "ultimatum",
                        "sort_ts": _entry_ts(r.get("created_at")),
                        "date": r.get("created_at"),
                        "type": label,
                        "result": (r.get("result") or "").lower(),
                        "team": "",
                        "opponent": "",
                        "kills": None,
                        "deaths": None,
                        "elo_change": r.get("elo_change") or 0,
                    }
                )
        return out
    except Exception:
        logger.debug("profile_hub: ult history failed", exc_info=True)
        return []


async def _br_history_entries(
    guild_id: int, user_id: int
) -> list[dict[str, Any]]:
    """BR-турниры, где участвовал пользователь (только завершённые)."""
    try:
        from storage.br_store import br_store
        from models.br_tournament import BRTournamentPhase

        done_phases = {
            BRTournamentPhase.RESULTS,
            BRTournamentPhase.COMPLETE,
        }
        # Фазы-хранители истории могут отличаться — берём всё из
        # history() стора и фильтруем по дате завершения/создания.
        tournaments = br_store.get_history_by_guild(guild_id)
    except Exception:
        logger.debug("profile_hub: br history failed", exc_info=True)
        return []

    out: list[dict[str, Any]] = []
    uid = int(user_id)
    for t in tournaments:
        try:
            if t.phase not in done_phases and not (
                getattr(t, "games_finished_at", "")
                or getattr(t, "published_at", "")
            ):
                continue
            members = _br_members(t)
            if uid not in members:
                continue
            place = _br_place_for(t, uid)
            date_raw = (
                getattr(t, "games_finished_at", "")
                or getattr(t, "published_at", "")
                or getattr(t, "created_at", "")
            )
            out.append(
                {
                    "kind": "br",
                    "sort_ts": _entry_ts(date_raw),
                    "date": date_raw,
                    "type": "Battle Royale",
                    "result": "win" if place == 1 else (
                        "loss" if place else "none"),
                    "team": "",
                    "opponent": "",
                    "kills": None,
                    "deaths": None,
                    "elo_change": 0,
                    "place": place,
                }
            )
        except Exception:
            continue
    return out


def _br_members(t) -> set[int]:
    """Discord ID участников BR-турнира (players + slots teams)."""
    ids: set[int] = set()
    for p in getattr(t, "players", []) or []:
        try:
            ids.add(int(p.get("id") or p.get("discord_id") or 0))
        except (TypeError, ValueError, AttributeError):
            continue
    for slot in getattr(t, "teams", []) or []:
        for m in (slot.get("members") or []) if isinstance(slot, dict) else ():
            try:
                ids.add(int(m))
            except (TypeError, ValueError):
                continue
    for tid in getattr(t, "registered_teams", []) or []:
        pass  # team_id — не user_id, пропускаем
    ids.discard(0)
    return ids


def _br_place_for(t, user_id: int) -> int | None:
    """Место игрока в завершённом BR (best-effort по snapshot)."""
    snapshot = getattr(t, "results_snapshot", None) or []
    # players: [{"name","id"}] — имя слота/игрока для сопоставления
    name_by_id: dict[int, str] = {}
    for p in getattr(t, "players", []) or []:
        try:
            name_by_id[int(p.get("id") or 0)] = str(p.get("name") or "")
        except (TypeError, ValueError, AttributeError):
            continue
    player_name = name_by_id.get(int(user_id), "")
    best: int | None = None
    for entry in snapshot:
        if not isinstance(entry, dict):
            continue
        ename = str(entry.get("name") or "")
        place = entry.get("place")
        try:
            place = int(place)
        except (TypeError, ValueError):
            place = None
        # entry.name — имя команды/слота; у solo-формата = имя игрока.
        if player_name and ename and (
            ename == player_name or player_name in ename
        ):
            if place is not None and (best is None or place < best):
                best = place
    return best


# ---------------------------------------------------------------------------
# Раздел: Коллекция (только policy-allowed предметы)
# ---------------------------------------------------------------------------

async def fetch_collection_entries(
    guild_id: int, user_id: int, *, page: int = 1
) -> tuple[list[dict[str, Any]], int, int]:
    """Страница коллекции + число страниц + всего предметов.

    Экипированные предметы идут первыми. Удалённые категории
    (frames/colors/pets/wardrobe) отфильтровываются через
    ``collection_policy.item_allowed`` — fail-closed.
    """
    from services.collection_policy import item_allowed
    from storage.shop_store import inventory_store, shop_store

    try:
        owned = inventory_store.get_player_inventory(guild_id, user_id)
    except Exception:
        logger.debug("profile_hub: inventory unavailable", exc_info=True)
        owned = []

    entries: list[dict[str, Any]] = []
    for cos in owned:
        item = shop_store.get_item(cos.item_id)
        if not item_allowed(item):
            continue
        rarity = getattr(getattr(item, "rarity", None), "value", None) or "basic"
        entries.append(
            {
                "item_id": cos.item_id,
                "name": getattr(item, "name", "") or cos.item_id,
                "rarity": rarity,
                "equipped": bool(cos.equipped),
                "category": getattr(item, "category", "") or "",
            }
        )

    entries.sort(key=lambda e: (not e["equipped"], e["name"].lower()))

    total = len(entries)
    pages = max(1, (total + COLLECTION_PER_PAGE - 1) // COLLECTION_PER_PAGE)
    page = max(1, min(page, pages))
    start = (page - 1) * COLLECTION_PER_PAGE
    return entries[start : start + COLLECTION_PER_PAGE], pages, total


# ---------------------------------------------------------------------------
# Раздел: Free Fire
# ---------------------------------------------------------------------------

_ff_refresh_locks: dict[tuple[int, int], asyncio.Lock] = {}


async def refresh_ff_snapshot(
    guild_id: int, user_id: int
) -> dict[str, Any] | None:
    """Обновить кэш FF-данных привязки через API.

    Вызывается только по явному действию владельца (cooldown
    проверяется вызывающим кодом). Сериализуется per-user lock'ом;
    результат пишется только если привязка (rev + uid/region) не
    изменилась за время запроса — stale API-ответ не перезапишет
    новую привязку. Возвращает link-запись или None.
    """
    import asyncio

    from services.freefire_service import FreeFireError, freefire_service
    from storage.ff_links_store import ff_links_store
    from utils.ff_stats_formatter import MODE_BY_KEY

    key = (int(guild_id), int(user_id))
    lock = _ff_refresh_locks.setdefault(key, asyncio.Lock())
    async with lock:
        link = ff_links_store.get_link(guild_id, user_id)
        if not link:
            return None
        # Fencing snapshot: привязка может смениться, пока API
        # отвечает — фиксируем rev/uid/region на момент запроса.
        fence_rev = int(link.get("rev") or 0)
        uid = str(link.get("ff_uid") or "")
        region = str(link.get("region") or "ru")
        if not uid:
            return None

        info: dict[str, Any] | None = None
        stats: dict[str, Any] | None = None
        errors: list[str] = []

        if freefire_service.configured:
            try:
                info = await freefire_service.get_info(region, uid)
            except FreeFireError as e:
                errors.append(f"info: {e}")
            except Exception:
                logger.debug("profile_hub: ff info fetch failed",
                             exc_info=True)
                errors.append("info: внутренняя ошибка")
            gamemode, matchmode, _ = MODE_BY_KEY["br_career"]
            try:
                stats = await freefire_service.get_stats(
                    region, uid, gamemode=gamemode, matchmode=matchmode
                )
            except FreeFireError as e:
                errors.append(f"stats: {e}")
            except Exception:
                logger.debug("profile_hub: ff stats fetch failed",
                             exc_info=True)
                errors.append("stats: внутренняя ошибка")
        else:
            errors.append("API не настроен (FREEFIRE_API_KEY)")

        if info is None and stats is None:
            # Полный сбой — не затираем старый кэш. Возвращаем его
            # с явным маркером неудачи: вызывающий НЕ должен
            # показывать это как успешное обновление.
            current = ff_links_store.get_link(guild_id, user_id)
            if current is None:
                return None
            current = dict(current)
            current["refresh_failed"] = True
            current["last_errors"] = errors
            return current

        # Partial failure честно: пишем только успешные поля, но
        # только если привязка не сменилась за время запроса.
        try:
            written = ff_links_store.update_snapshot(
                guild_id, user_id, info=info, stats=stats,
                expected_rev=fence_rev, ff_uid=uid, region=region,
            )
        except Exception:
            # Durable-запись снапшота не подтверждена —
            # in-memory состояние откачено стором; сообщаем
            # вызывающему правду: обновление не удалось.
            logger.exception(
                "profile_hub: ff snapshot persist failed")
            current = ff_links_store.get_link(guild_id, user_id)
            if current is None:
                return None
            current = dict(current)
            current["refresh_failed"] = True
            current["last_errors"] = errors + ["сохранение не удалось"]
            return current
        if not written:
            # Привязка сменилась/удалена во время запроса —
            # возвращаем актуальное состояние без ложного кэша.
            return ff_links_store.get_link(guild_id, user_id)
        updated = ff_links_store.get_link(guild_id, user_id) or {}
        if errors:
            updated = dict(updated)
            updated["last_errors"] = errors
            updated["refresh_partial"] = True
        return updated


def ff_snapshot_summary(link: dict[str, Any]) -> dict[str, Any]:
    """Человекочитаемая сводка по кэшу FF-данных (без сырых полей)."""
    info = link.get("info") or {}
    stats = link.get("stats") or {}
    out: dict[str, Any] = {}
    try:
        from utils import ff_profile_formatter as pf

        fields = pf.basic_fields(pf.normalize_profile(info)) if info else {}
        out["nickname"] = fields.get("nickname")
        out["level"] = fields.get("level")
        cs = pf.cs_rank(fields.get("cs_points")) if info else {}
        br = pf.br_rank(fields.get("rank_points")) if info else {}
        out["cs_rank"] = cs.get("name")
        out["br_rank"] = br.get("name")
        out["cs_points"] = fields.get("cs_points")
        out["br_points"] = fields.get("rank_points")
        out["liked"] = fields.get("liked")
        out["region"] = pf.region_label(fields.get("region"))
    except Exception:
        logger.debug("profile_hub: ff summary failed", exc_info=True)
    # BR career: соло-стата — игры/победы/KD.
    try:
        solo = (stats.get("solostats") or {})
        det = solo.get("detailedstats") or {}
        kills = solo.get("kills") or 0
        deaths = det.get("deaths") or det.get("knockdowns") or 0
        out["br_games"] = solo.get("gamesplayed")
        out["br_wins"] = solo.get("wins")
        out["br_kills"] = kills
        out["br_kd"] = (
            round(float(kills) / float(deaths), 2)
            if deaths else None
        )
    except Exception:
        pass
    age = None
    try:
        from storage.ff_links_store import FFLinksStore

        age = FFLinksStore.snapshot_age(link)
    except Exception:
        pass
    out["age_seconds"] = age
    out["stale"] = age is None or age > FF_SNAPSHOT_TTL
    return out
