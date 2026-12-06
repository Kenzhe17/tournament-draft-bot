"""logo_quiz — «Угадай логотип» (EVENT EXTENSION CONTRACT v1).

Чат-ивент: движок прикрепляет изображение логотипа к карточке
(``config["media"]`` → ``event_media.resolve`` → вложение),
игроки 25 секунд называют бренд/игру/приложение/киберспортивную
организацию в чат, побеждает первый правильный ответ.
Slowmode 5 c — обязательная часть chat_first_correct.

Каталог: ``content/events/logo_quiz.json`` (bundled,
CatalogSpec) — 175 проверенных записей: companies 52,
games 43, apps 42, esports 38. Медиа:
``content/events/media/logo_quiz/`` (MediaSpec, fail-closed;
114 Simple Icons CC0-1.0 + 61 Wikimedia Commons
PD/CC-BY/CC-BY-SA — права в manifest.rights).

Секреты (answer/accepted/source_refs/лицензии) живут только в
``config`` и раскрываются через ``reveal`` после завершения;
``public_payload`` показывает лишь категорию-подсказку.
"""
from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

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

GAME = "logo_quiz"
TITLE = "Угадай логотип"
DURATION = 25.0
CATALOG_FILE = "logo_quiz.json"
MEDIA_MANIFEST = "content/events/media/logo_quiz/manifest.json"

DIFFICULTIES = ("easy", "medium", "hard")
CATEGORIES = ("games", "apps", "companies", "esports")

DIFFICULTY_LABELS = {
    "easy": "Лёгкий",
    "medium": "Средний",
    "hard": "Сложный",
}
CATEGORY_LABELS = {
    "games": "Видеоигры",
    "apps": "Приложения",
    "companies": "Компании",
    "esports": "Киберспорт",
}
# Публичная подсказка: тип логотипа без раскрытия ответа.
CATEGORY_QUESTIONS = {
    "games": "Угадайте логотип **видеоигры**.",
    "apps": "Угадайте логотип **приложения**.",
    "companies": "Угадайте логотип **компании**.",
    "esports": "Угадайте логотип **киберспортивной организации**.",
}

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,80}$")
_ASSET_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,80}$")
_URL_RE = re.compile(r"https?://\S+")
_UNSAFE_RE = re.compile(r"<@|@everyone|@here|```")
MAX_ACCEPTED = 24


# ------------------------------------------------------------- normalize

def normalize(value: Any) -> str:
    """Ключ ответа: NFKC + casefold, ё→е, затем ТОЛЬКО
    буквы/цифры — пробелы, дефисы и пунктуация удаляются.

    «Coca-Cola», «coca cola», «cocacola» → один ключ;
    «Dota 2» ≡ «dota2». Сравнение — только точное равенство
    нормализованных строк (без substring/fuzzy)."""
    if not isinstance(value, str):
        return ""
    s = unicodedata.normalize("NFKC", value).casefold()
    s = s.replace("ё", "е")
    return "".join(ch for ch in s if ch.isalnum())


def answer_matches(text: str, accepted: Any) -> bool:
    n = normalize(text)
    if len(n) < 2 or not isinstance(accepted, (list, tuple)):
        return False
    return any(n == normalize(a) for a in accepted)


def question_for(category: str) -> str:
    return CATEGORY_QUESTIONS.get(str(category or ""),
                                  "Угадайте логотип!")


def _safe_text(value: Any) -> bool:
    return isinstance(value, str) and not _UNSAFE_RE.search(value)


# ------------------------------------------------------------- catalog

@lru_cache(maxsize=1)
def _load_bundled() -> dict[str, Any] | None:
    """Bundled-каталог (читается при вызове, не при импорте)."""
    try:
        from importlib import resources
        with resources.files("content.events") \
                .joinpath(CATALOG_FILE).open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        pass
    try:
        p = (Path(__file__).resolve().parents[2]
             / "content" / "events" / CATALOG_FILE)
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _bundled() -> dict[str, Any] | None:
    return _load_bundled()


def _bundled_version() -> str:
    data = _load_bundled() or {}
    return str(data.get("content_version") or "")


def _check_entry(entry: Any, idx: int, errors: list[str]) -> None:
    tag = f"entries[{idx}]"
    if not isinstance(entry, dict):
        errors.append(f"{tag}: object required")
        return
    eid = entry.get("id")
    if not isinstance(eid, str) or not _ID_RE.fullmatch(eid):
        errors.append(f"{tag}: invalid id")
    else:
        tag = f"entries[{idx}]({eid})"
    if type(entry.get("enabled")) is not bool:
        errors.append(f"{tag}: enabled must be bool")
    if entry.get("difficulty") not in DIFFICULTIES:
        errors.append(f"{tag}: invalid difficulty")
    if entry.get("category") not in CATEGORIES:
        errors.append(f"{tag}: invalid category")

    answer = entry.get("answer")
    if not isinstance(answer, str) or not 1 <= len(answer.strip()) <= 80:
        errors.append(f"{tag}: invalid answer")
    elif not _safe_text(answer):
        errors.append(f"{tag}: unsafe answer")

    accepted = entry.get("accepted")
    acc_norms: set[str] = set()
    if not isinstance(accepted, list) or not 1 <= len(accepted) <= MAX_ACCEPTED \
            or any(not isinstance(a, str)
                   or not 1 <= len(a.strip()) <= 80
                   for a in accepted):
        errors.append(f"{tag}: invalid accepted")
    else:
        for a in accepted:
            na = normalize(a)
            if not na:
                errors.append(f"{tag}: empty normalized alias {a!r}")
                continue
            if na in acc_norms:
                errors.append(f"{tag}: duplicate accepted {a!r}")
            acc_norms.add(na)
            if not _safe_text(a):
                errors.append(f"{tag}: unsafe accepted alias")
        if isinstance(answer, str) and normalize(answer) \
                and normalize(answer) not in acc_norms:
            errors.append(f"{tag}: accepted[0] must equal answer")

    refs = entry.get("source_refs")
    if refs is not None and (
            not isinstance(refs, list)
            or any(not isinstance(r, str) or not r.strip()
                   for r in refs)):
        errors.append(f"{tag}: invalid source_refs")

    expl = entry.get("explanation")
    if expl is not None and (not isinstance(expl, str)
                             or not 1 <= len(expl.strip()) <= 400
                             or not _safe_text(expl)):
        errors.append(f"{tag}: invalid explanation")

    asset = entry.get("asset")
    aid = None
    if not isinstance(asset, dict):
        errors.append(f"{tag}: missing asset object")
    else:
        aid = asset.get("asset_id")
        if not isinstance(aid, str) or not _ASSET_ID_RE.fullmatch(aid):
            errors.append(f"{tag}: invalid asset.asset_id")
            aid = None
        kind = asset.get("kind")
        if kind is not None and not isinstance(kind, str):
            errors.append(f"{tag}: invalid asset.kind")

    media = entry.get("media")
    if not isinstance(media, dict):
        errors.append(f"{tag}: missing media object")
    else:
        logo = media.get("logo")
        if not isinstance(logo, str) or not logo.strip():
            errors.append(f"{tag}: missing media.logo")
        elif aid is not None and logo != aid:
            errors.append(
                f"{tag}: media.logo {logo!r} != asset.asset_id {aid!r}")


def validate_catalog(data: Any) -> list[str]:
    """CatalogSpec.validate — чистая структурная валидация
    pseudo-каталога. [] = валиден. Не проверяет наличие файлов
    (это MediaSpec/event_media.verify_entry_assets)."""
    if not isinstance(data, dict):
        return ["catalog: object required"]
    errors: list[str] = []
    if data.get("game") != GAME:
        errors.append("catalog: game must be 'logo_quiz'")
    if data.get("locale") != "ru":
        errors.append("catalog: locale must be 'ru'")
    if data.get("schema_version") != 1:
        errors.append("catalog: schema_version must be 1")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"]:
        errors.append("catalog: invalid content_version")
    entries = data.get("entries")
    if not isinstance(entries, list):
        return errors + ["catalog: entries must be list"]
    seen_ids: set[str] = set()
    seen_answers: set[str] = set()
    for i, e in enumerate(entries):
        _check_entry(e, i, errors)
        if isinstance(e, dict):
            eid = e.get("id")
            if isinstance(eid, str) and eid in seen_ids:
                errors.append(f"entries[{i}]: duplicate id {eid}")
            elif isinstance(eid, str):
                seen_ids.add(eid)
            ans = e.get("answer")
            if isinstance(ans, str):
                na = normalize(ans)
                # Один ответ — одна запись: исключает ловушку
                # «продукт vs компания» и дублированные вопросы.
                if na in seen_answers:
                    errors.append(
                        f"entries[{i}]: duplicate normalized "
                        f"answer {ans!r}")
                seen_answers.add(na)
    return errors


# ------------------------------------------------------------- hooks

def _entry_asset_id(content: Mapping[str, Any]) -> str | None:
    """asset_id логотипа из записи каталога (media.logo)."""
    media = content.get("media")
    if isinstance(media, dict):
        aid = media.get("logo")
        if isinstance(aid, str) and aid.strip():
            return aid.strip()
    asset = content.get("asset")
    if isinstance(asset, dict):
        aid = asset.get("asset_id")
        if isinstance(aid, str) and aid.strip():
            return aid.strip()
    return None


def _payout(prize: Mapping[str, Any]) -> int | None:
    """Числовая выплата; для item — None (выдаётся предмет)."""
    if (prize or {}).get("type") == "item":
        return None
    try:
        return int((prize or {}).get("amount") or 0)
    except (TypeError, ValueError):
        return None


def make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                rng, *, content: Mapping[str, Any] | None = None
                ) -> dict[str, Any] | None:
    """Скрытая конфигурация: ответ + алиасы + media.

    Возвращает None при битой/неполной записи — тип пропускается
    fail-closed до публикации карточки."""
    if not isinstance(content, dict):
        return None
    asset = _entry_asset_id(content)
    if asset is None:
        return None
    answer = content.get("answer")
    accepted = content.get("accepted")
    if not isinstance(answer, str) or not answer.strip() \
            or not isinstance(accepted, list) or not accepted:
        return None
    return {
        "game": GAME,
        "answer_mode": "chat",
        "prize": dict(prize or {}),
        "content_id": str(content.get("id") or ""),
        "category": str(content.get("category") or ""),
        "difficulty": str(content.get("difficulty") or ""),
        "answer": answer.strip(),
        "accepted": [str(a) for a in accepted],
        "explanation": str(content.get("explanation") or ""),
        "media": {"logo": asset},
    }


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная карточка: категория-подсказка и сложность.

    Ответ/алиасы/источники/лицензии сюда не попадают — медиа
    крепится engine из config["media"] отдельно."""
    cat = str(config.get("category") or "")
    diff = str(config.get("difficulty") or "")
    hint = DIFFICULTY_LABELS.get(diff)
    return {
        "puzzle": question_for(cat),
        "hint": f"Сложность: {hint}" if hint else None,
    }


def validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """chat_first_correct: первый точный ответ завершает игру."""
    if ctx.kind != "chat":
        return None
    actions = ctx.actions or {}
    if actions.get("winner") is not None:
        return None
    accepted = (ctx.config or {}).get("accepted") or []
    if not answer_matches(ctx.text or "", accepted):
        return None
    return ActionVerdict(
        ok=True,
        patch={"winner": int(ctx.user_id), "winner_ts": ctx.now},
        finish="correct_answer")


def compute_outcome(config: Mapping[str, Any],
                    actions: Mapping[str, Any],
                    prize: Mapping[str, Any], now) -> dict[str, Any]:
    """Детерминированный итог по снимку actions."""
    w = (actions or {}).get("winner")
    if w is None:
        return {"winners": [], "reason": "timeout",
                "payout": None, "detail": "никто не угадал"}
    try:
        uid = int(w)
    except (TypeError, ValueError):
        return {"winners": [], "reason": "no_winner",
                "payout": None, "detail": "битый winner"}
    answer = str(config.get("answer") or "")
    return {"winners": [uid], "reason": "correct_answer",
            "payout": _payout(prize),
            "detail": f"логотип: {answer}" if answer else ""}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Ответ для финальной карточки (только после финала)."""
    answer = str((config or {}).get("answer") or "").strip()
    return answer or None


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Доп. строки финала: категория и объяснение."""
    out: list[str] = []
    cat = CATEGORY_LABELS.get(str(config.get("category") or ""), "")
    diff = DIFFICULTY_LABELS.get(str(config.get("difficulty") or ""), "")
    meta = " · ".join(p for p in (cat, diff) if p)
    if meta:
        out.append(meta)
    expl = str(config.get("explanation") or "").strip()
    if expl:
        out.append(expl)
    return out[:3]


# ------------------------------------------------------------------
# CatalogSpec / MediaSpec
# ------------------------------------------------------------------

_CATALOG = CatalogSpec(
    validate=validate_catalog,
    bundled=_bundled,
    bundled_version=_bundled_version,
    entry_fields=("answer", "accepted", "explanation",
                  "source_refs", "asset", "media"),
    required_fields=("answer", "accepted", "media"),
    locale="ru")

_MEDIA = MediaSpec(manifest=MEDIA_MANIFEST)


SPEC = GameSpec(
    game_id=GAME,
    title=TITLE,
    category="quiz",
    duration=DURATION,
    input_mode=InputMode.CHAT_FIRST_CORRECT,
    difficulty="medium",
    actions=(),
    ui=UiSpec(
        icon="🖼️",
        title=TITLE,
        accent=0xE8590C,
        rule="Первый правильный ответ в чат забирает приз!",
        chat_hint="Назови логотип — бренд, игру, приложение "
                  "или киберспортивную организацию."),
    catalog=_CATALOG,
    media=_MEDIA,
    item_prize=True,
    slowmode=True,
    make_config=make_config,
    public_payload=public_payload,
    validate_action=validate_action,
    compute_outcome=compute_outcome,
    reveal=reveal,
    result_extra=result_extra,
)

register(SPEC)
