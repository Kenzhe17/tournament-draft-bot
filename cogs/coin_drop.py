"""Спонтанные события 2.0 — Coin Drop cog.

Двенадцать игровых типов (services/event_games.py):
speed, raffle, chests, quick_math, minority, dice, growing,
word, last_click, guess_number, krokodil, history_kz.

Ключевые гарантии:
- Активити-гейт: sliding 5-мин окно (services/activity_tracker.py),
  оценка ТОЛЬКО на входящем сообщении; кулдаун 15 мин от успешного
  старта персистентен в event_channel_state (переживает рестарт).
- Одно активное событие на guild/channel — частичный UNIQUE-
  индекс spontaneous_events; естественный триггер и /forcedrop
  делят один атомарный claim.
- Приз выбирается и фиксируется ДО публикации карточки
  (services/event_rewards.py): coins/xp/rep/item.
- Выплаты — event_rewards ledger (как drop_coin_rewards):
  grant_key PK, lease+fencing, exactly-once через
  add_balance_once / add_xp_once / award_rep_logged(event_key) /
  инвентарь по item_id. Legacy drop_coin_rewards и pending-файл
  продолжают обслуживаться тем же worker'ом.
- Одна публичная карточка на событие; результаты — edit той же
  карточки с убранными кнопками. Кнопки — persistent DynamicItem
  ``se2:{event_id}:{action}`` (dispatch и после рестарта);
  модалки пересоздаются в callback — состояние в PostgreSQL.
- Дедлайны — серверное UTC время (deadline_at/close_at в БД +
  time.time() на клиенте); скрытые дедлайны (burn, last_click)
  не раскрываются в карточке.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import re
import time
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from config import BOT_OWNER_ID, NOTIFICATION_CHANNEL_ID, DATA_DIR
from services import (event_card_ui, event_config, event_content,
                      event_games, event_media, event_rewards,
                      event_types)
from services.activity_tracker import ActivityGate
from storage.drop_reward_store import drop_reward_store
from storage.drop_pending_store import DropPendingStore, drop_pending_store
from storage.event_reward_store import event_reward_store
from storage.event_store import event_store, _json_field
from storage.user_balance_store import user_balance_store

if TYPE_CHECKING:
    from bot import TournamentBot

logger = logging.getLogger(__name__)


# Custom check for bot owner
def is_bot_owner():
    def predicate(interaction: discord.Interaction):
        return interaction.user.id == BOT_OWNER_ID
    return app_commands.check(predicate)


# ==========================================
# Legacy coin-drop grant path (drop_coin_rewards)
# ==========================================
# Сохранён для обратной совместимости: старые pending-обязательства
# и возможные внешние вызовы. Новые события используют
# event_reward_store/event_pending_store.


async def add_balance(guild_id: int, user_id: int, amount: int) -> None:
    """Зачисление монет пользователю."""
    if amount <= 0:
        return
    await user_balance_store.add_balance(guild_id, user_id, amount)


_DROP_BACKOFF_BASE = 30.0
_DROP_BACKOFF_CAP = 1800.0
_DROP_WORKER_INTERVAL = 15.0
# Троттлинг перерисовки карточки «Растущий куш» и join-обновлений.
_CARD_EDIT_MIN_INTERVAL = 4.0


def _drop_backoff(attempts: int) -> float:
    return min(_DROP_BACKOFF_BASE * (2 ** max(0, attempts - 1)),
               _DROP_BACKOFF_CAP)


async def grant_drop_reward(cog, guild_id: int, user_id: int,
                            amount: int, grant_key: str,
                            kind: str) -> str:
    """Legacy-протокол фиксации награды drop_coin_rewards.

    Возвращает "credited" | "queued" | "other" | "failed".
    """
    if amount <= 0:
        return "credited"

    async def _fixate() -> str:
        item = drop_pending_store.get(grant_key)
        if item is not None:
            owner = int(item.get("user_id") or -1)
            if owner != int(user_id):
                return "other"
            return await cog._settle_pending_item(item)
        try:
            row = await drop_reward_store.record(
                grant_key, kind, guild_id, user_id, amount)
        except Exception:
            logger.critical(
                "drop reward PG record failed key=%s guild=%s "
                "user=%s amount=%s kind=%s — durable pending file",
                grant_key, guild_id, user_id, amount, kind)
            try:
                item = drop_pending_store.add({
                    "grant_key": grant_key, "kind": kind,
                    "guild_id": guild_id, "user_id": user_id,
                    "amount": amount,
                })
            except Exception:
                logger.critical(
                    "drop reward fixation FAILED key=%s — ни PG, "
                    "ни pending-файл недоступны", grant_key)
                return "failed"
            owner = int(item.get("user_id") or -1)
            if owner != int(user_id):
                return "other"
            return await cog._settle_pending_item(item)
        owner = int((row or {}).get("user_id") or -1)
        if owner != int(user_id):
            logger.warning(
                "drop reward grant_key %s уже принадлежит "
                "user=%s — отклонён user=%s",
                grant_key, owner, user_id)
            return "other"
        if (row or {}).get("status") == "completed":
            return "credited"
        claimed = await drop_reward_store.claim_key(grant_key)
        if claimed is None:
            return "queued"
        return ("credited" if await cog._process_drop_reward(claimed)
                else "queued")

    lock = getattr(cog, "_grant_lock", None)
    if lock is not None:
        async with lock:
            return await _fixate()
    return await _fixate()


# ==========================================
# Новые события 2.0: pending-файл и грант-протокол
# ==========================================

# Durable JSON-мост для event_rewards при недоступности PG —
# тот же атомарный DropPendingStore, отдельный файл.
event_pending_store = DropPendingStore(
    DATA_DIR / "event_pending_rewards.json")


async def grant_event_reward(cog, guild_id: int, user_id: int,
                             prize: dict[str, Any], grant_key: str
                             ) -> str:
    """Фиксация победителя event-награды (все 4 типа).

    Протокол идентичен grant_drop_reward, но поверх
    event_reward_store (kind=тип награды, item_id для item).
    """
    rtype = str(prize.get("type") or "")
    if rtype == "item":
        # Для item amount = замороженная компенсация за дубль
        # (dup_comp зафиксирован в призе при select_prize) —
        # событие помнит обязательство, смена настройки позже
        # его не меняет.
        amount = int(prize.get("dup_comp") or 0)
    else:
        amount = int(prize.get("amount") or 0)
    item_id = prize.get("item_id")

    async def _fixate() -> str:
        item = event_pending_store.get(grant_key)
        if item is not None:
            owner = int(item.get("user_id") or -1)
            if owner != int(user_id):
                return "other"
            return await cog._settle_event_pending(item)
        try:
            row = await event_reward_store.record(
                grant_key, rtype, guild_id, user_id,
                amount=amount, item_id=item_id)
        except Exception:
            logger.critical(
                "event reward PG record failed key=%s guild=%s "
                "user=%s type=%s — durable pending file",
                grant_key, guild_id, user_id, rtype)
            try:
                item = event_pending_store.add({
                    "grant_key": grant_key, "kind": rtype,
                    "guild_id": guild_id, "user_id": user_id,
                    "amount": amount, "item_id": item_id,
                })
            except Exception:
                logger.critical(
                    "event reward fixation FAILED key=%s — ни PG, "
                    "ни pending-файл недоступны", grant_key)
                return "failed"
            owner = int(item.get("user_id") or -1)
            if owner != int(user_id):
                return "other"
            return await cog._settle_event_pending(item)
        owner = int((row or {}).get("user_id") or -1)
        if owner != int(user_id):
            logger.warning(
                "event reward grant_key %s уже принадлежит "
                "user=%s — отклонён user=%s",
                grant_key, owner, user_id)
            return "other"
        if (row or {}).get("status") == "completed":
            return "credited"
        claimed = await event_reward_store.claim_key(grant_key)
        if claimed is None:
            return "queued"
        return ("credited" if await cog._process_event_reward(claimed)
                else "queued")

    lock = getattr(cog, "_grant_lock", None)
    if lock is not None:
        async with lock:
            return await _fixate()
    return await _fixate()


# ==========================================
# Сессия активного события
# ==========================================

class _EventSession:
    """In-memory состояние активного события.

    Источник истины — строка spontaneous_events (state/actions/
    deadline); объект — рабочая копия для UI и обработчиков.
    Все изменения actions проходят через session.lock и
    event_store.patch_actions (jsonb ||) — рестарт не теряет ходы.
    """

    def __init__(self, row: dict[str, Any]):
        self.event_id = str(row["event_id"])
        self.guild_id = int(row["guild_id"])
        self.channel_id = int(row["channel_id"])
        self.game = str(row["game_type"])
        self.prize = _json_field(row, "prize") or {}
        self.config = _json_field(row, "config") or {}
        self.actions = _json_field(row, "actions") or {}
        self.message_id = row.get("message_id")
        # Фактически применённый slowmode (5) — для честной
        # подписи в карточке: не заявляем "slowmode 5 сек",
        # если установить его не удалось.
        self.slowmode_applied = row.get("slowmode_applied")
        self.lock = asyncio.Lock()
        # Сериализует refresh и final edit карточки — иначе
        # «живой» снапшот мог перезаписать финальный результат.
        self.card_lock = asyncio.Lock()
        self.finished = False
        self.message: discord.Message | None = None
        self.task: asyncio.Task | None = None
        self.refresher: asyncio.Task | None = None
        self.last_card_edit = 0.0
        # Фактическое время публикации карточки: чат-ответы
        # принимаются только после него — сообщения, ушедшие
        # до появления задания, наград не получают. None —
        # карточка ещё отправляется; _publish_event будит
        # ожидающих обработчиков (и при отказе от send).
        self.published_ts = self.start_ts or None
        self._publish_event = asyncio.Event()
        self._publish_event.set()

    @property
    def start_ts(self) -> float:
        return float(self.config.get("started_ts")
                     or self.config.get("start_ts") or 0.0)

    @property
    def deadline_ts(self) -> float:
        return float(getattr(self, "_deadline_ts", 0.0))

    @property
    def end_ts(self) -> float:
        """Эффективный конец события (min публичного и скрытого)."""
        return float(getattr(self, "_end_ts", self.deadline_ts))

    def set_deadlines(self, deadline_ts: float,
                      close_ts: float | None) -> None:
        self._deadline_ts = deadline_ts
        ends = [deadline_ts]
        if close_ts is not None:
            ends.append(close_ts)
        self._end_ts = min(ends)

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "_EventSession":
        s = cls(row)
        dl = row.get("deadline_at")
        dl_ts = dl.timestamp() if hasattr(dl, "timestamp") else 0.0
        cl = row.get("close_at")
        cl_ts = cl.timestamp() if hasattr(cl, "timestamp") else None
        s.set_deadlines(dl_ts, cl_ts)
        return s


# ==========================================
# UI: карточка события и persistent-кнопки
# ==========================================

T_SE2 = re.compile(
    r"^se2:(?P<eid>[0-9a-f]{8}):(?P<rest>[a-z0-9_:]+)$")

_MODAL_TITLES = {
    "quick_math": "Быстрый счёт",
    "word": "Перепутанное слово",
    "guess_number": "Угадай число",
    "krokodil": "Крокодил",
}

# Чат-ивенты (Chat-Based Spontaneous Events): ответы — обычные
# сообщения в канале события, без модалок; на время события
# включается slowmode канала. Старые активные события тех же
# типов (без config.answer_mode='chat') продолжают работать
# через модалки — совместимость сохранена.
_CHAT_ANSWER_GAMES = frozenset(
    {"quick_math", "word", "guess_number", "krokodil",
     "history_kz"})
_EVENT_SLOWMODE_SECONDS = 5
# Запас дедлайна в PG на время подготовки чат-ивента
# (slowmode + send): после публикации дедлайн
# пересчитывается от фактического времени карточки.
_PUBLISH_SLACK_S = 30.0
# Сколько обработчик ответа ждёт подтверждения публикации
# карточки, пришедшей в полёте channel.send.
_PUBLISH_WAIT_S = 15.0
_INT_RE = re.compile(r"^[+-]?\d+$")


def _chat_mode(config: dict[str, Any] | None) -> bool:
    """Событие создано в чат-режиме (ответы в канал + slowmode)."""
    return bool((config or {}).get("answer_mode") == "chat")


def _is_chat_session(session: "_EventSession") -> bool:
    """Чат-ивент: legacy chat-игры в chat-режиме ИЛИ любой
    extension-тип с input_mode=chat_first_correct (slowmode и
    ответы сообщениями — контракт v1)."""
    if session.game in _CHAT_ANSWER_GAMES and _chat_mode(
            session.config):
        return True
    spec = event_types.get_spec(session.game)
    return spec is not None and spec.input_mode == \
        event_types.InputMode.CHAT_FIRST_CORRECT


def _compute_outcome(game: str, config: dict[str, Any] | None,
                     actions: dict[str, Any],
                     prize: dict[str, Any] | None,
                     now: float) -> dict[str, Any]:
    """Итог события: extension → spec.compute_outcome
    (публичный контракт), legacy → event_games.compute_outcome.
    Один и тот же код работает и в settle-пути, и в
    after-the-fact пересчёте."""
    spec = event_types.get_spec(game)
    if spec is not None:
        return event_types.spec_compute_outcome(
            spec, config or {}, actions or {},
            prize, now)
    return event_games.compute_outcome(
        game, config or {}, actions or {}, prize, now)


async def _event_game_type_autocomplete(
        interaction: discord.Interaction,
        current: str) -> list[app_commands.Choice]:
    """Подсказка типов событий для /forcedrop.

    Статических choices недостаточно: 12 legacy + 23 extension
    id = 35 > лимита Discord (25 статических options).
    Autocomplete фильтрует подстрокой и отдаёт максимум 25 —
    покрывает и будущие расширения реестра."""
    event_types.discover()
    ids = list(event_types.all_supported_ids())
    cur = (current or "").strip().lower()
    if cur:
        ids = [g for g in ids if cur in g]
    ids.sort(key=lambda g: (0 if g.startswith(cur) else 1, g))
    return [app_commands.Choice(name=g, value=g)
            for g in ids[:25]]


def _strict_int(text: str) -> int | None:
    """Строгое целое: только опциональный знак и цифры.
    Дроби/буквы/скобки — не числа."""
    t = (text or "").strip()
    if not _INT_RE.match(t):
        return None
    try:
        return int(t)
    except (ValueError, OverflowError):
        return None


# Упоминание ТОЛЬКО победителя: AllowedMentions принимает
# Snowflake-объекты, не сырые int.
def _winner_mentions(winners: list[int]) -> "discord.AllowedMentions":
    return discord.AllowedMentions(
        users=[discord.Object(id=int(u)) for u in winners],
        roles=False, everyone=False, replied_user=False)


# Маркер публичного сообщения результата — поиск по истории
# канала при восстановлении result_message_id после сбоя
# сохранения (send успешен, id не записан).
def _result_marker(event_id: str) -> str:
    return f"se2res:{event_id}"


# «Попытко-образный» текст для activity-gate: сообщения,
# которые могут быть игровыми ответами, не должны
# искусственно приближать запуск следующего ивента.
# - числовые игры: строгое целое (ответы guess_number/
#   quick_math — только целые);
# - word: один буквенный токен (строгий ответ — одно слово);
# - krokodil: текст только из букв/пробелов/дефисов
#   (ответы каталога — слова и короткие фразы; сообщения
#   с цифрами/пунктуацией/эмодзи остаются обычным чатом);
# - history_kz: короткая казахская/цифровая фраза (ответы —
#   слова, годы, имена; эмодзи/произвольная пунктуация — чат).
_WORD_ATTEMPT_RE = re.compile(r"^[A-Za-zА-Яа-яЁё]+$")
_KROK_ATTEMPT_RE = re.compile(
    r"^[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё \-]*$")
_HIST_ATTEMPT_RE = re.compile(
    r"^[^\W_]+(?:[ .\-–—]+[^\W_]+)*\.?$")


def _chat_attempt_shaped(game: str, text: str) -> bool:
    """Может ли сообщение быть попыткой ответа чат-ивента.

    Консервативная политика: лучше недосчитать обычное
    сообщение в коротком окне ивента (30–45с), чем позволить
    неограниченным попыткам накручивать activity gate.
    Пороги гейта не меняются — меняется только то, какие
    сообщения доходят до record()."""
    t = (text or "").strip()
    if not t:
        return False
    if game in ("quick_math", "guess_number"):
        return _strict_int(t) is not None
    if game == "word":
        return bool(_WORD_ATTEMPT_RE.match(t))
    if game == "krokodil":
        return bool(_KROK_ATTEMPT_RE.match(t))
    if game == "history_kz":
        return len(t) <= 100 and bool(_HIST_ATTEMPT_RE.match(t))
    spec = event_types.get_spec(game)
    if spec is not None:
        return event_types.spec_attempt_shaped(spec, t)
    return False


def _reveal_answer(session: "_EventSession") -> str | None:
    """Ответ для финальной карточки — показывается ТОЛЬКО после
    завершения события (в публичной карточке до финиша его нет)."""
    spec = event_types.get_spec(session.game)
    if spec is not None:
        return event_types.spec_reveal(spec, session.config or {})
    if session.game not in ("word", "krokodil", "guess_number",
                            "quick_math", "history_kz"):
        return None
    cfg = session.config or {}
    ans = cfg.get("word") or cfg.get("number") \
        or cfg.get("answer")
    return str(ans) if ans is not None else None


def _components_have_marker(components, marker: str,
                            cid_prefix: str) -> bool:
    """Рекурсивный поиск маркера карточки в дереве Components V2:
    TextDisplay с ``marker`` в content или кнопка с custom_id
    ``cid_prefix*`` (persistent se2:*)."""
    stack = list(components or [])
    while stack:
        comp = stack.pop()
        cid = getattr(comp, "custom_id", None)
        if isinstance(cid, str) and cid.startswith(cid_prefix):
            return True
        txt = getattr(comp, "content", None)
        if isinstance(txt, str) and marker in txt:
            return True
        stack.extend(getattr(comp, "children", None) or [])
        accessory = getattr(comp, "accessory", None)
        if accessory is not None:
            stack.append(accessory)
    return False


_GAME_ACTIONS: dict[str, set[str]] = {
    "speed": {"claim"},
    "raffle": {"join"},
    "chests": {"chest"},          # chest:<0..4>
    "quick_math": {"answer"},
    "minority": {"red", "blue"},
    "dice": {"roll"},
    "growing": {"claim"},
    "word": {"answer"},
    "last_click": {"click"},
    "guess_number": {"answer"},
    "krokodil": {"answer"},
}


def _action_allowed(game: str, action: str) -> bool:
    """Допустимость действия для типа события (защита от
    поддельных/устаревших custom_id)."""
    spec = event_types.get_spec(game)
    if spec is not None:
        # "answer" — служебное действие открытия модалки для
        # private_guess; оно не обязано быть в spec.actions.
        if action == "answer" and spec.input_mode == \
                event_types.InputMode.PRIVATE_GUESS:
            return True
        return event_types.spec_action_allowed(spec, action)
    allowed = _GAME_ACTIONS.get(game)
    if not allowed:
        return False
    if action in allowed:
        return True
    if "chest" in allowed and action.startswith("chest:"):
        try:
            idx = int(action.split(":", 1)[1])
        except (ValueError, IndexError):
            return False
        n = int(event_games.GAME_DEFS.get(game, {}).get("chests", 5))
        return 0 <= idx < n
    return False


class EventAnswerModal(discord.ui.Modal):
    """Модалка ответа для quick_math/word/guess_number/krokodil.

    Живёт только в памяти процесса — после рестарта кнопка
    «Ответить» просто пересоздаёт её; состояние в PostgreSQL.
    """

    def __init__(self, cog: "CoinDropCog", event_id: str,
                 game: str):
        title = _MODAL_TITLES.get(game)
        if title is None:
            spec = event_types.get_spec(game)
            title = (spec.ui.modal_title or spec.title
                     if spec is not None else None) or "Ответ"
        super().__init__(title=title)
        self.cog = cog
        self.event_id = event_id
        self.game = game
        self.answer = discord.ui.TextInput(
            label="Ваш ответ", required=True, max_length=100)
        self.add_item(self.answer)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_modal_answer(
            interaction, self.event_id, self.game,
            str(self.answer.value))


class Se2Button(discord.ui.DynamicItem[discord.ui.Button],
                 template=T_SE2):
    """Persistent-диспетчер кнопок ``se2:*`` — срабатывает и после
    рестарта бота (сессия и действия восстанавливаются из PG)."""

    def __init__(self, custom_id: str) -> None:
        super().__init__(discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="…",
            custom_id=custom_id,
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(str(interaction.data.get("custom_id")
                       or item.custom_id))

    async def callback(self, interaction: discord.Interaction) -> None:
        cog = interaction.client.get_cog("CoinDropCog")
        if cog is None:
            return
        m = T_SE2.match(str(interaction.data.get("custom_id") or ""))
        if not m:
            return
        # rest может содержать ':' (chest:3) — передаём целиком.
        await cog.handle_button(interaction, m.group("rest"))


class EventCardTemplateView(discord.ui.View):
    """Регистрируется один раз в cog_load — dynamic-item шаблон."""

    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(Se2Button("se2:00000000:claim"))


# ==========================================
# Cog
# ==========================================

from cogs.groups import admin_group, bind_commands


class CoinDropCog(commands.Cog):
    def __init__(self, bot: "TournamentBot"):
        self.bot = bot
        self._default_channel_id = NOTIFICATION_CHANNEL_ID
        self._drop_lock = asyncio.Lock()
        self._grant_lock = asyncio.Lock()
        self._sessions: dict[str, _EventSession] = {}
        self._by_channel: dict[tuple[int, int], str] = {}
        self._gate = ActivityGate()
        self._reward_task: asyncio.Task | None = None
        self._rng = random.Random()
        self._content_store_obj = None
        self._content_ready = False
        # per-channel сериализация slowmode set/restore —
        # два события одного канала не должны гонять
        # channel.edit(slowmode_delay=...) параллельно.
        self._slowmode_locks: dict[tuple[int, int],
                                   asyncio.Lock] = {}
        # Счётчики неудачных restore/публикации результата —
        # для эскалации администратору при длительном сбое.
        self._slowmode_fails: dict[str, int] = {}
        self._slowmode_notified: set[str] = set()
        self._slowmode_next_try: dict[str, float] = {}
        self._result_fails: dict[str, int] = {}
        self._result_notified: set[str] = set()

    # ---------------------------------------------------------- helpers

    def _content_store(self):
        """Ленивый синглтон PG-каталога контента событий."""
        if self._content_store_obj is None:
            from storage.event_content_store import (
                event_content_store)
            self._content_store_obj = event_content_store
        return self._content_store_obj

    async def _ensure_content_ready(self) -> None:
        """Схема + первичный сид из bundled-каталогов.
        Идемпотентно; ошибка не роняет cog — pick вернёт
        None и типы с каталогами просто не выберутся."""
        if self._content_ready:
            return
        try:
            from services import event_content
            store = self._content_store()
            await store.ensure_schema()
            for game in event_content.catalog_games():
                entries = event_content.bundled_entries(game)
                if entries:
                    await store.seed_bundled(
                        game, entries,
                        event_content.bundled_version(game))
            self._content_ready = True
        except Exception:
            logger.exception("event content init failed")

    async def _pick_content(self, game: str, guild_id: int,
                            settings: dict, event_id: str
                            ) -> dict[str, Any] | None:
        """Выбор записи каталога для игр с контентом.
        None → тип недоступен (пустой каталог/все записи
        выключены/зарезервированы)."""
        try:
            await self._ensure_content_ready()
            store = self._content_store()
            wkey = f"content_{game}_difficulty_weights"
            ckey = f"content_{game}_disabled_categories"
            weights = settings.get(wkey)
            cats = settings.get(ckey)
            # Extension-каталоги: per-game ключи не регистрируются
            # (их 23×2) — tuning через generic мапы
            # events.catalog_{difficulty_weights,
            # disabled_categories}[game].
            if weights is None:
                weights = (settings.get(
                    "catalog_difficulty_weights") or {}).get(game)
            if cats is None:
                cats = (settings.get(
                    "catalog_disabled_categories") or {}).get(game)
            return await store.pick(
                game, guild_id=str(guild_id), event_id=event_id,
                difficulty_weights=(weights
                                    if isinstance(weights, dict)
                                    else None),
                disabled_categories=(set(cats)
                                     if isinstance(cats, list)
                                     else None),
                rng=self._rng)
        except Exception:
            logger.exception("content pick failed game=%s", game)
            return None

    def _target_channel_id(self, guild) -> int:
        from services.discord_cfg import channel_id as _dc
        gid = guild.id if guild else None
        return _dc(gid, "discord.notification_channel_id",
                   self._default_channel_id)

    def _session_for(self, event_id: str) -> _EventSession | None:
        return self._sessions.get(event_id)

    def _active_for(self, guild_id: int,
                    channel_id: int) -> _EventSession | None:
        eid = self._by_channel.get((guild_id, channel_id))
        if eid is None:
            return None
        s = self._sessions.get(eid)
        if s is None or s.finished:
            self._by_channel.pop((guild_id, channel_id), None)
            self._sessions.pop(eid, None)
            return None
        return s

    def _register_session(self, session: _EventSession) -> None:
        self._sessions[session.event_id] = session
        self._by_channel[(session.guild_id, session.channel_id)] = \
            session.event_id

    def _unregister_session(self, session: _EventSession) -> None:
        self._sessions.pop(session.event_id, None)
        if self._by_channel.get((session.guild_id,
                                 session.channel_id)) == \
                session.event_id:
            self._by_channel.pop((session.guild_id,
                                  session.channel_id), None)

    # ---------------------------------------------------------- messages

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        # Боты, вебхуки и системные сообщения не считаются.
        # Обычные сообщения и Discord replies — считаются.
        if message.author.bot or message.webhook_id \
                or not message.guild:
            return
        mtype = getattr(message, "type", None)
        allowed_types = {discord.MessageType.default}
        reply_type = getattr(discord.MessageType, "reply", None)
        if reply_type is not None:
            allowed_types.add(reply_type)
        if mtype not in allowed_types:
            return
        # Команды (!...) не считаются.
        if (message.content or "").startswith("!"):
            return

        gid = message.guild.id
        cid = message.channel.id

        # Чат-ответы текстовых ивентов: обрабатываем ДО гейта и
        # независимо от notification-канала (событие может быть
        # запущено /forcedrop в другом канале). Попытки не
        # должны ни блокироваться порогами гейта, ни получать
        # отдельный зачёт (каждое сообщение учитывается ниже
        # ровно один раз, как обычное).
        session = self._active_for(gid, cid)
        if session is not None and _is_chat_session(session):
            await self._handle_chat_answer(message, session)
            # «Попытко-образные» сообщения (числа в числовых
            # играх, словесные ответы в текстовых) не считаем
            # активностью: неограниченные попытки не должны
            # искусственно приближать запуск следующего ивента.
            # Остальное общение учитывается как обычно.
            if _chat_attempt_shaped(
                    session.game, message.content or ""):
                return

        if message.channel.id != self._target_channel_id(message.guild):
            return
        key = (gid, cid)
        settings = event_config.event_settings(gid)
        if not event_config.feature_enabled(gid):
            return

        # Пороги гейта — per-key (guild/channel), настройки
        # разных серверов не протекают друг в друга.
        self._gate.configure(
            key,
            window_s=settings.get("window_minutes", 5) * 60.0,
            min_messages=settings.get("min_messages", 10),
            min_unique_users=settings.get("min_unique_users", 3),
            max_per_author=settings.get("max_per_author", 4),
            min_interval_s=settings.get(
                "min_message_interval_seconds", 10),
            min_active_authors=settings.get(
                "min_active_authors_60s", 2))

        now = time.time()
        # Сообщение учитывается ВСЕГДА (в т.ч. во время кулдауна и
        # активного события) — гейт «тёплый» к моменту оценки.
        # Запуск события — ТОЛЬКО на новом засчитанном сообщении:
        # флуд/дубли/незасчитанные не могут спровоцировать старт.
        if not self._gate.record(key, message.author.id,
                                 message.content or "", now):
            return
        if not self._gate.evaluate(key, now):
            return
        await self._try_start(message.channel, message.guild,
                              settings, natural=True)

    # ---------------------------------------------------------- start

    async def _try_start(self, channel, guild, settings: dict,
                         natural: bool,
                         force_type: str | None = None) -> str:
        """Атомарный запуск события. Возвращает статус-строку."""
        gid = guild.id if guild else channel.guild.id
        cid = channel.id
        async with self._drop_lock:
            if self._active_for(gid, cid) is not None:
                return "active"
            if natural:
                # Кулдаун — persisted, от успешного старта.
                if await event_store.cooldown_active(gid, cid):
                    return "cooldown"
            last_type = await event_store.last_event_type(gid, cid)

            games = event_games.enabled_games(
                settings.get("disabled_types"),
                settings.get("type_weights"))
            # Extension-типы (EVENTS EXPANSION): только явный
            # per-guild rollout (events.extension_enabled_types)
            # и не в disabled_types; веса применяет pick_game.
            # Новые типы по умолчанию НЕ выбираются.
            event_types.discover()
            ext = event_types.eligible_extensions(
                settings.get("disabled_types"),
                settings.get("extension_enabled_types"))
            if ext:
                have = set(games)
                games = games + [g for g in ext if g not in have]
            if force_type:
                games = [g for g in games if g == force_type]
                if not games:
                    return "disabled_type"
            elif not games:
                return "no_games"

            rng = self._rng
            chosen = None
            prize = None
            game = None
            content = None
            cfg = None
            event_id = uuid.uuid4().hex[:8]
            # До len(games) попыток: тип без возможности оплаты
            # (item без каталога и т.п.) пропускается до публикации.
            # Каталожные типы дополнительно требуют запись —
            # пустой/невалидный каталог делает тип недоступным
            # без падения бота. Extension-типы: spec.make_config
            # и fail-closed media-проверка — тоже внутри цикла,
            # чтобы сбой подготовки исключал тип, а не ронял запуск.
            for _ in range(len(games)):
                game = event_games.pick_game(
                    games, settings.get("type_weights"), rng,
                    last_type=last_type)
                if game is None:
                    break
                prize = event_rewards.select_prize(
                    gid, settings, game, rng)
                if prize is None:
                    games = [g for g in games if g != game]
                    continue
                content = None
                ext_spec = event_types.get_spec(game)
                if ext_spec is not None:
                    if ext_spec.catalog is not None:
                        content = await self._pick_content(
                            game, gid, settings, event_id)
                        if content is None:
                            games = [g for g in games if g != game]
                            continue
                    try:
                        cfg = ext_spec.make_config(
                            prize, settings, rng, content=content)
                    except Exception:
                        logger.exception(
                            "ext make_config failed game=%s", game)
                        cfg = None
                    if not isinstance(cfg, dict):
                        games = [g for g in games if g != game]
                        continue
                    bad_assets = event_media.verify_config_assets(
                        game, cfg, content)
                    if bad_assets:
                        logger.warning(
                            "ext media missing game=%s assets=%s",
                            game, bad_assets)
                        try:
                            await self._content_store() \
                                .release_event(event_id)
                        except Exception:
                            pass
                        games = [g for g in games if g != game]
                        continue
                else:
                    if event_content.is_catalog_game(game):
                        content = await self._pick_content(
                            game, gid, settings, event_id)
                        if content is None:
                            games = [g for g in games if g != game]
                            continue
                chosen = game
                break
            if chosen is None or prize is None:
                return "no_prize"
            game = chosen
            ext_spec = event_types.get_spec(game)
            if ext_spec is None:
                cfg = event_games.make_config(
                    game, prize, settings, rng, content=content)
            start_ts = time.time()
            cfg["started_ts"] = start_ts
            # Кулдаун фиксируется в config: при сбое между
            # публикацией карточки и mark_started он будет
            # восстановлен на finish тем же окном.
            cfg["cooldown_s"] = int(
                settings.get("cooldown_minutes", 15)) * 60
            chat_input = game in _CHAT_ANSWER_GAMES or (
                ext_spec is not None and ext_spec.input_mode ==
                event_types.InputMode.CHAT_FIRST_CORRECT)
            if chat_input:
                # Чат-режим: ответы сообщениями в канал +
                # slowmode. Флаг durable в config — старые
                # активные события тех же типов остаются
                # модальными.
                cfg["answer_mode"] = "chat"
            if ext_spec is not None:
                # Extension-дедлайны: spec.public_deadline/
                # close_deadline (секунды от start_ts).
                dur = event_types.spec_public_deadline(
                    ext_spec, cfg)
                deadline_ts = start_ts + (
                    dur if dur is not None else ext_spec.duration)
                cd = event_types.spec_close_deadline(ext_spec, cfg)
                close_ts = start_ts + cd if cd is not None else None
            else:
                deadline_ts = event_games.public_deadline(
                    game, cfg, start_ts)
                close_ts = event_games.close_deadline(
                    game, cfg, start_ts, deadline_ts)
            if chat_input:
                # Дедлайн в PG — с запасом на публикацию:
                # после send он пересчитывается от фактического
                # времени появления карточки (set_deadlines),
                # иначе PG-гарды отклоняли бы ответы в конце
                # игры на величину подготовки slowmode.
                deadline_ts += _PUBLISH_SLACK_S
                if close_ts is not None:
                    close_ts += _PUBLISH_SLACK_S
            try:
                row = await event_store.create(
                    event_id, gid, cid, game, prize, cfg,
                    datetime.fromtimestamp(deadline_ts, timezone.utc),
                    (datetime.fromtimestamp(close_ts, timezone.utc)
                     if close_ts else None))
            except Exception:
                logger.exception("event create failed guild=%s", gid)
                # Резервирование записи каталога снимаем —
                # событие не создано, lease не нужен.
                try:
                    await self._content_store().release_event(
                        event_id)
                except Exception:
                    pass
                return "db_error"
            if row is None:
                # UNIQUE-индекс: активное событие появилось
                # в гонке — освобождаем резервацию.
                try:
                    await self._content_store().release_event(
                        event_id)
                except Exception:
                    pass
                return "active"

        # Публикация карточки — вне лока (сетевой вызов).
        session = _EventSession.from_row(row)
        if _is_chat_session(session):
            # Приём ответов открывается ТОЛЬКО после
            # публикации карточки: до send сообщения не
            # считаются попытками, но и не теряются —
            # _handle_chat_answer ждёт _publish_event и
            # сверяет created_at с фактическим временем
            # появления задания.
            session.published_ts = None
            session._publish_event.clear()
        # Регистрируем ДО отправки карточки: чат-ответы,
        # пришедшие сразу после публикации (окно между send и
        # register), не должны теряться; параллельный
        # _try_start видит активную сессию и не запускает
        # второе событие в этом окне.
        self._register_session(session)
        # Slowmode — ДО карточки: карточка сразу рендерится с
        # актуальным статусом slowmode (инструкция не заявляет
        # 5 сек, если установить не удалось); обязательство в PG
        # уже до edit. Сбой send ниже гасит его явно.
        if _is_chat_session(session):
            await self._apply_event_slowmode(session, channel)
        if session.finished:
            # Мгновенный ответ успел финализировать событие
            # до публикации карточки — активную карточку не
            # шлём (результат уже объявлен финализатором).
            session._publish_event.set()
            self._unregister_session(session)
            return "finished"
        try:
            send_kwargs: dict[str, Any] = {
                "view": event_card_ui.active_view(session)}
            files = self._session_files(session)
            if files:
                send_kwargs["files"] = files
            msg = await channel.send(**send_kwargs)
        except Exception:
            logger.exception("event card send failed id=%s", event_id)
            session._publish_event.set()
            self._unregister_session(session)
            try:
                await event_store.finish(event_id, "cancelled",
                                         {"reason": "send_failed"})
            except Exception:
                pass
            # Slowmode мог быть применён до send — гасим
            # обязательство сразу, не дожидаясь свипера.
            if _is_chat_session(session):
                try:
                    await self._restore_event_slowmode(session)
                except Exception:
                    pass
            # Резервирование записи каталога снимаем — задание
            # могло не быть показано; вернётся в пул по TTL/
            # release. used-запись в цикле остаётся (не
            # переиспользуется до след. цикла).
            try:
                await self._content_store().release_event(event_id)
            except Exception:
                pass
            return "send_failed"
        session.message = msg
        if _is_chat_session(session):
            # Момент ФАКТИЧЕСКОЙ публикации карточки: приём
            # ответов открывается сейчас, а игровой таймер
            # отсчитывается от него — подготовка slowmode не
            # «съедает» время игры. Дедлайн в PG
            # пересчитывается согласованно (до этого там
            # лежал дедлайн с запасом _PUBLISH_SLACK_S).
            try:
                pub_at = getattr(msg, "created_at", None)
                published_ts = pub_at.timestamp() \
                    if pub_at is not None else time.time()
            except Exception:
                published_ts = time.time()
            session.published_ts = published_ts
            session._publish_event.set()
            new_deadline = event_games.public_deadline(
                game, cfg, published_ts)
            new_close = event_games.close_deadline(
                game, cfg, published_ts, new_deadline)
            try:
                ok = await event_store.set_deadlines(
                    session.event_id,
                    datetime.fromtimestamp(new_deadline,
                                           timezone.utc),
                    (datetime.fromtimestamp(new_close,
                                            timezone.utc)
                     if new_close else None))
            except Exception:
                logger.exception("deadline republish failed "
                                 "id=%s", event_id)
                ok = False
            if ok:
                session.set_deadlines(new_deadline, new_close)
            else:
                # PG не обновился (событие ушло из active или
                # сбой БД) — сессия и БД продолжают видеть
                # согласованный дедлайн с запасом.
                logger.warning("deadline update skipped "
                               "id=%s", event_id)
        # message_id — часть восстановления карточки; сбой не
        # должен ронять запуск — повторим с backoff.
        try:
            await event_store.set_message_id(event_id, msg.id)
        except Exception:
            logger.warning("set_message_id failed id=%s — retry",
                           event_id)
            asyncio.get_running_loop().create_task(
                self._ensure_message_id(session))

        async with self._drop_lock:
            # Кулдаун и last_type — только после успешной публикации.
            # Окно — ровно от зафиксированного started_ts (не от
            # момента публикации), как и при backfill на finish.
            # Сбой mark_started НЕ фатален: сессия уже
            # зарегистрирована, finish-задача создаётся ниже,
            # а кулдаун будет восстановлен на finish через
            # ensure_channel_state (config.cooldown_s +
            # started_ts).
            cooldown_s = int(session.config.get("cooldown_s")
                             or settings.get("cooldown_minutes", 15)
                             * 60)
            try:
                await event_store.mark_started(
                    gid, cid,
                    datetime.fromtimestamp(
                        session.start_ts + cooldown_s,
                        timezone.utc),
                    game, event_id,
                    started_at=datetime.fromtimestamp(
                        session.start_ts, timezone.utc))
            except Exception:
                logger.exception(
                    "mark_started failed id=%s — cooldown "
                    "will backfill at finish", event_id)

        # Финиш-задача на эффективный конец (скрытый дедлайн раньше
        # публичного — growing/last_click учитываются через close_at).
        delay = max(0.0, session.end_ts - time.time())
        session.task = asyncio.get_running_loop().create_task(
            self._finish_at(session, delay))
        self._start_refresher(session)
        logger.info("event started id=%s guild=%s channel=%s game=%s "
                    "prize=%s", event_id, gid, cid, game,
                    prize.get("type"))
        return "started"

    # ---------------------------------------------------------- finish

    async def _finish_at(self, session: _EventSession,
                         delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            await self._finish_event(session, "timeout")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("event finish task failed id=%s",
                             session.event_id)

    def _start_refresher(self, session: _EventSession) -> None:
        """Периодическая/фазовая перерисовка карточки.

        growing — непрерывная (троттлинг _CARD_EDIT_MIN_INTERVAL);
        extension-игры — только в точках phase_boundaries
        (timed_phases), без per-second edits."""
        if session.game == "growing":
            session.refresher = asyncio.get_running_loop() \
                .create_task(self._growing_refresher(session))
            return
        spec = event_types.get_spec(session.game)
        if spec is None or spec.phase_boundaries is None:
            return
        bounds = event_types.spec_phase_boundaries(
            spec, session.config or {})
        if bounds:
            session.refresher = asyncio.get_running_loop() \
                .create_task(self._phase_refresher(session, bounds))

    async def _phase_refresher(self, session: _EventSession,
                               bounds: list[float]) -> None:
        """Перерисовка карточки в фазовых точках extension-игры
        (смещения секунд от start_ts)."""
        try:
            start = session.start_ts or time.time()
            for off in bounds:
                delay = start + off - time.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                if session.finished:
                    return
                ok = await self._refresh_card(session, force=True)
                if session.finished:
                    return
                # Durable-маркер результата фазовой правки: игры
                # с conceal-фазами (memory_quiz) подтверждают
                # сокрытие только по phase_edit_ok:* в actions —
                # время само по себе не доказательство, что
                # карточка реально скрыла секрет.
                await self._mark_phase_edit(session, off, ok)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("phase refresher failed id=%s",
                             session.event_id)

    async def _mark_phase_edit(self, session: _EventSession,
                               offset: float, ok: bool) -> None:
        "Записать исход фазовой правки карточки в actions (PG)."
        key = f"phase_edit_{'ok' if ok else 'failed'}:{offset:g}"
        try:
            if await event_store.patch_actions(
                    session.event_id, {key: 1}):
                session.actions[key] = 1
        except Exception:
            logger.warning("phase edit marker failed id=%s",
                           session.event_id)

    async def _growing_refresher(self, session: _EventSession) -> None:
        """Периодическая перерисовка растущего куша (троттлинг
        _CARD_EDIT_MIN_INTERVAL — без per-second edits)."""
        try:
            while not session.finished:
                await asyncio.sleep(_CARD_EDIT_MIN_INTERVAL)
                if session.finished:
                    break
                await self._refresh_card(session, force=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("growing refresher failed id=%s",
                             session.event_id)

    async def _ensure_message_id(self, session: _EventSession,
                                 attempts: int = 5) -> None:
        """Retry сохранения message_id после send — карточка
        уже опубликована, id нужно для финальной правки."""
        msg = session.message
        if msg is None:
            return
        for i in range(attempts):
            try:
                await event_store.set_message_id(
                    session.event_id, msg.id)
                return
            except Exception:
                logger.warning("set_message_id retry %d id=%s",
                               i + 1, session.event_id)
                await asyncio.sleep(5 * (i + 1))

    async def _resolve_card_message(self, session: _EventSession):
        """Найти сообщение карточки: session.message → fetch по
        message_id → скан истории по footer-маркеру ``se2:{eid}``
        (восстановление при потере message_id)."""
        msg = session.message
        if msg is not None:
            return msg
        channel = await self._resolve_channel(session)
        if channel is None:
            return None
        if session.message_id:
            try:
                msg = await channel.fetch_message(session.message_id)
                session.message = msg
                return msg
            except Exception:
                pass
        # message_id потерян (крах между send и записью) —
        # ищем карточку по маркеру. Components V2 не даёт
        # embeds: маркер ищем и в footer эмбеда (legacy), и в
        # дереве компонентов — TextDisplay с текстом ``se2:{eid}``
        # или кнопка с custom_id ``se2:{eid}:*``. Окно — до 100
        # сообщений, не «последние 25».
        try:
            marker = f"se2:{session.event_id}"
            cid_prefix = f"se2:{session.event_id}:"
            async for m in channel.history(limit=100):
                author = getattr(m, "author", None)
                if author is not None and \
                        getattr(author, "bot", False) is not True:
                    continue
                found = False
                for emb in getattr(m, "embeds", []) or []:
                    if (getattr(emb, "footer", None)
                            and emb.footer.text == marker):
                        found = True
                        break
                if not found:
                    found = _components_have_marker(
                        getattr(m, "components", None),
                        marker, cid_prefix)
                if found:
                    session.message = m
                    try:
                        await event_store.set_message_id(
                            session.event_id, m.id)
                    except Exception:
                        pass
                    return m
        except Exception:
            pass
        return None

    async def _refresh_card(self, session: _EventSession,
                            force: bool = False) -> None:
        """Обновить публичную карточку (троттлинг).

        Не редактирует карточку завершённого события — финальный
        edit не должен перезаписываться «живым» снапшотом."""
        if session.finished:
            return False
        async with session.card_lock:
            return await self._refresh_card_locked(session, force=force)

    # ------------------------------------------------ media assets

    @staticmethod
    def _session_files(session: _EventSession
                       ) -> list[discord.File]:
        """Discord-вложения медиа extension-игры.

        Источник asset id — только ``config["media"]``
        (slot→asset_id), который ``make_config`` обязан
        собрать по контракту ``spec.media``. Fail-closed
        проверка уже пройдена на prepare; здесь битый или
        пропавший файл просто пропускается — вложение не
        должно ронять карточку."""
        spec = event_types.get_spec(session.game)
        if spec is None or spec.media is None:
            return []
        cfg_media = (session.config or {}).get("media")
        ids: list[str] = []
        if isinstance(cfg_media, dict):
            ids.extend(str(v) for v in cfg_media.values() if v)
        elif isinstance(cfg_media, (list, tuple)):
            ids.extend(str(v) for v in cfg_media if v)
        files: list[discord.File] = []
        for aid in dict.fromkeys(ids):
            ref = event_media.resolve(session.game, aid)
            if ref is None:
                continue
            try:
                files.append(discord.File(
                    str(ref.path), filename=ref.filename))
            except Exception:
                logger.warning("media file open failed game=%s "
                               "asset=%s", session.game, aid)
            if len(files) >= 10:
                break
        return files

    @classmethod
    def _edit_attachments(cls, session: _EventSession,
                          msg) -> list:
        """attachments для msg.edit карточки.

        Не-media игра — ``[]`` (как раньше: снять legacy-поля).
        Media-игра: существующие вложения сохраняем объектами
        Attachment (без повторной загрузки), при их отсутствии
        подкладываем файлы сессии."""
        spec = event_types.get_spec(session.game)
        if spec is None or spec.media is None:
            return []
        existing = list(getattr(msg, "attachments", None) or [])
        if existing:
            return existing
        return cls._session_files(session)

    async def _refresh_card_locked(self, session: _EventSession,
                                   force: bool) -> bool:
        """True — карточка реально отредактирована; False —
        правка не выполнена (троттлинг/нет сообщения/ошибка)."""
        now = time.time()
        if not force and now - session.last_card_edit < \
                _CARD_EDIT_MIN_INTERVAL:
            return False
        msg = await self._resolve_card_message(session)
        if msg is None or session.finished:
            return False
        session.last_card_edit = now
        try:
            # content/embeds/attachments явно очищаются: карточка
            # могла быть отправлена старым embed-форматом, а для
            # LayoutView discord.py требует снять прежние поля —
            # иначе старый embed останется рядом с V2-компонентами.
            await msg.edit(
                content=None, embeds=[],
                attachments=self._edit_attachments(session, msg),
                view=event_card_ui.active_view(session, now))
            return True
        except discord.HTTPException:
            logger.warning("event card refresh failed id=%s",
                           session.event_id)
            return False

    async def _resolve_channel(self, session: _EventSession):
        guild = self.bot.get_guild(session.guild_id)
        if guild is None:
            try:
                guild = await self.bot.fetch_guild(session.guild_id)
            except Exception:
                return None
        channel = guild.get_channel(session.channel_id)
        if channel is None:
            try:
                channel = await guild.fetch_channel(
                    session.channel_id)
            except Exception:
                return None
        return channel

    # --------------------------------------------------- slowmode

    def _channel_lock(self, guild_id: int,
                      channel_id: int) -> asyncio.Lock:
        """Per-channel lock: set/restore slowmode разных
        событий одного канала сериализованы — параллельные
        channel.edit(slowmode_delay=...) не гоняются."""
        key = (int(guild_id), int(channel_id))
        lock = self._slowmode_locks.get(key)
        if lock is None:
            lock = self._slowmode_locks[key] = asyncio.Lock()
        return lock

    async def _refresh_channel(self, channel):
        """Свежий слепок канала через Discord API для решений
        slowmode. Кеш НЕ используется и не подставляется при
        сбое: устаревший ``slowmode_delay`` привёл бы к
        неверному ``slowmode_original`` или ложному
        «админ изменил» при restore. None — актуальное
        состояние получить не удалось (обязательство
        остаётся pending, решение откладывается на retry)."""
        guild = getattr(channel, "guild", None)
        fetch = getattr(guild, "fetch_channel", None)
        if fetch is None:
            return None
        try:
            return await fetch(channel.id)
        except Exception:
            logger.warning("channel refresh failed id=%s",
                           getattr(channel, "id", "?"))
            return None

    async def _notify_admin(self, text: str) -> None:
        """Уведомить владельца бота о длительном сбое
        (slowmode/result). DM; при недоступности — critical
        в лог (сигнал не теряется)."""
        logger.error("admin notify: %s", text)
        if not BOT_OWNER_ID:
            return
        try:
            user = self.bot.get_user(BOT_OWNER_ID)
            if user is None:
                user = await self.bot.fetch_user(BOT_OWNER_ID)
            await user.send(text)
        except Exception:
            logger.critical("admin notify DM failed: %s", text)

    def _slowmode_fail(self, event_id: str, ok: bool) -> None:
        """Учёт попыток restore: done/none сбрасывает счётчик;
        retry инкрементирует и после порога один раз
        эскалирует администратору (retry НЕ прекращается —
        истечение какого-либо окна не отменяет обязательство)."""
        if ok:
            self._slowmode_fails.pop(event_id, None)
            self._slowmode_next_try.pop(event_id, None)
            return
        n = self._slowmode_fails.get(event_id, 0) + 1
        self._slowmode_fails[event_id] = n
        # Backoff: до 30 мин между попытками — обязательство
        # не отменяется, но Discord API не ддосится.
        self._slowmode_next_try[event_id] = time.time() + \
            min(60 * n, 1800)
        if n >= 12 and event_id not in self._slowmode_notified:
            self._slowmode_notified.add(event_id)
            logger.error(
                "slowmode restore failing id=%s attempts=%s",
                event_id, n)
            try:
                asyncio.get_running_loop().create_task(
                    self._notify_admin(
                        f"⚠️ Спонтанное событие `{event_id}`: "
                        f"slowmode канала не восстанавливается "
                        f"(попыток: {n}). Проверьте канал и "
                        f"права бота."))
            except RuntimeError:
                pass

    async def _apply_event_slowmode(self, session: _EventSession,
                                    channel) -> None:
        """Включить slowmode=5с на канал чат-ивента.

        Под per-channel lock: сначала доводится незавершённое
        slowmode-обязательство предыдущих событий этого канала
        (новое событие НЕ наследует временный slowmode=5
        предшественника), затем свежее состояние канала
        читается через API, исходное значение durable в PG ДО
        изменения. Без права Manage Channel или без
        durable-бэкапа slowmode не трогаем. Ошибки Discord API
        не роняют запуск."""
        gid, cid = session.guild_id, session.channel_id
        async with self._channel_lock(gid, cid):
            try:
                # Актуальный слепок канала (кеш может врать).
                # Без него нельзя сохранять original и нельзя
                # доверять решению о восстановлении.
                channel = await self._refresh_channel(channel)
                if channel is None:
                    logger.warning(
                        "slowmode apply skipped id=%s — fresh "
                        "channel state unavailable",
                        session.event_id)
                    return
                guild = getattr(channel, "guild", None)
                me = getattr(guild, "me", None) \
                    if guild is not None else None
                if me is None and guild is not None:
                    try:
                        me = await guild.fetch_member(
                            self.bot.user.id)
                    except Exception:
                        me = None
                if me is None or not channel.permissions_for(
                        me).manage_channels:
                    logger.warning(
                        "event slowmode skipped id=%s — no "
                        "manage_channels", session.event_id)
                    return
                # Сначала гасим чужие незавершённые
                # slowmode-обязательства этого канала — иначе
                # новый ивент сохранил бы как «исходный»
                # временный slowmode=5 предыдущего. Список не
                # прочитался — применять НЕЛЬЗЯ: не знаем,
                # какие обязательства ещё висят.
                try:
                    pending = await event_store \
                        .list_slowmode_pending()
                except Exception:
                    logger.exception(
                        "slowmode pending list failed id=%s — "
                        "apply skipped", session.event_id)
                    return
                # Новые обязательства первыми: исходное значение
                # самого старого события — истинный baseline
                # канала, применяется последним.
                pending = sorted(
                    pending or [],
                    key=lambda r: str(r.get("created_at") or ""),
                    reverse=True)
                drain_failed = False
                for row in pending:
                    try:
                        if int(row.get("guild_id") or -1) != gid \
                                or int(row.get("channel_id")
                                       or -1) != cid \
                                or str(row.get("event_id")) \
                                == session.event_id:
                            continue
                        # Актуальное состояние обязательства
                        # перечитываем из PG — строка из списка
                        # могла устареть (parallel finish).
                        fresh = await event_store.get(
                            str(row.get("event_id") or ""))
                        if fresh is None:
                            continue
                        res = await self._restore_slowmode_row_inner(
                            fresh)
                        if res == "retry":
                            drain_failed = True
                    except Exception:
                        logger.exception(
                            "pending slowmode drain failed "
                            "id=%s", (row or {}).get("event_id"))
                        drain_failed = True
                if drain_failed:
                    # Хоть одно обязательство канала не
                    # погашено — новый slowmode НЕ применяем:
                    # иначе перезапишем чужое восстановление
                    # или запомним неверный original. Ивент
                    # продолжает работать без slowmode.
                    logger.warning(
                        "slowmode apply skipped id=%s — "
                        "pending obligation not restored",
                        session.event_id)
                    return
                # Свежее значение ПОСЛЕ drain — не наследуем
                # чужой временный slowmode.
                channel = await self._refresh_channel(channel)
                if channel is None:
                    logger.warning(
                        "slowmode apply skipped id=%s — fresh "
                        "channel state unavailable after drain",
                        session.event_id)
                    return
                current = int(getattr(channel, "slowmode_delay",
                                      0) or 0)
                if current >= _EVENT_SLOWMODE_SECONDS:
                    # Уже ≥5с (админ или другое событие) —
                    # НЕ уменьшаем и обязательство не создаём:
                    # канал и так ограничен не слабее нужного.
                    logger.info(
                        "slowmode apply skipped id=%s — "
                        "current=%s >= %s",
                        session.event_id, current,
                        _EVENT_SLOWMODE_SECONDS)
                    return
                original = current
                ok = await event_store.set_slowmode(
                    session.event_id, original,
                    _EVENT_SLOWMODE_SECONDS)
                if not ok:
                    logger.warning("slowmode backup failed "
                                   "id=%s — skip",
                                   session.event_id)
                    return
                # Гонка «мгновенный ответ»: событие могло
                # завершиться между send карточки и применением
                # slowmode. set_slowmode пишет только в
                # state='active'; если уже finished — канал не
                # трогаем, обязательство закроет свипер.
                try:
                    fresh = await event_store.get(
                        session.event_id)
                except Exception:
                    fresh = None
                if fresh is None or \
                        fresh.get("state") != "active":
                    logger.info(
                        "slowmode apply aborted id=%s — event "
                        "state=%s", session.event_id,
                        (fresh or {}).get("state"))
                    return
                try:
                    await channel.edit(
                        slowmode_delay=_EVENT_SLOWMODE_SECONDS)
                    session.slowmode_applied = \
                        _EVENT_SLOWMODE_SECONDS
                except Exception:
                    # В БД applied=5, фактически не применено —
                    # restore увидит current != applied и
                    # пометит done, исходное не пострадает.
                    logger.warning("slowmode set failed id=%s",
                                   session.event_id)
                    return
                # Факт применения — для карточки: slowmode
                # упоминаем в инструкции только когда он
                # реально установлен.
                session.slowmode_applied = \
                    _EVENT_SLOWMODE_SECONDS
                # Событие могло завершиться МЕЖДУ проверкой
                # state и edit — тогда restore уже прошёл и
                # slowmode=5 остался бы висеть. Закрываем
                # гонку детерминированно: перечитываем state
                # и при завершении сразу восстанавливаем
                # (мы внутри channel lock — inner напрямую).
                try:
                    fresh2 = await event_store.get(
                        session.event_id)
                except Exception:
                    fresh2 = None
                if fresh2 is not None and \
                        fresh2.get("state") != "active":
                    session.slowmode_applied = None
                    try:
                        await self._restore_slowmode_row_inner(
                            fresh2)
                    except Exception:
                        logger.exception(
                            "post-edit slowmode restore "
                            "failed id=%s", session.event_id)
            except Exception:
                logger.exception("slowmode apply error id=%s",
                                 session.event_id)

    async def _restore_event_slowmode(
            self, session: _EventSession) -> None:
        """Восстановить slowmode после finish — читает
        durable-снимок из БД (а не память: рестарт-safe)."""
        try:
            row = await event_store.get(session.event_id)
        except Exception:
            logger.warning("slowmode restore: row fetch failed "
                           "id=%s", session.event_id)
            return
        if row is None:
            return
        # Финализация — важная разовая попытка: backoff
        # свипера не должен откладывать restore завершившегося
        # события (если Discord уже ожил — восстановим сразу).
        await self._restore_slowmode_row(row, bypass_backoff=True)

    async def _restore_slowmode_row(self, row: dict, *,
                                    bypass_backoff: bool = False
                                    ) -> str:
        """Публичная точка восстановления — под per-channel
        lock (сериализация с apply и другими restore).
        Backoff действует только для свипера."""
        try:
            gid = int(row.get("guild_id") or 0)
            cid = int(row.get("channel_id") or 0)
        except (TypeError, ValueError):
            return "retry"
        eid = str(row.get("event_id") or "")
        nxt = self._slowmode_next_try.get(eid)
        if not bypass_backoff and nxt is not None \
                and time.time() < nxt:
            return "retry"
        async with self._channel_lock(gid, cid):
            # Под lock'ом перечитываем обязательство из PG:
            # переданная строка могла устареть (parallel
            # finish/mark_slowmode_done между fetch и lock).
            # Ошибка чтения — НЕ восстанавливаем по устаревшим
            # данным: обязательство остаётся pending.
            try:
                fresh = await event_store.get(eid)
            except Exception:
                logger.warning("slowmode row re-read failed "
                               "id=%s — retry", eid)
                return "retry"
            if fresh is None:
                return "done"
            return await self._restore_slowmode_row_inner(fresh)

    async def _restore_slowmode_row_inner(self, row: dict) -> str:
        """Одна попытка восстановления по строке события.

        'none' — slowmode не применялся; 'done' — терминальное
        состояние (восстановлено или админ забрал управление);
        'retry' — повторить позже (Discord API/канал/новое
        событие-владелец). Вызывается под channel lock."""
        eid = str(row.get("event_id") or "")
        try:
            applied = row.get("slowmode_applied")
            if applied is None:
                return "none"
            # Уже закрытое обязательство — не трогаем.
            stored = _json_field(row, "result") or {}
            if stored.get("slowmode_done"):
                return "done"
            original = int(row.get("slowmode_original") or 0)
            applied = int(applied)
            session = _EventSession.from_row(row)
            # Старый ивент не должен трогать slowmode, который
            # уже принадлежит более новому незавершённому
            # событию того же канала.
            other = await event_store.get_active(
                session.guild_id, session.channel_id)
            if other is not None and \
                    str(other.get("event_id")) != eid and \
                    other.get("slowmode_applied") is not None:
                self._slowmode_fail(eid, False)
                return "retry"
            channel = await self._resolve_channel(session)
            if channel is None:
                self._slowmode_fail(eid, False)
                return "retry"
            # Актуальное состояние через API, не кеш. Без
            # свежего слепка решение о restore принимать
            # нельзя — обязательство остаётся pending.
            channel = await self._refresh_channel(channel)
            if channel is None:
                self._slowmode_fail(eid, False)
                return "retry"
            current = int(getattr(channel, "slowmode_delay", 0)
                          or 0)
            if current != applied:
                # Значение изменилось с момента apply: либо
                # админ, либо мы уже восстановили (напр. при
                # settling, а финиш повторяет проверку).
                # В обоих случаях перезаписывать нельзя.
                try:
                    await event_store.mark_slowmode_done(eid)
                except Exception:
                    pass
                logger.info("slowmode left as-is id=%s "
                            "current=%s applied=%s",
                            eid, current, applied)
                self._slowmode_fail(eid, True)
                return "done"
            try:
                await channel.edit(slowmode_delay=original)
            except Exception:
                logger.warning("slowmode restore failed id=%s",
                               eid)
                self._slowmode_fail(eid, False)
                return "retry"
            try:
                await event_store.mark_slowmode_done(eid)
            except Exception:
                pass
            logger.info("slowmode restored id=%s -> %s",
                        eid, original)
            self._slowmode_fail(eid, True)
            return "done"
        except Exception:
            logger.exception("slowmode restore error id=%s", eid)
            self._slowmode_fail(eid, False)
            return "retry"

    # ------------------------------------------------- чат-ответы

    async def _handle_chat_answer(self, message: discord.Message,
                                  session: _EventSession) -> None:
        """Проверить сообщение как ответ чат-ивента.

        Не отвечает на неверные попытки, не удаляет сообщения,
        не ограничивает количество попыток. Полное содержимое
        сообщения; только до дедлайна и после старта."""
        # Отредактированные сообщения не принимаются.
        if getattr(message, "edited_at", None) is not None:
            return
        text = (message.content or "").strip()
        if not text:
            return
        created = getattr(message, "created_at", None)
        ts = (created.timestamp() if created is not None
              else time.time())
        published = session.published_ts
        if published is None:
            # Карточка ещё отправляется (send в полёте):
            # ждём подтверждения публикации и сверяем
            # created_at с ФАКТИЧЕСКИМ временем появления
            # задания — сообщения, отправленные до карточки,
            # не считаются; мгновенные ответы после неё не
            # теряются.
            try:
                await asyncio.wait_for(
                    session._publish_event.wait(),
                    timeout=_PUBLISH_WAIT_S)
            except asyncio.TimeoutError:
                return
            published = session.published_ts
            if published is None:
                return
        # Нижняя граница — фактическая публикация (не
        # started_ts подготовки): ответ до появления карточки
        # награды не получает.
        earliest = max(published, session.start_ts)
        if ts < earliest or ts >= session.end_ts:
            return
        async with session.lock:
            now = time.time()
            if session.finished or now >= session.end_ts:
                return
            ext_spec = event_types.get_spec(session.game)
            if ext_spec is not None:
                # Extension chat_first_correct: чистый валидатор
                # spec.validate_action(kind="chat"); winner/patch
                # определяет сама игра.
                ctx = event_types.ActionContext(
                    game_id=ext_spec.game_id,
                    event_id=session.event_id,
                    guild_id=session.guild_id,
                    channel_id=session.channel_id,
                    user_id=int(message.author.id), kind="chat",
                    action=None, text=text, now=now,
                    config=session.config, actions=session.actions,
                    prize=session.prize, rng=self._rng)
                await self._extension_dispatch(session, ext_spec, ctx)
                return
            if "winner" in session.actions:
                return
            if not self._chat_answer_correct(session, text):
                return
            uid = int(message.author.id)
            # Атомарно: победитель + момент ответа — один патч,
            # must_absent гарантирует единственного победителя
            # при одновременных правильных ответах.
            ok = await event_store.patch_actions(
                session.event_id,
                {"winner": uid, "winner_ts": now},
                must_absent=["winner"])
            if not ok:
                return
            session.actions.update(
                {"winner": uid, "winner_ts": now})
            await self._finish_event(session, "correct_answer",
                                     locked=True)

    @staticmethod
    def _chat_answer_correct(session: _EventSession,
                             text: str) -> bool:
        """Проверка ответа по типу чат-ивента."""
        game = session.game
        cfg = session.config or {}
        if game == "quick_math":
            n = _strict_int(text)
            if n is None:
                return False
            accepted = cfg.get("accepted") or []
            for a in accepted:
                na = _strict_int(str(a))
                if na is not None and na == n:
                    return True
            return False
        if game == "guess_number":
            n = _strict_int(text)
            if n is None or not (1 <= n <= 20):
                return False
            try:
                return n == int(cfg.get("number"))
            except (TypeError, ValueError):
                return False
        if game == "word":
            # Строгая проверка: только исходное слово (регистр,
            # Ё/Е, внешние пробелы); fallback — accepted для
            # legacy-сессий без cfg["word"].
            w = str(cfg.get("word") or "")
            if w:
                return event_games.word_answer_matches(text, w)
            return event_games.answer_matches(
                text, cfg.get("accepted") or [])
        if game == "krokodil":
            return event_games.answer_matches(
                text, cfg.get("accepted") or [])
        if game == "history_kz":
            from services import history_kz
            return history_kz.answer_matches(
                text, cfg.get("accepted") or [])
        return False

    # ------------------------------------------------- результат

    async def _winner_avatar_url(self, session: "_EventSession",
                                 channel,
                                 winners: list[int]) -> str | None:
        """URL аватара победителя для карточки результата.

        Только локальный кеш гильдии — БЕЗ fetch_member:
        декоративный элемент не должен стоить лишний
        API-запрос на каждую публикацию/синхронизацию."""
        if not winners:
            return None
        guild = getattr(channel, "guild", None)
        if guild is None:
            return None
        get_member = getattr(guild, "get_member", None)
        member = get_member(winners[0]) if get_member else None
        if member is None:
            return None
        try:
            return member.display_avatar.replace(size=128).url
        except Exception:
            try:
                return member.display_avatar.url
            except Exception:
                return None

    def _result_view(self, session: "_EventSession",
                     outcome: dict[str, Any],
                     grant_status: str,
                     rewards: dict[str, Any] | None = None,
                     avatar_url: str | None = None):
        """V2-представление «Победитель найден» (Components V2)."""
        return event_card_ui.result_view(
            session, outcome, grant_status, rewards,
            avatar_url=avatar_url)

    async def _find_result_message(self, channel, event_id: str,
                                   after) -> "discord.Message | None":
        """Найти уже опубликованный embed результата по
        уникальному маркеру ``se2res:{eid}`` в истории канала.
        Покрывает случай «send успешен, result_message_id не
        сохранился» — повторная публикация не нужна.

        ``after`` — нижняя граница поиска (datetime): скан
        пагинируется от новых сообщений до события, жёсткого
        лимита в 100 сообщений нет. Ошибки Discord API
        НЕ проглатываются — вызывающий различает «не
        нашли» (None → можно слать) и «не смогли проверить»
        (исключение → публикация откладывается)."""
        marker = _result_marker(event_id)
        bot_id = getattr(getattr(self.bot, "user", None),
                         "id", None)
        async for m in channel.history(limit=None, after=after):
            author = getattr(m, "author", None)
            # Только сообщения ЭТОГО бота: чужой embed с
            # совпадающим футером не должен считаться
            # опубликованным результатом.
            if bot_id is None or \
                    getattr(author, "id", None) != bot_id:
                continue
            found = False
            for e in getattr(m, "embeds", None) or []:
                footer = getattr(e, "footer", None)
                if footer is not None and \
                        getattr(footer, "text", None) == marker:
                    found = True
                    break
            if not found:
                # V2-карточка результата: маркер в TextDisplay
                # ``-# se2res:{eid}`` (embeds у V2-сообщений
                # пусты).
                found = _components_have_marker(
                    getattr(m, "components", None),
                    marker, "se2res:")
            if found:
                return m
        return None

    async def _announce_chat_result(
            self, session: _EventSession,
            outcome: dict[str, Any], grant_status: str,
            rewards: dict[str, Any] | None = None) -> None:
        """Новое публичное сообщение с победителем — только
        чат-ивенты, только после атомарного finish().

        Дедупликация трёхуровневая:
        1. durable claim ``result_claim`` в PG — финализатор и
           свипер не публикуют одновременно;
        2. актуальный ``result_message_id`` перепроверяется
           перед отправкой;
        3. маркер ``se2res:{eid}`` в истории канала — если
           embed уже был отправлен, сохраняем его id вместо
           повторной публикации."""
        if not _is_chat_session(session) or \
                not (outcome.get("winners") or []):
            return
        eid = session.event_id
        # Owner детерминирован: pid уникален среди ЖИВЫХ
        # процессов (мертвый не может publish), TTL lease
        # покрывает переиспользование pid после рестарта.
        owner = f"pid{os.getpid()}:{eid}"
        # Durable claim: один издатель результата на событие.
        try:
            claimed = await event_store.claim_result_post(
                eid, owner, ttl_s=300)
        except Exception:
            logger.exception("result claim failed id=%s", eid)
            return
        if not claimed:
            return
        try:
            # Актуальный id перед отправкой: параллельный
            # финализатор мог уже опубликовать результат.
            # Ошибка чтения PG — НЕ публикуем: без актуального
            # состояния дедупликация не гарантирована.
            row = await event_store.get(eid)
            if row is None:
                return
            mid = row.get("result_message_id")
            if mid is not None:
                return
            channel = await self._resolve_channel(session)
            if channel is None:
                logger.warning("result message: no channel "
                               "id=%s", eid)
                return
            # Send прошёл, а id не сохранился — ищем embed
            # по маркеру вместо повторной отправки. Ошибка
            # сканирования истории пробрасывается наверх:
            # «не нашли» и «не смогли посмотреть» — разные
            # исходы, при ошибке отправлять нельзя.
            after = datetime.fromtimestamp(
                max(0.0, float(session.start_ts) - 300.0),
                timezone.utc)
            found = await self._find_result_message(
                channel, eid, after)
            if found is not None:
                try:
                    await event_store.set_result_message_id(
                        eid, found.id)
                except Exception:
                    pass
                return
            # Claim мог истечь и быть перехвачен другим
            # процессом за время сканирования — перепроверяем
            # владельца и актуальный mid НЕПОСРЕДСТВЕННО
            # перед send.
            row2 = await event_store.get(eid)
            if row2 is None:
                return
            if row2.get("result_message_id") is not None:
                return
            claim = (_json_field(row2, "result") or {}) \
                .get("result_claim") or {}
            try:
                claim_until = float(claim.get("until") or 0)
            except (TypeError, ValueError):
                claim_until = 0.0
            if str(claim.get("owner")) != owner or \
                    claim_until <= time.time():
                logger.info("result claim lost before send "
                            "id=%s", eid)
                return
            winners = [int(w) for w in
                       outcome.get("winners") or []]
            avatar_url = await self._winner_avatar_url(
                session, channel, winners)
            view = self._result_view(session, outcome, grant_status,
                                     rewards, avatar_url=avatar_url)
            if view is None:
                return
            msg = await channel.send(
                view=view,
                allowed_mentions=_winner_mentions(winners))
            try:
                await event_store.set_result_message_id(
                    eid, msg.id)
            except Exception:
                # id не сохранён — свипер найдёт сообщение
                # по маркеру и досохранит id.
                logger.warning("result_message_id save failed "
                               "id=%s", eid)
        except Exception:
            # claim истечёт по TTL — свипер повторит.
            self._result_fails[eid] = \
                self._result_fails.get(eid, 0) + 1
            if self._result_fails[eid] >= 12 and \
                    eid not in self._result_notified:
                self._result_notified.add(eid)
                logger.error(
                    "result message publish failing id=%s "
                    "attempts=%s", eid, self._result_fails[eid])
                await self._notify_admin(
                    f"⚠️ Спонтанное событие `{eid}`: не "
                    f"удаётся опубликовать сообщение с "
                    f"результатом (попыток: "
                    f"{self._result_fails[eid]}).")
            else:
                logger.exception("result message failed id=%s",
                                 eid)
        else:
            self._result_fails.pop(eid, None)

    async def _sync_result_embed(self, session: _EventSession,
                                 outcome: dict[str, Any],
                                 grant_status: str,
                                 rewards: dict[str, Any] | None,
                                 result_message_id
                                 ) -> None:
        """Обновить публичный embed результата после поздней
        выплаты (queued → credited и т.п.)."""
        if result_message_id is None:
            return
        if not _is_chat_session(session) or \
                not (outcome.get("winners") or []):
            return
        channel = await self._resolve_channel(session)
        if channel is None:
            return
        try:
            msg = await channel.fetch_message(result_message_id)
            winners = [int(w) for w in
                       outcome.get("winners") or []]
            avatar_url = await self._winner_avatar_url(
                session, channel, winners)
            view = self._result_view(session, outcome, grant_status,
                                     rewards, avatar_url=avatar_url)
            if view is None:
                return
            # Результат мог быть опубликован классическим
            # embed до перехода на V2 — снимаем прежние поля
            # явно (на V2-сообщении это no-op).
            await msg.edit(
                content=None, embeds=[], attachments=[],
                view=view,
                allowed_mentions=_winner_mentions(winners))
        except Exception:
            logger.warning("result embed sync failed id=%s",
                           session.event_id)

    async def _finish_event(self, session: _EventSession,
                            reason: str, *, locked: bool = False) -> None:
        """Единственный финализатор: outcome → durable grant →
        finish() (атомарно) → edit карточки.

        Идемпотентно: повторный вызов (overdue-sweeper после
        рестарта) видит state != active и завершается; grant_key
        защищает от двойной выплаты.

        locked=True — вызывающий уже держит session.lock
        (asyncio.Lock не реентерабелен).
        """
        if locked:
            await self._finish_event_inner(session, reason)
            return
        async with session.lock:
            await self._finish_event_inner(session, reason)

    async def _finish_event_inner(self, session: _EventSession,
                                  reason: str) -> None:
        if session.finished:
            return
        session.finished = True
        current = asyncio.current_task()
        for t in (session.task, session.refresher):
            # Не отменяем саму себя: _finish_event часто
            # вызывается ИЗ finish-задачи.
            if t is not None and t is not current:
                t.cancel()
        now = time.time()
        outcome = _compute_outcome(
            session.game, session.config, session.actions,
            session.prize, now)
        await self._settle_and_finish(session, outcome, reason)

    async def _settle_and_finish(self, session: _EventSession,
                                 outcome: dict[str, Any],
                                 reason: str, *,
                                 already_settled: bool = False
                                 ) -> None:
        """Финализация active → settling → finished.

        1. ``settle`` атомарно фиксирует outcome (победители,
           выплата) в БД ДО начислений — случайный победитель
           никогда не перевыбирается, даже после рестарта.
        2. Обязательства по всем победителям фиксируются в
           event_rewards / pending-файле. Если ни одно
           обязательство не удалось сохранить надёжно —
           событие НЕ закрывается: остаётся 'settling',
           свипер повторит.
        3. ``finish`` атомарен — карточку редактирует только
           победивший UPDATE процесс.
        """
        eid = session.event_id
        if not already_settled:
            # Outcome вычисляется из АТОМАРНО зафиксированного
            # снимка actions: settle() берёт строку FOR UPDATE,
            # вызывает builder внутри транзакции и только потом
            # переводит в settling — патчи либо попали в снимок,
            # либо отклонены PG-гардом state='active'.
            holder: dict[str, Any] = {}

            def _outcome_builder(row: dict[str, Any]) -> dict[str, Any]:
                computed = _compute_outcome(
                    str(row.get("game_type") or session.game),
                    _json_field(row, "config") or session.config,
                    _json_field(row, "actions")
                    or session.actions or {},
                    _json_field(row, "prize") or session.prize,
                    time.time())
                holder["outcome"] = computed
                return computed

            try:
                settled = await event_store.settle(
                    eid, _outcome_builder)
            except Exception:
                # PG недоступен — остаёмся 'active', свипер
                # просроченных повторит финализацию.
                logger.exception("event settle failed id=%s", eid)
                self._unregister_session(session)
                return
            if settled is not None and holder.get("outcome"):
                # Авторитетный outcome — из снимка БД, а не из
                # possibly-устаревшего session.actions.
                outcome = holder["outcome"]
            if settled is None:
                # Уже settling/finished: если settling — обязаны
                # использовать СОХРАНЁННЫЙ outcome (не наш RNG).
                try:
                    cur = await event_store.get(eid)
                except Exception:
                    cur = None
                if cur is not None and \
                        cur.get("state") == "settling":
                    stored = _json_field(cur, "result") or {}
                    so = stored.get("outcome")
                    if isinstance(so, dict) and so:
                        outcome = so
                else:
                    self._unregister_session(session)
                    return

        # Slowmode чат-ивента восстанавливаем СРАЗУ после
        # settle — игровой этап окончен, и обязательство не
        # должно зависеть от исхода выплаты (obligations_ok)
        # или правки карточки. Идемпотентно: повторные вызовы
        # видят slowmode_done и завершаются мгновенно.
        if _is_chat_session(session):
            try:
                await self._restore_event_slowmode(session)
            except Exception:
                logger.exception("slowmode restore call failed "
                                 "id=%s", session.event_id)

        winners = [int(w) for w in outcome.get("winners") or []]
        grant_status = "none"
        obligations_ok = True
        rewards_info: dict[str, Any] = {}
        if winners:
            # Фиксация обязательства ДО закрытия события:
            # crash между grant и finish → свипер доведёт
            # (grant_key идемпотентен).
            # Extension-игры могут вернуть outcome["payouts"]
            # {uid: amount} — персональные суммы; иначе единый
            # outcome["payout"] для всех победителей.
            payout_map = outcome.get("payouts")
            if not isinstance(payout_map, dict):
                payout_map = {}
            base_payout = outcome.get("payout")
            results = []
            for uid in winners:
                prize = dict(session.prize)
                per = payout_map.get(uid, payout_map.get(str(uid)))
                if per is None:
                    per = base_payout
                if per is not None:
                    prize["amount"] = int(per)
                try:
                    res = await grant_event_reward(
                        self, session.guild_id, uid, prize,
                        f"event:{eid}:{uid}")
                except Exception:
                    logger.exception("event grant raised id=%s", eid)
                    res = "failed"
                results.append(res)
            # Фактический способ исполнения каждой награды
            # (item/owned/comp:N) — для честного текста карточки.
            reward_modes: dict[int, str] = {}
            try:
                for r in await event_reward_store.get_many(
                        [f"event:{eid}:{u}" for u in winners]):
                    uid_r = int(r.get("user_id") or 0)
                    mode_r = r.get("result")
                    if uid_r and mode_r:
                        reward_modes[uid_r] = str(mode_r)
            except Exception:
                pass
            rewards_info = {
                str(u): {"status": res,
                         "mode": reward_modes.get(u)}
                for u, res in zip(winners, results)}
            if any(r in ("failed", "other") for r in results):
                grant_status = "failed"
                obligations_ok = False
            elif all(r == "credited" for r in results):
                grant_status = "credited"
            else:
                grant_status = "queued"

        if not obligations_ok:
            # Нет надёжно сохранённого обязательства — событие
            # остаётся 'settling', finished не ставим, карточку
            # не закрываем. Свипер повторит доведение.
            logger.critical(
                "event %s settling: payout obligation NOT durable "
                "(grant=%s) — stays settling for retry",
                eid, grant_status)
            self._unregister_session(session)
            return

        # Восстановление кулдауна/last_type ДО перехода в
        # finished: если процесс упал между публикацией
        # карточки и mark_started, channel_state мог не
        # записаться — окно считается от started_ts из config,
        # то же, что и при штатном mark_started. Запись до
        # finish гарантирует: либо channel_state durable до
        # finished, либо событие остаётся settling и свипер
        # повторит backfill идемпотентно (guard по
        # last_event_started_at не даст старому событию
        # затереть более новое).
        try:
            cooldown_s = int(session.config.get("cooldown_s")
                             or 15 * 60)
            if cooldown_s > 0:
                await event_store.ensure_channel_state(
                    session.guild_id, session.channel_id,
                    datetime.fromtimestamp(
                        session.start_ts + cooldown_s,
                        timezone.utc),
                    session.game, session.event_id,
                    started_at=datetime.fromtimestamp(
                        session.start_ts, timezone.utc))
        except Exception:
            # Cooldown не зафиксирован durable — finish() НЕ
            # вызываем: событие остаётся 'settling', свипер
            # повторит backfill+finish идемпотентно. Иначе
            # возможен «finished без кулдауна».
            logger.exception(
                "channel state backfill failed id=%s — "
                "stays settling for retry", session.event_id)
            self._unregister_session(session)
            return

        result = {
            "reason": outcome.get("reason"),
            "winners": winners,
            "payout": outcome.get("payout"),
            "detail": outcome.get("detail"),
            "grant": grant_status,
            "outcome": outcome,
            "rewards": rewards_info,
            "finished_ts": time.time(),
        }
        try:
            closed = await event_store.finish(
                eid, "finished", result)
        except Exception:
            logger.exception("event finish DB failed id=%s", eid)
            closed = None
        if closed is None:
            # Другой процесс уже закрыл событие — не дублируем
            # Discord-правки и не объявляем результат повторно.
            self._unregister_session(session)
            return

        # Резервирование записи каталога больше не нужно —
        # событие завершено; запись не переиспользуется в
        # текущем цикле (used), в следующем — может.
        try:
            await self._content_store().release_event(eid)
        except Exception:
            pass
        # Чат-ивенты: публикация embed результата и контроль
        # slowmode — ДО правки карточки: сбой Discord API при
        # edit не должен блокировать результат (свиперы
        # доводят оба независимо). Slowmode здесь — повторная
        # идемпотентная проверка (основное восстановление —
        # сразу после settle).
        if _is_chat_session(session):
            try:
                await self._restore_event_slowmode(session)
            except Exception:
                logger.exception("slowmode restore call failed "
                                 "id=%s", session.event_id)
            try:
                await self._announce_chat_result(
                    session, outcome, grant_status,
                    rewards=rewards_info)
            except Exception:
                logger.exception("result announce failed id=%s",
                                 session.event_id)
        await self._edit_final_card(session, outcome, grant_status,
                                    rewards=rewards_info)
        self._unregister_session(session)
        logger.info("event finished id=%s game=%s reason=%s "
                    "winners=%s grant=%s",
                    eid, session.game,
                    outcome.get("reason"), winners, grant_status)

    async def _resume_settling(self, row: dict[str, Any]) -> None:
        """Довести 'settling'-событие: обязательства уже
        зафиксированы (или фиксируются повторно идемпотентно),
        outcome берётся из сохранённого result — RNG не
        перевыбирается."""
        stored = _json_field(row, "result") or {}
        outcome = stored.get("outcome")
        if not isinstance(outcome, dict) or not outcome:
            # Settling без валидного сохранённого outcome НЕ
            # закрываем: finish() отклонит переход, а
            # синтезированный «no_winner» скрыл бы рассинхрон.
            # Оставляем в settling — критический лог для
            # ручного разбора (не должно возникать: settle()
            # всегда пишет outcome).
            logger.critical(
                "settling event %s has no stored outcome — "
                "manual reconciliation required",
                row.get("event_id"))
            return
        session = _EventSession.from_row(row)
        reason = str(stored.get("reason") or "resume")
        await self._settle_and_finish(session, outcome, reason,
                                      already_settled=True)

    async def _edit_final_card(self, session: _EventSession,
                               outcome: dict[str, Any],
                               grant_status: str,
                               rewards: dict[str, Any] | None = None
                               ) -> None:
        """Сериализовано с refresh через session.card_lock —
        финальный результат не может быть перезаписан
        «живым» снапшотом карточки."""
        async with session.card_lock:
            await self._edit_final_card_inner(
                session, outcome, grant_status, rewards=rewards)

    async def _edit_final_card_inner(self, session: _EventSession,
                                     outcome: dict[str, Any],
                                     grant_status: str,
                                     rewards: dict[str, Any] | None = None
                                     ) -> None:
        """Edit исходной карточки: финальный результат, кнопки
        убраны. Чужие сообщения не трогаем — только message_id
        события. Повторные попытки при сбое Discord; исход
        фиксируется в result.card_edit для свипера."""
        msg = await self._resolve_card_message(session)
        if msg is None:
            logger.warning("event card missing id=%s", session.event_id)
            try:
                await event_store.mark_card_edit(
                    session.event_id, "missing")
            except Exception:
                pass
            return

        # Компактная V2-финалка через event_card_ui.final_view:
        # секреты (ответ/сундук/кубик) раскрываются только здесь,
        # кнопки удаляются (LayoutView без ActionRow).
        view = event_card_ui.final_view(
            session, outcome, grant_status, rewards)
        # Финальный edit с одной повторной попыткой; итог
        # фиксируется в result.card_edit — свипер повторит при
        # 'failed'/'missing'.
        ok = False
        for attempt in range(2):
            try:
                # Как и в _refresh_card_locked: старый
                # embed-формат карточки конвертируем в V2
                # безопасно — прежние content/embeds/attachments
                # снимаем явно (для уже-V2 сообщений это no-op).
                await msg.edit(
                    content=None, embeds=[],
                    attachments=self._edit_attachments(session, msg),
                    view=view,
                    allowed_mentions=discord.AllowedMentions(
                        users=True, roles=False, everyone=False))
                ok = True
                break
            except discord.HTTPException:
                logger.warning("event final edit failed "
                               "id=%s attempt=%d",
                               session.event_id, attempt + 1)
                if attempt == 0:
                    await asyncio.sleep(2.0)
            except Exception:
                logger.exception("event final edit error id=%s",
                                 session.event_id)
                break
        try:
            await event_store.mark_card_edit(
                session.event_id, "ok" if ok else "failed")
        except Exception:
            pass

    # ---------------------------------------------------------- buttons

    async def handle_button(self, interaction: discord.Interaction,
                            action: str) -> None:
        """Обработчик persistent-кнопки ``se2:*``."""
        m = T_SE2.match(str(interaction.data.get("custom_id") or ""))
        if not m:
            return
        event_id = m.group("eid")
        session = self._session_for(event_id)
        if session is None:
            # Возможно, рестарт: восстанавливаем из БД.
            row = await event_store.get(event_id)
            if row is None or row.get("state") != "active":
                await interaction.response.send_message(
                    "Событие уже завершено.", ephemeral=True)
                return
            session = _EventSession.from_row(row)
            self._register_session(session)
            delay = max(0.0, session.end_ts - time.time())
            if delay <= 0:
                asyncio.get_running_loop().create_task(
                    self._finish_event(session, "timeout"))
            else:
                session.task = asyncio.get_running_loop().create_task(
                    self._finish_at(session, delay))
            self._start_refresher(session)

        if interaction.user.bot:
            return
        # Валидация контекста: действие должно относиться к
        # этому событию, каналу и карточке.
        if interaction.guild_id is not None and \
                int(interaction.guild_id) != session.guild_id:
            return
        if getattr(interaction, "channel_id", None) and \
                int(interaction.channel_id) != session.channel_id:
            return
        msg = getattr(interaction, "message", None)
        if session.message_id and msg is not None and \
                getattr(msg, "id", None) != session.message_id:
            await interaction.response.send_message(
                "Это устаревшая карточка события.", ephemeral=True)
            return
        # Чат-ивент: кнопки ответа нет; действие из старой
        # карточки не должно обходить чат-проверку.
        if _is_chat_session(session):
            await interaction.response.send_message(
                "Ответьте сообщением в чат — кнопки нет.",
                ephemeral=True)
            return
        if not _action_allowed(session.game, action):
            await interaction.response.send_message(
                "Неизвестное действие для этого события.",
                ephemeral=True)
            return
        async with session.lock:
            # Дедлайн перепроверяется ПОСЛЕ получения блокировки —
            # действие, ждавшее lock, не должно пройти.
            now = time.time()
            if session.finished or now >= session.end_ts:
                await interaction.response.send_message(
                    "Время события истекло.", ephemeral=True)
                return
            # Действия, открывающие модалку, не defer'ятся.
            if action == "answer":
                if self._modal_game(session.game) is None:
                    await interaction.response.send_message(
                        "Это действие недоступно.", ephemeral=True)
                    return
                await interaction.response.send_modal(
                    EventAnswerModal(self, session.event_id,
                                     session.game))
                return
            await interaction.response.defer(ephemeral=True)
            await self._apply_action(session, interaction, action)

    @staticmethod
    def _modal_game(game: str) -> str | None:
        """Игра принимает ответ модалкой: legacy modal-игры и
        extension input_mode=private_guess (заголовок — из
        spec.ui.modal_title/title)."""
        if game in _MODAL_TITLES:
            return game
        spec = event_types.get_spec(game)
        if spec is not None and spec.input_mode == \
                event_types.InputMode.PRIVATE_GUESS:
            return game
        return None

    # ------------------------------------------- extension games

    async def _extension_dispatch(self, session: _EventSession,
                                  spec, ctx,
                                  *, persist=None,
                                  respond=None) -> None:
        """Общий контур spec.validate_action → persist →
        finish → respond для ВСЕХ extension input_mode.

        ``persist`` — замыкание _apply_action/_handle_modal_answer
        (патчит actions через PG-гард); для chat-пути None —
        patch_actions вызывается напрямую. ``respond`` —
        эфемерный ответ (None для chat: молча)."""
        try:
            verdict = spec.validate_action(ctx)
        except Exception:
            logger.exception(
                "validate_action failed game=%s id=%s",
                spec.game_id, session.event_id)
            if respond is not None:
                await respond(
                    "Временная ошибка — попробуйте ещё раз.")
            return
        if verdict is None:
            return
        if not verdict.ok:
            if verdict.deny and respond is not None:
                await respond(verdict.deny)
            return
        patch = dict(verdict.patch or {})
        if patch:
            if persist is not None:
                ok = await persist(
                    patch, list(verdict.must_absent or ()))
            else:
                try:
                    ok = await event_store.patch_actions(
                        session.event_id, patch,
                        must_absent=list(
                            verdict.must_absent or ()))
                except Exception:
                    logger.warning("patch_actions failed id=%s",
                                   session.event_id)
                    ok = False
                if ok:
                    session.actions.update(patch)
            if not ok:
                if respond is not None:
                    await respond(
                        "Временная ошибка — попробуйте ещё раз.")
                return
        if verdict.finish:
            await self._finish_event(
                session, verdict.finish, locked=True)
        elif verdict.refresh and patch:
            await self._refresh_card(session)
        if verdict.ack and respond is not None:
            await respond(verdict.ack)

    async def _apply_extension_action(
            self, session: _EventSession,
            interaction: discord.Interaction, action: str,
            spec, persist, ack, deny) -> None:
        """Button-действие extension-игры (button_choice,
        timed_phases и др. не-chat режимы)."""
        ctx = event_types.ActionContext(
            game_id=spec.game_id, event_id=session.event_id,
            guild_id=session.guild_id,
            channel_id=session.channel_id,
            user_id=interaction.user.id, kind="button",
            action=action, text=None, now=time.time(),
            config=session.config, actions=session.actions,
            prize=session.prize, rng=self._rng)
        await self._extension_dispatch(
            session, spec, ctx, persist=persist, respond=ack)

    async def _handle_extension_guess(
            self, session: _EventSession,
            interaction: discord.Interaction, text: str,
            spec, persist, deny) -> None:
        """Ответ модалкой extension-игры (input_mode
        private_guess)."""
        ctx = event_types.ActionContext(
            game_id=spec.game_id, event_id=session.event_id,
            guild_id=session.guild_id,
            channel_id=session.channel_id,
            user_id=interaction.user.id, kind="guess",
            action="answer", text=text, now=time.time(),
            config=session.config, actions=session.actions,
            prize=session.prize, rng=self._rng)
        await self._extension_dispatch(
            session, spec, ctx, persist=persist, respond=deny)

    async def _apply_action(self, session: _EventSession,
                            interaction: discord.Interaction,
                            action: str) -> None:
        """Применить действие под session.lock (defer уже сделан)."""
        game = session.game
        uid = interaction.user.id
        now = time.time()
        actions = session.actions
        eid = session.event_id

        async def _persist(patch: dict[str, Any],
                          must_absent: list[str] | None = None
                          ) -> bool:
            """Сохранить действие; False — не сохранено (БД
            отклонила: дедлайн/закрыто/ключ занят) — результат
            ОБЯЗАТЕЛЬНО проверяется."""
            try:
                ok = await event_store.patch_actions(
                    eid, patch, must_absent=must_absent)
            except Exception:
                logger.warning("patch_actions failed id=%s", eid)
                return False
            if not ok:
                logger.info("patch_actions rejected id=%s patch=%s",
                            eid, list(patch))
                return False
            actions.update(patch)
            return True

        async def _ack(text: str) -> None:
            try:
                await interaction.followup.send(text, ephemeral=True)
            except Exception:
                pass

        async def _deny(text: str) -> None:
            await _ack(text)

        # Extension-игра: действие/патч/finish — по контракту
        # spec.validate_action; legacy-ветки ниже её не видят.
        ext_spec = event_types.get_spec(game)
        if ext_spec is not None:
            await self._apply_extension_action(
                session, interaction, action, ext_spec,
                _persist, _ack, _deny)
            return

        if game == "speed" and action == "claim":
            if "winner" in actions:
                await _deny("Кто-то уже успел первым!")
                return
            if not await _persist({"winner": uid},
                                  must_absent=["winner"]):
                await _deny("Временная ошибка — попробуйте ещё раз.")
                return
            await self._finish_event(session, "first_click",
                                     locked=True)
            await _ack("Вы первый! Результат — в карточке события.")
            return

        if game == "raffle" and action == "join":
            key = f"p:{uid}"
            if key in actions:
                await _deny("Вы уже участвуете в розыгрыше!")
                return
            if not await _persist({key: 1}, must_absent=[key]):
                await _deny("Временная ошибка — попробуйте ещё раз.")
                return
            await _ack("Вы в игре! Победителя выберут случайно.")
            await self._refresh_card(session)
            return

        if game == "chests" and action.startswith("chest:"):
            try:
                idx = int(action.split(":", 1)[1])
            except (ValueError, IndexError):
                await _deny("Некорректный сундук.")
                return
            n = int(event_games.GAME_DEFS[game].get("chests", 5))
            if not (0 <= idx < n):
                await _deny("Некорректный сундук.")
                return
            ckey = f"choice:{uid}"
            if ckey in actions:
                await _deny("Вы уже сделали выбор — он не меняется.")
                return
            # Первый выбор фиксируется на уровне PG (must_absent) —
            # гонка двух сундуков одного игрока не перезапишет.
            if not await _persist({ckey: idx}, must_absent=[ckey]):
                await _deny("Временная ошибка — попробуйте ещё раз.")
                return
            await _ack(f"Вы выбрали сундук **{idx + 1}**. "
                       "Удачи!")
            await self._refresh_card(session)
            return

        if game == "minority" and action in ("red", "blue"):
            # Перевыбор разрешён до дедлайна (последний выбор важен),
            # но результат _persist() проверяется — выбор
            # подтверждается только после записи в PG.
            if not await _persist({f"choice:{uid}": action}):
                await _deny("Временная ошибка — попробуйте ещё раз.")
                return
            side = "красных" if action == "red" else "синих"
            await _ack(f"Вы за {side}. Выбор можно изменить до конца.")
            await self._refresh_card(session)
            return

        if game == "dice" and action == "roll":
            rkey = f"roll:{uid}"
            if rkey in actions:
                await _deny(f"Ваш бросок уже сделан: "
                            f"**{int(actions[rkey])}**")
                return
            value = self._rng.randint(1, 100)
            if not await _persist({rkey: value}, must_absent=[rkey]):
                await _deny("Временная ошибка — попробуйте ещё раз.")
                return
            await _ack(f"Ваш бросок: **{value}**. Один бросок на игрока.")
            await self._refresh_card(session)
            return

        if game == "growing" and action == "claim":
            # Скрытый burn-дедлайн: клейм валиден только до него.
            burn_ts = session.start_ts + float(
                session.config.get("burn_after", 0.0))
            if now >= burn_ts:
                await _deny("Куш уже сгорел — поздно.")
                return
            # Глобальный атомарный ключ: первый клейм фиксируется
            # must_absent-гардом на уровне PG — два simultaneous
            # клейма разных игроков не могут оба сохраниться
            # (в отличие от per-user ключей claim:<uid>).
            if "gclaim" in actions or any(
                    k.startswith("claim:") for k in actions):
                await _deny("Куш уже забран другим игроком!")
                return
            elapsed = max(0.0, now - session.start_ts)
            if not await _persist(
                    {"gclaim": {"uid": uid, "elapsed": elapsed}},
                    must_absent=["gclaim"]):
                await _deny("Временная ошибка — попробуйте ещё раз.")
                return
            await self._finish_event(session, "claimed",
                                     locked=True)
            await _ack("Вы успели забрать куш!")
            return

        if game == "last_click" and action == "click":
            ckey = f"click:{uid}"
            if ckey in actions:
                await _deny("Вы уже кликали — один клик на игрока.")
                return
            if not await _persist({ckey: now}, must_absent=[ckey]):
                await _deny("Временная ошибка — попробуйте ещё раз.")
                return
            await _ack("Клик засчитан! Победит последний кликнувший.")
            await self._refresh_card(session)
            return

        await _deny("Неизвестное действие.")

    async def handle_modal_answer(self, interaction: discord.Interaction,
                                  event_id: str, game: str,
                                  text: str) -> None:
        """Ответ модалки: defer ephemeral → проверка → итог."""
        session = self._session_for(event_id)
        if session is None:
            row = await event_store.get(event_id)
            if row is None or row.get("state") != "active":
                await interaction.response.send_message(
                    "Событие уже завершено.", ephemeral=True)
                return
            session = _EventSession.from_row(row)
            self._register_session(session)
        # Валидация: модалка должна соответствовать событию,
        # его каналу и типу игры. _modal_game покрывает и
        # extension input_mode=private_guess.
        if session.game != game or self._modal_game(game) is None:
            await interaction.response.send_message(
                "Модалка не относится к этому событию.",
                ephemeral=True)
            return
        # Чат-ивент: ответы принимаются только сообщениями
        # в канал — модалка (напр. от устаревшей кнопки)
        # не должна обходить чат-проверку.
        if _is_chat_session(session):
            await interaction.response.send_message(
                "Это событие принимает ответы сообщениями "
                "в чат.", ephemeral=True)
            return
        if interaction.guild_id is not None and \
                int(interaction.guild_id) != session.guild_id:
            return
        if getattr(interaction, "channel_id", None) and \
                int(interaction.channel_id) != session.channel_id:
            return
        try:
            await interaction.response.defer(ephemeral=True)
        except Exception:
            return
        uid = interaction.user.id
        async with session.lock:
            # Дедлайн перепроверяется ПОСЛЕ получения блокировки.
            now = time.time()
            if session.finished or now >= session.end_ts:
                await interaction.followup.send(
                    "Время события истекло.", ephemeral=True)
                return
            actions = session.actions
            cfg = session.config

            async def _persist(patch, must_absent=None):
                try:
                    ok = await event_store.patch_actions(
                        session.event_id, patch,
                        must_absent=must_absent)
                except Exception:
                    return False
                if not ok:
                    return False
                actions.update(patch)
                return True

            async def _deny(msg):
                try:
                    await interaction.followup.send(msg, ephemeral=True)
                except Exception:
                    pass

            # Extension input_mode=private_guess: вердикт и
            # winner/patch — целиком контракт spec
            # (validate_action), legacy-логика ниже не видит.
            ext_spec = event_types.get_spec(session.game)
            if ext_spec is not None:
                await self._handle_extension_guess(
                    session, interaction, text, ext_spec,
                    _persist, _deny)
                return

            if "winner" in actions:
                await _deny("Победитель уже найден — событие завершено.")
                return

            correct = False
            if game == "quick_math":
                accepted = cfg.get("accepted") or []
                correct = event_games.answer_matches(text, accepted)
            elif game == "guess_number":
                gkey = f"guess:{uid}"
                if gkey in actions:
                    await _deny("Попытка уже использована — "
                                "одна попытка на игрока.")
                    return
                accepted = cfg.get("accepted") or []
                correct = event_games.answer_matches(text, accepted)
                if correct:
                    # Атомарно ОДНИМ патчем: потребление попытки +
                    # победитель. must_absent по обоим ключам —
                    # либо всё фиксируется, либо ничего (нет
                    # состояния «попытка сожжена, победитель
                    # потерян» и наоборот).
                    if not await _persist(
                            {gkey: 1, "winner": uid},
                            must_absent=[gkey, "winner"]):
                        await _deny("Победитель уже найден — "
                                    "событие завершено.")
                        return
                    await self._finish_event(session, "correct_answer",
                                             locked=True)
                    await _deny("Верно! Вы победили — "
                                "смотрите карточку.")
                    return
                # Неверно — фиксируем попытку (must_absent —
                # попытка не перезаписывается в PG).
                if not await _persist({gkey: 1},
                                      must_absent=[gkey]):
                    await _deny("Временная ошибка — попробуйте ещё раз.")
                    return
                await _deny("Неверно — попытка использована.")
                return
            elif game == "word":
                # Строгая проверка: только исходное слово,
                # без алиасов и удаления вставленных символов.
                # Fallback на accepted — для legacy-сессий без
                # cfg["word"] (старые снапшоты до каталога).
                w = str(cfg.get("word") or "")
                if w:
                    correct = event_games.word_answer_matches(
                        text, w)
                else:
                    correct = event_games.answer_matches(
                        text, cfg.get("accepted") or [])
            elif game == "krokodil":
                accepted = cfg.get("accepted") or []
                correct = event_games.answer_matches(text, accepted)
            else:
                await _deny("Это действие недоступно.")
                return

            if not correct:
                await _deny("Неверно — попробуйте ещё раз.")
                return
            # Победитель фиксируется атомарно в PG: при гонке
            # двух верных ответов должен победить только один.
            if not await _persist({"winner": uid},
                                  must_absent=["winner"]):
                await _deny("Победитель уже найден — событие завершено.")
                return
            await self._finish_event(session, "correct_answer",
                                     locked=True)
            await _deny("Верно! Вы победили — смотрите карточку.")

    # ---------------------------------------------------------- recovery

    async def _restore_sessions(self) -> None:
        """Восстановление активных событий после рестарта:
        сессии из БД, финиш-задачи по оставшемуся времени,
        просроченные — финализируются сразу (без двойных выплат
        благодаря grant_key и атомарному finish())."""
        try:
            rows = await event_store.list_active()
        except Exception:
            logger.exception("event restore: list_active failed")
            return
        now = time.time()
        for row in rows:
            try:
                state = str(row.get("state") or "")
                if state == "settling":
                    # Обязательства/выплаты доводятся из
                    # сохранённого outcome — без перевыбора RNG.
                    await self._resume_settling(row)
                    continue
                session = _EventSession.from_row(row)
                self._register_session(session)
                delay = session.end_ts - now
                if delay <= 0:
                    asyncio.get_running_loop().create_task(
                        self._finish_event(session, "timeout"))
                else:
                    session.task = \
                        asyncio.get_running_loop().create_task(
                            self._finish_at(session, delay))
                    self._start_refresher(session)
                logger.info("event restored id=%s game=%s "
                            "ends_in=%.0fs", session.event_id,
                            session.game, max(0.0, delay))
            except Exception:
                logger.exception("event restore failed row=%s",
                                 (row or {}).get("event_id"))

    # ---------------------------------------------------------- worker

    async def _process_event_reward(self, row: dict) -> bool:
        """Одна попытка начисления event-награды (все 4 типа).
        Идемпотентно на уровне целевого хранилища."""
        key = row["grant_key"]
        attempts = int(row.get("attempts") or 0)
        user_name = ""
        try:
            gid = int(row["guild_id"])
            uid = int(row["user_id"])
            guild = self.bot.get_guild(gid)
            member = guild.get_member(uid) if guild else None
            if member is not None:
                user_name = member.display_name
        except Exception:
            pass
        reward_result = ""
        try:
            reward_result = await event_rewards.apply_reward(
                row, user_name=user_name) or ""
        except Exception as exc:
            delay = _drop_backoff(attempts or 1)
            try:
                ok = await event_reward_store.retry(
                    key, attempts, f"{type(exc).__name__}: {exc}",
                    delay)
                if not ok:
                    logger.info(
                        "event reward retry skipped — lease lost "
                        "key=%s", key)
            except Exception:
                logger.critical(
                    "event reward retry-mark failed key=%s — row "
                    "stays processing until lease expiry", key)
            logger.warning(
                "event reward deferred key=%s attempts=%s next_in=%.0fs",
                key, attempts, delay)
            return False
        try:
            ok = await event_reward_store.complete(
                key, attempts, result=reward_result or None)
            if not ok:
                logger.info(
                    "event reward complete skipped — lease lost "
                    "key=%s", key)
            else:
                # Карточка события могла ещё показывать
                # «подтверждается» — после успешного (в т.ч.
                # позднего retry) синхронизируем фактический
                # итог.
                asyncio.get_running_loop().create_task(
                    self._sync_reward_card(key))
        except Exception:
            logger.exception(
                "event reward complete failed key=%s", key)
        logger.info("event reward credited key=%s user=%s kind=%s",
                    key, row.get("user_id"), row.get("kind"))
        return True

    async def _event_reward_status(
            self, eid: str, outcome: dict[str, Any],
            stored: dict[str, Any]
            ) -> tuple[str, dict[str, Any]]:
        """Актуальные статусы/режимы наград всех победителей —
        grant_status ПЕРЕСЧИТЫВАЕТСЯ по живому состоянию
        event_rewards, а не берётся из устаревшего result.
        Возвращает (grant_status, rewards)."""
        winners = [int(w) for w in outcome.get("winners") or []]
        rewards: dict[str, Any] = {}
        statuses: list[str] = []
        try:
            rows = await event_reward_store.get_many(
                [f"event:{eid}:{u}" for u in winners])
            by_uid = {int(r.get("user_id") or 0): r
                      for r in rows}
            for u in winners:
                r = by_uid.get(u)
                if r is None:
                    # Строки нет — обязательство не зафиксировано.
                    rewards[str(u)] = {"status": "missing",
                                       "mode": None}
                    statuses.append("missing")
                    continue
                st = ("credited" if r.get("status") == "completed"
                      else str(r.get("status") or "pending"))
                statuses.append(st)
                rewards[str(u)] = {
                    "status": st, "mode": r.get("result")}
        except Exception:
            rewards = stored.get("rewards") or {}
            statuses = []
        if statuses:
            if all(s == "credited" for s in statuses):
                grant_status = "credited"
            elif any(s == "missing" for s in statuses):
                grant_status = "failed"
            else:
                grant_status = "queued"
        else:
            grant_status = str(stored.get("grant") or "none")
        return grant_status, rewards

    async def _sync_reward_card(self, grant_key: str) -> None:
        """После успешного (в т.ч. позднего retry) завершения
        event-награды обновить финальную карточку события —
        она могла показывать «зачисление подтверждается»."""
        try:
            # grant_key = event:{event_id}:{user_id}
            parts = str(grant_key).split(":")
            if len(parts) != 3 or parts[0] != "event":
                return
            eid = parts[1]
            row = await event_store.get(eid)
            if row is None or row.get("state") != "finished":
                return
            stored = _json_field(row, "result") or {}
            outcome = stored.get("outcome")
            if not isinstance(outcome, dict) or not outcome:
                return
            session = _EventSession.from_row(row)
            grant_status, rewards = await self._event_reward_status(
                eid, outcome, stored)
            # Актуальный grant/rewards — в spontaneous_events.
            # result (jsonb ||), чтобы последующие retry карточки
            # и свипер видели свежий итог, а не снимок на момент
            # finish. patch_result мёржит только finished-строки.
            try:
                await event_store.patch_result(eid, {
                    "grant": grant_status, "rewards": rewards})
            except Exception:
                logger.warning("reward result persist failed "
                               "id=%s", eid)
            await self._edit_final_card(
                session, outcome, grant_status,
                rewards=rewards or None)
            # Публичный embed результата чат-ивента — тоже
            # актуализируем фактическим статусом выплаты.
            try:
                await self._sync_result_embed(
                    session, outcome, grant_status,
                    rewards or None,
                    row.get("result_message_id"))
            except Exception:
                logger.exception("result embed sync error "
                                 "id=%s", eid)
        except Exception:
            logger.exception("reward card sync failed key=%s",
                             grant_key)

    async def _settle_event_pending(self, item: dict) -> str:
        """event pending-файл → PG record → claim → process."""
        key = item["grant_key"]
        prize = {"type": item.get("kind"),
                 "amount": int(item.get("amount") or 0),
                 "item_id": item.get("item_id")}
        try:
            row = await event_reward_store.record(
                key, prize["type"], int(item["guild_id"]),
                int(item["user_id"]), amount=prize["amount"],
                item_id=prize["item_id"])
        except Exception:
            logger.warning("event reward still unpersisted key=%s",
                           key)
            return "queued"
        event_pending_store.remove(key)
        logger.info("event reward persisted from pending file key=%s",
                    key)
        owner = int((row or {}).get("user_id") or -1)
        if owner != int(item["user_id"]):
            return "other"
        if (row or {}).get("status") == "completed":
            return "credited"
        claimed = await event_reward_store.claim_key(key)
        if claimed is None:
            return "queued"
        return ("credited" if await self._process_event_reward(claimed)
                else "queued")

    async def _drain_event_pending(self) -> None:
        for item in event_pending_store.all():
            try:
                async with self._grant_lock:
                    await self._settle_event_pending(item)
            except Exception:
                logger.exception(
                    "event pending drain failed key=%s",
                    item.get("grant_key"))
                return

    async def _sweep_overdue(self) -> None:
        """Закрыть активные события с истёкшим эффективным
        дедлайном (страховка на случай потерянной finish-задачи)."""
        try:
            rows = await event_store.overdue()
        except Exception:
            logger.exception("event overdue sweep failed")
            return
        for row in rows:
            try:
                session = self._session_for(str(row["event_id"]))
                if session is not None and session.finished:
                    # Прошлая попытка финализации упала (напр. PG
                    # был недоступен) — пересоздаём из строки БД.
                    self._unregister_session(session)
                    session = None
                if session is None:
                    session = _EventSession.from_row(row)
                    self._register_session(session)
                await self._finish_event(session, "timeout")
            except Exception:
                logger.exception("overdue finalize failed id=%s",
                                 (row or {}).get("event_id"))

    async def _sweep_settling(self) -> None:
        """Довести settling-события: фиксация обязательств могла
        не пройти (PG/файл недоступны) — событие НЕ закрыто,
        повторяем идемпотентно."""
        try:
            rows = await event_store.list_settling()
        except Exception:
            logger.exception("event settling sweep failed")
            return
        for row in rows:
            try:
                await self._resume_settling(row)
            except Exception:
                logger.exception("settling resume failed id=%s",
                                 (row or {}).get("event_id"))

    async def _sweep_failed_cards(self) -> None:
        """Повторить финальную правку карточек, у которых edit
        не подтверждён (result.card_edit != 'ok')."""
        try:
            rows = await event_store.list_failed_cards()
        except Exception:
            logger.exception("failed-cards sweep failed")
            return
        for row in rows:
            try:
                stored = _json_field(row, "result") or {}
                outcome = stored.get("outcome")
                if not isinstance(outcome, dict) or not outcome:
                    continue
                session = _EventSession.from_row(row)
                await self._edit_final_card(
                    session, outcome,
                    str(stored.get("grant") or "none"),
                    rewards=stored.get("rewards")
                    if isinstance(stored.get("rewards"), dict)
                    else None)
            except Exception:
                logger.exception("card retry failed id=%s",
                                 (row or {}).get("event_id"))

    async def _sweep_slowmode(self) -> None:
        """Довести восстановление slowmode завершённых
        чат-ивентов (сбой Discord API / рестарт между
        finish и restore)."""
        try:
            rows = await event_store.list_slowmode_pending()
        except Exception:
            logger.exception("slowmode sweep failed")
            return
        for row in rows:
            try:
                await self._restore_slowmode_row(row)
            except Exception:
                logger.exception("slowmode sweep row failed id=%s",
                                 (row or {}).get("event_id"))

    async def _sweep_result_messages(self) -> None:
        """Довести публичные embed'ы результатов чат-ивентов:
        1) опубликовать недостающие (сбой send / рестарт /
           потерянный result_message_id — durable claim +
           поиск по маркеру внутри _announce_chat_result);
        2) ресинхронизировать статус награды в уже
           опубликованных embed'ах (поздние retry после
           рестарта/сбоев API)."""
        try:
            rows = await event_store.list_missing_result_messages()
        except Exception:
            logger.exception("result-message sweep failed")
            rows = []
        for row in rows:
            try:
                stored = _json_field(row, "result") or {}
                outcome = stored.get("outcome")
                if not isinstance(outcome, dict) or not outcome:
                    continue
                session = _EventSession.from_row(row)
                await self._announce_chat_result(
                    session, outcome,
                    str(stored.get("grant") or "none"),
                    rewards=stored.get("rewards")
                    if isinstance(stored.get("rewards"), dict)
                    else None)
            except Exception:
                logger.exception("result publish retry failed "
                                 "id=%s", (row or {}).get("event_id"))
        # Ресинхронизация статуса награды в опубликованных
        # embed'ах: edit только при реальном изменении,
        # чтобы не дёргать Discord API каждый тик.
        try:
            sync_rows = await event_store \
                .list_result_sync_pending()
        except Exception:
            logger.exception("result-sync sweep failed")
            sync_rows = []
        for row in sync_rows:
            try:
                eid = str(row.get("event_id") or "")
                stored = _json_field(row, "result") or {}
                outcome = stored.get("outcome")
                if not isinstance(outcome, dict) or not outcome:
                    continue
                grant_status, rewards = \
                    await self._event_reward_status(
                        eid, outcome, stored)
                if grant_status == stored.get("grant") and \
                        rewards == (stored.get("rewards") or {}):
                    continue
                try:
                    await event_store.patch_result(eid, {
                        "grant": grant_status,
                        "rewards": rewards})
                except Exception:
                    pass
                session = _EventSession.from_row(row)
                await self._sync_result_embed(
                    session, outcome, grant_status,
                    rewards or None,
                    row.get("result_message_id"))
            except Exception:
                logger.exception("result sync retry failed "
                                 "id=%s", (row or {}).get("event_id"))

    # ---------------------------------------------------------- legacy

    async def _process_drop_reward(self, row: dict) -> bool:
        """Legacy: начисление монет drop_coin_rewards."""
        key = row["grant_key"]
        attempts = int(row.get("attempts") or 0)
        try:
            if not user_balance_store._use_db:
                raise RuntimeError(
                    "drop rewards require PostgreSQL idempotency")
            await user_balance_store.add_balance_once(
                int(row["guild_id"]), int(row["user_id"]),
                int(row["amount"]), key)
        except Exception as exc:
            delay = _drop_backoff(attempts or 1)
            try:
                ok = await drop_reward_store.retry(
                    key, attempts, f"{type(exc).__name__}: {exc}", delay)
                if not ok:
                    logger.info(
                        "drop reward retry skipped — lease lost key=%s",
                        key)
            except Exception:
                logger.critical(
                    "drop reward retry-mark failed key=%s — "
                    "row stays processing until lease expiry", key)
            logger.warning(
                "drop reward deferred key=%s attempts=%s next_in=%.0fs",
                key, attempts, delay)
            return False
        try:
            ok = await drop_reward_store.complete(key, attempts)
            if not ok:
                logger.info(
                    "drop reward complete skipped — lease lost key=%s",
                    key)
        except Exception:
            logger.exception(
                "drop reward complete failed key=%s", key)
        logger.info("drop reward credited key=%s user=%s amount=%s",
                    key, row.get("user_id"), row.get("amount"))
        return True

    async def _settle_pending_item(self, item: dict) -> str:
        key = item["grant_key"]
        try:
            row = await drop_reward_store.record(
                key, item["kind"], int(item["guild_id"]),
                int(item["user_id"]), int(item["amount"]))
        except Exception:
            logger.warning("drop reward still unpersisted key=%s", key)
            return "queued"
        drop_pending_store.remove(key)
        logger.info("drop reward persisted from pending file key=%s",
                    key)
        owner = int((row or {}).get("user_id") or -1)
        if owner != int(item["user_id"]):
            return "other"
        if (row or {}).get("status") == "completed":
            return "credited"
        claimed = await drop_reward_store.claim_key(key)
        if claimed is None:
            return "queued"
        return ("credited" if await self._process_drop_reward(claimed)
                else "queued")

    async def _drain_pending_file(self) -> None:
        for item in drop_pending_store.all():
            try:
                async with self._grant_lock:
                    await self._settle_pending_item(item)
            except Exception:
                logger.exception(
                    "drop pending drain failed key=%s",
                    item.get("grant_key"))
                return

    async def _reward_worker(self) -> None:
        """Единый цикл: legacy drop-награды + event-награды +
        закрытие просроченных событий. Тикает каждые
        _DROP_WORKER_INTERVAL секунд; ошибки PG не роняют цикл."""
        while True:
            try:
                await self._drain_pending_file()
                for row in await drop_reward_store.claim_due(limit=10):
                    await self._process_drop_reward(row)
                await self._drain_event_pending()
                for row in await event_reward_store.claim_due(limit=10):
                    await self._process_event_reward(row)
                await self._sweep_overdue()
                await self._sweep_settling()
                await self._sweep_failed_cards()
                await self._sweep_slowmode()
                await self._sweep_result_messages()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("reward worker tick failed")
            await asyncio.sleep(_DROP_WORKER_INTERVAL)

    # ---------------------------------------------------------- commands

    async def cog_load(self) -> None:
        bind_commands(admin_group, self, ["forcedrop"])
        # Persistent DynamicItem-диспетчер кнопок se2:*.
        try:
            self.bot.add_view(EventCardTemplateView())
        except Exception as exc:
            logger.warning("event view registration failed: %s", exc)
        self._reward_task = asyncio.get_running_loop().create_task(
            self._reward_worker())
        asyncio.get_running_loop().create_task(
            self._restore_sessions())
        asyncio.get_running_loop().create_task(
            self._ensure_content_ready())

    async def cog_unload(self) -> None:
        task = self._reward_task
        self._reward_task = None
        if task:
            task.cancel()
        for s in list(self._sessions.values()):
            for t in (s.task, s.refresher):
                if t is not None:
                    t.cancel()
        self._sessions.clear()
        self._by_channel.clear()

    async def trigger_drop(self, channel: discord.TextChannel,
                           force_type: str | None = None) -> str:
        """Ручной запуск (/forcedrop): обходит активити-гейт и
        кулдаун, НО не обходит guard активного события и feature-
        flag. Только для владельца — тестовый контроль."""
        gid = channel.guild.id if channel.guild else None
        if not event_config.feature_enabled(gid):
            return "disabled"
        settings = event_config.event_settings(gid)
        return await self._try_start(channel, channel.guild, settings,
                                     natural=False,
                                     force_type=force_type)

    @admin_group.command(
        name="forcedrop",
        description="Принудительно запустить спонтанное событие "
                    "(только владелец бота; активное событие не "
                    "обходит)")
    @app_commands.describe(game_type="Тип события (пусто — случайный)")
    @app_commands.autocomplete(
        game_type=_event_game_type_autocomplete)
    @is_bot_owner()
    async def force_drop(self, interaction: discord.Interaction,
                         game_type: str | None = None):
        await interaction.response.defer(ephemeral=True)
        status = await self.trigger_drop(interaction.channel,
                                         force_type=game_type)
        msgs = {
            "started": "✅ Событие запущено!",
            "active": "⛔ На канале уже идёт событие — дубликат "
                      "не создан.",
            "cooldown": "⏳ Кулдаун ещё активен.",
            "disabled": "⛔ Спонтанные события выключены "
                        "(feature.coin_drop_enabled).",
            "disabled_type": "⛔ Указанный тип события отключён.",
            "no_games": "⛔ Нет доступных типов событий.",
            "no_prize": "⛔ Не удалось выбрать приз.",
            "db_error": "⛔ Ошибка базы данных.",
            "send_failed": "⛔ Не удалось отправить карточку.",
            "finished": "✅ Событие уже завершилось.",
        }
        await interaction.followup.send(
            msgs.get(status, f"Статус: {status}"), ephemeral=True)


async def setup(bot: "TournamentBot"):
    await bot.add_cog(CoinDropCog(bot))
