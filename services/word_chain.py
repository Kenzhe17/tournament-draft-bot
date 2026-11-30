"""Цепочка слов — автономный модуль Spontaneous Event ``word_chain``.

Механика: 45 секунд, коллективная цепочка существительных, победитель —
по наибольшему числу валидных ходов. Модуль не зависит от Discord/PG:
сериализуемое состояние лежит в ``actions`` события, а атомарность
обеспечивается уникальными ключами ``wc:m:<seq>`` / ``wc:msg:<id>`` и
``must_absent``-гардами ``event_store.patch_actions``.

Правила букв:
- ё приводится к е (NFKC + casefold);
- завершающие ``ь``, ``ъ``, ``ы`` пропускаются до последней
  пригодной буквы (``весы`` → требуется ``с``);
- иначе требуется строго первая буква нормализованного слова.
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
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

GAME_ID = "word_chain"
TITLE = "Цепочка слов"
DURATION_SECONDS = 45
RULES_VERSION = 1
MIN_DICTIONARY_WORDS = 3000
MOVE_PREFIX = "wc:m:"
MESSAGE_PREFIX = "wc:msg:"
TRAILING_SKIP = "ьыъ"
_WORD_RE = re.compile(r"^[а-я]+$")
_ID_RE = re.compile(r"^wc_[a-f0-9]{16}$")
DIFFICULTIES = ("easy", "medium", "hard")
DEFAULT_DIFFICULTY_WEIGHTS = {"easy": 40, "medium": 45, "hard": 15}
MIN_MOVE_INTERVAL_S = 1.0
MAX_CHAIN_MOVES = 60
CATALOG_PATH = (
    Path(__file__).resolve().parents[1]
    / "content" / "events" / "word_chain_ru.json"
)


class CatalogValidationError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors[:20]))
        self.errors = errors


# ------------------------------------------------------------------
# Каталог словаря
# ------------------------------------------------------------------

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


def validate_catalog(data: Any, *, min_entries: int = 1) -> list[str]:
    """Структурная проверка bundled/рабочего каталога словаря."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["catalog is not an object"]
    for key in ("schema_version", "content_version", "locale", "game",
                "entries"):
        if key not in data:
            errors.append(f"missing root key {key}")
    if data.get("game") != GAME_ID:
        errors.append(f"game mismatch: {data.get('game')!r}")
    if data.get("locale") != "ru":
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


def _import_file(filename: str):
    from importlib import resources
    try:
        return resources.files("content.events").joinpath(filename).open(
            "r", encoding="utf-8")
    except (ModuleNotFoundError, FileNotFoundError, TypeError):
        return CATALOG_PATH.open("r", encoding="utf-8")


@lru_cache(maxsize=1)
def bundled_catalog() -> dict[str, Any] | None:
    """Bundled RU-словарь или None при ошибке/невалидности."""
    try:
        with _import_file(CATALOG_PATH.name) as fh:
            data = json.load(fh)
    except Exception:
        logger.exception("word_chain catalog load failed")
        return None
    errors = validate_catalog(data, min_entries=MIN_DICTIONARY_WORDS)
    if errors:
        logger.error("word_chain catalog invalid: %s", errors[:10])
        return None
    return data


def bundled_entries() -> list[dict[str, Any]]:
    data = bundled_catalog() or {}
    return [dict(e) for e in data.get("entries") or []
            if isinstance(e, dict)]


def bundled_version() -> str:
    return str((bundled_catalog() or {}).get("content_version") or "")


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
    """Enabled-записи минус отключённые Control Center категории."""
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


# ------------------------------------------------------------------
# Состояние цепочки и сериализация в actions
# ------------------------------------------------------------------

@dataclass(frozen=True)
class ChainMove:
    seq: int
    user_id: int
    word: str
    message_id: int | None
    ts: float

    def to_dict(self) -> dict[str, Any]:
        return {"seq": self.seq, "user_id": self.user_id,
                "word": self.word, "message_id": self.message_id,
                "ts": self.ts}

    @classmethod
    def from_dict(cls, seq: int, data: Any) -> ChainMove | None:
        if not isinstance(data, dict):
            return None
        try:
            uid = int(data.get("user_id"))
            word = normalize_word(data.get("word"))
            mid = data.get("message_id")
            message_id = int(mid) if mid is not None else None
            ts = float(data.get("ts") or 0.0)
        except (TypeError, ValueError):
            return None
        if word is None or uid <= 0 or seq <= 0:
            return None
        return cls(seq=seq, user_id=uid, word=word,
                   message_id=message_id, ts=ts)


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
    def used_message_ids(self) -> frozenset[int]:
        return frozenset(m.message_id for m in self.moves
                         if m.message_id is not None)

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

    def public_state(self, *, recent_limit: int = 5) -> dict[str, Any]:
        """Публичный снимок для карточки: без словаря/конфига."""
        return {
            "required_letter": self.required_letter,
            "last_word": self.last_word,
            "move_count": len(self.moves),
            "player_count": len(self.scores),
            "leaderboard": self.leaderboard(limit=5),
            "recent_words": [m.word for m in self.moves[-recent_limit:]],
            "dead_end": self.is_dead_end,
        }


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


def initial_state(dictionary: WordChainDictionary,
                  start_word: str) -> WordChainState:
    word = normalize_word(start_word)
    if word is None or word not in dictionary.words:
        raise ValueError(f"invalid start word {start_word!r}")
    return WordChainState(dictionary=dictionary, start_word=word)


def state_from_config(config: Mapping[str, Any],
                      actions: Mapping[str, Any] | None = None
                      ) -> WordChainState:
    """Восстановить состояние из durable config+actions события."""
    words = config.get("allowed_words") or config.get("dictionary") or []
    if not isinstance(words, list):
        raise TypeError("word_chain config.allowed_words must be list")
    dictionary = WordChainDictionary(words)
    start = normalize_word(config.get("start_word"))
    if start is None or start not in dictionary.words:
        raise ValueError("word_chain config.start_word is invalid")
    moves = moves_from_actions(actions or {})
    _validate_move_history(dictionary, start, moves)
    return WordChainState(dictionary=dictionary, start_word=start,
                          moves=moves)


def _validate_move_history(
    dictionary: WordChainDictionary,
    start_word: str,
    moves: tuple[ChainMove, ...],
) -> None:
    """Fail closed на повреждённых/подменённых actions."""
    used = {start_word}
    used_messages: set[int] = set()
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
        if move.message_id is not None:
            if move.message_id in used_messages:
                raise ValueError("word_chain move repeats message_id")
            used_messages.add(move.message_id)
        used.add(move.word)
        last_word = move.word
        last_user = move.user_id


def dictionary_from_config(config: Mapping[str, Any]
                           ) -> WordChainDictionary:
    words = config.get("allowed_words") or config.get("dictionary") or []
    if not isinstance(words, list):
        raise TypeError("word_chain config.allowed_words must be list")
    return WordChainDictionary(words)


# ------------------------------------------------------------------
# Выбор стартового слова и конфиг события
# ------------------------------------------------------------------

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
                      and normalize_word(e.get("word")) in dictionary.words]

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


def make_config(
    catalog_data: Mapping[str, Any] | dict[str, Any] | None,
    rng: random.Random,
    *,
    settings: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Подготовить durable config события до публикации карточки.

    В config фиксируется снимок разрешённого словаря: изменение
    каталога/настроек категорий в середине игры не меняет правила.
    """
    entries = catalog_entries(catalog_data)
    settings = settings or {}
    disabled_categories = settings.get(
        "content_word_chain_disabled_categories")
    if not isinstance(disabled_categories, list):
        disabled_categories = settings.get(
            "word_chain_disabled_categories")
    eligible = selectable_entries(
        entries, disabled_categories=disabled_categories)
    if not eligible:
        return None
    try:
        dictionary = WordChainDictionary.from_entries(eligible)
    except ValueError:
        return None
    weights = settings.get("content_word_chain_difficulty_weights")
    if not isinstance(weights, dict):
        weights = settings.get("word_chain_difficulty_weights")
    start = choose_start_word(
        dictionary, rng, entries=eligible,
        difficulty_weights=weights if isinstance(weights, dict)
        else DEFAULT_DIFFICULTY_WEIGHTS)
    if start is None:
        return None
    return {
        "rules_version": RULES_VERSION,
        "start_word": start,
        "allowed_words": dictionary.snapshot(),
        "dictionary_fingerprint": dictionary.fingerprint(),
        "content_version": str(
            (catalog_data or {}).get("content_version") or ""),
        "answer_mode": "chat",
    }


# ------------------------------------------------------------------
# Проверка хода и атомарный patch
# ------------------------------------------------------------------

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
    message_id: int | None = None,
    ts: float | None = None,
    now: float | None = None,
    min_interval_s: float = MIN_MOVE_INTERVAL_S,
    max_moves: int = MAX_CHAIN_MOVES,
) -> MoveResult:
    """Проверить один ход. Чистая функция: без I/O и без мутаций.

    Принятый ход возвращает ``patch`` для одного PG-merge и
    ``absent_keys`` для must_absent-гарда. Повторный вызов на том
    же state даст тот же seq — конкурентный patch будет отклонён
    БД, после чего обработчик обязан перечитать actions.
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
    if message_id is not None and int(message_id) in state.used_message_ids:
        return MoveResult(False, "duplicate_message")
    if len(state.moves) >= max_moves:
        return MoveResult(False, "move_limit")
    now = time.time() if now is None else float(now)
    ts = now if ts is None else float(ts)
    if state.moves:
        elapsed = max(0.0, now - state.moves[-1].ts)
        if elapsed < min_interval_s:
            return MoveResult(False, "too_fast")
    seq = (max((m.seq for m in state.moves), default=0) + 1)
    move = ChainMove(seq=seq, user_id=int(user_id), word=word,
                     message_id=(int(message_id)
                                 if message_id is not None else None),
                     ts=ts)
    new_state = replace(state, moves=state.moves + (move,))
    patch: dict[str, Any] = {f"{MOVE_PREFIX}{seq}": move.to_dict()}
    absent = [f"{MOVE_PREFIX}{seq}"]
    if move.message_id is not None:
        key = f"{MESSAGE_PREFIX}{move.message_id}"
        patch[key] = 1
        absent.append(key)
    return MoveResult(True, "ok", state=new_state, move=move,
                      patch=patch, absent_keys=tuple(absent))


def compute_outcome(state: WordChainState,
                    *,
                    payout: int | None = None,
                    prize_type: str | None = None) -> dict[str, Any]:
    """Итог цепочки: максимум ходов; при равенстве — кто раньше
    достиг финального максимума (меньший seq последнего хода)."""
    none = {"winners": [], "reason": "no_winner", "payout": None,
            "detail": "нет ходов", "stats": {"moves": 0,
                                             "players": 0,
                                             "top_score": 0}}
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
    return {
        "winners": [winner],
        "reason": "most_moves",
        "payout": payout,
        "detail": f"рекорд: {top}",
        "stats": {
            "moves": len(state.moves),
            "players": len(scores),
            "top_score": top,
            "prize_type": prize_type,
        },
    }
