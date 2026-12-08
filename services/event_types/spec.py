"""Версионированный контракт extension-модулей спонтанных событий.

EVENT EXTENSION CONTRACT — v1 (foundation).

Каждый новый игровой тип — автономный модуль
``services/event_types/<game_id>.py``, который определяет
module-level ``SPEC: GameSpec``. Модуль НЕ должен импортировать
Discord/PG/бота на верхнем уровне и не должен выполнять I/O
при импорте: engine импортирует его один раз (auto-discovery),
вызывает хуки во время подготовки/игры/финала.

Разрешённые файлы агента (только свои):
- ``services/event_types/<game_id>.py`` — модуль игры;
- ``content/events/<game_id>.json`` (+ ``content/events/media/
  <game_id>/`` ассеты) — bundled-каталог/медиа при необходимости;
- ``tests/test_event_<game_id>.py`` — свои тесты.

ЗАПРЕЩЕНО агенту изменять shared-файлы (cogs/coin_drop.py,
services/event_games.py, event_card_ui.py, event_content*.py,
storage/*, settings_*, control_center/*, другие event_types/*).
Расширение контракта — только через PR координатору.

Инварианты engine (агенту не нужно и нельзя их обходить):
- атомарный slot claim одного активного события на канал;
- иммутабельный дедлайн (deadline_at/close_at в PG);
- first-correct concurrency через must_absent-гарды PG;
- idempotent reward ledger (event:{eid}:{uid});
- restart safety: actions/config в JSONB, восстановление из БД;
- slowmode ownership для chat-режима;
- ровно одна публичная карточка + отдельный result card.

Пять input_mode:
- ``chat_first_correct`` — ответы обычными сообщениями в чат,
  slowmode 5 c, первый верный завершает событие;
- ``private_guess``   — приватный ответ модалкой (1+ попыток),
  исход определяет compute_outcome;
- ``button_choice``   — кнопки se2:*, действия через
  validate_action(kind="button");
- ``timed_phases``    — фазы по расписанию (phase_boundaries),
  действия через validate_action;
- ``serial_moves``    — последовательные ходы (word_chain и т.п.),
  состояние только в плоских actions-ключах, reducer в
  compute_outcome.

Плоский actions-контракт: каждый ход — отдельный ключ
``<prefix>:<uid>[:<seq>]`` или глобальный ключ. must_absent
передаётся в patch_actions — гонки разруливаются на уровне PG,
а не в UI/кеше. Никаких «новых глобальных словарей».
"""

from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, MutableMapping

CONTRACT_VERSION = 1

GAME_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")

# Идентификаторы, запрещённые для extension-модулей: 12
# встроенных типов (legacy engine path) и служебные имена.
RESERVED_GAME_IDS = frozenset({
    "speed", "raffle", "chests", "quick_math", "minority", "dice",
    "growing", "word", "last_click", "guess_number", "krokodil",
    "history_kz",
})

DIFFICULTIES = ("easy", "medium", "hard")
REWARD_KINDS = ("coins", "xp", "rep", "item")


class InputMode(str, Enum):
    CHAT_FIRST_CORRECT = "chat_first_correct"
    PRIVATE_GUESS = "private_guess"
    BUTTON_CHOICE = "button_choice"
    TIMED_PHASES = "timed_phases"
    SERIAL_MOVES = "serial_moves"


@dataclass(frozen=True)
class ActionContext:
    """Вход validate_action — чистые данные, без I/O.

    ``actions`` — снимок persisted-очереди ходов (плоский dict);
    ``config`` — скрытая конфигурация события (секреты здесь,
    публичная часть — через public_payload); ``prize`` —
    зафиксированный приз; ``rng`` — RNG engine (детерминирован
    только в пределах процесса — не полагаться на воспроизводимость
    между рестартами).
    """
    game_id: str
    event_id: str
    guild_id: int
    channel_id: int
    user_id: int
    kind: str                 # "button" | "guess" | "chat" | "move"
    action: str | None        # action verb ("choice:red", "chest:2")
    text: str | None          # текст guess/chat ответа
    now: float
    config: Mapping[str, Any]
    actions: Mapping[str, Any]
    prize: Mapping[str, Any]
    rng: random.Random


@dataclass(frozen=True)
class ActionVerdict:
    """Решение validate_action.

    - ``ok=False`` — действие отклонено (``deny`` — текст для
      ephemeral-ответа; для kind="chat" deny игнорируется,
      сообщение просто не считается);
    - ``patch`` — плоские ключи actions для атомарного merge;
    - ``must_absent`` — ключи, обязанные отсутствовать в PG
      (first-correct, one-move-per-user и т.п.);
    - ``finish`` — причина немедленного завершения события
      ("correct_answer", "claimed", ...);
    - ``ack`` — ephemeral-подтверждение игроку;
    - ``refresh`` — нужно ли обновлять публичную карточку
      после patch (default True при непустом patch).
    """
    ok: bool = True
    deny: str | None = None
    ack: str | None = None
    patch: Mapping[str, Any] = field(default_factory=dict)
    must_absent: tuple[str, ...] = ()
    finish: str | None = None
    refresh: bool = True

    def __post_init__(self) -> None:
        # Защита first-correct: ключ "winner" в patch всегда
        # требует must_absent-гарда — иначе два одновременных
        # верных ответа могли бы записаться оба.
        if isinstance(self.patch, Mapping) and "winner" in self.patch:
            absent = set(self.must_absent)
            absent.add("winner")
            object.__setattr__(self, "must_absent", tuple(absent))


@dataclass(frozen=True)
class UiButton:
    """Кнопка действия в публичной карточке."""
    label: str
    action: str               # verb после se2:{eid}:
    style: str = "secondary"  # primary|secondary|success|danger


@dataclass(frozen=True)
class UiSpec:
    """Метаданные карточки (Components V2)."""
    icon: str = "🎲"
    title: str = ""
    accent: int = 0x5865F2
    rule: str = ""                     # короткое правило под заголовком
    modal_title: str | None = None     # заголовок модалки private_guess
    hidden_deadline: bool = False      # точный дедлайн не показывать
    chat_hint: str | None = None       # строка-подсказка чат-режима


@dataclass(frozen=True)
class CatalogSpec:
    """Каталог контента игры (PG event_content_*).

    ``validate`` — чистая функция ``(catalog_dict) -> list[str]``
    (пустой список = валиден); ``bundled`` — загрузчик bundled-
    каталога ``() -> dict|None`` (game_id известен модулю);
    ``entry_fields`` — редактируемые через Control Center поля
    записи (кроме общих id/enabled/difficulty/category);
    ``locale`` — локаль каталога ("ru"/"kk"/...).
    """
    validate: Callable[[Any], list[str]]
    bundled: Callable[[], dict[str, Any] | None]
    bundled_version: Callable[[], str] = lambda: ""
    entry_fields: tuple[str, ...] = ()
    required_fields: tuple[str, ...] = ()
    locale: str = "ru"


@dataclass(frozen=True)
class MediaSpec:
    """Медиа-ассеты игры.

    ``assets`` — статические ссылки на bundled-медиа; контентные
    записи каталога могут ссылаться на asset_id из манифеста
    ``content/events/media/<game_id>/manifest.json``. Engine
    проверяет наличие/валидность при prepare (fail-closed).
    """
    manifest: str | None = None        # путь bundled-манифеста
    max_asset_bytes: int = 8 * 1024 * 1024


@dataclass(frozen=True)
class GameSpec:
    """Полное описание extension-игры (contract v1).

    Обязательные хуки — чистые функции без I/O:

    - ``make_config(prize, settings, rng, *, content=None) -> dict``
      — скрытая конфигурация ДО публикации карточки;
    - ``public_payload(config, *, now=None, start_ts=None) -> dict``
      — публичная часть карточки (секреты НЕ включать); ключи:
      ``puzzle``, ``hint``, ``status``, ``counter``,
      ``rows`` (список рядов кнопок [[{label,action,style}]]),
      ``hide_rule``;
    - ``validate_action(ctx) -> ActionVerdict`` — для всех
      input_mode, кроме чистого chat_first_correct может
      использоваться и там (kind="chat");
    - ``compute_outcome(config, actions, prize, now) -> dict`` —
      ``{"winners": [uid], "reason": str, "payout": int|None,
      "detail": str}`` (+ опционально ``"payouts": {uid: int}``
      для будущего Event Rush; default — outcome["payout"]
      применяется ко всем победителям);
    - ``reveal(config) -> str | None`` — ответ для финальной
      карточки (только после завершения).

    Опциональные:
    - ``check_answer`` не нужен — вся проверка через
      validate_action;
    - ``attempt_shaped(text) -> bool`` — попытко-образность
      сообщения для activity-gate чат-режима (default: len<=200);
    - ``action_allowed(action) -> bool`` — допустимость button
      verb (default: точное совпадение или префикс ``name:`` из
      ``actions``);
    - ``actions`` — кортеж допустимых action verbs;
    - ``public_deadline(config) -> float | None`` — переопределить
      длительность (секунды от start_ts; None → ``duration``);
    - ``close_deadline(config) -> float | None`` — скрытое раннее
      закрытие (секунды от start_ts; None → нет);
    - ``phase_boundaries(config) -> list[float]`` — смещения фаз
      для перерисовки карточки (timed_phases);
    - ``result_extra(config, outcome) -> list[str]`` — доп. строки
      финальной карточки;
    - ``seed_fingerprint(entry) -> str`` — canonical fingerprint
      для procedural-контента (seed-based reproducibility).
    """
    game_id: str
    title: str
    category: str
    duration: float
    input_mode: InputMode
    difficulty: str = "medium"
    version: int = CONTRACT_VERSION
    actions: tuple[str, ...] = ()
    ui: UiSpec = field(default_factory=UiSpec)
    catalog: CatalogSpec | None = None
    media: MediaSpec | None = None
    # capability flags
    item_prize: bool = True
    slowmode: bool = True           # chat_first_correct → slowmode 5c
    # hooks
    make_config: Callable[..., dict] | None = None
    public_payload: Callable[..., dict] | None = None
    validate_action: Callable[[ActionContext], ActionVerdict] | None = None
    compute_outcome: Callable[..., dict] | None = None
    reveal: Callable[[Mapping[str, Any]], str | None] | None = None
    attempt_shaped: Callable[[str], bool] | None = None
    action_allowed: Callable[[str], bool] | None = None
    public_deadline: Callable[[Mapping[str, Any]], float | None] | None = None
    close_deadline: Callable[[Mapping[str, Any]], float | None] | None = None
    phase_boundaries: Callable[[Mapping[str, Any]], list[float] | None] | None = None
    result_extra: Callable[..., list[str]] | None = None
    seed_fingerprint: Callable[[Mapping[str, Any]], str] | None = None

    def __post_init__(self) -> None:
        if not GAME_ID_RE.match(self.game_id or ""):
            raise ValueError(f"bad game_id {self.game_id!r}")
        if self.game_id in RESERVED_GAME_IDS:
            raise ValueError(
                f"game_id {self.game_id!r} reserved for legacy engine")
        if self.difficulty not in DIFFICULTIES:
            raise ValueError(f"bad difficulty {self.difficulty!r}")
        for name in ("make_config", "public_payload",
                     "validate_action", "compute_outcome"):
            if getattr(self, name) is None:
                raise ValueError(f"GameSpec.{name} is required")
        if self.input_mode == InputMode.CHAT_FIRST_CORRECT \
                and self.slowmode is False:
            # slowmode — часть контракта chat-режима; отключать
            # можно только через явный capability (не v1).
            raise ValueError(
                "chat_first_correct requires slowmode=True")


def default_action_allowed(spec: GameSpec, action: str) -> bool:
    """Default: точное совпадение или ``prefix:`` из spec.actions."""
    if not action:
        return False
    for allowed in spec.actions:
        if action == allowed:
            return True
        if allowed.endswith(":") and action.startswith(allowed):
            return True
    return False


def default_attempt_shaped(text: str) -> bool:
    """Default attempt-heuristic: короткие сообщения — попытки."""
    t = (text or "").strip()
    return 0 < len(t) <= 200


def normalize_key_part(value: Any) -> str:
    """Безопасный фрагмент для ключа actions (uid/seq/slug)."""
    s = str(value).strip().lower()
    return re.sub(r"[^a-z0-9_.:-]", "_", s)[:80]
