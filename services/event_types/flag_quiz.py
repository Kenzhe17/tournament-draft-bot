"""flag_quiz — «угадай страну по флагу» (EVENTS EXPANSION).

Extension-игра по контракту v1 (``docs/EVENT_EXTENSION_CONTRACT.md``):
- ``input_mode`` = ``chat_first_correct``: ответ обычным сообщением
  в чат, slowmode 5 c, первый верный ответ завершает событие;
- ``duration`` = 25 c;
- каталог ``content/events/flag_quiz.json`` — 195 sovereign/observer
  государств (Flagpedia), имена RU/EN/KK + aliases;
- медиа ``content/events/media/flag_quiz/`` — публично-доступные
  изображения флагов flagcdn/Flagpedia (manifest + sha256).

Все хуки — чистые функции без I/O. Секрет (правильный ответ)
живёт только в ``config`` и раскрывается через ``reveal`` после
завершения; ``public_payload`` показывает лишь флаг/регион.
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
    MediaSpec,
    UiSpec,
    register,
)

GAME_ID = "flag_quiz"
_DURATION = 25.0
_CATALOG_FILE = "flag_quiz.json"
_MEDIA_DIR = "content/events/media/flag_quiz"

# ------------------------------------------------------------- normalize


def _norm(text: Any) -> str:
    """Нормализация ответа: NFC, lowercase, ё→е, только буквы/
    цифры/пробелы; дефисы/пробелы → один пробел (как
    event_content.normalize_answer)."""
    t = unicodedata.normalize("NFC", str(text or ""))
    t = t.strip().lower().replace("ё", "е")
    out = []
    for ch in t:
        if ch.isalnum():
            out.append(ch)
        elif ch in "-–—_" or ch.isspace():
            out.append(" ")
    return " ".join("".join(out).split())


# «Попытко-образный» ответ: слова буквами (RU/EN/KK) через
# пробелы/дефисы/апострофы/&, без цифр и эмодзи, ≤80 символов.
_ATTEMPT_RE = re.compile(
    r"^[^\W\d_]+(?:[ .'’\-&]+[^\W\d_]+)*\.?$", re.UNICODE)


def _attempt_shaped(text: str) -> bool:
    t = (text or "").strip()
    return 0 < len(t) <= 80 and bool(_ATTEMPT_RE.match(t))


def _flag_emoji(iso2: str) -> str:
    """Regional-indicator флаг по ISO alpha-2 (пусто если нет)."""
    s = str(iso2 or "").strip().lower()
    if len(s) != 2 or not s.isalpha():
        return ""
    return "".join(chr(0x1F1E6 + ord(c) - ord("a")) for c in s)


# ------------------------------------------------------------- catalog

@cache
def _load_bundled() -> dict[str, Any] | None:
    """Bundled-каталог (читается при вызове, не при импорте)."""
    try:
        from importlib import resources
        with resources.files("content.events") \
                .joinpath(_CATALOG_FILE).open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        pass
    try:
        p = Path(__file__).resolve().parents[2] / "content" / "events" \
            / _CATALOG_FILE
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _bundled() -> dict[str, Any] | None:
    return _load_bundled()


def _bundled_version() -> str:
    data = _load_bundled() or {}
    return str(data.get("content_version") or "")


_DIFFICULTIES = ("easy", "medium", "hard")
_ASSET_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,80}$")
_ISO2_RE = re.compile(r"^[a-z]{2}$")


def _validate_catalog(data: Any) -> list[str]:
    """Чистая валидация pseudo-каталога (см. CatalogSpec)."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["catalog is not an object"]
    if data.get("game") != GAME_ID:
        errors.append(f"game mismatch: {data.get('game')!r}")
    if data.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        return errors + ["entries must be a non-empty list"]

    seen_ids: set[str] = set()
    seen_iso2: set[str] = set()
    global_acc: dict[str, str] = {}
    for i, e in enumerate(entries):
        tag = f"entries[{i}]"
        if not isinstance(e, dict):
            errors.append(f"{tag}: not an object")
            continue
        eid = e.get("id")
        if not isinstance(eid, str) or not eid.strip():
            errors.append(f"{tag}: missing id")
        elif eid in seen_ids:
            errors.append(f"{tag}: duplicate id {eid!r}")
        else:
            seen_ids.add(eid)
            tag = f"entries[{i}]({eid})"

        if e.get("enabled") is not True and e.get("enabled") is not False:
            errors.append(f"{tag}: enabled must be bool")
        if e.get("difficulty") not in _DIFFICULTIES:
            errors.append(f"{tag}: bad difficulty {e.get('difficulty')!r}")
        if not isinstance(e.get("category"), str) \
                or not e.get("category", "").strip():
            errors.append(f"{tag}: category must be non-empty str")

        answer = e.get("answer")
        if not isinstance(answer, str) or not answer.strip():
            errors.append(f"{tag}: missing answer")

        names = e.get("names")
        names_ok = False
        if not isinstance(names, dict):
            errors.append(f"{tag}: names must be an object")
        else:
            for lang in ("en", "ru", "kk"):
                v = names.get(lang)
                if isinstance(v, str) and v.strip():
                    names_ok = True
            if not names_ok:
                errors.append(f"{tag}: names need en/ru/kk value")

        accepted = e.get("accepted")
        acc_norms: set[str] = set()
        if not isinstance(accepted, list) or not accepted:
            errors.append(f"{tag}: accepted must be non-empty list")
        else:
            for a in accepted:
                if not isinstance(a, str) or not a.strip():
                    errors.append(f"{tag}: accepted item not str")
                    continue
                n = _norm(a)
                if not n or len(n) > 120:
                    errors.append(f"{tag}: bad accepted {a!r}")
                    continue
                iso2 = str(e.get("iso2") or "")
                iso3 = str(e.get("iso3") or "")
                if (iso2 and n == _norm(iso2)) \
                        or (iso3 and n == _norm(iso3)):
                    errors.append(
                        f"{tag}: ISO code accepted {a!r}")
                    continue
                if n in acc_norms:
                    errors.append(f"{tag}: duplicate accepted {a!r}")
                    continue
                acc_norms.add(n)
                if n in global_acc and global_acc[n] != eid:
                    errors.append(
                        f"{tag}: accepted {a!r} shared with "
                        f"{global_acc[n]!r}")
                else:
                    global_acc[n] = str(eid)
            if isinstance(answer, str) and answer.strip() \
                    and _norm(answer) not in acc_norms:
                errors.append(f"{tag}: answer not in accepted")

        media = e.get("media")
        flag = media.get("flag") if isinstance(media, dict) else None
        if not isinstance(flag, str) or not flag.strip():
            errors.append(f"{tag}: media.flag required")
        elif not _ASSET_ID_RE.match(flag):
            errors.append(f"{tag}: bad media.flag {flag!r}")
        iso2 = e.get("iso2")
        if iso2 is not None:
            if not isinstance(iso2, str) or not _ISO2_RE.match(iso2):
                errors.append(f"{tag}: bad iso2 {iso2!r}")
            elif iso2 in seen_iso2:
                errors.append(f"{tag}: duplicate iso2 {iso2!r}")
            else:
                seen_iso2.add(iso2)
            if isinstance(iso2, str) and _ISO2_RE.match(iso2) \
                    and isinstance(flag, str) \
                    and flag != f"flag_{iso2}":
                errors.append(
                    f"{tag}: media.flag {flag!r} != flag_{iso2}")
    return errors


_CATALOG = CatalogSpec(
    validate=_validate_catalog,
    bundled=_bundled,
    bundled_version=_bundled_version,
    entry_fields=("answer", "names", "accepted", "media"),
    required_fields=("answer", "names", "accepted", "media"),
    locale="multi",
)
_MEDIA = MediaSpec(manifest=f"{_MEDIA_DIR}/manifest.json")


# ------------------------------------------------------------- hooks

def _entry_asset(content: Mapping[str, Any]) -> str | None:
    media = content.get("media")
    if isinstance(media, dict):
        aid = media.get("flag")
        if isinstance(aid, str) and aid.strip():
            return aid.strip()
    return None


def _make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                 rng, *, content: Mapping[str, Any] | None = None
                 ) -> dict[str, Any] | None:
    """Скрытая конфигурация: ответ + нормализованные ключи + media.

    Возвращает None (не-dict) при битой/неполной записи — тип
    пропускается fail-closed до публикации карточки."""
    if not isinstance(content, dict):
        return None
    asset = _entry_asset(content)
    if asset is None:
        return None
    answer = content.get("answer")
    accepted = content.get("accepted")
    if not isinstance(answer, str) or not answer.strip() \
            or not isinstance(accepted, list) or not accepted:
        return None
    keys = sorted({_norm(a) for a in accepted if _norm(a)})
    if _norm(answer) not in keys:
        keys.append(_norm(answer))
    if not keys:
        return None
    names = content.get("names")
    names = {str(k): str(v) for k, v in names.items()
             if isinstance(k, str) and isinstance(v, str)} \
        if isinstance(names, dict) else {}
    return {
        "answer": answer.strip(),
        "names": names,
        "answer_keys": keys,
        "iso2": str(content.get("iso2") or ""),
        "category": str(content.get("category") or ""),
        "difficulty": str(content.get("difficulty") or ""),
        "content_id": str(content.get("id") or ""),
        "media": {"flag": asset},
    }


def _public_payload(config: Mapping[str, Any], *, now: float | None = None,
                    start_ts: float | None = None) -> dict[str, Any]:
    """Публичная карточка: только флаг и регион — без ответа."""
    iso2 = str(config.get("iso2") or "")
    flag = _flag_emoji(iso2)
    puzzle = (f"{flag}  Какая это страна?" if flag
              else "Какая это страна по флагу?")
    cat = str(config.get("category") or "").strip()
    hint = f"Регион: {cat}" if cat else None
    return {"puzzle": puzzle, "hint": hint}


def _validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """chat_first_correct: точное совпадение с accepted-ключами."""
    if ctx.kind != "chat":
        return None
    actions = ctx.actions or {}
    if actions.get("winner") is not None:
        return None
    n = _norm(ctx.text)
    if not n:
        return None
    keys = ctx.config.get("answer_keys")
    if not isinstance(keys, (list, tuple, set)):
        return None
    if n not in set(keys):
        return None
    return ActionVerdict(
        ok=True,
        patch={"winner": int(ctx.user_id), "winner_ts": ctx.now},
        finish="correct_answer",
        ack="Верно!")


def _compute_outcome(config: Mapping[str, Any], actions: Mapping[str, Any],
                     prize: Mapping[str, Any], now: float) -> dict[str, Any]:
    w = (actions or {}).get("winner")
    if w is None:
        return {"winners": [], "reason": "timeout", "payout": None,
                "detail": "никто не угадал"}
    uid = int(w)
    payout = None
    if str((prize or {}).get("type") or "") != "item":
        try:
            payout = int((prize or {}).get("amount") or 0)
        except (TypeError, ValueError):
            payout = None
    return {"winners": [uid], "reason": "correct_answer",
            "payout": payout,
            "detail": f"страна: {config.get('answer')}"}


def _reveal(config: Mapping[str, Any]) -> str | None:
    answer = str((config or {}).get("answer") or "").strip()
    return answer or None


SPEC = GameSpec(
    game_id=GAME_ID,
    title="Угадай страну по флагу",
    category="География",
    duration=_DURATION,
    input_mode=InputMode.CHAT_FIRST_CORRECT,
    difficulty="medium",
    version=1,
    actions=(),
    ui=UiSpec(
        icon="🏳️",
        title="Угадай страну по флагу",
        accent=0x2E8B57,
        rule="Первый верный ответ в чате забирает приз.",
        chat_hint="Напишите название страны (RU / EN / KK)."),
    catalog=_CATALOG,
    media=_MEDIA,
    item_prize=True,
    slowmode=True,
    make_config=_make_config,
    public_payload=_public_payload,
    validate_action=_validate_action,
    compute_outcome=_compute_outcome,
    reveal=_reveal,
    attempt_shaped=_attempt_shaped,
)

register(SPEC)
