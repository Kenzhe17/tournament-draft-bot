"""BR Room System 2.0 — публикация реквизитов комнаты (hardening).

Одна кнопка «Данные» → модалка → новое публичное сообщение
«Комната открыта» с пингом роли уведомлений, embed (пароль и время
видны всем, ID — нет) и кнопкой «ID» для участников турнира.

Crash-safety: намерение публикации (pending_publication)
сохраняется в br_store ДО обращения к Discord; после send
фиксируется message_id. При рестарте незавершённая публикация
восстанавливается по уникальному publication_id — уже отправленное
сообщение принимается (adopt), повторный пинг не создаётся.

Идентификация карточек — только по namespace компонента
``br2:id:{gid}:{cid}:{tid}:{pub}`` + автору + каналу + publication_id;
заголовок embed как идентификатор не используется.

Роль уведомлений: ownership через ``t.notify_role_grants`` —
снимаются только роли, выданные системой BR.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import discord

from models.br_tournament import BRTournament, BRTournamentPhase
from services.br_locks import get_br_lock_key
from storage.br_room_pending import br_room_pending
from storage.br_store import br_store

logger = logging.getLogger(__name__)

# Роль уведомлений BR. Переопределяется env BR_NOTIFY_ROLE_ID.
BR_NOTIFY_ROLE_ID = int(os.getenv("BR_NOTIFY_ROLE_ID", "1575888148955791370"))

# Фазы, в которых разрешены публикация комнаты и участие в выдаче
# роли уведомлений. REGISTRATION исключена сознательно: роль
# выдаётся только после старта (draw → DRAFT/PLAYING).
ROOM_PUBLISH_PHASES = (
    BRTournamentPhase.DRAFT,
    BRTournamentPhase.PLAYING,
    BRTournamentPhase.COLLECT,
)
ROLE_ACTIVE_PHASES = ROOM_PUBLISH_PHASES

# custom_id кнопки «ID»: br2:id:{gid}:{cid}:{tid_token}:{pub}
# tid_token — первые 8 «безопасных» символов id турнира (uuid
# не помещается в лимит 100 символов Discord). Обратная
# совместимость: legacy-формат br2:id:{gid}:{cid}:{pub} тоже
# распознаётся (tid отсутствует).
_TID_SAFE = re.compile(r"[^A-Za-z0-9_-]")
T_ROOM_ID = re.compile(
    r"^br2:id:(?P<gid>\d+):(?P<cid>\d+)"
    r"(?::(?P<tid>[A-Za-z0-9_-]{1,12}))?"
    r":(?P<pub>[0-9a-f]{8,32})$"
)

ROOM_CARD_COLOR = discord.Color.from_rgb(69, 69, 69)
ROOM_CARD_TITLE = "Комната открыта"

MAX_SUBMIT_IDS = 100          # журнал обработанных interaction id
PENDING_MAX_ATTEMPTS = 8      # авто-повторов восстановления публикации
SWEEP_HISTORY_LIMIT = 500     # глубина scan при sweep дублей
PENDING_SCAN_LIMIT = 1000     # глубина scan при поиске pending-карточки
RECONCILE_MIN_INTERVAL = 300  # сек — периодический recovery (с backoff)


# ---------------------------------------------------------------------------
# Участники и права на ID
# ---------------------------------------------------------------------------


def participant_ids(t: BRTournament) -> set[int]:
    """Фактические участники турнира (все форматы BR).

    Только подтверждённые слоты: pending-инвайты Duo, исключённые и
    не вошедшие в составы игроки сюда не попадают. Капитан Squad
    Team и обычный член отряда имеют равный доступ.
    """
    ids: set[int] = set()
    for slot in t.filled_slots():
        ids.update(t.slot_member_ids(slot))
    if not ids and t.registered_teams:
        # Legacy squad-team без слотов: участники — члены
        # зарегистрированных команд.
        try:
            from storage.team_store import team_store
            for team_id in t.registered_teams:
                team = team_store.get(team_id)
                if team:
                    ids.update(int(m) for m in team.members)
        except Exception as exc:  # pragma: no cover - защитный контур
            logger.debug("BR room participant fallback failed: %s", exc)
    return ids


def is_room_participant(t: BRTournament, user_id: int) -> bool:
    return int(user_id) in participant_ids(t)


def _tid_token(tid: Any) -> str:
    return _TID_SAFE.sub("", str(tid))[:8]


def _parse_room_custom_id(custom_id: str) -> dict[str, str] | None:
    m = T_ROOM_ID.match(str(custom_id or ""))
    if not m:
        return None
    return {
        "gid": m.group("gid"),
        "cid": m.group("cid"),
        "tid": m.group("tid") or "",
        "pub": m.group("pub"),
    }


def _iter_component_custom_ids(message) -> list[str]:
    """custom_id всех кнопок/селектов сообщения (CV1 components)."""
    ids: list[str] = []
    for row in getattr(message, "components", None) or []:
        for child in getattr(row, "children", []) or []:
            cid = getattr(child, "custom_id", None)
            if cid:
                ids.append(str(cid))
    return ids


# ---------------------------------------------------------------------------
# Сборка карточки
# ---------------------------------------------------------------------------


def _room_allowed_mentions(is_test: bool) -> discord.AllowedMentions:
    if is_test:
        return discord.AllowedMentions.none()
    return discord.AllowedMentions(
        everyone=False,
        users=False,
        roles=[discord.Object(id=BR_NOTIFY_ROLE_ID)],
        replied_user=False,
    )


def room_message_parts(
    guild_id: int,
    channel_id: int,
    tournament_id: Any,
    publication_id: str,
    room_id: str,
    password: str,
    start_time: str,
    is_test: bool = False,
) -> tuple[str | None, discord.Embed, discord.ui.View]:
    """(content, embed, view) публичной карточки комнаты.

    ID комнаты в content/embed/custom_id не попадает — только в
    ephemeral-ответ кнопки «ID».
    """
    content = None if is_test else f"<@&{BR_NOTIFY_ROLE_ID}>"
    embed = discord.Embed(
        title=ROOM_CARD_TITLE,
        description=(
            f"Пароль: `{password}`\n"
            f"Время старта: **{start_time}**"
        ),
        color=ROOM_CARD_COLOR,
    )
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(
        style=discord.ButtonStyle.primary,
        label="ID",
        custom_id=(f"br2:id:{guild_id}:{channel_id}:"
                   f"{_tid_token(tournament_id)}:{publication_id}"),
    ))
    return content, embed, view


# ---------------------------------------------------------------------------
# Поиск карточек в канале (namespace-safe)
# ---------------------------------------------------------------------------


def _message_is_room_card(message, bot_user_id: int,
                          gid: int, cid: int) -> dict[str, str] | None:
    """Разбор карточки комнаты по компоненту: автор=бот, custom_id
    br2:id с совпадающими guild/channel. Иначе None — чужие
    системы (CS/MM/Cash Cup/другие embed) не трогаем."""
    author = getattr(message, "author", None)
    if author is None or getattr(author, "id", None) != bot_user_id:
        return None
    for cid_str in _iter_component_custom_ids(message):
        parsed = _parse_room_custom_id(cid_str)
        if parsed is None:
            continue
        if int(parsed["gid"]) != int(gid) \
                or int(parsed["cid"]) != int(cid):
            continue
        return parsed
    return None


async def find_room_card_by_pub(channel, bot_user_id: int,
                                gid: int, cid: int,
                                pub: str,
                                limit: int = PENDING_SCAN_LIMIT):
    """Найти сообщение карточки комнаты с данным publication_id.

    Скан истории до ``limit`` сообщений (не «последние 100»).
    Возвращает Message или None.
    """
    if not bot_user_id or bot_user_id < 0:
        return None
    try:
        async for m in channel.history(limit=limit):
            parsed = _message_is_room_card(m, bot_user_id, gid, cid)
            if parsed is not None and parsed["pub"] == pub:
                return m
    except Exception as exc:  # noqa: BLE001
        logger.warning("BR room card scan failed ch=%s: %s", cid, exc)
    return None


# ---------------------------------------------------------------------------
# Проверки перед публикацией
# ---------------------------------------------------------------------------


async def _resolve_notify_role(guild: discord.Guild):
    """(role, error). NotFound → (None, 'missing'); прочие сбои API —
    (None, 'api')."""
    role = guild.get_role(BR_NOTIFY_ROLE_ID)
    if role is not None:
        return role, ""
    try:
        role = await guild.fetch_role(BR_NOTIFY_ROLE_ID)
        return role, ""
    except discord.NotFound:
        return None, "missing"
    except Exception as exc:  # noqa: BLE001
        logger.warning("BR notify role fetch failed guild=%s: %s",
                       guild.id, exc)
        return None, "api"


async def check_notify_role(guild: discord.Guild,
                            channel=None) -> tuple[bool, str]:
    """Готовность роли уведомлений и канала к публикации.

    Проверяет эффективные права бота: роль существует и ниже роли
    бота, mentionable (или право mention everyone), send/embed/
    read_history в канале публикации.
    """
    role, err = await _resolve_notify_role(guild)
    if role is None:
        if err == "missing":
            return False, "Роль уведомлений BR не найдена на сервере."
        return False, "Не удалось проверить роль уведомлений (API)."
    me = getattr(guild, "me", None)
    if me is None:
        return False, "Не удалось определить права бота."
    perms = getattr(me, "guild_permissions", None)
    if perms is None or not getattr(perms, "manage_roles", False):
        return False, "У бота нет права Manage Roles."
    if role.position >= me.top_role.position:
        return False, "Роль уведомлений выше роли бота в иерархии."
    can_mention = bool(getattr(role, "mentionable", False)) or bool(
        getattr(perms, "mention_everyone", False))
    if not can_mention:
        return False, ("Роль уведомлений не mentionable, а у бота "
                       "нет права упоминать все роли.")
    if channel is not None:
        per_fn = getattr(channel, "permissions_for", None)
        if per_fn is not None:
            cp = per_fn(me)
            for attr, label in (("send_messages", "отправлять сообщения"),
                                ("embed_links", "встраивать embed"),
                                ("read_message_history",
                                 "читать историю канала")):
                if not getattr(cp, attr, False):
                    return False, (f"У бота нет права {label} "
                                   "в канале турнира.")
    return True, ""


# ---------------------------------------------------------------------------
# Удаление карточек и обязательства
# ---------------------------------------------------------------------------


async def _delete_message_safe(channel, message_id: int,
                               gid: int = 0, cid: int = 0,
                               tid: str = "") -> bool:
    """True — сообщение удалено или уже отсутствует (NotFound).

    При неудаче обязательство дублируется в br_room_pending —
    переживает purge турнира и рестарт.
    """
    try:
        msg = channel.get_partial_message(int(message_id))
        await msg.delete()
        br_room_pending.remove(int(message_id))
        return True
    except discord.NotFound:
        br_room_pending.remove(int(message_id))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("BR room card delete failed mid=%s: %s",
                       message_id, exc)
        if gid and cid:
            try:
                br_room_pending.add(gid, cid, tid, int(message_id))
            except Exception:  # noqa: BLE001
                pass
        return False


async def flush_pending_deletes(channel, t: BRTournament) -> list[int]:
    """Удалить карточки из room_pub.pending_delete. Возвращает
    оставшиеся (неудачные) id."""
    pub = t.room_pub or {}
    pending = [int(x) for x in pub.get("pending_delete") or []]
    if not pending:
        return []
    remaining: list[int] = []
    for mid in pending:
        if not await _delete_message_safe(
                channel, mid, t.guild_id, t.channel_id, str(t.id)):
            remaining.append(mid)
    if remaining != pending:
        pub["pending_delete"] = remaining
        try:
            br_store.set(t)
        except Exception as exc:  # noqa: BLE001
            logger.error("BR room_pub save after delete flush failed: %s",
                         exc)
    return remaining


# ---------------------------------------------------------------------------
# Публикация (вызывается под get_br_lock_key)
# ---------------------------------------------------------------------------


def _new_submit_ids(pub_state: dict, submit_id: str) -> list[str]:
    ids = [str(x) for x in (pub_state.get("submit_ids") or [])]
    if submit_id and submit_id not in ids:
        ids.append(submit_id)
    return ids[-MAX_SUBMIT_IDS:]


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def publish_room_card(
    client,
    guild: discord.Guild,
    channel,
    t: BRTournament,
    room_id: str,
    password: str,
    start_time: str,
    published_by: int,
    submit_id: str = "",
) -> dict[str, Any]:
    """Опубликовать новую карточку комнаты. Вызывающий код обязан
    держать get_br_lock_key(guild_id, channel_id, tid).

    Порядок: персистентное намерение (pending_publication) →
    Discord send → фиксация message_id → удаление предыдущей.
    """
    pub_state = dict(t.room_pub or {})
    submit_ids = _new_submit_ids(pub_state, submit_id)
    if submit_id and submit_id in (pub_state.get("submit_ids") or []):
        return {"ok": True, "duplicate": True,
                "publication_id": pub_state.get("publication_id", "")}

    room_id = str(room_id).strip()
    password = str(password).strip()
    start_time = str(start_time).strip()
    if not room_id or not password or not start_time:
        return {"ok": False, "error": "Все поля обязательны."}
    if len(room_id) > 64 or len(password) > 64 or len(start_time) > 100:
        return {"ok": False, "error": "Слишком длинные значения полей."}

    is_test = bool(getattr(t, "is_test", False))
    publication_id = uuid.uuid4().hex[:16]
    pending = {
        "publication_id": publication_id,
        "room_id": room_id,
        "password": password,
        "start_time": start_time,
        "published_by": int(published_by),
        "submit_id": submit_id or "",
        "created_at": _iso_now(),
        "attempts": 0,
        "state": "pending",
    }
    # 1) Намерение публикации — до Discord API.
    t.room_pub = {**pub_state,
                  "pending_publication": pending,
                  "submit_ids": submit_ids}
    try:
        br_store.set(t)
    except Exception as exc:  # noqa: BLE001
        t.room_pub = pub_state
        logger.error("BR room pending save failed tid=%s: %s", t.id, exc)
        return {"ok": False,
                "error": "Не удалось сохранить состояние публикации."}

    # 2) Discord send.
    content, embed, view = room_message_parts(
        t.guild_id, t.channel_id, t.id, publication_id,
        room_id, password, start_time, is_test=is_test)
    try:
        msg = await channel.send(
            content=content, embed=embed, view=view,
            allowed_mentions=_room_allowed_mentions(is_test))
    except Exception as exc:  # noqa: BLE001
        uncertain = isinstance(exc, asyncio.TimeoutError) or (
            getattr(exc, "status", 0) or 0) >= 500
        if uncertain:
            # Discord мог принять сообщение — намерение остаётся,
            # recovery найдёт карточку по publication_id и примет
            # её без повторного пинга.
            logger.warning("BR room publish uncertain tid=%s: %s",
                           t.id, exc)
            return {"ok": False, "uncertain": True,
                    "error": "Ответ Discord не получен — бот "
                             "проверит публикацию автоматически."}
        # Достоверный сбой — откатываем намерение (журнал submit
        # сохраняем: повторная обработка того же interaction —
        # не новая публикация).
        t.room_pub = {**pub_state, "submit_ids": submit_ids}
        try:
            br_store.set(t)
        except Exception:  # noqa: BLE001
            pass
        logger.warning("BR room publish send failed tid=%s: %s",
                       t.id, exc)
        return {"ok": False, "error": "Не удалось отправить сообщение."}

    # 3) Фиксация актуальной публикации (тот же lock).
    old_mid = pub_state.get("room_message_id")
    try:
        old_mid_int = int(old_mid) if old_mid else 0
    except (TypeError, ValueError):
        old_mid_int = 0
    pending_delete = [int(x) for x in
                      (pub_state.get("pending_delete") or [])]
    if old_mid_int:
        pending_delete.append(old_mid_int)
    active = {
        "room_id": room_id,
        "password": password,
        "start_time": start_time,
        "publication_id": publication_id,
        "room_message_id": int(msg.id),
        "published_at": _iso_now(),
        "published_by": int(published_by),
        "pending_delete": pending_delete,
        "submit_ids": submit_ids,
    }
    t.room_pub = active
    try:
        br_store.set(t)
    except Exception as exc:  # noqa: BLE001
        # Сбой записи ПОСЛЕ send: сообщение и пинг уже состоялись —
        # не теряем его: оставляем pending_publication с известным
        # message_id, recovery примет карточку без повторного пинга.
        t.room_pub = {**pub_state,
                      "submit_ids": submit_ids,
                      "pending_publication": {
                          **pending, "message_id": int(msg.id)}}
        try:
            br_store.set(t)
        except Exception:  # noqa: BLE001
            pass
        logger.error("BR room_pub commit save failed tid=%s: %s",
                     t.id, exc)
        return {"ok": False, "uncertain": True,
                "error": "Сообщение отправлено, но состояние не "
                         "сохранено — бот восстановит автоматически."}

    # 4) Удаление предыдущей карточки (ошибки — в pending_delete).
    await flush_pending_deletes(channel, t)
    return {"ok": True, "publication_id": publication_id}


async def _adopt_pending_message(channel, t: BRTournament,
                                 pending: dict,
                                 bot_user_id: int) -> bool:
    """Принять уже отправленную карточку как актуальную.

    message_id известен → проверяем существование; иначе ищем по
    publication_id в истории. True — публикация зафиксирована.
    """
    pub = pending["publication_id"]
    mid = pending.get("message_id")
    if mid:
        try:
            await channel.fetch_message(int(mid))
        except discord.NotFound:
            mid = None
        except Exception as exc:  # noqa: BLE001
            logger.warning("BR room pending fetch failed mid=%s: %s",
                           mid, exc)
            return False  # временный сбой API — повтор позже
    if not mid:
        found = await find_room_card_by_pub(
            channel, bot_user_id, t.guild_id, t.channel_id, pub)
        if found is None:
            return False
        mid = int(found.id)
    pub_state = dict(t.room_pub or {})
    old_mid = pub_state.get("room_message_id")
    try:
        old_mid_int = int(old_mid) if old_mid else 0
    except (TypeError, ValueError):
        old_mid_int = 0
    pending_delete = [int(x) for x in
                      (pub_state.get("pending_delete") or [])]
    if old_mid_int:
        pending_delete.append(old_mid_int)
    t.room_pub = {
        "room_id": pending["room_id"],
        "password": pending["password"],
        "start_time": pending["start_time"],
        "publication_id": pub,
        "room_message_id": int(mid),
        "published_at": _iso_now(),
        "published_by": int(pending.get("published_by") or 0),
        "pending_delete": pending_delete,
        "submit_ids": list(pub_state.get("submit_ids") or []),
    }
    br_store.set(t)
    await flush_pending_deletes(channel, t)
    return True


async def _resend_pending_message(channel, t: BRTournament,
                                  pending: dict) -> bool:
    """Повторная отправка карточки для pending_publication, у
    которого сообщения в канале не найдено (первый send достоверно
    не дошёл). True — отправлено и можно adopt."""
    is_test = bool(getattr(t, "is_test", False))
    content, embed, view = room_message_parts(
        t.guild_id, t.channel_id, t.id, pending["publication_id"],
        pending["room_id"], pending["password"], pending["start_time"],
        is_test=is_test)
    msg = await channel.send(
        content=content, embed=embed, view=view,
        allowed_mentions=_room_allowed_mentions(is_test))
    pending["message_id"] = int(msg.id)
    pending["attempts"] = int(pending.get("attempts") or 0) + 1
    pending["last_attempt_at"] = time.time()
    pub_state = dict(t.room_pub or {})
    pub_state["pending_publication"] = pending
    t.room_pub = pub_state
    br_store.set(t)
    return True


async def recover_pending_publication(guild, t: BRTournament,
                                      bot_user_id: int,
                                      stats: dict | None = None) -> str:
    """Восстановить незавершённую публикацию. Внешний wrapper —
    берёт per-tournament lock сам."""
    async with get_br_lock_key(t.guild_id, t.channel_id, str(t.id)):
        return await _recover_pending_locked(guild, t, bot_user_id)


async def _recover_pending_locked(guild, t: BRTournament,
                                  bot_user_id: int) -> str:
    """Тело восстановления — вызывать ТОЛЬКО под
    get_br_lock_key(guild_id, channel_id, tid)."""
    fresh = _fresh_tournament(t)
    if fresh is None or str(fresh.id) != str(t.id):
        return "none"
    pub = fresh.room_pub or {}
    pending = pub.get("pending_publication")
    if not pending:
        return "none"
    if pending.get("state") == "failed":
        return "failed"
    if fresh.phase not in ROOM_PUBLISH_PHASES:
        # Турнир завершился/отменён между сохранением намерения и
        # recovery — публиковать нельзя; уже отправленную карточку
        # удаляем, намерение снимаем.
        channel = await _channel_for(guild, fresh.channel_id)
        if channel is not None:
            mid = pending.get("message_id")
            if not mid:
                try:
                    found = await find_room_card_by_pub(
                        channel, bot_user_id, fresh.guild_id,
                        fresh.channel_id, pending["publication_id"])
                    mid = int(found.id) if found is not None else 0
                except Exception:  # noqa: BLE001
                    mid = 0
            if mid:
                await _delete_message_safe(
                    channel, int(mid), fresh.guild_id,
                    fresh.channel_id, str(fresh.id))
        pub = dict(fresh.room_pub or {})
        pub.pop("pending_publication", None)
        fresh.room_pub = pub
        try:
            br_store.set(fresh)
        except Exception:  # noqa: BLE001
            pass
        return "cancelled"
    channel = await _channel_for(guild, fresh.channel_id)
    if channel is None:
        return "error"
    try:
        if await _adopt_pending_message(channel, fresh, pending,
                                        bot_user_id):
            return "adopted"
        # сообщения нет — отправка достоверно не состоялась
        # (или scan не нашёл за LIMIT — редкий край, тогда
        # возможен дубль; attempts ограничивает повторы).
        attempts = int(pending.get("attempts") or 0)
        if attempts >= PENDING_MAX_ATTEMPTS:
            pending["state"] = "failed"
            pub["pending_publication"] = pending
            fresh.room_pub = pub
            try:
                br_store.set(fresh)
            except Exception:  # noqa: BLE001
                pass
            logger.error(
                "BR room pending publication failed tid=%s pub=%s",
                fresh.id, pending.get("publication_id"))
            return "failed"
        await _resend_pending_message(channel, fresh, pending)
        # после resend adopt тем же путём (message_id уже есть)
        pend2 = (fresh.room_pub or {}).get("pending_publication")
        if pend2 and await _adopt_pending_message(
                channel, fresh, pend2, bot_user_id):
            return "resent"
        return "error"
    except discord.NotFound:
        return "error"
    except Exception as exc:  # noqa: BLE001
        logger.warning("BR room pending recovery failed tid=%s: %s",
                       fresh.id, exc)
        return "error"


def _fresh_tournament(t: BRTournament) -> BRTournament | None:
    """Актуальный объект турнира из store (активный или архивный)."""
    cur = br_store.get(t.guild_id, t.channel_id)
    if cur is not None and str(cur.id) == str(t.id):
        return cur
    for h in br_store.history():
        if (h.guild_id == t.guild_id and h.channel_id == t.channel_id
                and str(h.id) == str(t.id)):
            return h
    return None


# ---------------------------------------------------------------------------
# Очистка при завершении/отмене/purge
# ---------------------------------------------------------------------------


async def cleanup_room_publication(
    client, guild: discord.Guild | None, t: BRTournament
) -> None:
    """Wrapper: per-tournament lock + свежий объект из store."""
    async with get_br_lock_key(t.guild_id, t.channel_id, str(t.id)):
        fresh = _fresh_tournament(t)
        if fresh is None:
            # запись уже удалена (purge) — обязательства по
            # известным message_id фиксируем в pending-store,
            # чтобы sweep их довёл.
            _record_delete_obligations(t)
            return
        await _cleanup_room_publication_locked(client, guild, fresh)


def _record_delete_obligations(t: BRTournament) -> None:
    pub = t.room_pub or {}
    mids: list[int] = []
    for key in ("room_message_id",):
        try:
            if pub.get(key):
                mids.append(int(pub[key]))
        except (TypeError, ValueError):
            pass
    for x in pub.get("pending_delete") or []:
        try:
            mids.append(int(x))
        except (TypeError, ValueError):
            pass
    pend = pub.get("pending_publication") or {}
    try:
        if pend.get("message_id"):
            mids.append(int(pend["message_id"]))
    except (TypeError, ValueError):
        pass
    for mid in dict.fromkeys(mids):
        try:
            br_room_pending.add(t.guild_id, t.channel_id,
                                str(t.id), mid)
        except Exception:  # noqa: BLE001
            pass


async def _cleanup_room_publication_locked(
    client, guild: discord.Guild | None, t: BRTournament
) -> None:
    """Удалить актуальную карточку, карточку незавершённой
    публикации и хвосты; очистить состояние публикации.

    Вызывать ТОЛЬКО под get_br_lock_key(gid, cid, tid) — reconcile
    использует этот же lock. Обязательства по неудачным
    удалениям дублируются в br_room_pending и переживают purge.
    """
    pub = dict(t.room_pub or {})
    mids: list[int] = []
    for key in ("room_message_id",):
        try:
            if pub.get(key):
                mids.append(int(pub[key]))
        except (TypeError, ValueError):
            pass
    for x in pub.get("pending_delete") or []:
        try:
            mids.append(int(x))
        except (TypeError, ValueError):
            pass
    pending_pub = pub.get("pending_publication") or {}
    pending_mid = pending_pub.get("message_id")
    try:
        if pending_mid:
            mids.append(int(pending_mid))
    except (TypeError, ValueError):
        pass

    channel = None
    if guild is not None:
        channel = guild.get_channel(t.channel_id)
        if channel is None:
            try:
                channel = await guild.fetch_channel(t.channel_id)
            except Exception:  # noqa: BLE001
                channel = None

    failed: list[int] = []
    if channel is not None:
        # pending без message_id: ищем карточку по pub и удаляем
        if pending_pub.get("publication_id") and not pending_mid:
            try:
                bot_uid = getattr(getattr(client, "user", None),
                                  "id", -1)
                found = await find_room_card_by_pub(
                    channel, int(bot_uid or -1), t.guild_id,
                    t.channel_id, pending_pub["publication_id"])
                if found is not None:
                    mids.append(int(found.id))
            except Exception:  # noqa: BLE001
                pass
        for mid in dict.fromkeys(mids):
            if not await _delete_message_safe(
                    channel, mid, t.guild_id, t.channel_id, str(t.id)):
                failed.append(mid)
    else:
        failed = list(dict.fromkeys(mids))
        # даже без канала обязательства фиксируем — sweep доведёт
        for mid in failed:
            try:
                br_room_pending.add(t.guild_id, t.channel_id,
                                    str(t.id), mid)
            except Exception:  # noqa: BLE001
                pass

    # Кнопки ID перестают работать сразу: publication_id стёрт.
    t.room_pub = {"pending_delete": failed}
    try:
        br_store.set(t)
    except Exception as exc:  # noqa: BLE001
        logger.error("BR room_pub cleanup save failed tid=%s: %s",
                     t.id, exc)


# ---------------------------------------------------------------------------
# Роль уведомлений (ownership через notify_role_grants)
# ---------------------------------------------------------------------------


async def _guild_member(guild, uid):
    """Member или None. NotFound → None навсегда; прочие сбои API
    пробрасываются как исключение."""
    member = guild.get_member(uid)
    if member is not None:
        return member
    try:
        return await guild.fetch_member(uid)
    except discord.NotFound:
        return None


async def _role_sync_precheck(guild) -> tuple[Any, dict[str, int]]:
    stats = {"granted": 0, "revoked": 0, "skipped": 0, "errors": 0}
    if guild is None:
        stats["errors"] += 1
        return None, stats
    role, err = await _resolve_notify_role(guild)
    if role is None:
        logger.error("BR notify role missing/unavailable guild=%s (%s)",
                     guild.id, err)
        stats["errors"] += 1
        return None, stats
    me = getattr(guild, "me", None)
    perms = getattr(me, "guild_permissions", None)
    can_manage = bool(
        me is not None and perms is not None
        and getattr(perms, "manage_roles", False)
        and role.position < me.top_role.position)
    if not can_manage:
        logger.error("BR notify role sync denied guild=%s", guild.id)
        stats["errors"] += 1
        return None, stats
    return role, stats


def _other_active_participants(t: BRTournament) -> set[int]:
    """Участники ДРУГИХ активных реальных BR этого guild в
    role-фазах — им роль снимать нельзя."""
    others: set[int] = set()
    for other in br_store.get_by_guild(t.guild_id):
        if other.id == t.id or getattr(other, "is_test", False):
            continue
        if other.phase not in ROLE_ACTIVE_PHASES:
            continue
        others.update(participant_ids(other))
    return others


async def sync_notify_roles_for_tournament(
    guild: discord.Guild, t: BRTournament, grant: bool
) -> dict[str, int]:
    """Wrapper: per-tournament lock + свежий объект из store."""
    stats = {"granted": 0, "revoked": 0, "skipped": 0, "errors": 0}
    if getattr(t, "is_test", False) or guild is None:
        return stats
    async with get_br_lock_key(t.guild_id, t.channel_id, str(t.id)):
        fresh = _fresh_tournament(t)
        if fresh is None or str(fresh.id) != str(t.id):
            return stats
        return await _sync_notify_locked(guild, fresh, grant)


async def _sync_notify_locked(
    guild: discord.Guild, t: BRTournament, grant: bool
) -> dict[str, int]:
    """Тело синхронизации роли — вызывать ТОЛЬКО под
    get_br_lock_key(gid, cid, tid).

    is_test — всегда no-op. Ownership: в notify_role_grants
    записываются только uid, которым бот реально выдал роль;
    снимаются только они и только если пользователь не участвует
    в другом активном BR.
    """
    stats = {"granted": 0, "revoked": 0, "skipped": 0, "errors": 0}
    if getattr(t, "is_test", False) or guild is None:
        return stats
    role, stats = await _role_sync_precheck(guild)
    if role is None:
        return stats

    if grant:
        changed = False
        grants = list(getattr(t, "notify_role_grants", None) or [])
        desired_now = participant_ids(t)
        others = _other_active_participants(t)
        # Исключённые/заменённые после выдачи: роль снимаем, только
        # если пользователь не участник другого активного BR.
        for uid in list(grants):
            if uid in desired_now or uid in others:
                continue
            try:
                member = await _guild_member(guild, uid)
            except Exception as exc:  # noqa: BLE001
                stats["errors"] += 1
                logger.warning("BR notify member fetch failed uid=%s: %s",
                               uid, exc)
                continue
            if member is not None and role in member.roles:
                try:
                    await member.remove_roles(
                        role, reason="BR roster changed")
                    stats["revoked"] += 1
                except Exception as exc:  # noqa: BLE001
                    stats["errors"] += 1
                    logger.warning("BR notify stale revoke uid=%s: %s",
                                   uid, exc)
                    continue
            grants.remove(uid)
            changed = True
        for uid in sorted(desired_now):
            try:
                member = await _guild_member(guild, uid)
            except Exception as exc:  # noqa: BLE001
                stats["errors"] += 1
                logger.warning("BR notify member fetch failed uid=%s: %s",
                               uid, exc)
                continue
            if member is None:
                stats["skipped"] += 1
                continue
            if role in member.roles:
                continue  # роль уже есть — не наша, в grants не пишем
            try:
                await member.add_roles(role, reason="BR started")
                stats["granted"] += 1
                if uid not in grants:
                    grants.append(uid)
                    changed = True
            except Exception as exc:  # noqa: BLE001
                stats["errors"] += 1
                logger.warning("BR notify grant failed uid=%s: %s",
                               uid, exc)
        if changed:
            t.notify_role_grants = grants
            try:
                br_store.set(t)
            except Exception as exc:  # noqa: BLE001
                logger.error("BR notify grants save failed tid=%s: %s",
                             t.id, exc)
        return stats

    # revoke: только ownership-записи этого турнира
    others = _other_active_participants(t)
    grants = list(getattr(t, "notify_role_grants", None) or [])
    changed = False
    for uid in list(grants):
        if uid in others:
            stats["skipped"] += 1
            continue
        try:
            member = await _guild_member(guild, uid)
        except Exception as exc:  # noqa: BLE001
            stats["errors"] += 1
            logger.warning("BR notify member fetch failed uid=%s: %s",
                           uid, exc)
            continue
        if member is not None and role in member.roles:
            try:
                await member.remove_roles(role, reason="BR finished")
                stats["revoked"] += 1
            except Exception as exc:  # noqa: BLE001
                stats["errors"] += 1
                logger.warning("BR notify revoke failed uid=%s: %s",
                               uid, exc)
                continue
        # сняли или роли уже нет/игрока нет на сервере — ownership
        # запись больше не нужна
        grants.remove(uid)
        changed = True
    if changed:
        t.notify_role_grants = grants
        try:
            br_store.set(t)
        except Exception as exc:  # noqa: BLE001
            logger.error("BR notify grants save failed tid=%s: %s",
                         t.id, exc)
    return stats


# ---------------------------------------------------------------------------
# Reconciliation (on_ready + periodic sweeper)
# ---------------------------------------------------------------------------

_RECONCILE_LOCK = asyncio.Lock()


async def _channel_for(guild, channel_id):
    channel = guild.get_channel(channel_id)
    if channel is None:
        try:
            channel = await guild.fetch_channel(channel_id)
        except Exception:  # noqa: BLE001
            return None
    return channel


async def _sweep_room_cards(guild, channel, t: BRTournament,
                            bot_user_id: int, stats: dict) -> None:
    """Удалить устаревшие/карточки-сироты в канале активного турнира.

    Идентификация — ТОЛЬКО по namespace компонента br2:id + автору
    + guild/channel + publication_id. Заголовок embed не
    используется. Актуальную карточку и карточку pending-
    публикации не трогаем.
    """
    try:
        bot_user_id = int(bot_user_id)
    except (TypeError, ValueError):
        bot_user_id = -1
    if bot_user_id < 0:
        return
    pub = t.room_pub or {}
    keep_pubs = set()
    keep_mid = 0
    try:
        keep_mid = int(pub.get("room_message_id") or 0)
    except (TypeError, ValueError):
        keep_mid = 0
    if pub.get("publication_id"):
        keep_pubs.add(str(pub["publication_id"]))
    pend = pub.get("pending_publication") or {}
    if pend.get("publication_id"):
        keep_pubs.add(str(pend["publication_id"]))
    tid_tok = _tid_token(t.id)
    try:
        async for m in channel.history(limit=SWEEP_HISTORY_LIMIT):
            if m.id == keep_mid:
                continue
            parsed = _message_is_room_card(
                m, bot_user_id, t.guild_id, t.channel_id)
            if parsed is None:
                continue  # не наша карточка — не трогаем
            # tid_token: новый формат привязан к турниру; legacy без
            # tid принимаем только если pub актуален
            if parsed["tid"] and parsed["tid"] != tid_tok:
                try:
                    await m.delete()
                    stats["deletes"] += 1
                except Exception:  # noqa: BLE001
                    pass
                continue
            if parsed["pub"] in keep_pubs:
                continue  # актуальная или pending — оставляем
            try:
                await m.delete()
                stats["deletes"] += 1
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001
        logger.warning("BR room sweep failed ch=%s: %s",
                       t.channel_id, exc)


async def _reconcile_tournament_cards(guild, t: BRTournament,
                                      bot_user_id: int,
                                      stats: dict) -> None:
    """Карточные обязательства одного турнира под его lock:
    pending_delete → pending_publication → sweep дублей."""
    async with get_br_lock_key(t.guild_id, t.channel_id, str(t.id)):
        fresh = _fresh_tournament(t)
        if fresh is None or str(fresh.id) != str(t.id):
            return
        pub = fresh.room_pub or {}
        has_work = bool(
            pub.get("pending_delete")
            or pub.get("pending_publication")
            or pub.get("publication_id")
            or pub.get("room_message_id"))
        if not has_work:
            return
        channel = await _channel_for(guild, fresh.channel_id)
        if channel is None:
            # Обязательства фиксируем в pending-store — retry позже.
            # room_message_id — обязательство только для
            # архивного турнира (crash между archive и cleanup);
            # у активного это актуальная карточка, её не трогаем.
            for x in pub.get("pending_delete") or []:
                try:
                    br_room_pending.add(
                        fresh.guild_id, fresh.channel_id,
                        str(fresh.id), int(x))
                except Exception:  # noqa: BLE001
                    pass
            cur_active = br_store.get(fresh.guild_id,
                                      fresh.channel_id)
            if cur_active is None \
                    or str(cur_active.id) != str(fresh.id):
                try:
                    mid = int(pub.get("room_message_id") or 0)
                    if mid:
                        br_room_pending.add(
                            fresh.guild_id, fresh.channel_id,
                            str(fresh.id), mid)
                except (TypeError, ValueError):
                    pass
            return
        # Неактивный для канала турнир (архивный/заменённый) с
        # оставшимся room_message_id — crash между archive и
        # cleanup: превращаем в обязательство по удалению.
        cur_active = br_store.get(fresh.guild_id, fresh.channel_id)
        if cur_active is None or str(cur_active.id) != str(fresh.id):
            pub = fresh.room_pub or {}
            try:
                mid = int(pub.get("room_message_id") or 0)
            except (TypeError, ValueError):
                mid = 0
            if mid:
                pub["pending_delete"] = [
                    int(x) for x in (pub.get("pending_delete") or [])
                ] + [mid]
                pub.pop("room_message_id", None)
                fresh.room_pub = pub
                try:
                    br_store.set(fresh)
                except Exception:  # noqa: BLE001
                    pass
        # 1) pending_delete
        before = len(pub.get("pending_delete") or [])
        remaining = await flush_pending_deletes(channel, fresh)
        stats["deletes"] += before - len(remaining)
        # 2) pending publication recovery (lock уже взят выше)
        pend = (fresh.room_pub or {}).get("pending_publication")
        if pend:
            res = await _recover_pending_locked(
                guild, fresh, bot_user_id)
            if res in ("adopted", "resent"):
                stats.setdefault("recovered", 0)
                stats["recovered"] += 1
        # 3) sweep дублей — только для АКТИВНОГО турнира канала
        cur = br_store.get(fresh.guild_id, fresh.channel_id)
        if cur is not None and str(cur.id) == str(fresh.id):
            await _sweep_room_cards(guild, channel, fresh,
                                    bot_user_id, stats)


async def _reconcile_roles(guild, stats: dict) -> None:
    """Роли уведомлений: grant недостающим участникам активных BR,
    revoke ownership-записей, не входящих в желаемый набор."""
    role, _pre = await _role_sync_precheck(guild)
    active_ts = list(br_store.get_by_guild(guild.id))
    role_ts = [t for t in active_ts
               if not getattr(t, "is_test", False)
               and t.phase in ROLE_ACTIVE_PHASES]
    desired: set[int] = set()
    for t in role_ts:
        desired.update(participant_ids(t))
    if role is None:
        if desired:
            stats["conflicts"] += 1
            logger.error(
                "BR notify role unavailable guild=%s — roles not "
                "synced", guild.id)
        return
    # grant — под lock каждого турнира, свежий объект
    for t in role_ts:
        async with get_br_lock_key(t.guild_id, t.channel_id,
                                   str(t.id)):
            fresh = _fresh_tournament(t)
            if fresh is None or str(fresh.id) != str(t.id):
                continue
            if fresh.phase not in ROLE_ACTIVE_PHASES \
                    or getattr(fresh, "is_test", False):
                continue
            s = await _sync_notify_locked(guild, fresh, grant=True)
            stats["roles_granted"] += s["granted"]
            stats["roles_revoked"] += s["revoked"]
            stats["roles_errors"] = stats.get("roles_errors", 0) \
                + s["errors"]

    # revoke — ownership-записи активных и архивных турниров
    candidates = list(active_ts) + [
        h for h in br_store.history()
        if h.guild_id == guild.id
        and getattr(h, "notify_role_grants", None)]
    for t in candidates:
        async with get_br_lock_key(t.guild_id, t.channel_id,
                                   str(t.id)):
            fresh = _fresh_tournament(t)
            if fresh is None or str(fresh.id) != str(t.id):
                continue
            grants = list(getattr(fresh, "notify_role_grants", None)
                          or [])
            if not grants:
                continue
            changed = False
            for uid in list(grants):
                if uid in desired:
                    continue
                try:
                    member = await _guild_member(guild, uid)
                except Exception as exc:  # noqa: BLE001
                    stats["roles_errors"] = stats.get(
                        "roles_errors", 0) + 1
                    logger.warning("BR notify revoke fetch uid=%s: %s",
                                   uid, exc)
                    continue
                if member is not None and role in member.roles:
                    try:
                        await member.remove_roles(
                            role, reason="BR finished")
                        stats["roles_revoked"] += 1
                    except Exception as exc:  # noqa: BLE001
                        stats["roles_errors"] = stats.get(
                            "roles_errors", 0) + 1
                        logger.warning("BR notify revoke uid=%s: %s",
                                       uid, exc)
                        continue
                grants.remove(uid)
                changed = True
            if changed:
                fresh.notify_role_grants = grants
                try:
                    br_store.set(fresh)
                except Exception as exc:  # noqa: BLE001
                    logger.error("BR notify grants save failed tid=%s: %s",
                                 fresh.id, exc)


async def reconcile_room_state(bot) -> dict[str, int]:
    """on_ready / periodic sweeper: карточные обязательства +
    pending publications + дубли + роль уведомлений + pending-store.

    Глобальный _RECONCILE_LOCK исключает параллельные прогоны
    (два on_ready, sweeper поверх on_ready). По каждому турниру —
    его per-tournament lock; объекты всегда перечитываются из
    store, устаревшие записи не перезаписываются.
    Новых сообщений/пингов не создаёт, кроме восстановления
    pending_publication, у которого отправка достоверно не
    состоялась.
    """
    stats = {"deletes": 0, "roles_granted": 0, "roles_revoked": 0,
             "roles_errors": 0, "conflicts": 0, "recovered": 0,
             "errors": 0}
    async with _RECONCILE_LOCK:
        for guild in bot.guilds:
            bot_user_id = getattr(getattr(bot, "user", None), "id", -1)
            active_ts = list(br_store.get_by_guild(guild.id))
            # --- карточные обязательства: активные + архивные с
            # room_pub-следами (pending_delete / room_message_id /
            # pending_publication) — покрывает crash после archive
            # до cleanup ---
            card_ts = list(active_ts) + [
                h for h in br_store.history()
                if h.guild_id == guild.id
                and _has_room_obligations(h)]
            for t in card_ts:
                try:
                    await _reconcile_tournament_cards(
                        guild, t, bot_user_id, stats)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("BR room reconcile tid=%s: %s",
                                   getattr(t, "id", "?"), exc)
                    stats["errors"] += 1
            # --- обязательства из pending-store (purge/crash) ---
            for item in br_room_pending.all():
                if int(item.get("guild_id") or 0) != guild.id:
                    continue
                channel = await _channel_for(
                    guild, int(item.get("channel_id") or 0))
                if channel is None:
                    continue
                mid = int(item.get("message_id") or 0)
                if mid and await _delete_message_safe(
                        channel, mid):
                    stats["deletes"] += 1
                elif mid:
                    br_room_pending.touch_attempt(mid)
            # --- роли ---
            try:
                await _reconcile_roles(guild, stats)
            except Exception as exc:  # noqa: BLE001
                logger.warning("BR role reconcile guild=%s: %s",
                               guild.id, exc)
                stats["roles_errors"] += 1
    return stats


def _has_room_obligations(t: BRTournament) -> bool:
    pub = t.room_pub or {}
    return bool(
        pub.get("pending_delete")
        or pub.get("pending_publication")
        or pub.get("room_message_id")
        or pub.get("publication_id"))


# ---------------------------------------------------------------------------
# Persistent dispatch кнопки «ID»
# ---------------------------------------------------------------------------


def _deny(interaction, text: str) -> None:
    return interaction.response.send_message(text, ephemeral=True)


class BrRoomIdBtn(discord.ui.DynamicItem[discord.ui.Button],
                  template=T_ROOM_ID):
    """«ID» — ephemeral с ID комнаты.

    Проверки при каждом нажатии: guild/channel/tournament binding,
    актуальность publication_id и message_id, фаза турнира,
    фактический состав участников (тестовые BR — только
    администраторам).
    """

    def __init__(self, custom_id: str) -> None:
        super().__init__(discord.ui.Button(
            style=discord.ButtonStyle.primary,
            label="ID",
            custom_id=custom_id,
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(str(interaction.data.get("custom_id")
                       or item.custom_id))

    async def callback(self, interaction: discord.Interaction) -> None:
        custom_id = str(interaction.data.get("custom_id") or "")
        parsed = _parse_room_custom_id(custom_id)
        if parsed is None:
            await _deny(interaction, "Кнопка устарела.")
            return
        gid, cid, pub = (int(parsed["gid"]), int(parsed["cid"]),
                         parsed["pub"])
        tid_tok = parsed["tid"]

        # привязка к гильдии/каналу interaction
        igid = getattr(interaction, "guild_id", None)
        if igid is None or int(igid) != gid:
            await _deny(interaction,
                        "Вы не являетесь участником этого турнира.")
            return
        icid = getattr(interaction, "channel_id", None)
        if icid is not None and int(icid) != cid:
            await _deny(interaction, "Кнопка устарела.")
            return

        t = br_store.get(gid, cid)
        if t is None:
            await _deny(interaction, "Турнир не найден.")
            return
        if tid_tok and not str(t.id).startswith(tid_tok):
            await _deny(interaction, "Эта карточка устарела.")
            return
        if t.phase not in ROOM_PUBLISH_PHASES:
            await _deny(interaction, "Данные комнаты недоступны.")
            return
        state = t.room_pub or {}
        if not state.get("publication_id") \
                or state.get("publication_id") != pub:
            await _deny(interaction, "Эта карточка устарела.")
            return
        # привязка к конкретному сообщению карточки
        mid = state.get("room_message_id")
        msg = getattr(interaction, "message", None)
        if msg is not None and mid \
                and int(getattr(msg, "id", 0) or 0) != int(mid):
            await _deny(interaction, "Эта карточка устарела.")
            return
        if getattr(t, "is_test", False):
            # тестовые BR — те же ограничения, что у player_allowed:
            # только управляющие администраторы
            try:
                from views.br_view import can_manage_br
                allowed = can_manage_br(interaction.user,
                                        interaction.guild)
            except Exception:  # noqa: BLE001
                allowed = False
            if not allowed:
                await _deny(interaction,
                            "Вы не являетесь участником этого турнира.")
                return
        elif not is_room_participant(t, interaction.user.id):
            await _deny(interaction,
                        "Вы не являетесь участником этого турнира.")
            return
        room_id = str(state.get("room_id") or "")
        if not room_id:
            await _deny(interaction, "Данные комнаты недоступны.")
            return
        await interaction.response.send_message(
            f"**ID комнаты**\n`{room_id}`", ephemeral=True)


class BrRoomTemplateView(discord.ui.View):
    """Регистрируется один раз в setup_hook — dispatch по шаблону."""

    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(BrRoomIdBtn(
            "br2:id:0:0:0:0000000000000000"))
