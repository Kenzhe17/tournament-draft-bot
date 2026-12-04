"""Squad Hub 2.0 — сервисный слой: защита активных турниров,
публичная карточка Squad Hub, рекрутинговые карточки, сводная
статистика игроков (SR/ELO).
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from datetime import datetime, timezone
from typing import Any

import discord

from models.team import (
    JOIN_APPLICATIONS, JOIN_CLOSED, JOIN_MODE_LABELS, JOIN_OPEN,
    JOIN_PASSWORD, PURPOSE_LABELS, TEAM_MAX_MEMBERS, Team,
)
from storage import squad_store
from storage.team_store import team_store, TeamStoreError

logger = logging.getLogger(__name__)

_NO_MENTIONS = discord.AllowedMentions.none()

# Debounce/coalescing обновления публичных карточек:
# guild_id -> asyncio.Task активного worker'а
_HUB_TASKS: dict[int, asyncio.Task] = {}
_HUB_GUILDS: dict[int, discord.Guild] = {}
_HUB_COALESCE_SECONDS = 1.5

# Подтверждение передачи капитанства: (guild_id, team_id) -> deadline
_PENDING_TRANSFERS: dict[tuple[int, str], tuple[int, float]] = {}
_TRANSFER_TTL = 300.0  # 5 минут на подтверждение


# ----------------------------------------------------------------------
# Защита активных турниров (BR + Cash Cup)
# ----------------------------------------------------------------------

async def is_team_in_active_tournament(guild_id: int,
                                       team_id: str) -> bool:
    """True — команда зафиксирована в активном BR или Cash Cup.

    BR: team_id в registered_teams не-завершённого и не-тестового
    турнира. Cash Cup: br_team_id совпадает с командой в статусе
    registration/running.
    """
    try:
        from models.br_tournament import BRTournamentPhase
        from storage.br_store import br_store
        for brt in br_store.all():
            if (brt and not getattr(brt, "is_test", False)
                    and int(getattr(brt, "guild_id", 0)) == int(guild_id)
                    and team_id in (brt.registered_teams or [])
                    and brt.phase not in (
                        BRTournamentPhase.COMPLETE,
                        BRTournamentPhase.CANCELLED)):
                return True
    except Exception as exc:
        logger.warning("BR protection check failed: %s", exc)

    try:
        from services.cashcup_store import cashcup_store
        state = await cashcup_store.active(guild_id)
        if state:
            for t in state.get("teams") or []:
                if t.get("br_team_id") == team_id:
                    return True
    except Exception as exc:
        logger.warning("CashCup protection check failed: %s", exc)

    return False


async def active_tournament_reason(guild_id: int, team_id: str) -> str | None:
    """Текст причины блокировки или None, если команда свободна."""
    if not await is_team_in_active_tournament(guild_id, team_id):
        return None
    return (
        "Команда зарегистрирована в активном турнире — состав, "
        "капитанство и расформирование временно заблокированы. "
        "После завершения турнира управление снова станет доступным."
    )


# ----------------------------------------------------------------------
# Статистика игроков (SR/ELO) — из существующих систем
# ----------------------------------------------------------------------

async def player_brief(guild_id: int, user_id: int,
                       guild: discord.Guild | None = None) -> dict[str, Any]:
    """Сводка по игроку: имя, SR, ELO. Нет данных — 'Не указан'."""
    name = f"<@{user_id}>"
    if guild is not None:
        m = guild.get_member(user_id)
        if m is not None:
            name = m.display_name
    sr = None
    elo = None
    try:
        from storage.player_stats_store import player_stats_store
        stats = await player_stats_store.get(guild_id, user_id)
        if stats is not None:
            sr = stats.skill_rating
            elo = stats.elo
            if stats.name:
                name = stats.name
    except Exception as exc:
        logger.debug("player_brief stats failed: %s", exc)
    return {"user_id": user_id, "name": name, "sr": sr, "elo": elo}


async def team_avg_sr(guild_id: int, members: list[int],
                      guild: discord.Guild | None = None) -> float | None:
    """Средний SR состава. None — нет данных ни у кого."""
    vals = []
    for uid in members:
        try:
            from storage.player_stats_store import player_stats_store
            stats = await player_stats_store.get(guild_id, uid)
            if stats is not None and stats.games > 0:
                vals.append(stats.skill_rating)
        except Exception:
            continue
    if not vals:
        return None
    return round(sum(vals) / len(vals), 1)


def fmt_sr(sr: float | None) -> str:
    return f"{sr:.1f}" if sr is not None else "Не указан"


def fmt_elo(elo: int | None) -> str:
    return str(elo) if elo is not None else "—"


# ----------------------------------------------------------------------
# Передача капитанства (подтверждение новым капитаном)
# ----------------------------------------------------------------------


def request_captain_transfer(guild_id: int, team_id: str,
                             new_captain_id: int) -> None:
    _PENDING_TRANSFERS[(int(guild_id), team_id)] = (
        int(new_captain_id), datetime.now(timezone.utc).timestamp()
        + _TRANSFER_TTL)


def pending_transfer_for(guild_id: int, team_id: str,
                         user_id: int) -> bool:
    """True — для этого пользователя есть ожидающее подтверждение."""
    item = _PENDING_TRANSFERS.get((int(guild_id), team_id))
    if item is None:
        return False
    cid, deadline = item
    if datetime.now(timezone.utc).timestamp() > deadline:
        _PENDING_TRANSFERS.pop((int(guild_id), team_id), None)
        return False
    return cid == int(user_id)


def consume_transfer_request(guild_id: int, team_id: str,
                             user_id: int) -> bool:
    """Атомарно забрать запрос на передачу (подтверждение)."""
    item = _PENDING_TRANSFERS.get((int(guild_id), team_id))
    if item is None:
        return False
    cid, deadline = item
    if datetime.now(timezone.utc).timestamp() > deadline or cid != int(user_id):
        return False
    _PENDING_TRANSFERS.pop((int(guild_id), team_id), None)
    return True


def cancel_transfer_request(guild_id: int, team_id: str) -> None:
    _PENDING_TRANSFERS.pop((int(guild_id), team_id), None)


# ----------------------------------------------------------------------
# Публичная карточка Squad Hub
# ----------------------------------------------------------------------
#
# Авторитетная привязка карточки — ui_bindings_store (kind
# ``squad_hub``) по контракту publish/repair из
# docs/experience4/renderer_handoff.md §2.6: intent-first
# (message_id=0 + nonce), одна попытка send, CAS-serialized
# публикация, reconcile «unknown» доставки вместо blind retry.
# Таблица squad_hub_state — legacy: используется только для
# одноразового усыновления уже опубликованной карточки.

HUB_KIND = "squad_hub"
_HUB_INTENT_TTL = 120.0  # свежий pending-intent = публикация идёт
_HUB_LOCKS: dict[int, asyncio.Lock] = {}
_HUB_VIEW_BOUND: set[int] = set()  # message_id с add_view
_HUB_ENSURE_TASKS: dict[int, asyncio.Task] = {}
_HUB_ENSURE_CTX: dict[int, tuple] = {}  # gid → (bot, guild)


def _hub_lock(guild_id: int) -> asyncio.Lock:
    lock = _HUB_LOCKS.get(guild_id)
    if lock is None:
        lock = _HUB_LOCKS[guild_id] = asyncio.Lock()
    return lock


def hub_channel_id(guild_id: int | None) -> int:
    """Настроенный канал Squad Hub (Control Center / settings)."""
    try:
        from services.discord_cfg import channel_id as _cid
        return int(_cid(guild_id, "discord.squad_hub_channel_id", 0) or 0)
    except Exception:
        return 0


def recruitment_channel_id(guild_id: int | None) -> int:
    try:
        from services.discord_cfg import channel_id as _cid
        return int(_cid(guild_id, "discord.recruitment_channel_id", 0) or 0)
    except Exception:
        return 0


async def _hub_stats(guild_id: int) -> dict[str, int]:
    return await squad_store.squad_hub_stats(guild_id)


def render_hub_card(stats: dict[str, int],
                    nonce: str = "") -> discord.ui.LayoutView:
    """Публичная карточка Squad Hub — Social-Aesthetic compact card.

    ``nonce`` — delivery-маркер: единственный технический элемент,
    muted-футер ``-# squad hub · <nonce>``. Reconcile доказывает
    владение сообщением по автору/guild/каналу/nonce — одного
    текста недостаточно (скопированный nonce не создаёт привязку).
    Кнопки — те же ``hub_buttons()``, что и у persistent
    SquadHubView: отправленное сообщение регистрируется
    discord.py автоматически, callbacks рабочие и в сессии."""
    from utils.design import colors
    from utils.design.emojis import rz_em
    from utils.design.formatters import muted
    from views.squad_hub_view import hub_buttons

    view = discord.ui.LayoutView(timeout=None)
    container = discord.ui.Container(
        accent_colour=discord.Colour(colors.SIGNATURE))
    container.add_item(discord.ui.TextDisplay(content=(
        f"{rz_em('heart')} find your people\n"
        "## squad hub\n"
        "Найди своих. Играй вместе.")))
    container.add_item(discord.ui.Separator())
    container.add_item(discord.ui.TextDisplay(content=(
        f"{rz_em('group')} **Команды:** {stats.get('teams', 0)}\n"
        f"{rz_em('bell')} **Ведут набор:** "
        f"{stats.get('recruiting', 0)}\n"
        f"{rz_em('search')} **Ищут команду:** "
        f"{stats.get('lfg', 0)}")))
    if nonce:
        container.add_item(discord.ui.TextDisplay(
            content=muted(f"squad hub · {nonce}")))
    row = discord.ui.ActionRow()
    for b in hub_buttons():
        row.add_item(b)
    container.add_item(row)
    view.add_item(container)
    return view


# ----------------------------------------------------------------------
# Publish / repair протокол (ui_bindings, renderer_handoff §2.6)
# ----------------------------------------------------------------------


def _hub_item_key(item: dict) -> str:
    return (f"{item.get('kind')}:{item.get('channel_id')}:"
            f"{item.get('message_id')}")


def _binding_items(items: list[dict]) -> tuple[dict | None, dict | None]:
    """Разделить bindings вида squad_hub на (published, intent).

    published — свежайшая запись с message_id > 0 и
    state=published; intent — запись intent-слота message_id == 0."""
    published = intent = None
    for it in items:
        mid = int(it.get("message_id") or 0)
        if mid > 0 and published is None:
            payload = it.get("payload") or {}
            if payload.get("state", "published") == "published":
                published = it
        elif mid == 0 and intent is None:
            intent = it
    return published, intent


def _find_intent(items: list[dict], channel_id: int) -> dict | None:
    """Intent-слот конкретного канала (message_id == 0).

    Все переходы intent'а фехтуются по фактической идентичности —
    channel_id + nonce из payload — поверх expected_version CAS:
    version гарантирует, что snapshot не менялся, nonce проверка
    гарантирует, что слот всё ещё принадлежит НАМ."""
    for it in items:
        if (int(it.get("message_id") or 0) == 0
                and int(it.get("channel_id") or 0) == int(channel_id)):
            return it
    return None


def _intent_nonce(item: dict | None) -> str:
    if item is None:
        return ""
    return str((item.get("payload") or {}).get("nonce") or "")


async def _hub_snapshot(guild_id: int
                        ) -> tuple[list[dict], int] | None:
    """(items, kind_version) — согласованный снимок bindings.

    Wave II ``snapshot()`` возвращает (latest, version) из одного
    read; ``get()`` — полный список items. Пара считается
    согласованной, только если ни один item не новее version и
    latest присутствует в items — иначе между чтениями была
    конкурентная запись и мы делаем re-read. Все переходы
    состояний выполняются с ``expected_version`` из этого
    снимка: CAS-конфликт → re-read/reconcile, не overwrite.
    None — store corrupt/unavailable → fail closed."""
    from storage.ui_bindings_store import ui_bindings_store
    for _ in range(3):
        try:
            latest, version = await ui_bindings_store.snapshot(
                guild_id, HUB_KIND)
            items = await ui_bindings_store.get(guild_id, HUB_KIND)
        except Exception as exc:
            logger.warning("hub bindings snapshot failed: %s", exc)
            return None
        version = int(version)
        if any(int(it.get("version") or 0) > version for it in items):
            continue
        if latest is not None and not any(
                _hub_item_key(it) == _hub_item_key(latest)
                for it in items):
            continue
        return items, version
    logger.warning("hub bindings snapshot unstable")
    return None


async def _resolve_hub_channel(guild: discord.Guild, channel_id: int
                               ) -> tuple[str, Any]:
    """('ok', channel) | ('gone', None) | ('unknown', None).

    Кэш-промах — НЕ «канала нет»: пробуем авторитетный
    fetch_channel. NotFound → gone (доказано); Forbidden/
    HTTPException/отсутствие fetch_channel → unknown."""
    ch = guild.get_channel(int(channel_id))
    if ch is not None:
        return "ok", ch
    fetch = getattr(guild, "fetch_channel", None)
    if fetch is None:
        return "unknown", None
    try:
        ch = await fetch(int(channel_id))
    except discord.NotFound:
        return "gone", None
    except Exception as exc:
        logger.info("hub channel fetch failed: %s", exc)
        return "unknown", None
    return ("ok", ch) if ch is not None else ("unknown", None)


async def _fetch_hub_message(guild: discord.Guild, binding: dict
                             ) -> tuple[Any, str]:
    """(msg, 'found') | (None, 'not_found') | (None, 'unknown').

    Только подтверждённый NotFound (сообщение или канал)
    разрешает замену привязки. Forbidden/timeout/HTTPException —
    unknown: привязка сохраняется, републикация запрещена."""
    ch_state, ch = await _resolve_hub_channel(
        guild, int(binding["channel_id"]))
    if ch_state == "gone":
        return None, "not_found"
    if ch_state != "ok" or ch is None:
        return None, "unknown"
    try:
        msg = await ch.fetch_message(int(binding["message_id"]))
    except discord.NotFound:
        return None, "not_found"
    except Exception as exc:
        logger.info("hub message fetch failed: %s", exc)
        return None, "unknown"
    return msg, "found"


async def _message_texts(msg: discord.Message) -> str:
    """Собрать весь текст сообщения (content + components V2)."""
    parts = [getattr(msg, "content", "") or ""]

    def _walk(item) -> None:
        for attr in ("content", "text", "label"):
            v = getattr(item, attr, None)
            if isinstance(v, str) and v:
                parts.append(v)
        for attr in ("children", "components"):
            for sub in getattr(item, attr, None) or []:
                _walk(sub)

    for comp in getattr(msg, "components", None) or []:
        _walk(comp)
    return "\n".join(parts)


def _bot_user_id(bot) -> int | None:
    user = getattr(bot, "user", None)
    uid = getattr(user, "id", None)
    try:
        return int(uid) if uid is not None else None
    except (TypeError, ValueError):
        return None


_DISCORD_EPOCH_MS = 1420070400000
_HUB_SCAN_LIMIT = 500
_HUB_RECONCILE_TIMEOUT = 30.0


def _snowflake_after(unix_ts: float):
    """Snowflake-граница ``after`` для channel.history: сканируем
    только сообщения, отправленные не раньше intent.ts — это
    делает проверку отсутствия nonce авторитетной, а не
    «последние N сообщений»."""
    if unix_ts <= 0:
        return None
    try:
        ms = int(unix_ts * 1000) - _DISCORD_EPOCH_MS
        if ms < 0:
            return None
        return discord.Object(id=ms << 22)
    except Exception:
        return None


def _hub_message_proven(msg, bot_id: int | None,
                        guild: discord.Guild,
                        channel) -> bool:
    """Доказательство владения сообщением: автор — сам бот,
    guild и channel совпадают. Скопированный в чужое сообщение
    nonce привязку НЕ создаёт."""
    if bot_id is None:
        return False
    author = getattr(msg, "author", None)
    try:
        if int(getattr(author, "id", -1)) != int(bot_id):
            return False
    except (TypeError, ValueError):
        return False
    mg = getattr(msg, "guild", None)
    if mg is not None:
        try:
            if int(getattr(mg, "id", -1)) != int(guild.id):
                return False
        except (TypeError, ValueError):
            return False
    mch = getattr(msg, "channel", None)
    if mch is not None:
        try:
            if int(getattr(mch, "id", -1)) != int(channel.id):
                return False
        except (TypeError, ValueError):
            return False
    return True


async def _clear_intent(gid: int, ch_id: int,
                        expected_version: int) -> tuple[str, Any]:
    """Снять intent-слот с CAS. ('absent', None) — доказанное
    отсутствие, публикация разрешена; ('unknown'/'conflict')."""
    from storage.ui_bindings_store import (
        ui_bindings_store, BindingsConflictError)
    try:
        await ui_bindings_store.remove(
            gid, HUB_KIND, ch_id, 0, expected_version=expected_version)
    except BindingsConflictError:
        return "conflict", None
    except Exception as exc:
        logger.warning("hub intent clear failed: %s", exc)
        return "unknown", None
    return "absent", None


async def _reconcile_intent(guild: discord.Guild, intent: dict,
                            bot, *, expected_version: int,
                            published: dict | None = None
                            ) -> tuple[str, Any]:
    """Разобрать незавершённый intent (stale pending / unknown).

    Сканирует историю канала ОТ intent.ts до конца (не «limit=50»):
    найдено авторское (bot) сообщение с nonce → published-binding;
    полный скан без совпадения → доказанное отсутствие. Неполный
    скан (лимит, таймаут, Forbidden, HTTP, кэш-мисс канала) →
    'unknown': intent сохраняется, дублирующая публикация
    блокируется — никакого «не нашли в 50 → failed».

    Recovery-gate: доказанное отсутствие НЕ авторизует send
    немедленно. Пока исходный издатель может быть активен
    (send в полёте дольше TTL), повторная отправка запрещена —
    сначала intent переводится в state="unknown" +
    recovery=True (updated_at=now, ts/nonce сохранены); только
    по прошествии _HUB_INTENT_TTL от recovery-claim intent
    снимается и публикация разрешается. Если published-binding
    уже существует, recovery не нужен — publish-путь и так
    недостижим, intent снимается сразу."""
    from storage.ui_bindings_store import (
        ui_bindings_store, BindingsConflictError)
    gid = int(guild.id)
    payload = dict(intent.get("payload") or {})
    nonce = str(payload.get("nonce") or "")
    ch_id = int(intent["channel_id"])

    ch_state, ch = await _resolve_hub_channel(guild, ch_id)
    if ch_state == "gone":
        # Канал удалён — доставленное сообщение не существует,
        # send в мёртвый канал невозможен: intent снимаем сразу.
        return await _clear_intent(gid, ch_id, expected_version)
    if ch_state != "ok" or ch is None:
        return "unknown", None
    if not nonce:
        # Intent без nonce невозможно доказать — не трогаем.
        return "unknown", None

    bot_id = _bot_user_id(bot)
    after = _snowflake_after(float(payload.get("ts") or 0))
    found: discord.Message | None = None
    incomplete = False

    async def _scan() -> None:
        nonlocal found, incomplete
        seen = 0
        async for m in ch.history(limit=None, after=after):
            seen += 1
            if seen > _HUB_SCAN_LIMIT:
                incomplete = True
                return
            try:
                if nonce not in await _message_texts(m):
                    continue
            except Exception:
                continue
            if _hub_message_proven(m, bot_id, guild, ch):
                found = m
                return

    try:
        await asyncio.wait_for(_scan(), _HUB_RECONCILE_TIMEOUT)
    except Exception as exc:
        logger.info("hub intent reconcile scan failed: %s", exc)
        return "unknown", None
    if incomplete:
        logger.info("hub intent reconcile scan incomplete "
                    "(>%d messages)", _HUB_SCAN_LIMIT)
        return "unknown", None

    if found is not None:
        if published is not None:
            # Авторитетная карточка уже привязана: найденное
            # сообщение — либо она сама, либо доказанный дубль.
            # Дубль удаляем, intent снимаем в любом случае.
            if not (int(published["channel_id"]) == ch_id
                    and int(published["message_id"]) == int(found.id)):
                try:
                    await found.delete()
                except Exception:
                    pass
            return await _clear_intent(gid, ch_id, expected_version)
        try:
            version = await ui_bindings_store.upsert(
                gid, HUB_KIND, ch_id, int(found.id),
                payload={"state": "published", "nonce": nonce,
                         "reconciled": True},
                expected_version=expected_version)
            await ui_bindings_store.remove(
                gid, HUB_KIND, ch_id, 0, expected_version=version)
        except BindingsConflictError:
            return "conflict", None
        except Exception as exc:
            logger.warning("hub reconcile bind failed: %s", exc)
            return "unknown", None
        return "published", found

    # Скан завершён полностью — nonce доказанно отсутствует.
    if published is not None:
        # Живая привязка есть — новой отправки не будет,
        # recovery-окно не нужно.
        return await _clear_intent(gid, ch_id, expected_version)

    now = time.time()
    updated = float(payload.get("updated_at")
                    or payload.get("ts") or 0)
    if payload.get("recovery"):
        remaining = _HUB_INTENT_TTL - (now - updated)
        if remaining > 0:
            # Recovery-claim ещё свежий — исходный издатель
            # мог быть активен; ждём и перепроверим позже.
            return "blocked", remaining
        # Recovery выдержал TTL — отсутствие доказано,
        # публикация разрешена.
        return await _clear_intent(gid, ch_id, expected_version)

    # Первый доказанный absence: НЕ снимаем intent и НЕ
    # публикуем — фиксируем recovery-claim (nonce/ts
    # сохраняются, updated_at=now), блокируя send на TTL.
    try:
        await ui_bindings_store.upsert(
            gid, HUB_KIND, ch_id, 0,
            payload={**payload, "state": "unknown",
                     "updated_at": now, "recovery": True},
            expected_version=expected_version)
    except BindingsConflictError:
        return "conflict", None
    except Exception as exc:
        logger.warning("hub intent recovery claim failed: %s", exc)
        return "unknown", None
    return "blocked", _HUB_INTENT_TTL


async def _adopt_legacy_hub_state(guild: discord.Guild, bot,
                                  *, expected_version: int
                                  ) -> tuple[str, Any]:
    """Одноразовое усыновление карточки из squad_hub_state
    (legacy-хранилище до перехода на ui_bindings).

    ('adopted', msg) | ('none', None) — legacy нет;
    ('dead', None) — legacy-сообщение/канал доказанно мертвы;
    ('unknown', None) — проверить не удалось (Forbidden/
    timeout/кэш-мисс) → НЕ публикуем дубль;
    ('conflict', None) — CAS-конфликт → re-read."""
    from storage import squad_store
    from storage.ui_bindings_store import (
        ui_bindings_store, BindingsConflictError)
    gid = int(guild.id)
    try:
        state = await squad_store.get_hub_state(gid)
    except Exception as exc:
        logger.warning("hub legacy state read failed: %s", exc)
        return "unknown", None
    if not state:
        return "none", None
    ch_state, ch = await _resolve_hub_channel(
        guild, int(state["channel_id"]))
    if ch_state == "gone":
        return "dead", None
    if ch_state != "ok" or ch is None:
        return "unknown", None
    try:
        msg = await ch.fetch_message(int(state["message_id"]))
    except discord.NotFound:
        return "dead", None
    except Exception as exc:
        logger.info("hub legacy message fetch failed: %s", exc)
        return "unknown", None
    # Legacy-привязка могла указывать на чужое/удалённое
    # сообщение — усыновляем только авторское (bot) сообщение.
    bot_id = _bot_user_id(bot)
    if bot_id is not None and not _hub_message_proven(
            msg, bot_id, guild, ch):
        return "dead", None
    try:
        await ui_bindings_store.upsert(
            gid, HUB_KIND, int(state["channel_id"]),
            int(state["message_id"]),
            payload={"state": "published", "adopted": "legacy"},
            expected_version=expected_version)
    except BindingsConflictError:
        return "conflict", None
    except Exception as exc:
        logger.warning("hub legacy adopt failed: %s", exc)
        return "unknown", None
    return "adopted", msg


async def _mark_intent_unknown(gid: int, channel_id: int,
                               nonce: str, *,
                               created_ts: float | None = None
                               ) -> None:
    """Best-effort: intent-слот → state="unknown" (CAS по
    свежему snapshot). Нужно при сбое send и при
    неподтверждённом binding — reconcile позже докажет
    доставку по nonce. Идемпотентно по ключу channel:0.

    Фехтинг по nonce: переход выполняется, только если слот
    всё ещё принадлежит ЭТОМУ nonce (или слот пуст — тогда
    восстанавливаем unknown-маркер, чтобы reconcile мог найти
    уже отправленное сообщение). Чужой intent не трогаем.
    ``ts`` — исходное время создания intent'а, сохраняется
    при переходе; ``updated_at`` — время этого перехода."""
    from storage.ui_bindings_store import (
        ui_bindings_store, BindingsConflictError)
    for _ in range(4):
        snap = await _hub_snapshot(gid)
        if snap is None:
            return
        items, version = snap
        intent = _find_intent(items, channel_id)
        if intent is not None:
            old = intent.get("payload") or {}
            if str(old.get("nonce") or "") != nonce:
                return  # слот перехвачен другим издателем
            payload = {**old, "state": "unknown",
                       "updated_at": time.time()}
        else:
            payload = {"state": "unknown", "nonce": nonce,
                       "ts": float(created_ts or time.time()),
                       "updated_at": time.time()}
        try:
            await ui_bindings_store.upsert(
                gid, HUB_KIND, int(channel_id), 0,
                payload=payload,
                expected_version=version)
            return
        except BindingsConflictError:
            continue
        except Exception as exc:
            logger.warning("hub intent unknown mark failed: %s", exc)
            return


async def _confirm_hub_publish(guild: discord.Guild, channel,
                               msg_id: int, nonce: str
                               ) -> tuple[str, Any]:
    """Подтвердить доставку: published-binding + снять intent.

    Все переходы — CAS по свежему snapshot (ожидаемая версия
    НЕ берётся из чтения до send — publish мог идти долго) и
    фехтинг по nonce: intent-слот снимается/учитывается,
    только если он всё ещё принадлежит ЭТОМУ nonce.
    'bound' — наша карточка привязана; 'duplicate' — пока шёл
    send, другой издатель подтвердил свою карточку (возвращаем
    ЕЁ сообщение, наш дубль удаляет вызывающий); 'orphan' —
    intent перехвачен другим nonce, наше сообщение не должно
    стать привязкой (вызывающий удаляет его); 'failed' —
    store нестабилен, intent остаётся для reconcile."""
    from storage.ui_bindings_store import (
        ui_bindings_store, BindingsConflictError)
    gid = int(guild.id)
    ch_id = int(channel.id)
    for _ in range(4):
        snap = await _hub_snapshot(gid)
        if snap is None:
            return "failed", None
        items, version = snap
        published, _any_intent = _binding_items(items)
        our_intent = _find_intent(items, ch_id)
        ours = our_intent is not None
        if published is not None:
            if (int(published["channel_id"]) == ch_id
                    and int(published["message_id"]) == int(msg_id)):
                # Уже привязано (retry после частичного confirm) —
                # добиваем снятие intent, если он наш.
                if (ours and _intent_nonce(our_intent) == nonce):
                    try:
                        await ui_bindings_store.remove(
                            gid, HUB_KIND, ch_id, 0,
                            expected_version=version)
                    except BindingsConflictError:
                        continue
                    except Exception:
                        pass
                return "bound", None
            # Чужая опубликованная карточка — наш msg дубль.
            other, fstate = await _fetch_hub_message(
                guild, published)
            if fstate == "found":
                return "duplicate", other
            return "failed", None
        if (ours and _intent_nonce(our_intent) != nonce):
            # Пока шёл наш send, intent-слот перехвачен другим
            # издателем — наше сообщение сирота, привязкой
            # становиться не должно.
            return "orphan", None
        try:
            new_version = await ui_bindings_store.upsert(
                gid, HUB_KIND, ch_id, int(msg_id),
                payload={"state": "published", "nonce": nonce},
                expected_version=version)
        except BindingsConflictError:
            continue
        except Exception as exc:
            logger.warning("hub publish confirm failed: %s", exc)
            return "failed", None
        if ours:
            try:
                await ui_bindings_store.remove(
                    gid, HUB_KIND, ch_id, 0,
                    expected_version=new_version)
            except BindingsConflictError:
                continue
            except Exception:
                pass
        return "bound", None
    return "failed", None


def _register_hub_view(bot, msg) -> None:
    """Persistent dispatch для hub-карточки.

    Отправленные через send(view=) сообщения discord.py
    регистрирует сам (на сессию); для adopted/reconciled/
    восстановленных после рестарта сообщений регистрируем
    SquadHubView явно — один раз на message_id. Глобальная
    регистрация без message_id (cog setup) покрывает остальные
    сообщения; дублирующих DynamicItem нет."""
    if bot is None or msg is None:
        return
    mid = int(getattr(msg, "id", 0) or 0)
    if mid <= 0 or mid in _HUB_VIEW_BOUND:
        return
    add_view = getattr(bot, "add_view", None)
    if not callable(add_view):
        return
    try:
        from views.squad_hub_view import SquadHubView
        add_view(SquadHubView(), message_id=mid)
        _HUB_VIEW_BOUND.add(mid)
    except Exception as exc:
        logger.info("hub view register failed: %s", exc)


async def hub_message_is_bound(guild_id: int, channel_id: int,
                               message_id: int) -> bool:
    """Binding-авторитет карточки: True, только если сообщение
    является текущей published-привязкой kind=squad_hub.

    Используется callbacks публичной карточки: кнопки на
    orphan/устаревшей/скопированной карточке (intent не
    подтверждён, привязка снята или перехвачена) отвечают
    ephemeral-отказом вместо работы от имениguild."""
    from storage.ui_bindings_store import ui_bindings_store
    try:
        items = await ui_bindings_store.get(
            int(guild_id), HUB_KIND)
    except Exception as exc:
        logger.info("hub binding check failed: %s", exc)
        return False
    for it in items:
        payload = it.get("payload") or {}
        if (int(it.get("message_id") or 0) == int(message_id)
                and int(it.get("channel_id") or 0) == int(channel_id)
                and payload.get("state", "published") == "published"):
            return True
    return False


async def _publish_hub_card(guild: discord.Guild, channel, bot,
                            *, expected_version: int
                            ) -> discord.Message | None:
    """Intent-first публикация карточки (одна попытка send).

    Claim intent-слота — CAS по версии из согласованного
    snapshot: конкурентный издатель (в т.ч. другой процесс)
    получает BindingsConflictError и НЕ отправляет дубликат.
    Send идёт вне CAS; сбой send → intent в state="unknown"
    (blind retry запрещён — сначала authoritative reconcile).
    Подтверждение — _confirm_hub_publish со своим CAS-протоколом:
    publish мог идти долго, версия могла уйти вперёд."""
    from storage.ui_bindings_store import (
        ui_bindings_store, BindingsConflictError)
    gid = int(guild.id)
    stats = await _hub_stats(gid)
    nonce = secrets.token_hex(6)
    claim_ts = time.time()
    try:
        await ui_bindings_store.upsert(
            gid, HUB_KIND, int(channel.id), 0,
            payload={"state": "pending", "nonce": nonce,
                     "ts": claim_ts, "updated_at": claim_ts},
            expected_version=expected_version)
    except BindingsConflictError:
        raise  # CAS-конфликт claim'а — caller перечитает state
    except Exception as exc:
        logger.warning("hub intent upsert failed: %s", exc)
        return None
    try:
        msg = await channel.send(
            view=render_hub_card(stats, nonce=nonce),
            allowed_mentions=_NO_MENTIONS)
    except Exception as exc:
        logger.warning("hub card send failed: %s", exc)
        await _mark_intent_unknown(
            gid, int(channel.id), nonce, created_ts=claim_ts)
        return None
    outcome, other = await _confirm_hub_publish(
        guild, channel, int(msg.id), nonce)
    if outcome == "bound":
        _register_hub_view(bot, msg)
        return msg
    if outcome == "orphan":
        # Intent перехвачен другим издателем — наше сообщение
        # доказанный сирота: удаляем, чтобы не осталось
        # карточки с мёртвыми/чужими callbacks.
        try:
            await msg.delete()
        except Exception:
            pass
        return None
    if outcome == "duplicate":
        # Параллельный издатель подтвердил свою карточку —
        # наше сообщение доказанный дубль, убираем его и
        # возвращаем авторитетное. Наш intent (если ещё наш)
        # помечаем unknown — reconcile докажет отсутствие.
        try:
            await msg.delete()
        except Exception:
            pass
        await _mark_intent_unknown(
            gid, int(channel.id), nonce, created_ts=claim_ts)
        _register_hub_view(bot, other)
        return other
    # "failed": send прошёл, binding не подтверждён — intent
    # помечается unknown (nonce-fenced), reconcile найдёт
    # сообщение по nonce и привяжет или докажет отсутствие.
    # Сообщение НЕ удаляем: это и есть «unknown delivery»,
    # которое контракт обязан reconcile'ить, а не терять.
    await _mark_intent_unknown(
        gid, int(channel.id), nonce, created_ts=claim_ts)
    return None


def _schedule_hub_ensure_retry(gid: int, bot, guild,
                               delay: float) -> None:
    """Отложенный повтор ensure после recovery-окна.

    ensure_hub_card вызывается только на старте; без retry
    карточка оставалась бы отсутствующей до рестарта. Один
    coalesced task на guild: перепроверка состояния через
    delay секунд (CAS-протокол внутри ensure сам решит,
    что делать — publish только если recovery выдержан)."""
    task = _HUB_ENSURE_TASKS.get(gid)
    if task is not None and not task.done():
        return
    _HUB_ENSURE_CTX[gid] = (bot, guild)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _worker() -> None:
        try:
            await asyncio.sleep(max(1.0, float(delay)))
            ctx = _HUB_ENSURE_CTX.pop(gid, None)
            if ctx is None:
                return
            bot_, guild_ = ctx
            await ensure_hub_card(bot_, guild_)
        except Exception as exc:
            logger.info("hub ensure retry failed: %s", exc)
        finally:
            _HUB_ENSURE_TASKS.pop(gid, None)

    _HUB_ENSURE_TASKS[gid] = loop.create_task(_worker())


async def ensure_hub_card(bot: discord.Client,
                          guild: discord.Guild) -> discord.Message | None:
    """Гарантировать ровно одну авторитетную карточку Squad Hub.

    Per-guild asyncio.Lock — только coalescing/оптимизация;
    корректность при независимых издателях (и процессах)
    обеспечивает CAS expected_version на каждом переходе
    ui_bindings. Канал берётся из настроек; канал не создаётся
    автоматически."""
    async with _hub_lock(int(guild.id)):
        return await _ensure_hub_card(bot, guild)


async def _ensure_hub_card(bot, guild: discord.Guild
                           ) -> discord.Message | None:
    """Core ensure без process-lock'а — все переходы через
    согласованный snapshot + CAS. 'unknown'/'conflict' →
    re-read/reconcile; 'unknown' fetch → fail closed."""
    from storage.ui_bindings_store import (
        ui_bindings_store, BindingsConflictError)
    gid = int(guild.id)
    for _ in range(4):
        snap = await _hub_snapshot(gid)
        if snap is None:
            return None
        items, version = snap
        published, intent = _binding_items(items)

        if intent is not None:
            payload = intent.get("payload") or {}
            state = str(payload.get("state") or "pending")
            ts = float(payload.get("ts") or 0)
            if (state == "pending"
                    and time.time() - ts < _HUB_INTENT_TTL):
                # Публикация другого издателя в процессе —
                # recovery-claim не должен её обгонять.
                return None
            status, msg = await _reconcile_intent(
                guild, intent, bot, expected_version=version,
                published=published)
            if status == "conflict":
                continue
            if status in ("unknown", "blocked"):
                # 'unknown' — проверить не удалось;
                # 'blocked' — recovery-окно ещё идёт: в обоих
                # случаях intent сохранён, send заблокирован.
                # Для blocked планируем отложенный retry —
                # ensure на старте больше не позовут.
                if status == "blocked":
                    try:
                        delay = float(msg)
                    except (TypeError, ValueError):
                        delay = _HUB_INTENT_TTL
                    _schedule_hub_ensure_retry(
                        gid, bot, guild, delay)
                return None
            if status == "published":
                _register_hub_view(bot, msg)
                return msg
            continue  # absent → re-snapshot

        if published is not None:
            msg, fstate = await _fetch_hub_message(guild, published)
            if fstate == "found":
                _register_hub_view(bot, msg)
                return msg
            if fstate == "unknown":
                # Forbidden/timeout — привязка живая, просто
                # недоступна сейчас: НЕ снимаем, НЕ републикуем.
                return None
            # Подтверждённый NotFound — привязку снимаем CAS'ом.
            try:
                await ui_bindings_store.remove(
                    gid, HUB_KIND, int(published["channel_id"]),
                    int(published["message_id"]),
                    expected_version=version)
            except BindingsConflictError:
                continue
            except Exception as exc:
                logger.warning("hub stale binding remove failed: %s",
                               exc)
                return None
            continue

        # Bindings пусты — legacy adopt (CAS по той же версии:
        # гонка с первым publish разрешается конфликтом).
        status, msg = await _adopt_legacy_hub_state(
            guild, bot, expected_version=version)
        if status == "conflict":
            continue
        if status == "unknown":
            return None
        if status == "adopted":
            _register_hub_view(bot, msg)
            return msg
        # 'none'/'dead' → intent-first publish в настроенный канал
        channel_id = hub_channel_id(gid)
        if not channel_id:
            return None
        ch_state, channel = await _resolve_hub_channel(
            guild, channel_id)
        if ch_state != "ok" or channel is None:
            return None
        try:
            return await _publish_hub_card(
                guild, channel, bot, expected_version=version)
        except BindingsConflictError:
            continue
        except Exception as exc:
            logger.warning("hub publish failed: %s", exc)
            return None
    return None


async def refresh_hub_card(guild: discord.Guild) -> None:
    """Обновить счётчики карточки (debounced через schedule)."""
    schedule_hub_refresh(guild)


def schedule_hub_refresh(guild: discord.Guild) -> None:
    """Отложенное обновление карточки: несколько изменений подряд
    схлопываются в одну правку сообщения (coalescing window)."""
    gid = int(guild.id)
    _HUB_GUILDS[gid] = guild
    task = _HUB_TASKS.get(gid)
    if task is not None and not task.done():
        return  # worker уже запланирован — он перечитает состояние
    _HUB_TASKS[gid] = asyncio.get_event_loop().create_task(
        _hub_refresh_worker(gid))


async def _hub_refresh_worker(gid: int) -> None:
    try:
        await asyncio.sleep(_HUB_COALESCE_SECONDS)
        guild = _HUB_GUILDS.get(gid)
        if guild is None:
            return
        await _do_hub_refresh(guild)
    except Exception as exc:
        logger.warning("hub refresh failed: %s", exc)
    finally:
        _HUB_TASKS.pop(gid, None)


async def _do_hub_refresh(guild: discord.Guild) -> None:
    """Обновить счётчики привязанной карточки (ui_bindings).

    Редактируется только сообщение, реально привязанное к
    kind=squad_hub. Tri-state fetch: только подтверждённый
    NotFound снимает привязку (CAS); Forbidden/timeout —
    привязка сохраняется, правка пропускается."""
    from storage.ui_bindings_store import (
        ui_bindings_store, BindingsConflictError)
    gid = int(guild.id)
    snap = await _hub_snapshot(gid)
    if snap is None:
        return
    items, version = snap
    published, _intent = _binding_items(items)
    if published is None:
        return
    msg, fstate = await _fetch_hub_message(guild, published)
    if fstate == "unknown":
        return
    if fstate == "not_found":
        try:
            await ui_bindings_store.remove(
                gid, HUB_KIND, int(published["channel_id"]),
                int(published["message_id"]),
                expected_version=version)
        except Exception:
            pass
        return
    stats = await _hub_stats(gid)
    nonce = str((published.get("payload") or {}).get("nonce") or "")
    try:
        await msg.edit(
            view=render_hub_card(stats, nonce=nonce),
            allowed_mentions=_NO_MENTIONS)
    except (discord.NotFound, discord.Forbidden) as exc:
        logger.info("hub card edit skipped: %s", exc)


async def restore_hub_views(bot: discord.Client) -> int:
    """Восстановить persistent views карточек Squad Hub после рестарта.

    Авторитетный источник — ui_bindings (kind=squad_hub):
    view регистрируется только для реально привязанных и
    подтверждённо живых сообщений (tri-state fetch — unknown
    не регистрирует и не снимает привязку). Возвращает число
    восстановленных сообщений."""
    restored = 0
    for guild in bot.guilds:
        gid = int(guild.id)
        snap = await _hub_snapshot(gid)
        if snap is None:
            continue
        items, _version = snap
        published, _intent = _binding_items(items)
        if published is not None:
            msg, fstate = await _fetch_hub_message(guild, published)
            if fstate == "found":
                _register_hub_view(bot, msg)
                restored += 1
        # Рекрутинговые карточки: dispatch кнопок squad:rec:* уже
        # зарегистрирован глобально через DynamicItem (setup),
        # привязка к сообщению не требуется — только проверяем,
        # что сохранённые сообщения ещё живы.
        for team in team_store.get_by_guild(guild.id):
            if team.recruitment_message_id and team.recruitment_channel_id:
                ch = guild.get_channel(team.recruitment_channel_id)
                if ch is not None:
                    try:
                        await ch.fetch_message(team.recruitment_message_id)
                        restored += 1
                    except (discord.NotFound, discord.Forbidden):
                        pass
    return restored


# ----------------------------------------------------------------------
# Рекрутинговая карточка команды
# ----------------------------------------------------------------------

async def _card_view(guild: discord.Guild, team: Team):
    from views.team_recruit_view import render_recruit_card
    stats = await _recruit_stats(guild, team)
    return await render_recruit_card(guild, team, stats)


async def _edit_bound_card(guild: discord.Guild,
                           team: Team) -> discord.Message | None:
    """Отредактировать привязанную карточку на месте.

    Никогда не переносит и не удаляет объявление — используется
    для синхронизации состава и обычного обновления."""
    if not (team.recruitment_channel_id
            and team.recruitment_message_id):
        return None
    ch = guild.get_channel(team.recruitment_channel_id)
    if ch is None:
        return None
    try:
        msg = await ch.fetch_message(team.recruitment_message_id)
    except (discord.NotFound, discord.Forbidden):
        return None
    view = await _card_view(guild, team)
    await msg.edit(view=view, allowed_mentions=_NO_MENTIONS)
    return msg


async def post_public_card(guild: discord.Guild,
                           team: Team,
                           channel: discord.abc.Messageable
                           ) -> discord.Message | None:
    """Публичный просмотр карточки (/team status, /team create).

    Показывает карточку в ``channel`` для всех. Привязанное
    объявление о наборе НЕ удаляется и НЕ переносится:

    - привязанная карточка в этом же канале → редактируется;
    - привязанная карточка в другом канале → публикуется копия
      просмотра без смены привязки;
    - карточки нет → сообщение публикуется и становится
      привязанной (создание привязки best-effort).
    """
    fresh = await team_store.refresh_from_db(team.team_id) or team
    view = await _card_view(guild, fresh)

    bound_ch = fresh.recruitment_channel_id
    bound_msg = fresh.recruitment_message_id
    has_bound = bool(bound_ch and bound_msg)

    if has_bound and bound_ch == channel.id:
        try:
            msg = await channel.fetch_message(bound_msg)
            await msg.edit(view=view, allowed_mentions=_NO_MENTIONS)
            return msg
        except (discord.NotFound, discord.Forbidden):
            pass

    msg = await channel.send(view=view, allowed_mentions=_NO_MENTIONS)
    if not has_bound:
        try:
            await team_store.set_recruit_card(
                fresh.team_id, channel.id, msg.id)
        except Exception as exc:
            # Предыдущей привязки не было — рабочую карточку
            # удалять не нужно; сообщение остаётся непривязанной
            # (но функциональной) копией.
            logger.info("recruit card bind failed: %s", exc)
    return msg


async def publish_recruitment_card(bot: discord.Client,
                                   guild: discord.Guild,
                                   team: Team,
                                   *,
                                   create_if_missing: bool = True,
                                   fallback_channel: discord.abc.Messageable
                                   | None = None
                                   ) -> discord.Message | None:
    """Опубликовать/перенести объявление о наборе (только капитан).

    Целевой канал: настроенный ``discord.recruitment_channel_id``;
    если он не задан — ``fallback_channel`` (канал, откуда вызвано
    действие). Существующая привязанная карточка редактируется на
    месте; перенос происходит только при явной публикации: новая
    привязка сохраняется ПЕРЕД удалением старого сообщения — при
    ошибке сохранения прежняя рабочая карточка сохраняется.
    ``create_if_missing=False`` — только обновить уже привязанную
    карточку (синхронизация состава).
    """
    fresh = await team_store.refresh_from_db(team.team_id) or team
    has_card = bool(fresh.recruitment_channel_id
                    and fresh.recruitment_message_id)
    if not has_card and not create_if_missing:
        return None

    # Целевой канал: настроенный канал рекрутинга имеет ПРИОРИТЕТ
    # над каналом вызова — даже если карточка уже привязана в
    # другом канале, явная публикация переносит объявление туда.
    channel_id = recruitment_channel_id(guild.id)
    channel = guild.get_channel(channel_id) if channel_id else None
    if channel is None:
        channel = fallback_channel

    if has_card:
        # Редактируем на месте только если карточка уже в целевом
        # канале (или целевой канал неизвестен — тогда просто
        # обновляем, где она есть).
        bound_ch = fresh.recruitment_channel_id
        if channel is None or bound_ch == channel.id:
            edited = await _edit_bound_card(guild, fresh)
            if edited is not None:
                return edited
        # Иначе — привязанная карточка в другом канале: идём на
        # переопубликацию/перенос ниже.
        if channel is None:
            return None

    if channel is None:
        return None

    view = await _card_view(guild, fresh)
    old_ch_id = fresh.recruitment_channel_id
    old_msg_id = fresh.recruitment_message_id

    msg = await channel.send(view=view, allowed_mentions=_NO_MENTIONS)
    try:
        ok = await team_store.set_recruit_card(
            fresh.team_id, channel.id, msg.id)
    except Exception as exc:
        logger.warning("recruit card bind failed: %s", exc)
        ok = False
    if not ok:
        # Новая привязка не сохранена — старое объявление (если
        # было) остаётся рабочим; сироту убираем.
        try:
            await msg.delete()
        except (discord.NotFound, discord.Forbidden,
                discord.HTTPException):
            pass
        return None

    # Привязка сохранена — теперь можно убрать старое сообщение.
    if old_ch_id and old_msg_id and not (
            old_ch_id == channel.id and old_msg_id == msg.id):
        old_ch = guild.get_channel(old_ch_id)
        if old_ch is not None:
            try:
                old = await old_ch.fetch_message(old_msg_id)
                await old.delete()
            except (discord.NotFound, discord.Forbidden,
                    discord.HTTPException):
                pass
    fresh.recruitment_channel_id = channel.id
    fresh.recruitment_message_id = msg.id
    return msg


async def _recruit_stats(guild: discord.Guild,
                         team: Team) -> dict[str, Any]:
    avg_sr = await team_avg_sr(guild.id, team.members, guild)
    captain = guild.get_member(team.captain_id)
    return {
        "avg_sr": avg_sr,
        "captain_name": (captain.display_name if captain else
                         f"<@{team.captain_id}>"),
    }


async def sync_recruit_card(bot: discord.Client,
                            guild: discord.Guild,
                            team_id: str) -> None:
    """Обновить привязанную карточку после изменения состава —
    только если карточка уже опубликована. Карточка правится
    на месте, без переноса и удаления."""
    try:
        team = await team_store.refresh_from_db(team_id)
        if team is not None and (team.recruitment_channel_id
                                 or team.recruitment_message_id):
            await _edit_bound_card(guild, team)
    except Exception as exc:
        logger.info("recruit card sync failed: %s", exc)


async def close_recruitment_card(bot: discord.Client,
                                 guild: discord.Guild,
                                 team: Team) -> None:
    """Обновить карточку после заполнения/закрытия набора."""
    try:
        await publish_recruitment_card(bot, guild, team)
    except Exception as exc:
        logger.info("recruit card refresh failed: %s", exc)


async def archive_recruitment_card(bot: discord.Client,
                                   guild: discord.Guild,
                                   team_name: str) -> None:
    """Пометить карточку расформированной команды."""
    # Карточка удаляется из teams каскадом — ищем по сохранённым id
    # невозможно после delete; вызыется ДО disband с team объектом.
    pass  # реализовано в потоке расформирования


# ----------------------------------------------------------------------
# Утилиты для видов
# ----------------------------------------------------------------------


async def member_line(guild: discord.Guild, team: Team,
                      index: int) -> str:
    """Строка участника для карточки команды."""
    uid = team.members[index]
    m = guild.get_member(uid)
    name = m.display_name if m else f"<@{uid}>"
    brief = await player_brief(guild.id, uid, guild)
    role = "Капитан" if uid == team.captain_id else "Участник"
    return f"{index + 1:02d}. {name} — {role} · SR {fmt_sr(brief['sr'])}"


def join_mode_allows_view(team: Team) -> bool:
    return True


def can_apply(team: Team) -> bool:
    return (team.recruiting and not team.is_full()
            and team.join_mode == JOIN_APPLICATIONS)


def can_join_open(team: Team) -> bool:
    return (team.recruiting and not team.is_full()
            and team.join_mode == JOIN_OPEN)


def needs_password(team: Team) -> bool:
    """Вход по паролю доступен при свободном месте — флаг
    ``recruiting`` (публичный набор) не требуется: пароль сам по
    себе согласие капитана, иначе legacy password-команды потеряли
    бы возможность пополнения состава."""
    return (not team.is_full()
            and team.join_mode == JOIN_PASSWORD)
