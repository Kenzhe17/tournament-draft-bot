"""Игра ``cartoon_frame`` — «Угадай мультфильм по кадру» (Session 03).

Автономный модуль: не-аниме анимация (фильмы и мультсериалы).
30 секунд, чат-ответы, первый правильный побеждает, slowmode 5 c
(применяет адаптер штатным механизмом).

Offline-логика без Discord/PG-зависимостей — тот же паттерн, что
``services/history_kz.py``: валидатор каталога, нормализация
ответов, make_config/correct/public/final presentation и чистый
evaluator для будущего Event Rush. Интеграция в общий движок —
только после утверждённого Foundation SHA (EVENT_EXTENSION_CONTRACT).

Каталог: ``content/events/cartoon_frame.json``.

Правила каталога:
* ``enabled=true`` допустимо ТОЛЬКО при ``asset.status='cleared'``
  с заполненными license/source_url/attribution/checksum —
  записи без подтверждённых прав на кадр остаются выключенными
  и не участвуют в выборе.
* Ответ — произведение (фильм/мультсериал), а не имя героя.
* ``kind`` ∈ {film, series}; ``technique`` ∈ {2d, 3d,
  stop_motion, other}; ``country`` — ISO-3166 alpha-2.
* ``accepted[0]`` обязан нормализованно совпадать с ``answer``;
  остальные — только проверенные локализации/оригинальные названия.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

GAME = "cartoon_frame"
TITLE = "Угадай мультфильм по кадру"
DURATION = 30
SLOWMODE = 5
INPUT_MODE = "chat"
LOCALE = "ru"
SCHEMA_VERSION = 1

DIFFICULTIES = ("easy", "medium", "hard")
DIFFICULTY_WEIGHTS = {"easy": 40, "medium": 45, "hard": 15}
KINDS = ("film", "series")
TECHNIQUES = ("2d", "3d", "stop_motion", "other")
CATEGORIES = (
    "us_classic",      # классическая американская 2D-анимация
    "us_modern",       # современные американские студии
    "pixar",           # Pixar
    "dreamworks",      # DreamWorks
    "tv_series",       # анимационные сериалы (US/EU)
    "ru_soviet",       # советская/российская анимация
    "europe",          # европейская (не US/RU)
    "asia_other",      # Азия вне «anime»-категории
)
ASSET_STATUSES = ("pending", "cleared", "rejected")
REVIEW_STATUSES = ("metadata_reviewed", "pending_review",
                   "rejected")

CATALOG_PATH = (
    Path(__file__).resolve().parents[1]
    / "content" / "events" / "cartoon_frame.json"
)

_UNSAFE = ("<@", "@everyone", "@here", "```")
_ACCEPTED_MAX = 20
_ANSWER_MAX = 120
_ACCEPTED_LEN_MAX = 160
_YEAR_MIN, _YEAR_MAX = 1900, 2100
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^cf_[a-f0-9]{16}$")


def normalize(value: str) -> str:
    """NFKC + casefold; ё→е; любой не-буквенно-цифровой
    символ (пробелы, дефисы, пунктуация) → пробел;
    схлопывание пробелов. Строгое точное сравнение —
    без fuzzy/substring."""
    if not isinstance(value, str):
        return ""
    s = unicodedata.normalize("NFKC", value).casefold().strip()
    s = s.replace("ё", "е")
    return " ".join(
        "".join(ch if ch.isalnum() else " " for ch in s).split())


def answer_matches(text: str, accepted: list[str] | tuple[str, ...]
                   ) -> bool:
    """Точное совпадение после нормализации. Пустой ответ — False."""
    n = normalize(text)
    if not n:
        return False
    return any(n == normalize(a) for a in accepted)


# ------------------------------------------------------------------
# Валидация каталога
# ------------------------------------------------------------------

def _is_safe(text: Any) -> bool:
    return isinstance(text, str) and not any(
        u in text for u in _UNSAFE)


def _valid_asset(asset: Any, *, enabled: bool,
                 tag: str) -> list[str]:
    """Проверка блока прав на кадр. enabled-запись обязана иметь
    cleared-ассет с полным provenance — иначе ошибка."""
    errors: list[str] = []
    if not isinstance(asset, dict):
        return [f"{tag}: asset must be object"]
    status = asset.get("status")
    if status not in ASSET_STATUSES:
        errors.append(f"{tag}: bad asset.status {status!r}")
        return errors
    aid = asset.get("asset_id")
    if aid is not None and not (
            isinstance(aid, str) and re.fullmatch(
                r"[a-z0-9][a-z0-9_-]{2,80}", aid)):
        errors.append(f"{tag}: bad asset.asset_id")
    for key in ("license", "source_url", "attribution"):
        v = asset.get(key)
        if v is not None and not (
                isinstance(v, str) and v.strip()):
            errors.append(f"{tag}: asset.{key} must be non-empty str")
    cs = asset.get("checksum_sha256")
    if cs is not None and not (
            isinstance(cs, str) and _SHA256_RE.match(cs)):
        errors.append(f"{tag}: bad asset.checksum_sha256")
    if enabled:
        missing = [k for k in ("asset_id", "license", "source_url",
                               "attribution", "checksum_sha256")
                   if not asset.get(k)]
        if status != "cleared" or missing:
            errors.append(
                f"{tag}: enabled entry requires cleared asset "
                f"with license/source/attribution/checksum "
                f"(status={status!r}, missing={missing})")
    return errors


def validate_catalog(data: Any) -> list[str]:
    """Структурная валидация каталога. Пустой список = валиден."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["catalog: object required"]
    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append("catalog: invalid schema_version")
    if data.get("game") != GAME:
        errors.append(f"catalog: game mismatch {data.get('game')!r}")
    if data.get("locale") != LOCALE:
        errors.append("catalog: locale must be 'ru'")
    if not isinstance(data.get("content_version"), str) \
            or not data["content_version"]:
        errors.append("catalog: invalid content_version")
    entries = data.get("entries")
    if not isinstance(entries, list):
        return errors + ["catalog: entries must be list"]

    seen_ids: set[str] = set()
    seen_answer_norm: dict[str, str] = {}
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

        # --- произведение и ответы (приватные до финиша) ---
        ans = e.get("answer")
        if not isinstance(ans, str) or not ans.strip() \
                or len(ans.strip()) > _ANSWER_MAX:
            errors.append(tag + ": invalid answer")
        accepted = e.get("accepted")
        if not isinstance(accepted, list) \
                or not 1 <= len(accepted) <= _ACCEPTED_MAX \
                or any(not isinstance(a, str)
                       or not 1 <= len(a.strip())
                       <= _ACCEPTED_LEN_MAX for a in accepted):
            errors.append(tag + ": invalid accepted")
        elif isinstance(ans, str):
            norms = [normalize(a) for a in accepted]
            if len(set(norms)) != len(norms):
                errors.append(tag + ": duplicate accepted")
            if norms and norms[0] != normalize(ans):
                errors.append(
                    tag + ": accepted[0] must equal answer")
            if not _is_safe(ans) or any(
                    not _is_safe(a) for a in accepted):
                errors.append(tag + ": unsafe answer text")

        # --- метаданные произведения ---
        if e.get("kind") not in KINDS:
            errors.append(tag + f": bad kind {e.get('kind')!r}")
        if e.get("technique") not in TECHNIQUES:
            errors.append(
                tag + f": bad technique {e.get('technique')!r}")
        if e.get("category") not in CATEGORIES:
            errors.append(
                tag + f": bad category {e.get('category')!r}")
        if e.get("difficulty") not in DIFFICULTIES:
            errors.append(
                tag + f": bad difficulty {e.get('difficulty')!r}")
        if type(e.get("enabled")) is not bool:
            errors.append(tag + ": enabled must be bool")
        year = e.get("year")
        if not isinstance(year, int) \
                or not _YEAR_MIN <= year <= _YEAR_MAX:
            errors.append(tag + ": bad year")
        country = e.get("country")
        if not isinstance(country, str) \
                or not re.fullmatch(r"[A-Z]{2}", country):
            errors.append(tag + ": bad country (ISO alpha-2)")
        for key in ("title_en", "original_title", "studio"):
            v = e.get(key)
            if v is not None and not (
                    isinstance(v, str) and v.strip()):
                errors.append(tag + f": bad {key}")
        if e.get("anime_excluded") is not True:
            errors.append(
                tag + ": anime_excluded must be true "
                "(cartoon_frame — только не-аниме)")
        if e.get("review_status") not in REVIEW_STATUSES:
            errors.append(
                tag + f": bad review_status "
                f"{e.get('review_status')!r}")

        # --- публичное задание ---
        task = e.get("task")
        if not isinstance(task, str) or len(task.strip()) < 10:
            errors.append(tag + ": missing/short task")
        elif isinstance(ans, str) and isinstance(accepted, list):
            nt = normalize(task)
            na = normalize(ans)
            if na and na in nt:
                errors.append(tag + ": task contains answer")
            for a in accepted:
                if isinstance(a, str):
                    naa = normalize(a)
                    if naa and naa in nt:
                        errors.append(
                            tag + ": task contains alias "
                            f"{a!r}")
        frame = e.get("frame")
        if not isinstance(frame, dict):
            errors.append(tag + ": frame must be object")
        else:
            desc = frame.get("description")
            if not isinstance(desc, str) or len(
                    desc.strip()) < 10:
                errors.append(tag + ": bad frame.description")
            elif isinstance(ans, str) and isinstance(
                    accepted, list):
                nd = normalize(desc)
                na = normalize(ans)
                if na and na in nd:
                    errors.append(
                        tag + ": frame.description leaks answer")
                for a in accepted:
                    if isinstance(a, str):
                        naa = normalize(a)
                        if naa and naa in nd:
                            errors.append(
                                tag + ": frame.description leaks "
                                f"alias {a!r}")
        if not isinstance(e.get("source_refs"), list) \
                or not e["source_refs"] \
                or any(not isinstance(r, str) or not r.strip()
                       for r in e["source_refs"]):
            errors.append(tag + ": missing source_refs")

        # --- права на медиа ---
        errors.extend(_valid_asset(
            e.get("asset"), enabled=e.get("enabled") is True,
            tag=tag))

        # --- дедупликация произведений ---
        if isinstance(ans, str):
            na = normalize(ans)
            if na:
                if na in seen_answer_norm:
                    # Несколько кадров одного произведения
                    # допустимы (цель ≥60 работ при 120 задачах),
                    # но ответ обязан быть тем же.
                    pass
                else:
                    seen_answer_norm[na] = eid
    return errors


# ------------------------------------------------------------------
# Загрузка bundled-каталога
# ------------------------------------------------------------------

@lru_cache(maxsize=1)
def load_catalog() -> dict[str, Any]:
    data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    errors = validate_catalog(data)
    if errors:
        raise ValueError("; ".join(errors[:10]))
    return data


def bundled_entries() -> list[dict[str, Any]]:
    return [dict(e) for e in load_catalog().get("entries") or []
            if isinstance(e, dict)]


def bundled_version() -> str:
    return str(load_catalog().get("content_version") or "")


def enabled_entries() -> list[dict[str, Any]]:
    return [e for e in bundled_entries() if e.get("enabled")]


def catalog_stats() -> dict[str, Any]:
    """Фактическая статистика для отчёта/диагностики."""
    entries = bundled_entries()
    works = {normalize(e.get("answer", "")) for e in entries}
    by_tech: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    by_diff: dict[str, int] = {}
    for e in entries:
        by_tech[e.get("technique", "?")] = \
            by_tech.get(e.get("technique", "?"), 0) + 1
        by_kind[e.get("kind", "?")] = \
            by_kind.get(e.get("kind", "?"), 0) + 1
        by_diff[e.get("difficulty", "?")] = \
            by_diff.get(e.get("difficulty", "?"), 0) + 1
    return {
        "entries": len(entries),
        "works": len(works),
        "enabled": sum(1 for e in entries if e.get("enabled")),
        "by_technique": by_tech,
        "by_kind": by_kind,
        "by_difficulty": by_diff,
    }


# ------------------------------------------------------------------
# Конфиг события и presentation
# ------------------------------------------------------------------

def stable_id(work_key: str, frame_key: str) -> str:
    """Стабильный id записи: sha256(work|frame)[:16]."""
    h = hashlib.sha256(
        f"{normalize(work_key)}|{normalize(frame_key)}"
        .encode("utf-8")).hexdigest()
    return "cf_" + h[:16]


def make_config(entry: dict[str, Any]) -> dict[str, Any]:
    """Заморозить выбранную запись. Вызывать ТОЛЬКО после
    durable PG-резервации — config хранит приватный ответ."""
    return {
        "answer_mode": "chat",
        "content_id": str(entry["id"]),
        "content_difficulty": str(entry.get("difficulty") or ""),
        "content_category": str(entry.get("category") or ""),
        "content_technique": str(entry.get("technique") or ""),
        "content_kind": str(entry.get("kind") or ""),
        "task": str(entry["task"]),
        "answer": str(entry["answer"]),
        "accepted": [str(a) for a in entry.get("accepted") or []],
        "explanation": str(entry.get("explanation") or ""),
        "asset_id": (entry.get("asset") or {}).get("asset_id"),
    }


def public_task(config: dict[str, Any]) -> str:
    """Публичная формулировка задания: тип (фильм/сериал) виден,
    ответ — нет."""
    kind = config.get("content_kind")
    noun = "мультсериал" if kind == "series" else "мультфильм"
    return (f"{config.get('task') or ''} "
            f"(это {'сериал' if kind == 'series' else 'фильм'})"
            .strip())


def correct(config: dict[str, Any], text: str) -> bool:
    return answer_matches(text, config.get("accepted") or [])


def evaluate_answer(config: dict[str, Any],
                    text: str) -> dict[str, Any]:
    """Чистый evaluator для будущего Event Rush: принимает
    сохранённое задание и текст ответа, возвращает корректность
    и нормализованный ключ. Без таймеров, сети и начислений."""
    n = normalize(text)
    ok = bool(n) and any(n == normalize(a)
                         for a in config.get("accepted") or [])
    return {"correct": ok, "normalized": n}


def outcome_for_winner(config: dict[str, Any],
                       winner_uid: int,
                       prize: dict[str, Any]) -> dict[str, Any]:
    """Результат «первый правильный в чат» в формате, совместимом
    с compute_outcome: winners/reason/payout/detail."""
    payout = None
    if (prize or {}).get("type") != "item":
        try:
            payout = int((prize or {}).get("amount") or 0)
        except (TypeError, ValueError):
            payout = None
    return {
        "winners": [int(winner_uid)],
        "reason": "correct_answer",
        "payout": payout,
        "detail": str(config.get("content_id") or ""),
    }


def no_winner_outcome() -> dict[str, Any]:
    return {"winners": [], "reason": "no_winner", "payout": None,
            "detail": ""}


ACCENT = 0x8E6FD8  # фиолетовый — «мультяшный» акцент карточки


def active_text(config: dict[str, Any], reward_label: str,
                deadline: int, *, slowmode_applied: bool = False
                ) -> dict[str, Any]:
    """Presentation активной карточки. Никогда не возвращает
    answer/accepted/source_refs/asset provenance."""
    media = None
    aid = config.get("asset_id")
    if aid:
        media = {"asset_id": aid}
    return {
        "title": "🎬 Угадай мультфильм по кадру",
        "accent": ACCENT,
        "task": public_task(config),
        "instruction": "Ответ — название произведения. "
                       "Пиши ответ в чат!",
        "reward": reward_label,
        "deadline": f"<t:{int(deadline)}:R>",
        "meta": "Ответы без лимита · 30 сек."
                + (" · Баяу режим: 5 сек." if slowmode_applied
                   else ""),
        "media": media,
    }


def final_text(config: dict[str, Any], winner_id: int | None,
               actual_reward: str = "",
               elapsed: float | None = None) -> dict[str, Any]:
    """Финальная карточка. actual_reward должен приходить из
    штатного grant settlement — до успешного grant не показывать
    «начислено»."""
    if winner_id is None:
        return {
            "title": "⏰ Время вышло",
            "status": "Победителя нет",
            "answer": str(config.get("answer") or ""),
            "winner": None,
            "reward": "",
            "accent": 0x747F8D,
        }
    return {
        "title": "🏆 Победитель найден",
        "game": TITLE,
        "winner": f"<@{int(winner_id)}>",
        "answer": str(config.get("answer") or ""),
        "reward": actual_reward,
        "elapsed": (f"{max(0, elapsed):.1f}".replace(".", ",")
                    + " сек." if elapsed is not None else ""),
        "accent": 0xF1C40F,
    }
