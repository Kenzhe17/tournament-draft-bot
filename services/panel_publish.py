"""Shared publication protocol for persistent UI panels.

Единая реализация контракта publish/repair из
docs/experience4/renderer_handoff.md §2.6 поверх
``storage/ui_bindings_store`` (kind per panel):

- **Intent-first**: durable intent (message_id=0 + nonce + ts +
  immutable created_at) записывается CAS'ом ДО Discord send —
  конкурентный издатель (включая другой процесс) получает
  BindingsConflictError и не отправляет дубликат.
- **Одна попытка send**: сбой send → intent в state="unknown"
  (nonce-fenced); blind retry запрещён — сначала authoritative
  reconcile.
- **Nonce — идентичность попытки**: отправленное сообщение
  обязано содержать nonce (muted-футер); reconcile доказывает
  владение по автору/guild/каналу/nonce, а не по равенству
  контента. Скопированный nonce в чужом сообщении привязку
  не создаёт.
- **Reconcile**: скан истории канала ОТ intent.ts (snowflake
  after) до конца; лимит/таймаут/Forbidden/HTTP → 'unknown',
  intent сохраняется. Найдено авторское сообщение с nonce →
  published-binding; полный скан без совпадения → доказанное
  отсутствие.
- **Recovery gate**: доказанное отсутствие НЕ авторизует send
  немедленно — intent переводится в state="unknown" +
  recovery=True; только по прошествии ``intent_ttl`` intent
  снимается и публикация разрешается. TTL сам по себе не
  доказывает завершение исходного Discord-запроса.
- **CAS на каждом переходе**: ``expected_version`` из
  согласованного snapshot; все intent-переходы фехтуются по
  nonce — чужой intent не затирается.

Используется Squad Hub (services/squad_service.py — делегирует
сюда), Info Hub (services/info_panel.py) и Administration Hub
(services/admin_hub.py + cogs/admin_hub.py). Это НЕ второй
реестр: authoritative state — те же ui_bindings records.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from typing import Any, Callable

import discord

from storage.ui_bindings_store import (
    BindingsConflictError,
    ui_bindings_store,
)

logger = logging.getLogger(__name__)

# Сколько последних сообщений канала сканируем при reconcile —
# верхняя граница; при достижении скан считается неполным.
SCAN_LIMIT = 500
RECONCILE_TIMEOUT = 30.0
INTENT_TTL = 120.0  # recovery-окно после доказанного absence
SNAPSHOT_READ_ATTEMPTS = 3
CONFIRM_ATTEMPTS = 4

_DISCORD_EPOCH_MS = 1420070400000


def _item_key(item: dict) -> str:
    return (f"{item.get('kind')}:{item.get('channel_id')}:"
            f"{item.get('message_id')}")


def split_items(items: list[dict]) -> tuple[dict | None, dict | None]:
    """(published, intent) — свежайшие записи kind.

    published — запись с message_id > 0 и state=published;
    intent — запись intent-слота message_id == 0."""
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


def find_intent(items: list[dict], channel_id: int) -> dict | None:
    """Intent-слот конкретного канала (message_id == 0).

    Переходы intent'а фехтуются по фактической идентичности —
    channel_id + nonce из payload — поверх expected_version CAS."""
    for it in items:
        if (int(it.get("message_id") or 0) == 0
                and int(it.get("channel_id") or 0) == int(channel_id)):
            return it
    return None


def intent_nonce(item: dict | None) -> str:
    if item is None:
        return ""
    return str((item.get("payload") or {}).get("nonce") or "")


def intent_ts(item: dict | None) -> float:
    """Время создания intent'а (immutable ts/created_at)."""
    payload = (item or {}).get("payload") or {}
    for key in ("created_at", "ts"):
        try:
            return float(payload.get(key) or 0)
        except (TypeError, ValueError):
            continue
    return 0.0


def intent_state(item: dict | None) -> str:
    return str(((item or {}).get("payload") or {}).get("state") or "")


def new_nonce() -> str:
    return secrets.token_hex(6)


def snowflake_after(unix_ts: float):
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


def bot_user_id(bot) -> int | None:
    user = getattr(bot, "user", None)
    uid = getattr(user, "id", None)
    try:
        return int(uid) if uid is not None else None
    except (TypeError, ValueError):
        return None


async def message_texts(msg: discord.Message) -> str:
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


def message_proven(msg, bot_id: int | None,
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


class PanelPublisher:
    """Publish/reconcile протокол для одного ui_bindings kind.

    ``kind`` — bindings kind панели ("squad_hub", "info_panel",
    "admin_hub", ...). Экземпляр держит только конфигурацию —
    состояние живёт в ui_bindings_store.
    """

    def __init__(self, kind: str, *,
                 scan_limit: int = SCAN_LIMIT,
                 reconcile_timeout: float = RECONCILE_TIMEOUT,
                 intent_ttl: float = INTENT_TTL) -> None:
        self.kind = str(kind)
        self.scan_limit = int(scan_limit)
        self.reconcile_timeout = float(reconcile_timeout)
        self.intent_ttl = float(intent_ttl)

    # ------------------------------------------------------------------
    # Snapshot / reads
    # ------------------------------------------------------------------

    async def snapshot(self, guild_id: int
                       ) -> tuple[list[dict], int] | None:
        """(items, kind_version) — согласованный снимок bindings.

        Пара считается согласованной, только если ни один item не
        новее version и latest присутствует в items — иначе между
        чтениями была конкурентная запись и делаем re-read.
        None — store corrupt/unavailable → fail closed."""
        for _ in range(SNAPSHOT_READ_ATTEMPTS):
            try:
                latest, version = await ui_bindings_store.snapshot(
                    guild_id, self.kind)
                items = await ui_bindings_store.get(guild_id, self.kind)
            except Exception as exc:
                logger.warning("%s bindings snapshot failed: %s",
                               self.kind, exc)
                return None
            version = int(version)
            if any(int(it.get("version") or 0) > version
                   for it in items):
                continue
            if latest is not None and not any(
                    _item_key(it) == _item_key(latest)
                    for it in items):
                continue
            return items, version
        logger.warning("%s bindings snapshot unstable", self.kind)
        return None

    async def published_and_intent(
            self, guild_id: int) -> tuple[dict | None, dict | None,
                                          int] | None:
        """(published, intent, version) или None при сбое store."""
        snap = await self.snapshot(guild_id)
        if snap is None:
            return None
        items, version = snap
        published, intent = split_items(items)
        return published, intent, version

    async def published_binding(self, guild_id: int) -> dict | None:
        snap = await self.snapshot(guild_id)
        if snap is None:
            return None
        items, _version = snap
        published, _intent = split_items(items)
        return published

    # ------------------------------------------------------------------
    # Channel / message resolution (tri-state)
    # ------------------------------------------------------------------

    async def resolve_channel(self, guild: discord.Guild,
                              channel_id: int) -> tuple[str, Any]:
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
            logger.info("%s channel fetch failed: %s",
                        self.kind, exc)
            return "unknown", None
        return ("ok", ch) if ch is not None else ("unknown", None)

    async def fetch_bound_message(self, guild: discord.Guild,
                                  binding: dict
                                  ) -> tuple[Any, str]:
        """(msg, 'found') | (None, 'not_found') | (None, 'unknown').

        Только подтверждённый NotFound (сообщение или канал)
        разрешает замену привязки. Forbidden/timeout/HTTPException —
        unknown: привязка сохраняется, републикация запрещена."""
        ch_state, ch = await self.resolve_channel(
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
            logger.info("%s message fetch failed: %s",
                        self.kind, exc)
            return None, "unknown"
        return msg, "found"

    async def remove_item(self, guild_id: int, channel_id: int,
                          message_id: int) -> bool:
        """Снять запись binding (kind, channel, message) с CAS-retry.

        Для stale-binding (подтверждённый NotFound) и старых
        карточек после relocation. True — запись снята."""
        for _ in range(CONFIRM_ATTEMPTS):
            snap = await self.snapshot(guild_id)
            if snap is None:
                return False
            _items, version = snap
            try:
                await ui_bindings_store.remove(
                    guild_id, self.kind, int(channel_id),
                    int(message_id), expected_version=version)
                return True
            except BindingsConflictError:
                continue
            except Exception as exc:
                logger.warning("%s binding remove failed: %s",
                               self.kind, exc)
                return False
        return False

    # ------------------------------------------------------------------
    # Intent transitions (все CAS + nonce-fenced)
    # ------------------------------------------------------------------

    async def clear_intent(self, gid: int, ch_id: int,
                           expected_version: int) -> tuple[str, Any]:
        """Снять intent-слот с CAS. ('absent', None) — доказанное
        отсутствие, публикация разрешена; ('unknown'/'conflict')."""
        try:
            await ui_bindings_store.remove(
                gid, self.kind, ch_id, 0,
                expected_version=expected_version)
        except BindingsConflictError:
            return "conflict", None
        except Exception as exc:
            logger.warning("%s intent clear failed: %s",
                           self.kind, exc)
            return "unknown", None
        return "absent", None

    async def _upsert_intent_slot(
            self, gid: int, channel_id: int, payload: dict,
            *, expected_version: int) -> int | None:
        """CAS-upsert intent-слота (message_id=0). None — конфликт."""
        try:
            return await ui_bindings_store.upsert(
                gid, self.kind, int(channel_id), 0,
                payload=payload,
                expected_version=expected_version)
        except BindingsConflictError:
            return None
        except Exception as exc:
            logger.warning("%s intent upsert failed: %s",
                           self.kind, exc)
            return None

    async def mark_intent_unknown(self, gid: int, channel_id: int,
                                  nonce: str, *,
                                  created_ts: float | None = None
                                  ) -> None:
        """Best-effort: intent-слот → state="unknown" (CAS по
        свежему snapshot). Фехтинг по nonce: переход выполняется,
        только если слот всё ещё принадлежит ЭТОМУ nonce."""
        for _ in range(CONFIRM_ATTEMPTS):
            snap = await self.snapshot(gid)
            if snap is None:
                return
            items, version = snap
            intent = find_intent(items, channel_id)
            if intent is not None:
                old = intent.get("payload") or {}
                if str(old.get("nonce") or "") != nonce:
                    return  # слот перехвачен другим издателем
                payload = {**old, "state": "unknown",
                           "updated_at": time.time()}
            else:
                payload = {"state": "unknown", "nonce": nonce,
                           "created_at": float(
                               created_ts or time.time()),
                           "ts": float(created_ts or time.time()),
                           "updated_at": time.time()}
            new_version = await self._upsert_intent_slot(
                gid, channel_id, payload,
                expected_version=version)
            if new_version is not None:
                return

    # ------------------------------------------------------------------
    # Reconcile
    # ------------------------------------------------------------------

    async def reconcile_intent(
            self, guild: discord.Guild, intent: dict, bot, *,
            expected_version: int,
            published: dict | None = None
    ) -> tuple[str, Any]:
        """Разобрать незавершённый intent (stale pending / unknown).

        Сканирует историю канала ОТ intent.ts до конца (не
        «limit=N»): найдено авторское (bot) сообщение с nonce →
        published-binding; полный скан без совпадения →
        доказанное отсутствие. Неполный скан → 'unknown': intent
        сохраняется, дублирующая публикация блокируется.

        Recovery-gate: доказанное отсутствие НЕ авторизует send
        немедленно. Пока исходный издатель может быть активен,
        сначала intent → state="unknown" + recovery=True
        (updated_at=now); только по прошествии intent_ttl intent
        снимается и публикация разрешается. Если published-
        binding уже существует, recovery не нужен.

        Возвращает (status, payload):
        'published' → (msg, сообщение); 'absent' → слот снят;
        'conflict' → re-read; 'unknown'/'blocked' → intent жив
        ('blocked' payload — оставшиеся секунды recovery-окна).
        """
        gid = int(guild.id)
        payload = dict(intent.get("payload") or {})
        nonce = str(payload.get("nonce") or "")
        ch_id = int(intent["channel_id"])

        ch_state, ch = await self.resolve_channel(guild, ch_id)
        if ch_state == "gone":
            # Канал удалён — доставленное сообщение не существует,
            # send в мёртвый канал невозможен: intent снимаем сразу.
            return await self.clear_intent(gid, ch_id, expected_version)
        if ch_state != "ok" or ch is None:
            return "unknown", None
        if not nonce:
            # Intent без nonce невозможно доказать — не трогаем.
            return "unknown", None

        bot_id = bot_user_id(bot)
        after = snowflake_after(intent_ts(intent))
        found: discord.Message | None = None
        incomplete = False

        async def _scan() -> None:
            nonlocal found, incomplete
            seen = 0
            async for m in ch.history(limit=None, after=after):
                seen += 1
                if seen > self.scan_limit:
                    incomplete = True
                    return
                try:
                    if nonce not in await message_texts(m):
                        continue
                except Exception:
                    continue
                if message_proven(m, bot_id, guild, ch):
                    found = m
                    return

        try:
            await asyncio.wait_for(_scan(), self.reconcile_timeout)
        except Exception as exc:
            logger.info("%s intent reconcile scan failed: %s",
                        self.kind, exc)
            return "unknown", None
        if incomplete:
            logger.info("%s intent reconcile scan incomplete "
                        ">(%d messages)", self.kind, self.scan_limit)
            return "unknown", None

        if found is not None:
            if published is not None:
                # Авторитетная карточка уже привязана: найденное
                # сообщение — либо она сама, либо доказанный дубль.
                # Дубль удаляем, intent снимаем в любом случае.
                if not (int(published["channel_id"]) == ch_id
                        and int(published["message_id"])
                        == int(found.id)):
                    try:
                        await found.delete()
                    except Exception:
                        pass
                return await self.clear_intent(
                    gid, ch_id, expected_version)
            try:
                version = await ui_bindings_store.upsert(
                    gid, self.kind, ch_id, int(found.id),
                    payload={"state": "published", "nonce": nonce,
                             "reconciled": True},
                    expected_version=expected_version)
                await ui_bindings_store.remove(
                    gid, self.kind, ch_id, 0,
                    expected_version=version)
            except BindingsConflictError:
                return "conflict", None
            except Exception as exc:
                logger.warning("%s reconcile bind failed: %s",
                               self.kind, exc)
                return "unknown", None
            return "published", found

        # Скан завершён полностью — nonce доказанно отсутствует.
        if published is not None:
            # Живая привязка есть — новой отправки не будет,
            # recovery-окно не нужно.
            return await self.clear_intent(gid, ch_id, expected_version)

        now = time.time()
        updated = float(payload.get("updated_at")
                        or payload.get("ts") or 0)
        if payload.get("recovery"):
            remaining = self.intent_ttl - (now - updated)
            if remaining > 0:
                # Recovery-claim ещё свежий — исходный издатель
                # мог быть активен; ждём и перепроверим позже.
                return "blocked", remaining
            # Recovery выдержал TTL — отсутствие доказано,
            # публикация разрешена.
            return await self.clear_intent(gid, ch_id, expected_version)

        # Первый доказанный absence: НЕ снимаем intent и НЕ
        # публикуем — фиксируем recovery-claim (nonce/ts
        # сохраняются, updated_at=now), блокируя send на TTL.
        new_version = await self._upsert_intent_slot(
            gid, ch_id,
            {**payload, "state": "unknown",
             "updated_at": now, "recovery": True},
            expected_version=expected_version)
        if new_version is None:
            return "conflict", None
        return "blocked", self.intent_ttl

    # ------------------------------------------------------------------
    # Publish
    # ------------------------------------------------------------------

    async def confirm_publish(self, guild: discord.Guild, channel,
                              msg_id: int, nonce: str
                              ) -> tuple[str, Any]:
        """Подтвердить доставку: published-binding + снять intent.

        Все переходы — CAS по свежему snapshot и фехтинг по nonce.
        'bound' — наша карточка привязана; 'duplicate' — пока шёл
        send, другой издатель подтвердил свою карточку (возвращаем
        ЕЁ сообщение, наш дубль удаляет вызывающий); 'orphan' —
        intent перехвачен другим nonce; 'failed' — store
        нестабилен, intent остаётся для reconcile."""
        gid = int(guild.id)
        ch_id = int(channel.id)
        for _ in range(CONFIRM_ATTEMPTS):
            snap = await self.snapshot(gid)
            if snap is None:
                return "failed", None
            items, version = snap
            published, _any_intent = split_items(items)
            our_intent = find_intent(items, ch_id)
            ours = our_intent is not None
            if published is not None:
                if (int(published["channel_id"]) == ch_id
                        and int(published["message_id"]) == int(msg_id)):
                    # Уже привязано (retry после частичного confirm) —
                    # добиваем снятие intent, если он наш.
                    if (ours and intent_nonce(our_intent) == nonce):
                        try:
                            await ui_bindings_store.remove(
                                gid, self.kind, ch_id, 0,
                                expected_version=version)
                        except BindingsConflictError:
                            continue
                        except Exception:
                            pass
                    return "bound", None
                # Чужая опубликованная карточка — наш msg дубль.
                other, fstate = await self.fetch_bound_message(
                    guild, published)
                if fstate == "found":
                    return "duplicate", other
                return "failed", None
            if (ours and intent_nonce(our_intent) != nonce):
                # Пока шёл наш send, intent-слот перехвачен —
                # наше сообщение сирота, привязкой становиться
                # не должно.
                return "orphan", None
            try:
                new_version = await ui_bindings_store.upsert(
                    gid, self.kind, ch_id, int(msg_id),
                    payload={"state": "published", "nonce": nonce},
                    expected_version=version)
            except BindingsConflictError:
                continue
            except Exception as exc:
                logger.warning("%s publish confirm failed: %s",
                               self.kind, exc)
                return "failed", None
            if ours:
                try:
                    await ui_bindings_store.remove(
                        gid, self.kind, ch_id, 0,
                        expected_version=new_version)
                except BindingsConflictError:
                    continue
                except Exception:
                    pass
            return "bound", None
        return "failed", None

    async def publish(
            self, guild: discord.Guild, channel, bot, *,
            render: Callable[[str], Any],
            expected_version: int,
            allowed_mentions: Any = None,
    ) -> tuple[Any, str]:
        """Intent-first публикация карточки (одна попытка send).

        ``render(nonce)`` — фабрика view/сообщения, обязана
        включать nonce в отрисованный текст (muted-футер).

        Возвращает (msg|other_msg|None, outcome):
        'bound' — наша карточка привязана; 'duplicate' — другая
        карточка авторитетна (msg = она); 'failed'/'conflict' —
        публикация не подтверждена, intent сохранён для reconcile.
        """
        gid = int(guild.id)
        nonce = new_nonce()
        claim_ts = time.time()
        new_version = await self._upsert_intent_slot(
            gid, int(channel.id),
            {"state": "pending", "nonce": nonce,
             "created_at": claim_ts, "ts": claim_ts,
             "updated_at": claim_ts},
            expected_version=expected_version)
        if new_version is None:
            return None, "conflict"
        mentions = allowed_mentions
        try:
            msg = await channel.send(
                view=render(nonce), allowed_mentions=mentions)
        except Exception as exc:
            logger.warning("%s card send failed: %s", self.kind, exc)
            await self.mark_intent_unknown(
                gid, int(channel.id), nonce, created_ts=claim_ts)
            return None, "failed"
        outcome, other = await self.confirm_publish(
            guild, channel, int(msg.id), nonce)
        if outcome == "bound":
            return msg, "bound"
        if outcome == "orphan":
            # Intent перехвачен другим издателем — наше сообщение
            # доказанный сирота: удаляем.
            try:
                await msg.delete()
            except Exception:
                pass
            return None, "orphan"
        if outcome == "duplicate":
            try:
                await msg.delete()
            except Exception:
                pass
            await self.mark_intent_unknown(
                gid, int(channel.id), nonce, created_ts=claim_ts)
            return other, "duplicate"
        await self.mark_intent_unknown(
            gid, int(channel.id), nonce, created_ts=claim_ts)
        return None, "failed"

    # ------------------------------------------------------------------
    # Binding authority (для callbacks панелей)
    # ------------------------------------------------------------------

    async def is_bound_message(self, guild_id: int, channel_id: int,
                               message_id: int) -> bool:
        """True — сообщение является текущей published-привязкой.

        Callbacks публичной карточки используют это как
        binding-авторитет: кнопки на orphan/устаревшей/скопиро-
        ванной карточке отвечают ephemeral-отказом."""
        try:
            items = await ui_bindings_store.get(
                int(guild_id), self.kind)
        except Exception as exc:
            logger.info("%s binding check failed: %s",
                        self.kind, exc)
            return False
        for it in items:
            payload = it.get("payload") or {}
            if (int(it.get("message_id") or 0) == int(message_id)
                    and int(it.get("channel_id") or 0)
                    == int(channel_id)
                    and payload.get("state", "published")
                    == "published"):
                return True
        return False
