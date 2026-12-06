"""outline_quiz — «Угадай страну по контуру» (contract v1).

Chat-first-correct: движок прикладывает к карточке bundled PNG-
силуэт страны (MediaSpec), игроки 30 секунд называют государство
обычными сообщениями; побеждает первый точный ответ. Slowmode 5 c —
обязательная часть ``chat_first_correct``.

Каталог ``content/events/outline_quiz.json`` — 187 sovereign/homepart
стран Natural Earth 1:50m (public domain); медиа —
``content/events/media/outline_quiz/`` (opaque sha256-имена,
manifest + sha256). Ответ/алиасы живут только в ``config`` и
раскрываются через ``reveal`` после завершения.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from services.event_types import (
    ActionContext, ActionVerdict, CatalogSpec, GameSpec, InputMode,
    MediaSpec, UiSpec, register)

GAME_ID = "outline_quiz"
TITLE = "Угадай страну по контуру"
CATEGORY = "География"
DURATION = 30.0
SCHEMA_VERSION = 1
CATALOG_PATH = (Path(__file__).resolve().parents[2]
                / "content" / "events" / "outline_quiz.json")
MEDIA_MANIFEST = "content/events/media/outline_quiz/manifest.json"

DIFFICULTIES = ("easy", "medium", "hard")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,80}$")
_ASSET_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,80}$")
_ATTEMPT_RE = re.compile(
    r"^[^\W\d_]+(?:[ .'’\-–—&]+[^\W\d_]+)*\.?$", re.UNICODE)
_UNSAFE = ("<@", "@everyone", "@here", "```")
_SCHEMA_KEYS = {"schema_version", "content_version", "locale", "game",
                "entries"}


def _fold_char(ch: str) -> str:
    """Латинские диакритики → ASCII; кириллицу не трогаем."""
    if ch.isascii():
        return ch
    name = unicodedata.name(ch, "")
    if name.startswith("CYRILLIC"):
        return ch
    dec = unicodedata.normalize("NFKD", ch)
    out = "".join(c for c in dec if not unicodedata.combining(c))
    return out if out.isascii() else ch


def normalize(text: Any) -> str:
    """NFC + casefold + ё→е; любой не-алфанум → пробел.

    Латинские диакритики сворачиваются (ô→o, ã→a), кириллица
    сохраняется; «Кот-д’Ивуар» и «Côte d'Ivoire» нормализуются
    предсказуемо для exact-match."""
    t = unicodedata.normalize("NFC", str(text or ""))
    t = t.strip().lower().replace("ё", "е")
    out = []
    for ch in t:
        if ch.isalnum():
            out.append(_fold_char(ch))
        else:
            out.append(" ")
    return " ".join("".join(out).split())


def answer_matches(text: str, accepted: Any) -> bool:
    n = normalize(text)
    if not n or not isinstance(accepted, (list, tuple)):
        return False
    return any(n == normalize(a) for a in accepted)


def attempt_shaped(text: str) -> bool:
    """Строка похожа на название страны: буквы RU/EN/KK через
    пробелы/дефисы/апострофы/&, ≤100 символов, без цифр/эмодзи."""
    t = (text or "").strip()
    return 0 < len(t) <= 100 and bool(_ATTEMPT_RE.match(t))


def _safe_text(value: Any, max_len: int = 160) -> bool:
    return (isinstance(value, str) and 0 < len(value.strip()) <= max_len
            and not any(x in value for x in _UNSAFE))


def _media_ref(entry: Mapping[str, Any]) -> str | None:
    media = entry.get("media")
    if not isinstance(media, dict):
        return None
    aid = media.get("outline")
    return str(aid) if isinstance(aid, str) and aid else None


def validate_catalog(data: Any) -> list[str]:
    """Чистая валидация pseudo/bundled каталога ([] = валиден).

    Файлы/манифест здесь не проверяются — это event_media.
    verify_entry_assets на prepare."""
    if not isinstance(data, dict):
        return ["catalog is not an object"]
    errors: list[str] = []
    if not _SCHEMA_KEYS <= set(data):
        errors.append("catalog: missing root keys")
    if data.get("game") != GAME_ID:
        errors.append(f"catalog: game mismatch {data.get('game')!r}")
    if data.get("locale") != "ru":
        errors.append("catalog: locale must be 'ru'")
    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append("catalog: schema_version must be 1")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"].strip():
        errors.append("catalog: invalid content_version")
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        return errors + ["catalog: entries must be a non-empty list"]

    seen_ids: set[str] = set()
    seen_assets: set[str] = set()
    seen_answers: dict[str, str] = {}
    seen_accepted: dict[str, str] = {}
    for i, e in enumerate(entries):
        tag = f"entries[{i}]"
        if not isinstance(e, dict):
            errors.append(f"{tag}: not an object")
            continue
        eid = e.get("id")
        if not isinstance(eid, str) or not _ID_RE.match(eid):
            errors.append(f"{tag}: invalid id")
        elif eid in seen_ids:
            errors.append(f"{tag}: duplicate id")
        else:
            seen_ids.add(eid)
            tag = eid

        if type(e.get("enabled")) is not bool:
            errors.append(f"{tag}: enabled must be bool")
        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(f"{tag}: invalid difficulty")
        if not isinstance(e.get("category"), str) \
                or not e.get("category", "").strip():
            errors.append(f"{tag}: category must be non-empty str")

        answer = e.get("answer")
        accepted = e.get("accepted")
        if not _safe_text(answer):
            errors.append(f"{tag}: invalid answer")
        if not isinstance(accepted, list) or not 1 <= len(accepted) <= 20 \
                or any(not _safe_text(a) for a in accepted):
            errors.append(f"{tag}: invalid accepted")
        elif isinstance(answer, str):
            norms = [normalize(a) for a in accepted]
            if len(set(norms)) != len(norms):
                errors.append(f"{tag}: duplicate accepted")
            if norms and norms[0] != normalize(answer):
                errors.append(f"{tag}: accepted[0] must equal answer")
            for a, na in zip(accepted, norms):
                if na in seen_accepted and seen_accepted[na] != eid:
                    errors.append(
                        f"{tag}: accepted {a!r} shared with "
                        f"{seen_accepted[na]!r}")
                else:
                    seen_accepted[na] = str(eid)
            na = normalize(answer)
            if na in seen_answers and seen_answers[na] != eid:
                errors.append(f"{tag}: answer shared with "
                              f"{seen_answers[na]!r}")
            seen_answers[na] = str(eid)

        aid = _media_ref(e)
        if aid is None:
            errors.append(f"{tag}: media.outline asset_id required")
        elif not _ASSET_RE.match(aid):
            errors.append(f"{tag}: media.outline bad asset_id")
        elif aid in seen_assets:
            errors.append(f"{tag}: duplicate media asset")
        else:
            seen_assets.add(aid)
    return errors


def _catalog_file():
    from importlib import resources
    try:
        return resources.files("content.events").joinpath(
            "outline_quiz.json").open("r", encoding="utf-8")
    except (ImportError, OSError, ValueError):
        p = Path(__file__).resolve().parents[2] / "content" / "events" \
            / "outline_quiz.json"
        return p.open("r", encoding="utf-8")


@lru_cache(maxsize=1)
def _load_bundled() -> dict[str, Any] | None:
    try:
        with _catalog_file() as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return None
        if validate_catalog(data):
            return None
        return data
    except Exception:
        return None


def bundled_catalog() -> dict[str, Any] | None:
    return _load_bundled()


def bundled_version() -> str:
    data = bundled_catalog()
    return str((data or {}).get("content_version") or "")


# ------------------------------------------------------------- hooks

def _payout(prize: Mapping[str, Any]) -> int | None:
    if (prize or {}).get("type") == "item":
        return None
    try:
        return int((prize or {}).get("amount") or 0)
    except (TypeError, ValueError):
        return 0


def make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                rng, *, content: Mapping[str, Any] | None = None
                ) -> dict[str, Any]:
    """Скрытая конфигурация: ответ + алиасы + media asset_id."""
    if not isinstance(content, Mapping):
        return None
    aid = _media_ref(content)
    if aid is None or not _ASSET_RE.match(aid):
        return None
    accepted = [str(x) for x in content.get("accepted") or []]
    answer = str(content.get("answer") or "").strip()
    if not answer or not accepted:
        return None
    keys = sorted({normalize(a) for a in accepted if normalize(a)})
    if normalize(answer) not in keys:
        keys.append(normalize(answer))
    return {
        "answer_mode": "chat",
        "content_id": str(content.get("id") or ""),
        "content_difficulty": str(content.get("difficulty") or ""),
        "content_category": str(content.get("category") or ""),
        "answer": answer,
        "accepted": accepted,
        "answer_keys": keys,
        "media": {"outline": aid},
    }


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная карточка: только текст/регион — без ответа и media-id."""
    cat = str(config.get("content_category") or "").strip()
    return {
        "puzzle": "На изображении — контур государства. "
                  "Назовите его в чат.",
        "hint": f"Регион: {cat}" if cat else None,
        "status": "Приём ответов",
    }


def validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """chat_first_correct: первый точный ответ → winner+finish."""
    if ctx.kind != "chat":
        return None
    actions = ctx.actions or {}
    if actions.get("winner") is not None:
        return None
    cfg = ctx.config or {}
    keys = cfg.get("answer_keys")
    text = ctx.text or ""
    n = normalize(text)
    if not n:
        return None
    if isinstance(keys, (list, tuple, set)):
        if n not in set(keys):
            return None
    elif not answer_matches(text, cfg.get("accepted") or []):
        return None
    return ActionVerdict(
        ok=True,
        patch={"winner": int(ctx.user_id), "winner_ts": float(ctx.now)},
        must_absent=("winner",),
        finish="correct_answer",
        refresh=False,
    )


def compute_outcome(config: Mapping[str, Any],
                    actions: Mapping[str, Any],
                    prize: Mapping[str, Any], now) -> dict[str, Any]:
    """Детерминированный итог по атомарному снимку actions."""
    w = (actions or {}).get("winner")
    if w is None:
        return {"winners": [], "reason": "timeout", "payout": None,
                "detail": "никто не назвал страну"}
    try:
        uid = int(w)
    except (TypeError, ValueError):
        return {"winners": [], "reason": "no_winner", "payout": None,
                "detail": "битый winner"}
    return {"winners": [uid], "reason": "correct_answer",
            "payout": _payout(prize), "detail": "первый точный ответ"}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Ответ для финальной карточки — только после завершения."""
    answer = str((config or {}).get("answer") or "").strip()
    return answer or None


def seed_fingerprint(entry: Mapping[str, Any]) -> str:
    raw = "|".join(str(entry.get(k) or "")
                   for k in ("id", "answer", "media"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


CATALOG = CatalogSpec(
    validate=validate_catalog,
    bundled=bundled_catalog,
    bundled_version=bundled_version,
    entry_fields=("answer", "accepted", "media"),
    required_fields=("answer", "accepted", "media"),
    locale="ru",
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
        icon="🗺️",
        title=TITLE,
        accent=0x2980B9,
        rule="Первый правильный ответ в чат забирает приз.",
        chat_hint="Напишите название страны (RU / EN)."),
    catalog=CATALOG,
    media=MediaSpec(
        manifest=MEDIA_MANIFEST,
        max_asset_bytes=2_000_000,
    ),
    item_prize=True,
    slowmode=True,
    make_config=make_config,
    public_payload=public_payload,
    validate_action=validate_action,
    compute_outcome=compute_outcome,
    reveal=reveal,
    attempt_shaped=attempt_shaped,
    seed_fingerprint=seed_fingerprint,
)

register(SPEC)
