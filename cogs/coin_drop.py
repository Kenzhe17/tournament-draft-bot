"""Спонтанные события 2.0 — Coin Drop cog.

Двенадцать... ровно 11 игровых типов (services/event_games.py):
speed, raffle, chests, quick_math, minority, dice, growing,
word, last_click, guess_number, krokodil.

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
from utils.design import compose, smart_view

from discord import app_commands
from discord.ext import commands

from config import get_emoji, BOT_OWNER_ID, NOTIFICATION_CHANNEL_ID, DATA_DIR
from services import event_config, event_games, event_rewards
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
        self.lock = asyncio.Lock()
        # Сериализует refresh и final edit карточки — иначе
        # «живой» снапшот мог перезаписать финальный результат.
        self.card_lock = asyncio.Lock()
        self.finished = False
        self.message: discord.Message | None = None
        self.task: asyncio.Task | None = None
        self.refresher: asyncio.Task | None = None
        self.last_card_edit = 0.0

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
    {"quick_math", "word", "guess_number", "krokodil"})
_EVENT_SLOWMODE_SECONDS = 5
_INT_RE = re.compile(r"^[+-]?\d+$")


def _chat_mode(config: dict[str, Any] | None) -> bool:
    """Событие создано в чат-режиме (ответы в канал + slowmode)."""
    return bool((config or {}).get("answer_mode") == "chat")


def _is_chat_session(session: "_EventSession") -> bool:
    return (session.game in _CHAT_ANSWER_GAMES
            and _chat_mode(session.config))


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
#   с цифрами/пунктуацией/эмодзи остаются обычным чатом).
_WORD_ATTEMPT_RE = re.compile(r"^[A-Za-zА-Яа-яЁё]+$")
_KROK_ATTEMPT_RE = re.compile(
    r"^[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё \-]*$")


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
    return False


def _prize_line(prize: dict[str, Any], game: str = "") -> str:
    rtype = prize.get("type")
    if game == "growing":
        return (f"**{event_rewards.prize_public_label(prize)}** "
                f"{_PUBLIC_TYPE_LABEL.get(rtype, '')}".strip())
    label = event_rewards.prize_public_label(prize)
    suffix = _PUBLIC_TYPE_LABEL.get(rtype, "")
    if rtype == "item":
        return f"**{label}**"
    return f"**{label}** {suffix}".strip()


_PUBLIC_TYPE_LABEL = {
    "coins": get_emoji("money"),
    "xp": "✨ XP",
    "rep": "🏆 REP",
    "item": "",
}


def _reveal_answer(session: "_EventSession") -> str | None:
    """Ответ для финальной карточки — показывается ТОЛЬКО после
    завершения события (в публичной карточке до финиша его нет)."""
    if session.game not in ("word", "krokodil", "guess_number",
                            "quick_math"):
        return None
    cfg = session.config or {}
    ans = cfg.get("word") or cfg.get("number") \
        or cfg.get("answer")
    return str(ans) if ans is not None else None


_CHAT_INSTRUCTIONS = {
    "quick_math": "Решите пример — напишите ответ прямо в чат.",
    "word": "Угадайте слово по перемешанным буквам — "
            "напишите ответ прямо в чат.",
    "guess_number": "Угадайте число от 1 до 20 — напишите "
                    "ответ прямо в чат.",
    "krokodil": "Угадайте слово по подсказке — напишите "
                "ответ прямо в чат.",
}


def _game_instructions(game: str, chat: bool = False) -> str:
    if chat and game in _CHAT_INSTRUCTIONS:
        return _CHAT_INSTRUCTIONS[game]
    return {
        "speed": "Нажмите кнопку как можно быстрее — кто первый, тот забрал приз.",
        "raffle": "Нажмите «Участвовать» — победитель будет выбран случайно.",
        "chests": "Выберите один из 5 сундуков. Победит случайный "
                  "игрок, выбравший правильный.",
        "quick_math": "Решите пример — ответьте через кнопку и модальное окно.",
        "minority": "Тайно выберите красных или синих. Победит меньшая "
                    "сторона (при равенстве — никто).",
        "dice": "Бросьте кубик (1–100) — один бросок на игрока, "
                "побеждает максимум.",
        "growing": "Нажмите «Забрать куш» — сумма растёт, но куш может "
                   "сгореть в любой момент.",
        "word": "Угадайте слово по перемешанным буквам.",
        "last_click": "Кликните кнопку — победит последний кликнувший "
                      "перед скрытым дедлайном.",
        "guess_number": "Угадайте число от 1 до 20 (одна попытка).",
        "krokodil": "Угадайте слово по подсказке.",
    }.get(game, "")


def _chat_attempts_line(game: str, chat: bool) -> str:
    """Строка карточки чат-ивента: неограниченные попытки."""
    if chat and game in _CHAT_ANSWER_GAMES:
        return " Попыток: **неограниченно**\n"
    return ""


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


def _actions_summary(game: str, actions: dict[str, Any]) -> dict[str, int]:
    """Счётчики для публичной карточки (без раскрытия секретов)."""
    out: dict[str, int] = {}
    if game == "raffle":
        out["participants"] = sum(
            1 for k in actions if k.startswith("p:"))
    elif game == "chests":
        out["choices"] = sum(
            1 for k in actions if k.startswith("choice:"))
    elif game == "minority":
        # Распределение голосов СКРЫТО до завершения — публично
        # только суммарное число участников.
        out["participants"] = sum(
            1 for k in actions if k.startswith("choice:"))
    elif game == "dice":
        out["rolls"] = sum(1 for k in actions if k.startswith("roll:"))
    elif game == "last_click":
        out["clicks"] = sum(1 for k in actions if k.startswith("click:"))
    elif game == "growing":
        out["claims"] = (1 if "gclaim" in actions else
                         sum(1 for k in actions
                             if k.startswith("claim:")))
    return out


def _build_card(session: _EventSession,
                now: float | None = None) -> discord.Embed:
    """Публичная карточка активного события. Секреты не раскрываются."""
    game = session.game
    cfg = session.config
    prize = session.prize
    title = f"**СПОНТАННЫЙ ИВЕНТ | {event_games.GAME_DEFS[game]['title'].upper()}**"
    now = time.time() if now is None else now

    if game == "growing":
        dur = float(event_games.GAME_DEFS[game]["duration"])
        elapsed = max(0.0, now - session.start_ts)
        value = event_games.growing_value(prize, elapsed, dur)
        prize_part = (f"**{value:,} → {int(prize.get('amount') or 0):,}** "
                      f"{_PUBLIC_TYPE_LABEL.get(prize.get('type'), '')}")
        desc = (
            " В чате растёт куш! Сумма увеличивается с каждой секундой,\n"
            " но в любой момент может **сгореть** — кто успеет нажать\n"
            " «Забрать куш» первым, тот и забирает текущую сумму.\n\n"
            f" Текущий куш: {prize_part}\n"
        )
    else:
        chat = _chat_mode(cfg)
        desc = (
            f" {event_games.GAME_DEFS[game]['title']}!\n\n"
            f" {_game_instructions(game, chat=chat)}\n\n"
            f" {_chat_attempts_line(game, chat)}"
            f" Приз: {_prize_line(prize, game)}\n"
        )
        riddle = event_games.scramble_display(game, cfg)
        if riddle:
            desc += f"\n {riddle}\n"
        if game == "chests":
            desc += "\n Выберите один из пяти сундуков ниже.\n"
        if game != "last_click":
            ts = int(session.deadline_ts)
            desc += f"\n ⏱ Завершение <t:{ts}:R>"

    summ = _actions_summary(game, session.actions)
    if summ:
        if game == "raffle":
            desc += f"\n\n Участников: **{summ['participants']}**"
        elif game == "chests":
            desc += f"\n\n Выбрали сундук: **{summ['choices']}**"
        elif game == "minority":
            desc += f"\n\n Участников: **{summ['participants']}**"
        elif game == "dice":
            desc += f"\n\n Бросков: **{summ['rolls']}**"
        elif game == "last_click":
            desc += f"\n\n Кликов: **{summ['clicks']}**"
        elif game == "growing":
            desc += f"\n\n Клеймов: **{summ['claims']}**"

    color = 0xF1C40F
    if game == "growing":
        color = 0xE67E22
    embed = discord.Embed(title=title, description=desc, color=color)
    # Невидимый маркер для восстановления карточки, если
    # message_id не сохранился (крах между send и записью).
    embed.set_footer(text=f"se2:{session.event_id}")
    return embed


def _build_view(session: _EventSession) -> discord.ui.View:
    """Кнопки карточки. custom_id ``se2:{eid}:{action}`` —
    persistent dispatch через DynamicItem после рестарта."""
    eid = session.event_id
    view = discord.ui.View(timeout=None)
    game = session.game

    def _btn(label: str, style: discord.ButtonStyle, action: str,
             emoji: str | None = None, row: int = 0):
        btn = discord.ui.Button(
            label=label, style=style, emoji=emoji,
            custom_id=f"se2:{eid}:{action}", row=row)
        # callback НЕ назначаем: диспетч идёт через persistent
        # DynamicItem Se2Button — единый код-путь и после рестарта.
        view.add_item(btn)

    if game == "speed":
        _btn("Забрать!", discord.ButtonStyle.green, "claim",
             emoji="⚡")
    elif game == "raffle":
        _btn("Участвовать", discord.ButtonStyle.blurple, "join",
             emoji="🎟️")
    elif game == "chests":
        n = int(event_games.GAME_DEFS[game].get("chests", 5))
        for i in range(n):
            _btn(f"Сундук {i + 1}", discord.ButtonStyle.secondary,
                 f"chest:{i}", row=0)
    elif game in ("quick_math", "word", "krokodil",
                  "guess_number"):
        # Чат-ивенты: ответ — сообщением в канал, кнопки нет.
        if not _chat_mode(session.config):
            _btn("Ответить", discord.ButtonStyle.primary,
                 "answer", emoji="✏️")
    elif game == "minority":
        _btn("За красных", discord.ButtonStyle.danger, "red",
             emoji="🔴", row=0)
        _btn("За синих", discord.ButtonStyle.primary, "blue",
             emoji="🔵", row=0)
    elif game == "dice":
        _btn("Бросить кубик", discord.ButtonStyle.blurple, "roll",
             emoji="🎲")
    elif game == "growing":
        _btn("Забрать куш", discord.ButtonStyle.green, "claim",
             emoji="💰")
    elif game == "last_click":
        _btn("Кликнуть", discord.ButtonStyle.secondary, "click",
             emoji="👆")
    return view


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
        super().__init__(title=_MODAL_TITLES.get(game, "Ответ"))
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
        None и типы word/krokodil просто не выберутся."""
        if self._content_ready:
            return
        try:
            from services import event_content
            store = self._content_store()
            await store.ensure_schema()
            for game in event_content.GAMES:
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
        """Выбор записи каталога для word/krokodil.
        None → тип недоступен (пустой каталог/все записи
        выключены/зарезервированы)."""
        try:
            await self._ensure_content_ready()
            store = self._content_store()
            wkey = f"content_{game}_difficulty_weights"
            ckey = f"content_{game}_disabled_categories"
            weights = settings.get(wkey)
            cats = settings.get(ckey)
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
            event_id = uuid.uuid4().hex[:8]
            # До len(games) попыток: тип без возможности оплаты
            # (item без каталога и т.п.) пропускается до публикации.
            # word/krokodil дополнительно требуют запись каталога —
            # пустой/невалидный каталог делает тип недоступным
            # без падения бота.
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
                if game in ("word", "krokodil"):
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

            cfg = event_games.make_config(game, prize, settings, rng,
                                          content=content)
            if game in _CHAT_ANSWER_GAMES:
                # Чат-режим: ответы сообщениями в канал +
                # slowmode. Флаг durable в config — старые
                # активные события тех же типов остаются
                # модальными.
                cfg["answer_mode"] = "chat"
            start_ts = time.time()
            cfg["started_ts"] = start_ts
            # Кулдаун фиксируется в config: при сбое между
            # публикацией карточки и mark_started он будет
            # восстановлен на finish тем же окном.
            cfg["cooldown_s"] = int(
                settings.get("cooldown_minutes", 15)) * 60
            deadline_ts = event_games.public_deadline(
                game, cfg, start_ts)
            close_ts = event_games.close_deadline(
                game, cfg, start_ts, deadline_ts)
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
        # Регистрируем ДО отправки карточки: чат-ответы,
        # пришедшие сразу после публикации (окно между send и
        # register), не должны теряться; параллельный
        # _try_start видит активную сессию и не запускает
        # второе событие в этом окне.
        self._register_session(session)
        try:
            msg = await channel.send(
                view=compose(_build_card(session), _build_view(session)))
        except Exception:
            logger.exception("event card send failed id=%s", event_id)
            self._unregister_session(session)
            try:
                await event_store.finish(event_id, "cancelled",
                                         {"reason": "send_failed"})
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
        # Slowmode чат-ивента: исходное значение уже в PG
        # (set_slowmode внутри), ошибка не роняет запуск.
        if _is_chat_session(session):
            await self._apply_event_slowmode(session, channel)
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
        if game == "growing":
            session.refresher = asyncio.get_running_loop().create_task(
                self._growing_refresher(session))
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
            return
        async with session.card_lock:
            await self._refresh_card_locked(session, force=force)

    async def _refresh_card_locked(self, session: _EventSession,
                                   force: bool) -> None:
        now = time.time()
        if not force and now - session.last_card_edit < \
                _CARD_EDIT_MIN_INTERVAL:
            return
        msg = await self._resolve_card_message(session)
        if msg is None or session.finished:
            return
        session.last_card_edit = now
        try:
            await msg.edit(
                view=compose(_build_card(session, now),
                             _build_view(session)))
        except discord.HTTPException:
            logger.warning("event card refresh failed id=%s",
                           session.event_id)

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
                except Exception:
                    # В БД applied=5, фактически не применено —
                    # restore увидит current != applied и
                    # пометит done, исходное не пострадает.
                    logger.warning("slowmode set failed id=%s",
                                   session.event_id)
                    return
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
        if ts < session.start_ts or ts >= session.end_ts:
            return
        async with session.lock:
            now = time.time()
            if session.finished or now >= session.end_ts:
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
        return False

    # ------------------------------------------------- результат

    def _result_embed(self, session: _EventSession,
                      outcome: dict[str, Any],
                      grant_status: str,
                      rewards: dict[str, Any] | None
                      ) -> discord.Embed | None:
        """Публичный embed «Победитель найден» для чат-ивента.
        None — не чат-режим или нет победителя."""
        if not _is_chat_session(session):
            return None
        winners = [int(w) for w in outcome.get("winners") or []]
        if not winners:
            return None
        uid = winners[0]
        prize = session.prize or {}
        rtype = prize.get("type")
        info = (rewards or {}).get(str(uid)) or {}
        mode = info.get("mode")
        wstatus = info.get("status")

        if grant_status == "failed":
            prize_txt = ("⛔ Награда не зафиксирована — "
                         "обратитесь к администратору.")
        elif rtype == "item":
            item_name = prize.get("item_name") or "предмет"
            if grant_status == "queued" or wstatus in (
                    None, "queued", "pending", "processing"):
                prize_txt = (f"**{item_name}** — будет "
                             "зафиксирован")
            elif mode and str(mode).startswith("comp:"):
                comp = str(mode).split(":", 1)[1]
                prize_txt = (f"**{item_name}** — уже был у "
                             f"вас, компенсация **{comp}** "
                             "монет")
            elif mode == "owned":
                prize_txt = f"**{item_name}** — уже есть у вас"
            else:
                prize_txt = f"**{item_name}** — добавлен " \
                            "в инвентарь"
        else:
            prize_txt = (f"**{event_rewards.prize_public_label(prize)}**"
                         f" {_PUBLIC_TYPE_LABEL.get(rtype, '')}")
            if grant_status == "queued":
                prize_txt += ("\n*Начисление подтверждается — "
                              "повторное начисление исключено.*")

        ans = _reveal_answer(session)
        lines = [
            " 🏆 **Победитель найден**\n",
            f" <@{uid}> первым дал правильный ответ!\n",
            f" Ивент: **{event_games.GAME_DEFS[session.game]['title']}**",
        ]
        if ans:
            lines.append(f" Правильный ответ: **{ans}**")
        lines.append(f" Награда: {prize_txt}")
        wt = (session.actions or {}).get("winner_ts")
        try:
            elapsed = float(wt) - session.start_ts
            if elapsed >= 0:
                lines.append(
                    " Время угадывания: "
                    f"{elapsed:.1f}".replace(".", ",") + " сек.")
        except (TypeError, ValueError):
            pass
        lines.append("\n*r!z3 • Спонтанные ивенты*")
        embed = discord.Embed(
            description="\n".join(lines), color=0xF1C40F)
        # Уникальный маркер события: при сбое сохранения
        # result_message_id свипер находит уже отправленное
        # сообщение по истории канала вместо повторной
        # публикации.
        embed.set_footer(text=_result_marker(session.event_id))
        return embed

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
            for e in getattr(m, "embeds", None) or []:
                footer = getattr(e, "footer", None)
                if footer is not None and \
                        getattr(footer, "text", None) == marker:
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
        embed = self._result_embed(session, outcome,
                                   grant_status, rewards)
        if embed is None:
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
            msg = await channel.send(
                embed=embed,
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
        embed = self._result_embed(session, outcome,
                                   grant_status, rewards)
        if embed is None:
            return
        channel = await self._resolve_channel(session)
        if channel is None:
            return
        try:
            msg = await channel.fetch_message(result_message_id)
            winners = [int(w) for w in
                       outcome.get("winners") or []]
            await msg.edit(
                embed=embed,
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
        outcome = event_games.compute_outcome(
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
                computed = event_games.compute_outcome(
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
            prize = dict(session.prize)
            if outcome.get("payout") is not None:
                prize["amount"] = int(outcome["payout"])
            results = []
            for uid in winners:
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

        game = session.game
        prize = session.prize
        winners = [int(w) for w in outcome.get("winners") or []]
        reason = str(outcome.get("reason") or "")

        if winners:
            title = (f"**ИВЕНТ ЗАВЕРШЁН | "
                     f"{event_games.GAME_DEFS[game]['title'].upper()}**")
            mentions = " ".join(f"<@{u}>" for u in winners)
            if grant_status == "failed":
                prize_txt = ("⛔ Награда не зафиксирована — "
                             "обратитесь к администратору.")
            else:
                if session.game == "growing" and \
                        outcome.get("payout") is not None:
                    rtype = prize.get("type")
                    prize_txt = (f"**{int(outcome['payout']):,}** "
                                 f"{_PUBLIC_TYPE_LABEL.get(rtype, '')}")
                elif prize.get("type") == "item":
                    # Фактический итог item-награды из
                    # event_rewards.result (item/owned/comp:N) —
                    # не заявляем выдачу до подтверждения.
                    item_name = (prize.get('item_name')
                                 or 'предмет')
                    mode = None
                    wstatus = None
                    for u in winners:
                        info = (rewards or {}).get(str(u)) or {}
                        if info.get("mode") or info.get("status"):
                            mode = info.get("mode")
                            wstatus = info.get("status")
                            break
                    if grant_status == "queued" or \
                            wstatus in (None, "queued", "pending",
                                        "processing"):
                        prize_txt = (f"**{item_name}**\n"
                                     "*Предмет или компенсация "
                                     "будут зафиксированы — "
                                     "повторное начисление "
                                     "исключено.*")
                    elif mode and str(mode).startswith("comp:"):
                        comp = str(mode).split(":", 1)[1]
                        prize_txt = (f"**{item_name}** — уже был "
                                     f"у вас, компенсация "
                                     f"**{comp}** монет")
                    elif mode == "owned":
                        prize_txt = (f"**{item_name}** — уже есть "
                                     "у вас")
                    else:
                        prize_txt = (f"**{item_name}** — добавлен "
                                     "в инвентарь")
                else:
                    prize_txt = _prize_line(prize, game)
                if grant_status == "queued" and \
                        prize.get("type") != "item":
                    prize_txt += ("\n*Зачисление подтверждается — "
                                  "повторное начисление исключено.*")
                elif prize.get("type") == "coins":
                    prize_txt += "\n*Проверить баланс: `/balance`*"
            detail = outcome.get("detail") or ""
            desc = (
                f" **Победитель:** {mentions}\n"
                f" **Приз:** {prize_txt}\n"
            )
            if detail:
                desc += f" _{detail}_\n"
            ans = _reveal_answer(session)
            if ans:
                desc += f" **Ответ:** {ans}\n"
        else:
            if reason == "tie":
                title = "**ИВЕНТ ЗАВЕРШЁН | НИЧЬЯ**"
            elif reason == "burned":
                title = "**ИВЕНТ ЗАВЕРШЁН | КУШ СГОРЕЛ**"
            elif reason == "no_correct":
                title = "**ИВЕНТ ЗАВЕРШЁН | НИКТО НЕ УГАДАЛ**"
            else:
                title = "**ИВЕНТ ЗАВЕРШЁН | БЕЗ ПОБЕДИТЕЛЯ**"
            detail = outcome.get("detail") or reason
            desc = (f" {event_games.GAME_DEFS[game]['title']}: "
                    f"победителя нет.\n")
            if detail:
                desc += f" _{detail}_\n"
            ans = _reveal_answer(session)
            if ans:
                desc += f" **Ответ:** {ans}\n"
            if session.game == "growing":
                desc += " Куш сгорел — приз не был выплачен."

        embed = discord.Embed(title=title, description=desc,
                              color=0x2ECC71 if winners else 0xED4245)
        # Финальный edit с одной повторной попыткой; итог
        # фиксируется в result.card_edit — свипер повторит при
        # 'failed'/'missing'.
        ok = False
        for attempt in range(2):
            try:
                await msg.edit(
                    view=compose(embed, None),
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
            if session.game == "growing":
                session.refresher = asyncio.get_running_loop() \
                    .create_task(self._growing_refresher(session))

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
        return game if game in _MODAL_TITLES else None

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
        # его каналу и типу игры.
        if session.game != game or game not in _MODAL_TITLES:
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
                    if session.game == "growing":
                        session.refresher = \
                            asyncio.get_running_loop().create_task(
                                self._growing_refresher(session))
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
    @app_commands.choices(game_type=[
        app_commands.Choice(name=g, value=g)
        for g in event_games.GAME_ORDER])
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
        }
        await interaction.followup.send(
            msgs.get(status, f"Статус: {status}"), ephemeral=True)


async def setup(bot: "TournamentBot"):
    await bot.add_cog(CoinDropCog(bot))
