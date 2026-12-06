"""word_chain — «Цепочка слов» (Слова, 45 с, serial_moves).

Extension-модуль EVENT EXTENSION CONTRACT v1. Автономен:
без Discord/PG/сети на верхнем уровне; вся проверка — чистые
функции. Ответ — одно русское существительное в чат, начинающееся
с последней пригодной буквы предыдущего слова (ь/ъ/ы в конце
пропускаются, ё=е). Ходы сериализуются плоскими ключами
``wc:m:<seq>`` в ``actions`` — состояние восстанавливается из
config+actions после рестарта, гонки разруливает PG
must_absent-гард. Победитель — наибольшее число валидных ходов;
ничья → первый достигший финального максимума; нет ходов или
тупик словаря → без победителя (тупик завершает событие раньше).

Каталог ``content/events/word_chain.json`` — shared-словарь
(5000 существительных, OpenRussian CC BY-SA 4.0), а не
«один вопрос на событие»: engine-каталог выбирает ОДНУ запись,
поэтому ``content`` используется как seed стартового слова
(с учётом difficulty-весов и disabled-категорий настроек), а
рабочий словарь собирается из bundled-каталога при make_config
и фиксируется снимком в ``config.allowed_words``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from functools import cache, lru_cache
from pathlib import Path
from typing import Any

from services.event_types import register
from services.event_types.spec import (
    ActionContext,
    ActionVerdict,
    CatalogSpec,
    GameSpec,
    InputMode,
    UiSpec,
)

logger = logging.getLogger(__name__)

GAME_ID = "word_chain"
TITLE = "Цепочка слов"
CATEGORY = "Слова"
DURATION = 45.0
LOCALE = "ru"
CATALOG_FILENAME = "word_chain.json"
RULES_VERSION = 1
MIN_DICTIONARY_WORDS = 3000
MOVE_PREFIX = "wc:m:"
TRAILING_SKIP = "ьыъ"
_WORD_RE = re.compile(r"^[а-я]+$")
_ID_RE = re.compile(r"^wc_[a-f0-9]{16}$")
DIFFICULTIES = ("easy", "medium", "hard")
DEFAULT_DIFFICULTY_WEIGHTS = {"easy": 40, "medium": 45, "hard": 15}
DEFAULT_DICTIONY_WEIGHTS = {"easy": 40, "medium": 45, "hard": 15}
MIN_MOVE_INTERVAL_S = 1.0
MAX_CHAIN_MOVES = 60


# ------------------------------------------------------------ нормализация

def normalize_word(text: Any) -> str | None:
    """Каноническая форма слова: NFKC, casefold, ё→е, только буквы.

    Возвращает ``None`` для пустого/не-одного-слова/не-кириллицы.
    Знаки препинания, пробелы и дефисы не удаляются — такой ответ
    считается невалидным, а не «угадывается».
    """
    if not isinstance(text, str):
        return None
    t = unicodedata.normalize("NFKC", text).strip().casefold()
    t = t.replace("ё", "е")
    if not t or not _WORD_RE.fullmatch(t):
        return None
    if not (2 <= len(t) <= 30):
        return None
    return t


def chain_letter(word: Any) -> str | None:
    """Буква, с которой должно начинаться следующее слово.

    Завершающие ь/ъ/ы пропускаются; ё уже нормализована в е.
    """
    w = normalize_word(word)
    if w is None:
        return None
    w = w.rstrip(TRAILING_SKIP)
    return w[-1] if w else None


def attempt_shaped(text: str) -> bool:
    """Сообщение похоже на попытку-слово: одно кириллическое
    слово 2–30 букв. Фразы/цифры/эмодзи — обычный чат."""
    return normalize_word(text) is not None


# ------------------------------------------------------------- каталог

def validate_catalog(data: Any, *,
                     min_entries: int = MIN_DICTIONARY_WORDS
                     ) -> list[str]:
    """Структурная проверка каталога-словаря. [] = валиден."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["catalog is not an object"]
    for key in ("schema_version", "content_version", "locale", "game",
                "entries"):
        if key not in data:
            errors.append(f"missing root key {key}")
    if data.get("game") != GAME_ID:
        errors.append(f"game mismatch: {data.get('game')!r}")
    if data.get("locale") != LOCALE:
        errors.append("locale must be 'ru'")
    if data.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    if not isinstance(data.get("content_version"), str) or \
            not data.get("content_version"):
        errors.append("content_version must be non-empty str")
    provenance = data.get("provenance")
    if not isinstance(provenance, dict):
        errors.append("provenance must be object")
    else:
        for key in ("source", "license", "attribution"):
            if not isinstance(provenance.get(key), str) or \
                    not provenance.get(key):
                errors.append(f"provenance.{key} must be non-empty str")
    entries = data.get("entries")
    if not isinstance(entries, list):
        return errors + ["entries is not a list"]
    if len(entries) < min_entries:
        errors.append(f"entries count {len(entries)} < {min_entries}")

    seen_ids: set[str] = set()
    seen_words: set[str] = set()
    for idx, e in enumerate(entries):
        tag = f"entries[{idx}]"
        if not isinstance(e, dict):
            errors.append(f"{tag}: not an object")
            continue
        eid = e.get("id")
        if not isinstance(eid, str) or not _ID_RE.fullmatch(eid):
            errors.append(f"{tag}: invalid id {eid!r}")
        elif eid in seen_ids:
            errors.append(f"{tag}: duplicate id {eid}")
        else:
            seen_ids.add(eid)
            tag = eid
        word = e.get("word")
        norm = normalize_word(word)
        if norm is None:
            errors.append(f"{tag}: invalid word {word!r}")
        elif word != norm:
            errors.append(f"{tag}: word is not canonical {word!r}")
        elif norm in seen_words:
            errors.append(f"{tag}: duplicate word {word!r}")
        else:
            seen_words.add(norm)
        cat = e.get("category")
        if not isinstance(cat, str) or not cat.strip():
            errors.append(f"{tag}: category must be non-empty str")
        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(f"{tag}: bad difficulty {e.get('difficulty')!r}")
        if type(e.get("enabled")) is not bool:
            errors.append(f"{tag}: enabled must be bool")
        for forbidden in ("answer", "accepted", "clue", "question"):
            if forbidden in e:
                errors.append(f"{tag}: forbidden field {forbidden}")
    return errors


def _import_catalog_file():
    """importlib.resources → filesystem fallback (как
    services/event_content._import_file)."""
    from importlib import resources
    try:
        return resources.files("content.events") \
            .joinpath(CATALOG_FILENAME).open("r", encoding="utf-8")
    except (ModuleNotFoundError, FileNotFoundError, TypeError):
        base = Path(__file__).resolve().parents[2] \
            / "content" / "events" / CATALOG_FILENAME
        return base.open("r", encoding="utf-8")


@cache
def _load_bundled() -> dict[str, Any] | None:
    try:
        with _import_catalog_file() as fh:
            data = json.load(fh)
    except Exception:
        logger.exception("word_chain catalog load failed")
        return None
    errors = validate_catalog(data)
    if errors:
        logger.error("word_chain catalog invalid: %s", errors[:10])
        return None
    return data


def bundled_catalog() -> dict[str, Any] | None:
    return _load_bundled()


def bundled_entries() -> list[dict[str, Any]]:
    data = bundled_catalog() or {}
    return [dict(e) for e in data.get("entries") or []
            if isinstance(e, dict)]


def bundled_version() -> str:
    data = bundled_catalog()
    return str((data or {}).get("content_version") or "")


def catalog_entries(data: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(data, Mapping):
        return []
    return [dict(e) for e in data.get("entries") or []
            if isinstance(e, dict)]


def selectable_entries(
    entries: Iterable[Mapping[str, Any]],
    *,
    disabled_categories: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """Enabled-записи минус отключённые категории."""
    disabled = {str(c) for c in (disabled_categories or [])}
    out: list[dict[str, Any]] = []
    for e in entries:
        if not isinstance(e, Mapping) or e.get("enabled") is not True:
            continue
        if str(e.get("category") or "") in disabled:
            continue
        word = normalize_word(e.get("word"))
        if word is None:
            continue
        item = dict(e)
        item["word"] = word
        out.append(item)
    return out


class WordChainDictionary:
    """Неизменяемый словарь цепочки с индексом по первой букве."""

    def __init__(self, words: Iterable[str]):
        normalized: list[str] = []
        for raw in words:
            w = normalize_word(raw)
            if w is None:
                raise ValueError(f"invalid dictionary word {raw!r}")
            normalized.append(w)
        self.words: frozenset[str] = frozenset(normalized)
        if not self.words:
            raise ValueError("empty word_chain dictionary")
        by_first: dict[str, set[str]] = {}
        for w in self.words:
            by_first.setdefault(w[0], set()).add(w)
        self._by_first = {
            k: frozenset(v) for k, v in by_first.items()}

    @classmethod
    def from_entries(
        cls,
        entries: Iterable[Mapping[str, Any]],
        *,
        disabled_categories: Iterable[str] | None = None,
    ) -> WordChainDictionary:
        return cls(e["word"] for e in selectable_entries(
            entries, disabled_categories=disabled_categories))

    def has(self, word: Any) -> bool:
        w = normalize_word(word)
        return w is not None and w in self.words

    def starting_with(self, letter: str | None) -> frozenset[str]:
        if not letter:
            return frozenset()
        return self._by_first.get(letter, frozenset())

    def continuations(self, letter: str | None,
                      used: Iterable[str]) -> set[str]:
        used_set = set(used)
        return {w for w in self.starting_with(letter)
                if w not in used_set}

    def snapshot(self) -> list[str]:
        return sorted(self.words)

    def fingerprint(self) -> str:
        payload = "\n".join(sorted(self.words)).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()


@lru_cache(maxsize=4)
def _dictionary_cached(fingerprint: str,
                       words: tuple[str, ...]) -> WordChainDictionary:
    """Словарь из снимка config.allowed_words (кэш по
    fingerprint+snapshot — события короткие, записей мало)."""
    return WordChainDictionary(words)


def dictionary_from_config(config: Mapping[str, Any]
                           ) -> WordChainDictionary:
    words = config.get("allowed_words") or config.get("dictionary") or []
    if not isinstance(words, (list, tuple)):
        raise TypeError("word_chain config.allowed_words must be list")
    fp = str(config.get("dictionary_fingerprint") or "")
    return _dictionary_cached(fp, tuple(words))


# ------------------------------------------------------------- состояние

@dataclass(frozen=True)
class ChainMove:
    seq: int
    user_id: int
    word: str
    ts: float

    def to_dict(self) -> dict[str, Any]:
        return {"seq": self.seq, "user_id": self.user_id,
                "word": self.word, "ts": self.ts}

    @classmethod
    def from_dict(cls, seq: int, data: Any) -> ChainMove | None:
        if not isinstance(data, dict):
            return None
        try:
            uid = int(data.get("user_id"))
            word = normalize_word(data.get("word"))
            ts = float(data.get("ts") or 0.0)
        except (TypeError, ValueError):
            return None
        if word is None or uid <= 0 or seq <= 0:
            return None
        return cls(seq=seq, user_id=uid, word=word, ts=ts)


@dataclass(frozen=True)
class WordChainState:
    dictionary: WordChainDictionary
    start_word: str
    moves: tuple[ChainMove, ...] = field(default_factory=tuple)

    @property
    def last_word(self) -> str:
        return self.moves[-1].word if self.moves else self.start_word

    @property
    def last_user_id(self) -> int | None:
        return self.moves[-1].user_id if self.moves else None

    @property
    def required_letter(self) -> str | None:
        return chain_letter(self.last_word)

    @property
    def used_words(self) -> frozenset[str]:
        return frozenset([self.start_word] + [m.word for m in self.moves])

    @property
    def scores(self) -> Counter[int]:
        return Counter(m.user_id for m in self.moves)

    def available_moves(self, letter: str | None = None) -> set[str]:
        return self.dictionary.continuations(
            letter or self.required_letter, self.used_words)

    @property
    def is_dead_end(self) -> bool:
        return not self.available_moves()

    def leaderboard(self, limit: int = 5) -> list[dict[str, Any]]:
        scores = self.scores
        reach: dict[int, int] = {}
        counts: Counter[int] = Counter()
        for m in self.moves:
            counts[m.user_id] += 1
            if counts[m.user_id] == scores[m.user_id]:
                reach[m.user_id] = m.seq
        rows = [{"user_id": uid, "moves": scores[uid],
                 "last_seq": reach.get(uid, 0)}
                for uid in scores]
        rows.sort(key=lambda r: (-r["moves"], r["last_seq"],
                                 r["user_id"]))
        return rows[:limit]


def moves_from_actions(actions: Mapping[str, Any]
                       ) -> tuple[ChainMove, ...]:
    """Извлечь принятые ходы из плоского JSONB ``actions``."""
    out: list[ChainMove] = []
    if not isinstance(actions, Mapping):
        return ()
    for key, value in actions.items():
        if not isinstance(key, str) or not key.startswith(MOVE_PREFIX):
            continue
        try:
            seq = int(key[len(MOVE_PREFIX):])
        except ValueError:
            continue
        move = ChainMove.from_dict(seq, value)
        if move is not None:
            out.append(move)
    out.sort(key=lambda m: m.seq)
    return tuple(out)


def _validate_move_history(
    dictionary: WordChainDictionary,
    start_word: str,
    moves: tuple[ChainMove, ...],
) -> None:
    """Fail closed на повреждённых/подменённых actions."""
    used = {start_word}
    last_word = start_word
    last_user: int | None = None
    for idx, move in enumerate(moves, start=1):
        if move.seq != idx:
            raise ValueError(f"word_chain move seq gap at {move.seq}")
        if move.word not in dictionary.words:
            raise ValueError(f"word_chain move unknown word {move.word!r}")
        required = chain_letter(last_word)
        if required is None or not move.word.startswith(required):
            raise ValueError(f"word_chain move breaks chain at {idx}")
        if move.word in used:
            raise ValueError(f"word_chain move repeats word {move.word!r}")
        if move.user_id == last_user:
            raise ValueError("word_chain move repeats last player")
        used.add(move.word)
        last_word = move.word
        last_user = move.user_id


def state_from_config(config: Mapping[str, Any],
                      actions: Mapping[str, Any] | None = None
                      ) -> WordChainState:
    """Восстановить состояние из durable config+actions события."""
    dictionary = dictionary_from_config(config)
    start = normalize_word(config.get("start_word"))
    if start is None or start not in dictionary.words:
        raise ValueError("word_chain config.start_word is invalid")
    moves = moves_from_actions(actions or {})
    _validate_move_history(dictionary, start, moves)
    return WordChainState(dictionary=dictionary, start_word=start,
                          moves=moves)


# ------------------------------------------------------------- выбор хода

def _entry_weight(entry: Mapping[str, Any],
                  weights: Mapping[str, Any] | None) -> float:
    diff = str(entry.get("difficulty") or "easy")
    if weights is None:
        return 1.0
    try:
        return max(0.0, float(weights.get(diff, 1.0) or 0.0))
    except (TypeError, ValueError):
        return 0.0


def choose_start_word(
    dictionary: WordChainDictionary,
    rng: random.Random,
    *,
    entries: Iterable[Mapping[str, Any]] | None = None,
    difficulty_weights: Mapping[str, Any] | None = None,
) -> str | None:
    """Стартовое слово: только если после него есть продолжение.

    Вес — по сложности записи (fallback к равным весам). Полный
    словарь остаётся доступным для ответов; difficulty влияет
    только на выбор стартовой подсказки.
    """
    if entries is None:
        candidates = [{"word": w, "difficulty": "easy"}
                      for w in dictionary.words]
    else:
        candidates = [dict(e) for e in entries
                      if isinstance(e, Mapping)
                      and normalize_word(e.get("word"))
                      in dictionary.words]

    viable: list[tuple[str, float]] = []
    for e in candidates:
        word = normalize_word(e.get("word"))
        if word is None:
            continue
        letter = chain_letter(word)
        if letter is None:
            continue
        continuations = dictionary.continuations(letter, {word})
        if not continuations:
            continue
        viable.append((word, _entry_weight(e, difficulty_weights)))
    if not viable:
        return None
    weights = [w for _, w in viable]
    if sum(weights) <= 0:
        weights = [1.0] * len(viable)
    chosen = rng.choices([w for w, _ in viable], weights=weights, k=1)[0]
    return chosen


@dataclass(frozen=True)
class MoveResult:
    accepted: bool
    reason: str
    state: WordChainState | None = None
    move: ChainMove | None = None
    patch: dict[str, Any] | None = None
    absent_keys: tuple[str, ...] = ()


def evaluate_move(
    state: WordChainState,
    *,
    user_id: int,
    text: Any,
    now: float | None = None,
) -> MoveResult:
    """Проверить один ход. Чистая функция: без I/O и без мутаций.

    Принятый ход возвращает ``patch`` для одного PG-merge и
    ``absent_keys`` для must_absent-гарда. Повторный вызов на том
    же state даст тот же seq — конкурентный patch будет отклонён
    БД, после чего engine перечитает actions.
    """
    word = normalize_word(text)
    if word is None:
        return MoveResult(False, "invalid_format")
    if not state.dictionary.has(word):
        return MoveResult(False, "unknown_word")
    required = state.required_letter
    if required is None or not word.startswith(required):
        return MoveResult(False, "wrong_letter")
    if word in state.used_words:
        return MoveResult(False, "duplicate_word")
    if state.last_user_id == int(user_id):
        return MoveResult(False, "same_player")
    if len(state.moves) >= MAX_CHAIN_MOVES:
        return MoveResult(False, "move_limit")
    now = time.time() if now is None else float(now)
    if state.moves:
        elapsed = max(0.0, now - state.moves[-1].ts)
        if elapsed < MIN_MOVE_INTERVAL_S:
            return MoveResult(False, "too_fast")
    seq = max((m.seq for m in state.moves), default=0) + 1
    move = ChainMove(seq=seq, user_id=int(user_id), word=word,
                     ts=now)
    new_state = replace(state, moves=state.moves + (move,))
    patch: dict[str, Any] = {f"{MOVE_PREFIX}{seq}": move.to_dict()}
    return MoveResult(True, "ok", state=new_state, move=move,
                      patch=patch, absent_keys=(f"{MOVE_PREFIX}{seq}",))


# ---------------------------------------------------------------- хуки

def _settings_map(settings: Mapping[str, Any], key: str
                  ) -> dict[str, Any]:
    val = (settings or {}).get(key)
    return dict(val) if isinstance(val, dict) else {}


def make_config(prize: Mapping[str, Any],
                settings: Mapping[str, Any], rng,
                *, content: Mapping[str, Any] | None = None
                ) -> dict[str, Any] | None:
    """Скрытая конфигурация ДО публикации карточки.

    Снимок словаря фиксируется в ``config.allowed_words`` —
    изменение bundled/настроек в середине игры не меняет правила.
    ``content`` — единственная запись, выбранная engine-каталогом:
    используется как seed стартового слова (с учётом фильтров
    pick); словарь — весь bundled-каталог минус disabled-
    категории из настроек.
    """
    settings = settings or {}
    cats = _settings_map(settings, "catalog_disabled_categories") \
        .get(GAME_ID)
    weights = _settings_map(settings, "catalog_difficulty_weights") \
        .get(GAME_ID)
    if not isinstance(cats, list):
        cats = None
    if not isinstance(weights, dict):
        weights = DEFAULT_DIFFICULTY_WEIGHTS

    entries = selectable_entries(
        bundled_entries(), disabled_categories=cats)
    if len(entries) < MIN_DICTIONARY_WORDS:
        return None
    try:
        dictionary = WordChainDictionary.from_entries(entries)
    except ValueError:
        return None

    start: str | None = None
    start_entry: Mapping[str, Any] | None = None
    content_word = normalize_word((content or {}).get("word"))
    if content_word in dictionary.words:
        letter = chain_letter(content_word)
        if letter and dictionary.continuations(letter,
                                               {content_word}):
            start = content_word
            start_entry = content
    if start is None:
        start = choose_start_word(
            dictionary, rng, entries=entries,
            difficulty_weights=weights)
    if start is None:
        return None
    if start_entry is None:
        for e in entries:
            if normalize_word(e.get("word")) == start:
                start_entry = e
                break

    return {
        "rules_version": RULES_VERSION,
        "start_word": start,
        "allowed_words": dictionary.snapshot(),
        "dictionary_fingerprint": dictionary.fingerprint(),
        "content_version": bundled_version(),
        "content_id": str((start_entry or {}).get("id") or ""),
        "start_difficulty": str(
            (start_entry or {}).get("difficulty") or ""),
        "start_category": str(
            (start_entry or {}).get("category") or ""),
    }


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная часть карточки: стартовое слово и требуемая
    буква. Словарь/config-секреты сюда НЕ попадают; живое
    состояние цепочки контракт v1 в payload не передаёт —
    цепочка видна по сообщениям игроков в чате."""
    cfg = config or {}
    start = normalize_word(cfg.get("start_word")) or ""
    letter = chain_letter(start)
    n_words = len(cfg.get("allowed_words") or [])
    puzzle = ""
    if start:
        puzzle = (f"**{start}**\n\n"
                  f"🔤 Продолжите словом на букву "
                  f"**{(letter or '?').upper()}**")
    return {
        "puzzle": puzzle,
        "hint": ("Одно существительное в чат. Нельзя повторять "
                 "слова и ходить дважды подряд. ь/ъ/ы в конце "
                 "слова пропускаются, ё = е."),
        "status": "Цепочка началась — пишите слова в чат",
        "counter": f"📖 Словарь: {n_words} слов"
                   if n_words else "",
        "rows": [],
        "hide_rule": False,
    }


def validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """serial_moves: ход цепочки по сообщению в чат (kind=chat;
    kind=move оставлен для будущего transport).

    Невалидные попытки молча отклоняются (для chat deny/ack
    игнорируются движком). Принятый ход — один ключ
    ``wc:m:<seq>`` с must_absent-гардом; dead-end завершает
    событие досрочно."""
    if ctx.kind not in ("chat", "move"):
        return None
    try:
        state = state_from_config(ctx.config or {}, ctx.actions or {})
    except Exception:
        logger.exception("word_chain state rebuild failed")
        return ActionVerdict(ok=False)
    text = ctx.text if ctx.text is not None else ctx.action
    result = evaluate_move(state, user_id=ctx.user_id, text=text,
                           now=ctx.now)
    if not result.accepted or result.patch is None:
        return ActionVerdict(ok=False)
    new_state = result.state
    finish = None
    if new_state is not None and new_state.is_dead_end:
        finish = "dead_end"
    return ActionVerdict(
        ok=True,
        patch=result.patch,
        must_absent=result.absent_keys,
        finish=finish,
        refresh=True,
        ack=None,
    )


def _payout(prize: Mapping[str, Any] | None) -> int | None:
    prize = prize or {}
    if prize.get("type") == "item":
        return None
    try:
        return int(prize.get("amount") or 0)
    except (TypeError, ValueError):
        return 0


def compute_outcome(config: Mapping[str, Any],
                    actions: Mapping[str, Any],
                    prize: Mapping[str, Any],
                    now: float) -> dict[str, Any]:
    """Итог цепочки: максимум ходов; при равенстве — кто раньше
    достиг финального максимума (меньший seq последнего хода).
    Тупик словаря и таймаут дают одинаковый подсчёт; без ходов —
    победителя нет."""
    none = {"winners": [], "reason": "no_winner", "payout": None,
            "detail": "нет ходов"}
    try:
        state = state_from_config(config or {}, actions or {})
    except Exception:
        logger.exception("word_chain outcome rebuild failed")
        return none
    if not state.moves:
        return none
    scores = state.scores
    top = max(scores.values())
    leaders = [uid for uid, n in scores.items() if n == top]
    last_seq: dict[int, int] = {}
    counts: Counter[int] = Counter()
    for m in state.moves:
        counts[m.user_id] += 1
        if counts[m.user_id] == scores[m.user_id]:
            last_seq[m.user_id] = m.seq
    winner = min(leaders, key=lambda uid: (last_seq.get(uid, 10**9),
                                           uid))
    reason = "dead_end" if state.is_dead_end else "time_up"
    return {
        "winners": [winner],
        "reason": reason,
        "payout": _payout(prize),
        "detail": f"рекорд: {top}",
        "stats": {
            "moves": len(state.moves),
            "players": len(scores),
            "top_score": top,
        },
    }


def reveal(config: Mapping[str, Any]) -> str | None:
    """Стартовое слово цепочки — показывается только после
    завершения (итоговая цепочка живёт в actions, а reveal
    получает только config)."""
    start = normalize_word((config or {}).get("start_word"))
    return f"Стартовое слово: {start}" if start else None


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Доп. строки финальной карточки (движение/игроки/рекорд)."""
    stats = (outcome or {}).get("stats") or {}
    out: list[str] = []
    if stats.get("moves") is not None:
        out.append(f"Ходов: {stats.get('moves')}")
    if stats.get("players") is not None:
        out.append(f"Игроков: {stats.get('players')}")
    if stats.get("top_score") is not None:
        out.append(f"Рекорд: {stats.get('top_score')}")
    cat = str((config or {}).get("start_category") or "").strip()
    diff = str((config or {}).get("start_difficulty") or "").strip()
    if cat:
        out.append(f"Старт: {cat}")
    if diff:
        out.append(f"Сложность старта: {diff}")
    return out[:8]


def seed_fingerprint(entry: Mapping[str, Any]) -> str:
    """Стабильный fingerprint записи (id+word+difficulty)."""
    raw = "|".join(str(entry.get(k) or "") for k in
                   ("id", "word", "difficulty"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


SPEC = GameSpec(
    game_id=GAME_ID,
    title=TITLE,
    category=CATEGORY,
    duration=DURATION,
    input_mode=InputMode.SERIAL_MOVES,
    difficulty="medium",
    ui=UiSpec(
        icon="🔗",
        title=TITLE,
        accent=0x58D68D,
        rule=("Существительное на последнюю пригодную букву "
              "предыдущего слова."),
        chat_hint=("Пишите одно слово в чат — цепочка "
                   "продолжается! ь/ъ/ы пропускаются, ё=е."),
    ),
    catalog=CatalogSpec(
        validate=validate_catalog,
        bundled=bundled_catalog,
        bundled_version=bundled_version,
        entry_fields=("word", "category"),
        required_fields=("word", "category"),
        locale=LOCALE,
    ),
    make_config=make_config,
    public_payload=public_payload,
    validate_action=validate_action,
    compute_outcome=compute_outcome,
    reveal=reveal,
    attempt_shaped=attempt_shaped,
    result_extra=result_extra,
    seed_fingerprint=seed_fingerprint,
)

register(SPEC)
