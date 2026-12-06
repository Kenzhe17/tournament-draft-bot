"""geo_guess — «Угадай страну или город по фото» (contract v1).

Extension-игра EVENTS EXPANSION: chat_first_correct, 40 секунд,
slowmode 5 c. Каталог ``content/events/geo_guess.json`` хранит
150 мест (country/city, RU/EN/KK aliases); медиа — только
bundled ``content/events/media/geo_guess/`` с manifest.json.

Fail-closed: записи без licensed+verified asset остаются
``enabled=false``/``media_status=pending_license`` и не выбираются;
``make_config`` возвращает None для неготовой записи, а engine
дополнительно проверяет ``config["media"]`` через event_media.
"""
from __future__ import annotations

import json
import re
import unicodedata
from functools import cache
from pathlib import Path
from typing import Any, Mapping

from services.event_types import (
    ActionContext, ActionVerdict, CatalogSpec, GameSpec,
    InputMode, MediaSpec, UiSpec, register)

GAME_ID = "geo_guess"
TITLE = "Угадай место по фото"
CATEGORY = "География"
LOCALE = "multi"
SCHEMA_VERSION = 1
DURATION = 40.0

MODES = ("country", "city")
MODE_LABELS = {"country": "страну", "city": "город"}
ANSWER_LEVEL_LABELS = {"country": "страна", "city": "город"}
DIFFICULTIES = ("easy", "medium", "hard")
DIFFICULTY_LABELS = {"easy": "Лёгкий", "medium": "Средний",
                     "hard": "Сложный"}
REGIONS = ("cis", "europe", "asia", "africa", "north_america",
           "south_america", "oceania")
REGION_LABELS = {
    "cis": "СНГ", "europe": "Европа", "asia": "Азия",
    "africa": "Африка", "north_america": "Северная Америка",
    "south_america": "Южная Америка", "oceania": "Океания",
}
MEDIA_STATUS_LICENSED = "licensed"
MEDIA_STATUS_PENDING = "pending_license"
MEDIA_SLOT = "photo"
_PENDING_PREFIX = "geo_pending_"

_ID_RE = re.compile(r"^geo_[a-f0-9]{16}$")
_ASSET_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,80}$")
_COUNTRY_CODE_RE = re.compile(r"^[A-Z]{2}$")
_UNSAFE = ("<@", "@everyone", "@here", "```")
_ATTEMPT_RE = re.compile(
    r"^[^\W\d_]+(?:[ .'’\-&]+[^\W\d_]+)*\.?$", re.UNICODE)
_DASHES = str.maketrans({
    "-": " ", "–": " ", "—": " ", "‑": " ", "−": " ", "‐": " ",
    "_": " ",
})


def normalize(value: Any) -> str:
    """NFKC/casefold, ё→е, дефисы/подчёркивания → пробел.

    Кириллица и латиница НЕ транслитерируются: кросс-скриптовое
    совпадение возможно только через явный alias в каталоге.
    """
    if not isinstance(value, str):
        return ""
    s = unicodedata.normalize("NFKC", value).casefold().strip()
    s = s.translate(_DASHES).replace("ё", "е")
    out = []
    for ch in s:
        if ch.isalnum():
            out.append(ch)
        elif ch.isspace():
            out.append(" ")
    return " ".join("".join(out).split())


def answer_matches(text: str, accepted: Any) -> bool:
    """Точное совпадение нормализованной формы — без fuzzy."""
    n = normalize(text)
    if not n or not isinstance(accepted, (list, tuple)):
        return False
    return any(n == normalize(a) for a in accepted)


def attempt_shaped(text: str) -> bool:
    """Похоже на название места: буквы RU/EN/KK, пробелы,
    дефисы/апострофы; без цифр и эмодзи, ≤80 символов."""
    t = (text or "").strip()
    return 0 < len(t) <= 80 and bool(_ATTEMPT_RE.match(t))


def _safe_text(value: Any, lo: int = 1, hi: int = 500) -> bool:
    return (isinstance(value, str) and lo <= len(value.strip()) <= hi
            and not any(x in value for x in _UNSAFE))


def _norm_list(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    out: list[str] = []
    for v in values:
        n = normalize(v)
        if n and n not in out:
            out.append(n)
    return out


def _contains_answer(hint: str, answer_norm: str,
                     alias_norms: list[str]) -> bool:
    """Публичный hint/question не должен раскрывать ответ/alias."""
    h = normalize(hint)
    if not h:
        return False
    tokens = set(h.split())
    for key in [answer_norm, *alias_norms]:
        if not key:
            continue
        if " " in key:
            if key in h:
                return True
        elif len(key) >= 4:
            if key in tokens:
                return True
        elif key in tokens:
            return True
    return False


def _media_photo(entry: Mapping[str, Any]) -> str:
    media = entry.get("media")
    if isinstance(media, dict):
        aid = media.get(MEDIA_SLOT)
        if isinstance(aid, str):
            return aid.strip()
    return ""


def validate_catalog(data: Any) -> list[str]:
    """Чистая валидация pseudo-каталога/ bundled JSON.

    Не проверяет файлы/манифест — это event_media.verify_* на
    prepare. Здесь: схема, уникальность answer/alias по режиму,
    отсутствие утечки ответа в публичные поля и согласованность
    enabled/media_status/media-ссылки (fail-closed)."""
    if not isinstance(data, dict):
        return ["catalog is not an object"]
    errors: list[str] = []
    if data.get("game") != GAME_ID or data.get("schema_version") != SCHEMA_VERSION:
        errors.append("catalog: invalid game/schema_version")
    if data.get("locale") not in ("ru", "multi"):
        errors.append("catalog: invalid locale")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"]:
        errors.append("catalog: invalid content_version")
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        return errors + ["catalog: entries must be a non-empty list"]

    seen_ids: set[str] = set()
    seen_keys: dict[str, set[str]] = {m: set() for m in MODES}
    licensed_assets: set[str] = set()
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

        mode = e.get("mode")
        if mode not in MODES:
            errors.append(tag + ": invalid mode")
            mode = ""
        answer = e.get("answer")
        if not _safe_text(answer, 1, 120):
            errors.append(tag + ": invalid answer")
        accepted = e.get("accepted")
        accepted_norms = _norm_list(accepted)
        if not isinstance(accepted, list) or not 1 <= len(accepted) <= 30 \
                or not accepted_norms or len(accepted_norms) != len(accepted) \
                or any(not _safe_text(a, 1, 120) for a in accepted):
            errors.append(tag + ": invalid accepted")
        elif answer and accepted_norms[0] != normalize(answer):
            errors.append(tag + ": accepted[0] must equal answer")

        if answer and mode:
            keys = list(dict.fromkeys([normalize(answer), *accepted_norms]))
            bucket = seen_keys[mode]
            for key in keys:
                if key in bucket:
                    errors.append(tag + ": duplicate answer/alias "
                                  f"for mode {mode}: {key!r}")
                bucket.add(key)

        cc = e.get("country_code")
        if not isinstance(cc, str) or not _COUNTRY_CODE_RE.match(cc):
            errors.append(tag + ": invalid country_code")
        region = e.get("region")
        if region not in REGIONS:
            errors.append(tag + ": invalid region")
        if e.get("category") != REGION_LABELS.get(region):
            errors.append(tag + ": category must match region label")
        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(tag + ": invalid difficulty")
        if type(e.get("enabled")) is not bool:
            errors.append(tag + ": invalid enabled")

        question = e.get("question")
        if not _safe_text(question, 10, 300):
            errors.append(tag + ": invalid question")
        hint = e.get("hint", "")
        if hint is None:
            hint = ""
        if not isinstance(hint, str) or len(hint) > 300 \
                or any(x in hint for x in _UNSAFE):
            errors.append(tag + ": invalid hint")
        elif answer and _contains_answer(
                str(hint), normalize(answer), accepted_norms):
            errors.append(tag + ": hint contains answer/alias")
        if _safe_text(question, 10, 300) and answer and _contains_answer(
                str(question), normalize(answer), accepted_norms):
            errors.append(tag + ": question contains answer/alias")
        expl = e.get("explanation")
        if expl is not None and not _safe_text(expl, 1, 600):
            errors.append(tag + ": invalid explanation")
        refs = e.get("source_refs")
        if not isinstance(refs, list) or not refs \
                or any(not isinstance(r, str) or not r for r in refs):
            errors.append(tag + ": missing source_refs")

        status = e.get("media_status")
        if status not in (MEDIA_STATUS_LICENSED, MEDIA_STATUS_PENDING):
            errors.append(tag + ": invalid media_status")
        enabled = e.get("enabled") is True
        aid = _media_photo(e)
        if status == MEDIA_STATUS_LICENSED:
            if not enabled:
                errors.append(tag + ": licensed media requires enabled")
            if not aid or aid.startswith(_PENDING_PREFIX) \
                    or not _ASSET_RE.match(aid):
                errors.append(tag + ": licensed media.photo required")
            elif aid in licensed_assets:
                errors.append(tag + ": duplicate licensed media asset")
            else:
                licensed_assets.add(aid)
        else:  # pending_license
            if enabled:
                errors.append(tag + ": pending media cannot be enabled")
            if not aid or not aid.startswith(_PENDING_PREFIX) \
                    or not _ASSET_RE.match(aid):
                errors.append(tag + ": pending media.photo required")
    return errors


# ------------------------------------------------------------------
# bundled catalog
# ------------------------------------------------------------------

def _catalog_file():
    from importlib import resources
    try:
        return resources.files("content.events") \
            .joinpath("geo_guess.json").open("r", encoding="utf-8")
    except Exception:
        p = Path(__file__).resolve().parents[2] / "content" / "events" \
            / "geo_guess.json"
        return p.open("r", encoding="utf-8")


@cache
def _load_bundled() -> dict[str, Any] | None:
    try:
        with _catalog_file() as fh:
            data = json.load(fh)
    except Exception:
        return None
    if not isinstance(data, dict) or validate_catalog(data):
        return None
    return data


def bundled_catalog() -> dict[str, Any] | None:
    return _load_bundled()


def bundled_version() -> str:
    data = bundled_catalog()
    return str((data or {}).get("content_version") or "")


def catalog_stats(data: Mapping[str, Any] | None) -> dict[str, Any]:
    entries = [e for e in (data or {}).get("entries") or []
               if isinstance(e, dict)]
    by_mode = {m: 0 for m in MODES}
    by_region = {r: 0 for r in REGIONS}
    by_diff = {d: 0 for d in DIFFICULTIES}
    enabled = licensed = 0
    for e in entries:
        if e.get("mode") in by_mode:
            by_mode[e["mode"]] += 1
        if e.get("region") in by_region:
            by_region[e["region"]] += 1
        if e.get("difficulty") in by_diff:
            by_diff[e["difficulty"]] += 1
        if e.get("enabled") is True:
            enabled += 1
            if e.get("media_status") == MEDIA_STATUS_LICENSED:
                licensed += 1
    return {"tasks": len(entries), "enabled": enabled,
            "licensed": licensed, "by_mode": by_mode,
            "by_region": by_region, "by_difficulty": by_diff}


def is_ready(data: Mapping[str, Any] | None) -> bool:
    """Готова ли игра к выбору: есть enabled+licensed записи."""
    return catalog_stats(data)["licensed"] > 0


# ------------------------------------------------------------------
# hooks
# ------------------------------------------------------------------

def _entry_asset(content: Mapping[str, Any]) -> str | None:
    aid = _media_photo(content)
    if aid and not aid.startswith(_PENDING_PREFIX):
        return aid
    return None


def make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                rng, *, content: Mapping[str, Any] | None = None
                ) -> dict[str, Any] | None:
    """Скрытая конфигурация. None → тип пропускается fail-closed."""
    if not isinstance(content, Mapping):
        return None
    if content.get("media_status") != MEDIA_STATUS_LICENSED \
            or content.get("enabled") is not True:
        return None
    asset = _entry_asset(content)
    answer = content.get("answer")
    accepted = content.get("accepted")
    mode = content.get("mode")
    if asset is None or mode not in MODES \
            or not _safe_text(answer, 1, 120) \
            or not isinstance(accepted, list) or not accepted:
        return None
    keys = sorted({n for n in (normalize(a) for a in accepted) if n})
    if normalize(answer) not in keys:
        keys.append(normalize(answer))
    if not keys:
        return None
    return {
        "game": GAME_ID,
        "answer_mode": "chat",
        "content_id": str(content.get("id") or ""),
        "mode": str(mode),
        "answer_level": str(mode),
        "content_difficulty": str(content.get("difficulty") or ""),
        "content_category": str(content.get("category") or ""),
        "country_code": str(content.get("country_code") or ""),
        "region": str(content.get("region") or ""),
        "question": str(content.get("question") or ""),
        "hint": str(content.get("hint") or ""),
        "answer": str(answer),
        "accepted": [str(a) for a in accepted],
        "answer_keys": keys,
        "explanation": str(content.get("explanation") or ""),
        "media": {MEDIA_SLOT: asset},
    }


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная карточка: только вопрос/подсказка, без ответа,
    country_code, asset_id и лицензионных полей."""
    cfg = config or {}
    mode = str(cfg.get("mode") or cfg.get("answer_level") or "")
    label = MODE_LABELS.get(mode, "место")
    puzzle = str(cfg.get("question") or "").strip() or \
        f"Угадайте {label} по фотографии места."
    hint = str(cfg.get("hint") or "").strip()
    if not hint:
        level = ANSWER_LEVEL_LABELS.get(mode, "место")
        hint = f"Нужен ответ: {level} (RU / EN / KK)."
    return {
        "puzzle": puzzle,
        "hint": hint,
        "status": "Приём ответов",
    }


def validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """chat_first_correct: первый точный ответ завершает игру."""
    if ctx.kind != "chat":
        return None
    if "winner" in (ctx.actions or {}):
        return None
    cfg = ctx.config or {}
    if not answer_matches(ctx.text or "", cfg.get("accepted") or []):
        return None
    return ActionVerdict(
        ok=True,
        patch={"winner": int(ctx.user_id), "winner_ts": float(ctx.now)},
        finish="correct_answer",
        refresh=False,
    )


def _payout(prize: Mapping[str, Any]) -> int | None:
    if str((prize or {}).get("type") or "") == "item":
        return None
    try:
        return int((prize or {}).get("amount") or 0)
    except (TypeError, ValueError):
        return None


def compute_outcome(config: Mapping[str, Any], actions: Mapping[str, Any],
                    prize: Mapping[str, Any], now: float) -> dict[str, Any]:
    """Детерминированный итог по атомарному снимку actions."""
    w = (actions or {}).get("winner")
    if w is None:
        return {"winners": [], "reason": "timeout", "payout": None,
                "detail": "время вышло — никто не угадал"}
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
    if not answer:
        return None
    mode = str((config or {}).get("mode") or "")
    level = ANSWER_LEVEL_LABELS.get(mode)
    return f"{answer} ({level})" if level else answer


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Строки финала: режим/регион/сложность/пояснение."""
    cfg = config or {}
    out: list[str] = []
    mode = str(cfg.get("mode") or "")
    if mode in ANSWER_LEVEL_LABELS:
        out.append(f"Режим: {ANSWER_LEVEL_LABELS[mode]}")
    region = str(cfg.get("region") or "")
    if region in REGION_LABELS:
        out.append(f"Регион: {REGION_LABELS[region]}")
    diff = str(cfg.get("content_difficulty") or "")
    if diff in DIFFICULTY_LABELS:
        out.append(f"Сложность: {DIFFICULTY_LABELS[diff]}")
    expl = str(cfg.get("explanation") or "").strip()
    if expl:
        out.append(expl)
    return out[:8]


CATALOG = CatalogSpec(
    validate=validate_catalog,
    bundled=bundled_catalog,
    bundled_version=bundled_version,
    entry_fields=(
        "mode", "answer", "accepted", "country_code", "region",
        "question", "hint", "explanation", "source_refs",
        "media_status", "media", "origin", "review_status"),
    required_fields=("mode", "answer", "accepted", "question",
                     "media_status", "media"),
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
        icon="🌍",
        title=TITLE,
        accent=0x2ECC71,
        rule="Первый верный ответ в чат забирает приз!",
        chat_hint="Назовите страну или город (RU / EN / KK)."),
    catalog=CATALOG,
    media=MediaSpec(
        manifest="content/events/media/geo_guess/manifest.json",
        max_asset_bytes=8 * 1024 * 1024),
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
