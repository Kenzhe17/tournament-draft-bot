"""movie_frame — «Угадай фильм по кадру» (EVENT EXTENSION CONTRACT v1).

Категория «Кино»: один кадр полнометражного фильма, 30 секунд,
первый точный ответ в чат. Каталог и media-манифест bundled
(``content/events/movie_frame.json`` + ``content/events/media/
movie_frame/``); тип выключен по умолчанию до rollout через
``events.extension_enabled_types``.

Все хуки чистые: без Discord/PG/сети и без чтения файлов при
импорте. Ответы — только проверенные алиасы (RU/EN/KK при
наличии), без fuzzy/substring; каждый публичный prompt содержит
год, чтобы ремейки/продолжения/одноимённые фильмы различались.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from services.event_types import (
    ActionContext,
    ActionVerdict,
    CatalogSpec,
    GameSpec,
    InputMode,
    MediaSpec,
    UiSpec,
    register,
)

GAME_ID = "movie_frame"
TITLE = "Угадай фильм по кадру"
CATEGORY = "Кино"
LOCALE = "ru"
DURATION = 30.0
SCHEMA_VERSION = 1
CONTENT_VERSION = "2.0.0"

GENRES = {
    "drama", "comedy", "action", "adventure", "horror", "sci-fi",
    "western", "thriller", "mystery", "romance", "war", "fantasy",
    "crime", "noir", "musical", "epic", "satire", "monster",
}
GENRE_LABELS = {
    "drama": "Драма", "comedy": "Комедия", "action": "Боевик",
    "adventure": "Приключения", "horror": "Ужасы", "sci-fi": "Фантастика",
    "western": "Вестерн", "thriller": "Триллер", "mystery": "Детектив",
    "romance": "Мелодрама", "war": "Военное кино", "fantasy": "Фэнтези",
    "crime": "Криминал", "noir": "Нуар", "musical": "Мюзикл",
    "epic": "Эпик", "satire": "Сатира", "monster": "Монстры",
}
DIFFICULTIES = ("easy", "medium", "hard")
# Launch catalog is exactly 30 tasks / 30 works (KZ edition reset);
# the floor stays lower so curated daily updates remain "ready".
MIN_TASKS = 15
MIN_FILMS = 10

_DASHES = str.maketrans({"–": "-", "—": "-", "‑": "-", "−": "-", "‐": "-"})
_UNSAFE = ("<@", "@everyone", "@here", "```")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{7,80}$")
_FILM_RE = re.compile(r"^film_[a-f0-9]{16}$")
_ASSET_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,80}$")
_MAX_TEXT = 500


def normalize(value: str) -> str:
    """NFKC/casefold, ё→е, безопасная пунктуация → пробелы.

    Кириллица и латиница НЕ транслитерируются: кросс-скриптовое
    совпадение возможно только через явный проверенный alias.
    Значимые числа и части названия сохраняются."""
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
    return isinstance(value, int) and not isinstance(value, bool) and 1888 <= value <= 2035


def _media_ref(entry: Mapping[str, Any]) -> str | None:
    media = entry.get("media")
    if not isinstance(media, dict):
        return None
    aid = media.get("frame")
    return str(aid) if isinstance(aid, str) and aid else None


def validate_catalog(data: Any) -> list[str]:
    """Чистая структурная валидация pseudo-каталога/ bundled JSON.

    Не проверяет файлы/манифест (это event_media.verify_entry_assets
    и resolve на prepare) и не требует минимальный объём — единичная
    запись через Control Center валидна сама по себе."""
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
    seen_assets: set[str] = set()
    films: dict[str, dict[str, Any]] = {}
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
        genre = e.get("genre")
        if genre not in GENRES:
            errors.append(tag + ": invalid genre")
        elif e.get("category") != GENRE_LABELS.get(genre):
            errors.append(tag + ": category must match genre label")
        if not _is_year(e.get("year")):
            errors.append(tag + ": invalid year")
        if not _safe_text(e.get("original_title"), 200):
            errors.append(tag + ": invalid original_title")

        answer = e.get("answer")
        accepted = e.get("accepted")
        prompt = e.get("prompt")
        if not isinstance(answer, str) or not 1 <= len(answer.strip()) <= 140:
            errors.append(tag + ": invalid answer")
        if not isinstance(prompt, str) or not 10 <= len(prompt.strip()) <= 300:
            errors.append(tag + ": invalid prompt")
        elif not _safe_text(prompt, 300):
            errors.append(tag + ": unsafe prompt")
        if not isinstance(accepted, list) or not 1 <= len(accepted) <= 30 \
                or any(not isinstance(a, str) or not 1 <= len(a.strip()) <= 140 for a in accepted):
            errors.append(tag + ": invalid accepted")
        else:
            norms = [normalize(a) for a in accepted]
            if len(set(norms)) != len(norms):
                errors.append(tag + ": duplicate accepted")
            if norms[0] != normalize(answer):
                errors.append(tag + ": accepted[0] must equal answer")
            if any(any(x in a for x in _UNSAFE) for a in accepted):
                errors.append(tag + ": unsafe answer alias")
        if isinstance(prompt, str) and isinstance(accepted, list):
            np = normalize(prompt)
            for a in accepted:
                na = normalize(a)
                if na and na in np:
                    errors.append(tag + ": prompt contains answer/alias")
                    break
            if _is_year(e.get("year")) and str(e["year"]) not in prompt:
                errors.append(tag + ": prompt must contain year")
        if not _safe_text(e.get("explanation"), 500):
            errors.append(tag + ": invalid explanation")

        film_key = e.get("film_key")
        if not isinstance(film_key, str) or not _FILM_RE.match(film_key):
            errors.append(tag + ": invalid film_key")
        else:
            prev = films.setdefault(film_key, {
                "answer": answer, "year": e.get("year"),
                "original_title": e.get("original_title")})
            if prev.get("answer") != answer or prev.get("year") != e.get("year") \
                    or prev.get("original_title") != e.get("original_title"):
                errors.append(tag + ": film_key metadata mismatch")

        aid = _media_ref(e)
        if aid is None:
            errors.append(tag + ": media.frame asset_id required")
        elif not _ASSET_RE.match(aid):
            errors.append(tag + ": media.frame bad asset_id")
        elif aid in seen_assets:
            errors.append(tag + ": duplicate media asset")
        else:
            seen_assets.add(aid)

        for field in ("source_label", "license_label", "credit"):
            if field in e and e.get(field) is not None \
                    and not _safe_text(e.get(field), 300):
                errors.append(tag + f": invalid {field}")
    return errors


def _catalog_file():
    from importlib import resources
    try:
        return resources.files("content.events").joinpath("movie_frame.json").open("r", encoding="utf-8")
    except (ImportError, OSError, ValueError):
        import pathlib
        p = pathlib.Path(__file__).resolve().parents[2] / "content" / "events" / "movie_frame.json"
        return p.open("r", encoding="utf-8")


def _load_bundled() -> dict[str, Any] | None:
    try:
        with _catalog_file() as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (ImportError, OSError, ValueError):
        return None


@lru_cache(maxsize=1)
def bundled_catalog() -> dict[str, Any] | None:
    data = _load_bundled()
    if data is None:
        return None
    errors = validate_catalog(data)
    if errors:
        return None
    return data


def bundled_version() -> str:
    data = bundled_catalog()
    return str((data or {}).get("content_version") or "")


def catalog_stats(data: Mapping[str, Any] | None) -> dict[str, Any]:
    entries = [e for e in (data or {}).get("entries") or [] if isinstance(e, dict)]
    films = {e.get("film_key") for e in entries if e.get("film_key")}
    by_diff = {d: 0 for d in DIFFICULTIES}
    by_genre: dict[str, int] = {}
    decades: dict[str, int] = {}
    for e in entries:
        d = e.get("difficulty")
        if d in by_diff:
            by_diff[d] += 1
        g = e.get("genre")
        if g:
            by_genre[g] = by_genre.get(g, 0) + 1
        y = e.get("year")
        if _is_year(y):
            dec = f"{(y // 10) * 10}s"
            decades[dec] = decades.get(dec, 0) + 1
    return {"tasks": len(entries), "films": len(films),
            "by_difficulty": by_diff, "by_genre": by_genre,
            "by_decade": dict(sorted(decades.items()))}


def is_ready(data: Mapping[str, Any] | None) -> bool:
    s = catalog_stats(data)
    return s["tasks"] >= MIN_TASKS and s["films"] >= MIN_FILMS


def content_fingerprint(entry: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        f"{entry.get('id')}:{_media_ref(entry)}:{entry.get('answer')}".encode()
    ).hexdigest()[:16]


def make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                rng, *, content: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Скрытая конфигурация события (секреты — answer/accepted)."""
    if not isinstance(content, Mapping):
        raise TypeError("movie_frame requires content entry")
    aid = _media_ref(content)
    if aid is None:
        raise ValueError("movie_frame entry missing media.frame")
    accepted = [str(x) for x in content.get("accepted") or []]
    if not accepted:
        raise ValueError("movie_frame entry missing accepted")
    return {
        "answer_mode": "chat",
        "content_id": str(content.get("id") or ""),
        "content_fingerprint": content_fingerprint(content),
        "content_difficulty": str(content.get("difficulty") or ""),
        "content_category": str(content.get("category") or ""),
        "film_key": str(content.get("film_key") or ""),
        "prompt": str(content.get("prompt") or ""),
        "year": int(content.get("year") or 0),
        "original_title": str(content.get("original_title") or ""),
        "answer": str(content.get("answer") or ""),
        "accepted": accepted,
        "explanation": str(content.get("explanation") or ""),
        "source_label": str(content.get("source_label") or "Wikimedia Commons"),
        "license_label": str(content.get("license_label") or ""),
        "credit": str(content.get("credit") or ""),
        # Единственный контрактный источник asset_id для engine.
        "media": {"frame": aid},
    }


def public_payload(config: Mapping[str, Any], *, now: float | None = None,
                   start_ts: float | None = None) -> dict[str, Any]:
    """Публичная карточка: только prompt/подсказка, без ответа и media-id."""
    prompt = str(config.get("prompt") or "")
    if not prompt:
        return {}
    return {
        "puzzle": prompt,
        "hint": "Кадр приложен к сообщению. Назовите фильм в чат.",
    }


def validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """chat_first_correct: первый точный ответ → winner+finish."""
    if ctx.kind != "chat":
        return None
    config = ctx.config or {}
    if "winner" in (ctx.actions or {}):
        return None
    text = ctx.text or ""
    if not answer_matches(text, list(config.get("accepted") or [])):
        return None  # неверные попытки молча игнорируются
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
        return {"winners": [], "reason": "no_winner", "payout": None,
                "detail": "никто не назвал фильм"}
    uid = int(w)
    payout = None if prize.get("type") == "item" else int(prize.get("amount") or 0)
    return {"winners": [uid], "reason": "correct_answer",
            "payout": payout, "detail": "первый точный ответ"}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Ответ для финальной карточки — только после завершения."""
    answer = str(config.get("answer") or "").strip()
    if not answer:
        return None
    year = config.get("year")
    original = str(config.get("original_title") or "").strip()
    base = f"{answer} ({year})" if _is_year(year) else answer
    if original and normalize(original) != normalize(answer):
        return f"{base} — {original}"
    return base


def result_extra(config: Mapping[str, Any], outcome: Mapping[str, Any]) -> list[str]:
    """Строки финала: источник/лицензия/кредит медиа (после reveal)."""
    out = []
    src = str(config.get("source_label") or "").strip()
    lic = str(config.get("license_label") or "").strip()
    credit = str(config.get("credit") or "").strip()
    if src:
        out.append(f"Источник кадра: {src}")
    if lic:
        out.append(f"Лицензия: {lic}")
    if credit:
        out.append(f"Кредит: {credit}")
    return out[:3]


def attempt_shaped(text: str) -> bool:
    t = (text or "").strip()
    return 0 < len(t) <= 200


CATALOG = CatalogSpec(
    validate=validate_catalog,
    bundled=bundled_catalog,
    bundled_version=bundled_version,
    entry_fields=(
        "prompt", "answer", "accepted", "explanation", "year",
        "original_title", "genre", "media", "source_label",
        "license_label", "credit",
    ),
    required_fields=("prompt", "answer", "accepted", "year",
                     "original_title", "media"),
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
        icon="🎬",
        title=TITLE,
        accent=0x8E44AD,
        rule="Кадр из фильма — назовите его в чат. Первый точный ответ побеждает.",
        chat_hint="Пишите ответ обычным сообщением: точное название фильма.",
    ),
    catalog=CATALOG,
    media=MediaSpec(
        manifest="content/events/media/movie_frame/manifest.json",
        max_asset_bytes=2_500_000,
    ),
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
