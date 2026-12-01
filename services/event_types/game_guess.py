"""game_guess — «Угадай видеоигру» (EVENT EXTENSION CONTRACT v1).

Категория «Игры»: текстовая подсказка (описание мира/механики,
при необходимости год/платформа/серия), 30 секунд, первый точный
ответ в чат побеждает. Каталог — ``content/events/game_guess.json``
(bundled, CatalogSpec). Медиа не bundled: ТЗ разрешает текстовое
описание, а лицензионные скриншоты/кадры интерфейса — отдельный
контентный трек; никаких фиктивных изображений.

Все хуки чистые: без Discord/PG/сети и без чтения файлов при
импорте. Ответ — только точное название игры после нормализации
(без fuzzy/substring); секреты живут в ``config`` и раскрываются
через ``reveal``/``result_extra`` после завершения.
"""

from __future__ import annotations

import json
import re
import unicodedata
from functools import cache
from pathlib import Path
from typing import Any, Mapping

from services.event_types import (
    ActionContext,
    ActionVerdict,
    CatalogSpec,
    GameSpec,
    InputMode,
    UiSpec,
    register,
)

GAME_ID = "game_guess"
TITLE = "Угадай видеоигру"
CATEGORY = "Игры"
LOCALE = "ru"
DURATION = 30.0
SCHEMA_VERSION = 1
MIN_TASKS = 200
MIN_GAMES = 100

DIFFICULTIES = ("easy", "medium", "hard")
CATEGORIES = (
    "Экшен", "Приключения", "RPG", "Стратегия", "Шутер",
    "Головоломка", "Платформер", "Гонки", "Спорт", "Симулятор",
    "Хоррор", "Инди", "MMORPG", "Файтинг", "Пошаговая",
    "Песочница", "Выживание", "Визуальная новелла", "Метроидвания",
    "Музыка", "VR",
)
PLATFORMS = (
    "PC", "PlayStation", "Xbox", "Nintendo", "Mobile",
    "Multiplatform", "Console", "Arcade", "VR", "PC VR",
)

_DASHES = str.maketrans({"–": "-", "—": "-", "‑": "-", "−": "-", "‐": "-"})
_UNSAFE = ("<@", "@everyone", "@here", "```")
_ID_RE = re.compile(r"^gg_[a-z0-9][a-z0-9_]{2,70}$")
_GAME_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_]{1,70}$")
_MAX_TEXT = 700


def normalize(value: str) -> str:
    """NFKC/casefold, ё→е, безопасная пунктуация → пробелы.

    Кириллица и латиница НЕ транслитерируются: кросс-скриптовое
    совпадение возможно только через явный проверенный alias.
    """
    if not isinstance(value, str):
        return ""
    s = unicodedata.normalize("NFKC", value).casefold().strip().translate(_DASHES)
    s = s.replace("ё", "е")
    s = re.sub(r"\s+", " ", s)
    out = []
    for ch in s:
        if ch.isalnum() or ch == " ":
            out.append(ch)
        elif ch in "'’´`":
            continue
        else:
            out.append(" ")
    return " ".join("".join(out).split())


def answer_matches(text: str, accepted: list[str] | tuple[str, ...]) -> bool:
    """Точное совпадение нормализованной формы — без fuzzy."""
    n = normalize(text)
    return bool(n and any(n == normalize(a) for a in accepted))


def _safe_text(value: Any, max_len: int = _MAX_TEXT) -> bool:
    return (isinstance(value, str) and 0 < len(value.strip()) <= max_len
            and not any(x in value for x in _UNSAFE))


def _is_year(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1970 <= value <= 2035


def _entry_media(entry: Mapping[str, Any]) -> dict[str, str]:
    """game_guess v1 — text-only; media-слоты зарезервированы."""
    return {}


def _content_fingerprint(entry: Mapping[str, Any]) -> str:
    import hashlib
    raw = "|".join(str(entry.get(k) or "") for k in (
        "id", "game_key", "answer", "prompt", "year"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def validate_catalog(data: Any) -> list[str]:
    """Чистая структурная валидация pseudo-каталога/bundled JSON.

    Проверяет схему, уникальность game_key/answer/accepted между
    записями и отсутствие утечки ответа/алиасов в публичный prompt.
    Не проверяет минимальный объём (единичная запись через Control
    Center валидна сама по себе) и не читает файлы.
    """
    if not isinstance(data, dict):
        return ["catalog is not an object"]
    errors: list[str] = []
    if data.get("game") != GAME_ID or data.get("locale") != LOCALE \
            or data.get("schema_version") != SCHEMA_VERSION:
        errors.append("catalog: invalid game/locale/schema_version")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"]:
        errors.append("catalog: invalid content_version")
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        return errors + ["catalog: entries must be a non-empty list"]

    seen_ids: set[str] = set()
    seen_keys: set[str] = set()
    seen_answers: set[str] = set()
    global_acc: dict[str, str] = {}
    for i, e in enumerate(entries):
        tag = f"entries[{i}]"
        if not isinstance(e, dict):
            errors.append(tag + ": object required")
            continue
        eid = e.get("id")
        if not isinstance(eid, str) or not _ID_RE.match(eid):
            errors.append(tag + ": invalid id")
        elif eid in seen_ids:
            errors.append(tag + ": duplicate id")
        else:
            seen_ids.add(eid)
            tag = eid

        if type(e.get("enabled")) is not bool:
            errors.append(tag + ": enabled must be bool")
        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(tag + ": invalid difficulty")
        if e.get("category") not in CATEGORIES:
            errors.append(tag + ": invalid category")
        if not _is_year(e.get("year")):
            errors.append(tag + ": invalid year")
        platform = e.get("platform")
        if platform not in PLATFORMS:
            errors.append(tag + ": invalid platform")
        series = e.get("series")
        if not _safe_text(series, 120):
            errors.append(tag + ": invalid series")

        game_key = e.get("game_key")
        if not isinstance(game_key, str) or not _GAME_KEY_RE.match(game_key):
            errors.append(tag + ": invalid game_key")
        elif game_key in seen_keys:
            errors.append(tag + ": duplicate game_key")
        else:
            seen_keys.add(game_key)

        answer = e.get("answer")
        accepted = e.get("accepted")
        prompt = e.get("prompt")
        if not isinstance(answer, str) or not 1 <= len(answer.strip()) <= 140:
            errors.append(tag + ": invalid answer")
        else:
            na = normalize(answer)
            if na in seen_answers:
                errors.append(tag + ": duplicate canonical answer")
            seen_answers.add(na)
        if not isinstance(prompt, str) or not 20 <= len(prompt.strip()) <= 500:
            errors.append(tag + ": invalid prompt")
        elif not _safe_text(prompt, 500):
            errors.append(tag + ": unsafe prompt")
        if not isinstance(accepted, list) or not 1 <= len(accepted) <= 30 \
                or any(not isinstance(a, str) or not 1 <= len(a.strip()) <= 140 for a in accepted):
            errors.append(tag + ": invalid accepted")
        else:
            norms = [normalize(a) for a in accepted]
            if len(set(norms)) != len(norms):
                errors.append(tag + ": duplicate accepted")
            if isinstance(answer, str) and normalize(answer) != norms[0]:
                errors.append(tag + ": accepted[0] must equal answer")
            if any(any(x in a for x in _UNSAFE) for a in accepted):
                errors.append(tag + ": unsafe answer alias")
            for a, na in zip(accepted, norms):
                if not na or len(na) > 120:
                    errors.append(tag + ": bad accepted alias")
                    continue
                if na in global_acc and global_acc[na] != eid:
                    errors.append(
                        tag + f": accepted {a!r} shared with "
                        f"{global_acc[na]!r}")
                else:
                    global_acc[na] = str(eid)
        if isinstance(prompt, str) and isinstance(accepted, list):
            np = normalize(prompt)
            for a in accepted:
                na = normalize(a)
                if na and na in np:
                    errors.append(tag + ": prompt contains answer/alias")
                    break
        if not _safe_text(e.get("explanation"), 500):
            errors.append(tag + ": invalid explanation")
        refs = e.get("source_refs")
        if not isinstance(refs, list) or not refs \
                or any(not _safe_text(r, 300) for r in refs):
            errors.append(tag + ": invalid source_refs")
    return errors


def _catalog_file() -> Path:
    return Path(__file__).resolve().parents[2] / "content" / "events" / "game_guess.json"


@cache
def _load_bundled() -> dict[str, Any] | None:
    """Bundled-каталог (читается при вызове, не при импорте)."""
    try:
        from importlib import resources
        with resources.files("content.events") \
                .joinpath("game_guess.json").open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        pass
    try:
        data = json.loads(_catalog_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _bundled() -> dict[str, Any] | None:
    return _load_bundled()


def _bundled_version() -> str:
    data = _load_bundled() or {}
    return str(data.get("content_version") or "")


def catalog_stats(data: Mapping[str, Any] | None) -> dict[str, Any]:
    entries = [e for e in (data or {}).get("entries") or [] if isinstance(e, dict)]
    games = {e.get("game_key") for e in entries if e.get("game_key")}
    by_diff = {d: 0 for d in DIFFICULTIES}
    by_cat: dict[str, int] = {}
    by_platform: dict[str, int] = {}
    for e in entries:
        d = e.get("difficulty")
        if d in by_diff:
            by_diff[d] += 1
        c = e.get("category")
        if c:
            by_cat[c] = by_cat.get(c, 0) + 1
        p = e.get("platform")
        if p:
            by_platform[p] = by_platform.get(p, 0) + 1
    return {"tasks": len(entries), "games": len(games),
            "by_difficulty": by_diff, "by_category": by_cat,
            "by_platform": by_platform}


def is_ready(data: Mapping[str, Any] | None) -> bool:
    s = catalog_stats(data)
    return s["tasks"] >= MIN_TASKS and s["games"] >= MIN_GAMES


# ------------------------------------------------------------- hooks


def _payout(prize: Mapping[str, Any]) -> int | None:
    if (prize or {}).get("type") == "item":
        return None
    try:
        return int((prize or {}).get("amount") or 0)
    except (TypeError, ValueError):
        return None


def make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                rng, *, content: Mapping[str, Any] | None = None
                ) -> dict[str, Any] | None:
    """Скрытая конфигурация события (секреты — answer/accepted)."""
    if not isinstance(content, Mapping):
        return None
    answer = content.get("answer")
    accepted = content.get("accepted")
    prompt = content.get("prompt")
    if not isinstance(answer, str) or not answer.strip() \
            or not isinstance(accepted, list) or not accepted \
            or not isinstance(prompt, str) or not prompt.strip():
        return None
    keys = sorted({normalize(a) for a in accepted if normalize(a)})
    if not keys or normalize(answer) not in keys:
        keys = sorted(set(keys) | {normalize(answer)})
    return {
        "game": GAME_ID,
        "answer_mode": "chat",
        "prize": dict(prize or {}),
        "content_id": str(content.get("id") or ""),
        "content_fingerprint": _content_fingerprint(content),
        "content_difficulty": str(content.get("difficulty") or ""),
        "content_category": str(content.get("category") or ""),
        "game_key": str(content.get("game_key") or ""),
        "prompt": prompt.strip(),
        "year": int(content.get("year") or 0),
        "platform": str(content.get("platform") or ""),
        "series": str(content.get("series") or ""),
        "answer": answer.strip(),
        "accepted": [str(a) for a in accepted],
        "answer_keys": keys,
        "explanation": str(content.get("explanation") or ""),
        "source_refs": [str(r) for r in content.get("source_refs") or []],
        "media": _entry_media(content),
    }


def public_payload(config: Mapping[str, Any], *, now: float | None = None,
                   start_ts: float | None = None) -> dict[str, Any]:
    """Публичная карточка: только prompt — без ответа/алиасов."""
    prompt = str(config.get("prompt") or "").strip()
    if not prompt:
        return {}
    return {
        "puzzle": prompt,
        "hint": "Назовите игру точным названием в чат.",
        "status": "Угадайте видеоигру!",
    }


def validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """chat_first_correct: первый точный ответ завершает игру."""
    if ctx.kind != "chat":
        return None
    actions = ctx.actions or {}
    if actions.get("winner") is not None:
        return None
    keys = ctx.config.get("answer_keys")
    if not isinstance(keys, (list, tuple, set)):
        keys = [normalize(a) for a in ctx.config.get("accepted") or []]
    n = normalize(ctx.text)
    if not n or n not in set(keys):
        return None
    return ActionVerdict(
        ok=True,
        patch={"winner": int(ctx.user_id), "winner_ts": float(ctx.now)},
        finish="correct_answer",
        refresh=False,
    )


def compute_outcome(config: Mapping[str, Any], actions: Mapping[str, Any],
                    prize: Mapping[str, Any], now: float) -> dict[str, Any]:
    """Детерминированный итог по атомарному снимку actions."""
    w = (actions or {}).get("winner")
    if w is None:
        return {"winners": [], "reason": "timeout", "payout": None,
                "detail": "никто не назвал игру"}
    try:
        uid = int(w)
    except (TypeError, ValueError):
        return {"winners": [], "reason": "no_winner", "payout": None,
                "detail": "битый winner"}
    return {"winners": [uid], "reason": "correct_answer",
            "payout": _payout(prize), "detail": "первый точный ответ"}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Ответ для финальной карточки — только после завершения."""
    answer = str(config.get("answer") or "").strip()
    if not answer:
        return None
    parts = [answer]
    year = config.get("year")
    platform = str(config.get("platform") or "").strip()
    if _is_year(year):
        parts.append(str(int(year)))
    if platform and platform != "Multiplatform":
        parts.append(platform)
    series = str(config.get("series") or "").strip()
    if series and series != "Standalone" and normalize(series) not in normalize(answer):
        parts.append(series)
    return " — ".join(parts[:1]) + (" (" + ", ".join(parts[1:]) + ")" if len(parts) > 1 else "")


def result_extra(config: Mapping[str, Any], outcome: Mapping[str, Any]) -> list[str]:
    """Строки финала: объяснение и источники (после reveal)."""
    out: list[str] = []
    expl = str(config.get("explanation") or "").strip()
    if expl:
        out.append(expl)
    refs = [str(r).strip() for r in config.get("source_refs") or [] if str(r).strip()]
    if refs:
        out.append("Источники: " + ", ".join(refs[:4]))
    return out[:3]


def attempt_shaped(text: str) -> bool:
    t = (text or "").strip()
    return 0 < len(t) <= 200


CATALOG = CatalogSpec(
    validate=validate_catalog,
    bundled=_bundled,
    bundled_version=_bundled_version,
    entry_fields=(
        "game_key", "prompt", "answer", "accepted", "year",
        "platform", "series", "explanation", "source_refs",
    ),
    required_fields=(
        "game_key", "prompt", "answer", "accepted", "year",
        "platform", "series", "explanation", "source_refs",
    ),
    locale=LOCALE,
)

SPEC = GameSpec(
    game_id=GAME_ID,
    title=TITLE,
    category=CATEGORY,
    duration=DURATION,
    input_mode=InputMode.CHAT_FIRST_CORRECT,
    difficulty="medium",
    version=1,
    actions=(),
    ui=UiSpec(
        icon="🎮",
        title=TITLE,
        accent=0x27AE60,
        rule="Подсказка описывает игру — назовите её точным названием в чат. Первый верный ответ побеждает.",
        chat_hint="Пишите название игры обычным сообщением: точное название, RU/EN.",
    ),
    catalog=CATALOG,
    media=None,
    item_prize=True,
    slowmode=True,
    make_config=make_config,
    public_payload=public_payload,
    validate_action=validate_action,
    compute_outcome=compute_outcome,
    reveal=reveal,
    attempt_shaped=attempt_shaped,
    result_extra=result_extra,
)

register(SPEC)
