"""Quiz Library — read-only проекция пакетов Quiz Time для Control Center.

Только чтение: никакие записи в quiz_*/packs/revisions/jobs этот модуль
не выполняет. Горячие пути — чистые функции над уже загруженными
строками БД и IR-словарями ревизий.

Источники данных:
- ``quiz_packs`` / ``quiz_questions`` — legacy (V1) импорт SIQ;
- ``quiz_v2_revisions`` — immutable IR-ревизии (JSONB ``ir`` +
  ``asset_manifest``); questions/answers/media выводятся из IR;
- ``quiz_v2_prepare_jobs`` — durable статусы подготовки;
- ``quiz_v2_assets`` — зеркало manifest (status per asset_key).

Media resolution (path contract Agent 02):
- ``storage_path`` — оригинал внутри ``DATA_DIR/quiz_time_v2_media/
  pack_<id>/`` (posix rel, никогда не удаляется);
- ``prepared_path`` — плоское имя файла в ``DATA_DIR/quiz_time_v2/
  prepared/`` (LRU, content-addressed).

Path safety: все filesystem-кандидаты проходят safe-rel нормализацию
и containment-check относительно разрешённого root; наружу отдаются
только файлы внутри этих корней.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import Any

# MIME-allowlist для preview: активный контент (html/svg/js) никогда
# не отдаётся — §12.1 contracts (HTML только как неисполняемый контекст).
SERVABLE_MIME_PREFIXES = ("image/", "audio/", "video/")
SERVABLE_MIME_EXACT = {
    "image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp",
    "audio/mpeg", "audio/mp3", "audio/ogg", "audio/wav", "audio/x-wav",
    "audio/mp4", "audio/x-m4a", "audio/aac", "audio/flac", "audio/opus",
    "audio/webm",
    "video/mp4", "video/webm", "video/quicktime",
}
BLOCKED_MIME = {"text/html", "application/xhtml+xml", "image/svg+xml"}

MAX_PREVIEW_BYTES = 64 * 1024 * 1024

_PHASE_KIND_RANK = {"question": 0, "answer": 1, "explanation": 2}


def safe_rel(rel: str) -> str | None:
    """Нормализовать posix-rel путь; None при выходе за пределы root.

    Зеркалит ``assets._safe_relpath``: NFC, ``\\`` -> ``/``,
    запрет absolute/``..``/пустого.
    """
    if not rel:
        return None
    v = unicodedata.normalize("NFC", str(rel)).replace("\\", "/")
    v = v.lstrip("/")
    p = PurePosixPath(v)
    if p.is_absolute() or ".." in p.parts or not v:
        return None
    return "/".join(p.parts)


def resolve_within(root: Path, rel: str) -> Path | None:
    """abs path ``root/rel`` если существует файл и не выходит из root."""
    s = safe_rel(rel)
    if s is None:
        return None
    try:
        root_r = Path(root).resolve()
        cand = root_r.joinpath(*PurePosixPath(s).parts).resolve()
    except (OSError, ValueError):
        return None
    if cand == root_r or root_r not in cand.parents:
        return None
    return cand if cand.is_file() else None


def mime_allowed(mime: str, filename: str = "") -> bool:
    """True если mime безопасен для inline-preview в браузере."""
    m = (mime or "").split(";")[0].strip().lower()
    if m in BLOCKED_MIME:
        return False
    if m in SERVABLE_MIME_EXACT:
        return True
    if any(m.startswith(p) for p in SERVABLE_MIME_PREFIXES):
        # image/svg+xml уже заблокирован выше; audio/x-* и пр. — ok
        return not m.endswith("+xml")
    if not m:
        # fallback по расширению, если mime не задан
        ext = Path(filename).suffix.lower()
        return ext in {
            ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp",
            ".mp3", ".ogg", ".oga", ".wav", ".m4a", ".opus", ".flac",
            ".mp4", ".webm", ".mov",
        }
    return False


def guess_mime(filename: str, fallback: str = "") -> str:
    import mimetypes
    m = mimetypes.guess_type(filename)[0] or ""
    return m or (fallback or "").split(";")[0].strip()


# ------------------------------------------------------- IR flattening

def _item_dict(it: Any) -> dict[str, Any]:
    return it if isinstance(it, dict) else {}


def _phase_items(phase: dict[str, Any]) -> list[dict[str, Any]]:
    return [_item_dict(i) for i in (phase.get("items") or [])]


def _item_kind(it: dict[str, Any]) -> str:
    return str(it.get("kind") or "text").lower()


def phase_text(phase: dict[str, Any] | None) -> str:
    """Текстовые items фазы, склеенные в строку (порядок сохранён)."""
    if not phase:
        return ""
    parts = [
        str(it.get("value") or "")
        for it in _phase_items(phase)
        if _item_kind(it) == "text" and str(it.get("value") or "")
    ]
    return "\n".join(parts).strip()


def phase_media(phase: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Медиа-items фазы в исходном порядке: kind/asset_key/value."""
    if not phase:
        return []
    out = []
    for it in _phase_items(phase):
        kind = _item_kind(it)
        if kind in ("image", "audio", "video", "html"):
            extra = it.get("extra") if isinstance(it.get("extra"), dict) \
                else {}
            out.append({
                "kind": kind,
                "asset_key": it.get("asset_key"),
                "value": str(it.get("value") or ""),
                "placement": str(it.get("placement") or "screen"),
                "duration_ms": it.get("duration_ms"),
                "parallel_group": it.get("parallel_group"),
                "seq": bool(extra.get("qt2_seq")),
                "au_cover": bool(extra.get("qt2_au_cover")),
            })
    return out


def _phases_of(q: dict[str, Any]) -> list[dict[str, Any]]:
    phases = [p for p in (q.get("phases") or []) if isinstance(p, dict)]
    return sorted(
        phases,
        key=lambda p: _PHASE_KIND_RANK.get(str(p.get("kind") or ""), 9))


def answer_summary(answer: dict[str, Any] | None) -> dict[str, Any]:
    """Каноническая серверная семантика ответа (AnswerSpec)."""
    a = answer if isinstance(answer, dict) else {}
    kind = str(a.get("kind") or "aliases")
    out: dict[str, Any] = {
        "kind": kind,
        "case_sensitive": bool(a.get("case_sensitive")),
    }
    aliases = [str(x) for x in (a.get("aliases") or []) if str(x) != ""]
    composite = [str(x) for x in (a.get("composite") or [])
                 if str(x) != ""]
    choices_raw = a.get("choices") or []
    if isinstance(choices_raw, (str, dict)):
        choices_raw = [choices_raw]
    choices = []
    for c in choices_raw:
        if isinstance(c, str):
            choices.append({"id": "", "text": c, "correct": False,
                            "asset_key": None})
        elif isinstance(c, dict):
            choices.append({
                "id": str(c.get("id") or ""),
                "text": str(c.get("text") or c.get("label") or ""),
                "correct": bool(c.get("correct")),
                "asset_key": c.get("asset_key"),
            })
    numeric = a.get("numeric")
    out.update({
        "aliases": aliases,
        "composite": composite,
        "choices": choices,
        "numeric": dict(numeric) if isinstance(numeric, dict) else None,
        "display": answer_display(kind, aliases, composite, choices,
                                  numeric),
    })
    return out


def answer_display(a_kind: str, aliases: list[str], composite: list[str],
                   choices: list[dict[str, Any]],
                   numeric: dict[str, Any] | None) -> str:
    """Человекочитаемая строка канонического ответа для панели."""
    if a_kind == "aliases":
        return " / ".join(aliases)
    if a_kind == "composite":
        return " + ".join(composite)
    if a_kind == "choice":
        correct = [c["text"] for c in choices if c.get("correct")]
        return " / ".join(correct) if correct else ""
    if a_kind == "numeric" and isinstance(numeric, dict):
        parts = []
        for k in ("minimum", "maximum", "step", "tolerance", "unit"):
            if numeric.get(k) not in (None, ""):
                parts.append(f"{k}={numeric[k]}")
        return ", ".join(parts)
    return ""


def flatten_question(q: dict[str, Any],
                     round_name: str = "",
                     theme_name: str = "") -> dict[str, Any]:
    """Один QuestionIR-dict -> плоская запись для списка/детали."""
    phases = _phases_of(q)
    qphase = next((p for p in phases if p.get("kind") == "question"),
                  None)
    aphase = next((p for p in phases if p.get("kind") == "answer"), None)
    ephase = next((p for p in phases
                   if p.get("kind") == "explanation"), None)
    q_media = phase_media(qphase)
    a_media = phase_media(aphase)
    e_items = _phase_items(ephase) if ephase else []
    answer = answer_summary(q.get("answer"))
    text = phase_text(qphase)
    media_keys = [str(m.get("asset_key")) for m in q_media
                  if m.get("asset_key")]
    media_keys += [str(m.get("asset_key")) for m in a_media
                   if m.get("asset_key")]
    return {
        "question_key": str(q.get("question_key") or ""),
        "ordinal": int(q.get("ordinal") or 0),
        "fingerprint": str(q.get("fingerprint") or ""),
        "source_format": str(q.get("source_format") or ""),
        "question_type": str(q.get("question_type") or ""),
        "round_name": str(q.get("round_name") or round_name or ""),
        "theme_name": str(q.get("theme_name") or theme_name or ""),
        "cost": q.get("cost"),
        "status": str(q.get("status") or "active"),
        "exclude_reason": q.get("exclude_reason"),
        "diagnostics": [str(d) for d in (q.get("diagnostics") or [])],
        "text": text,
        "text_preview": text[:160],
        "question_media": q_media,
        "answer_media": a_media,
        "explanation_text": phase_text(ephase),
        "explanation_items": [
            {"kind": _item_kind(i),
             "value": str(i.get("value") or ""),
             "asset_key": i.get("asset_key")}
            for i in e_items],
        "answer_phase_text": phase_text(aphase),
        "answer": answer,
        # сырой AnswerSpec-dict — нужен для legacy verdict
        # (session.match_answer_spec) в acceptance-test; в списке
        # не отдаётся (router выбирает поля явно).
        "answer_spec": (q.get("answer")
                        if isinstance(q.get("answer"), dict) else {}),
        "search_text": " ".join(
            [text, str(answer.get("display") or "")]
            + [str(x) for x in (answer.get("aliases") or [])]
            + [str(x) for x in (answer.get("composite") or [])]
            + [str(c.get("text") or "")
               for c in (answer.get("choices") or [])]
        ).lower(),
        "media_asset_keys": media_keys,
        "media_kinds": sorted({m["kind"] for m in q_media + a_media}),
        "has_media": bool(q_media or a_media),
        "authors": [dict(a) for a in (q.get("authors") or [])
                    if isinstance(a, dict)],
        "sources": [dict(s) for s in (q.get("sources") or [])
                    if isinstance(s, dict)],
        "comments": str(q.get("comments") or ""),
        "showman_comments": str(q.get("showman_comments") or ""),
    }


def flatten_ir_questions(ir: dict[str, Any]) -> list[dict[str, Any]]:
    """Все вопросы IR (rounds->themes->questions) в порядке пакета."""
    out: list[dict[str, Any]] = []
    for rnd in (ir.get("rounds") or []):
        if not isinstance(rnd, dict):
            continue
        rname = str(rnd.get("name") or "")
        for th in (rnd.get("themes") or []):
            if not isinstance(th, dict):
                continue
            tname = str(th.get("name") or "")
            for q in (th.get("questions") or []):
                if isinstance(q, dict):
                    out.append(flatten_question(q, rname, tname))
    out.sort(key=lambda x: (x["round_name"], x["theme_name"],
                            x["ordinal"], x["question_key"]))
    return out


def rounds_themes_summary(questions: Iterable[dict[str, Any]]
                          ) -> dict[str, Any]:
    """Round/theme разбивка для pack detail (из плоских вопросов)."""
    rounds: dict[str, dict[str, Any]] = {}
    for q in questions:
        r = rounds.setdefault(q["round_name"] or "—",
                              {"name": q["round_name"] or "—",
                               "questions": 0, "themes": {}})
        r["questions"] += 1
        tname = q["theme_name"] or "—"
        t = r["themes"].setdefault(
            tname, {"name": tname, "questions": 0})
        t["questions"] += 1
    out = []
    for r in rounds.values():
        out.append({
            "name": r["name"],
            "questions": r["questions"],
            "themes": sorted(r["themes"].values(),
                             key=lambda t: (-t["questions"], t["name"])),
        })
    out.sort(key=lambda r: (-r["questions"], r["name"]))
    return {"rounds": out}


def media_breakdown(questions: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Счётчики вопросов/медиа по kind для pack detail."""
    q_with = 0
    kinds: dict[str, int] = {}
    total_items = 0
    for q in questions:
        if q["has_media"]:
            q_with += 1
        for k in q["media_kinds"]:
            kinds[k] = kinds.get(k, 0) + 1
        total_items += len(q["question_media"]) + len(q["answer_media"])
    return {"questions_with_media": q_with,
            "media_kind_questions": kinds,
            "media_items_total": total_items}


# ------------------------------------------------------- admission merge

def merge_admission(questions: list[dict[str, Any]],
                    admission: dict[str, Any] | None
                    ) -> list[dict[str, Any]]:
    """Добавить per-question admission verdict (playability) к записям.

    ``admission`` — ``AdmissionReport.to_dict()`` (questions[] с
    question_key/status/playable/primary_reason/...)."""
    by_key: dict[str, dict[str, Any]] = {}
    for qa in ((admission or {}).get("questions") or []):
        if isinstance(qa, dict) and qa.get("question_key"):
            by_key[str(qa["question_key"])] = qa
    for q in questions:
        qa = by_key.get(q["question_key"])
        if qa is None:
            q["admission"] = {"status": "unknown", "playable": False,
                              "primary_reason": ""}
            continue
        q["admission"] = {
            "status": str(qa.get("status") or ""),
            "playable": bool(qa.get("playable")),
            "primary_reason": str(qa.get("primary_reason") or ""),
            "primary_stage": str(qa.get("primary_stage") or ""),
            "answer_kind": str(qa.get("answer_kind") or ""),
            "media_kinds": list(qa.get("media_kinds") or []),
            "ux_class": str(qa.get("ux_class") or ""),
            "technical_reason": str(qa.get("technical_reason") or ""),
            "runtime_reason": str(qa.get("runtime_reason") or ""),
        }
    return questions


def filter_questions(
    questions: list[dict[str, Any]], *,
    q: str = "", theme: str = "", round_name: str = "",
    media: str = "", playability: str = "", status: str = "",
    enabled: bool | None = None,
    answer_class: str = "", smart: str = "",
    exclude_reason: str = "",
    smart_map: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """In-memory фильтрация плоских вопросов (V2 revision view).

    Уже после merge_admission. ``playability`` — admission.status
    (playable|supported|unsupported|invalid|pending|runtime_blocked)
    или 'excluded' для importer-excluded; 'all'/'' — без фильтра.
    """
    ql = q.strip().lower()
    out = []
    for it in questions:
        if ql and ql not in (it.get("search_text") or "") \
                and ql not in (it["theme_name"] or "").lower() \
                and ql not in (it["round_name"] or "").lower():
            continue
        if theme and it["theme_name"] != theme:
            continue
        if round_name and it["round_name"] != round_name:
            continue
        if media == "with" and not it["has_media"]:
            continue
        if media == "without" and it["has_media"]:
            continue
        if media in ("image", "audio", "video", "html") \
                and media not in it["media_kinds"]:
            continue
        adm = it.get("admission") or {}
        if playability and playability != "all":
            if playability == "excluded":
                if it["status"] != "excluded":
                    continue
            elif str(adm.get("status") or "") != playability:
                continue
        if status and it["status"] != status:
            continue
        if enabled is not None and bool(it.get("enabled", True)) != enabled:
            continue
        if exclude_reason:
            er = str(it.get("exclude_reason") or "")
            if exclude_reason.lower() not in er.lower():
                continue
        if answer_class or (smart and smart != "all"):
            sm = (smart_map or {}).get(it["question_key"])
            if answer_class:
                want = "" if answer_class == "none" else answer_class
                if (sm or {}).get("answer_class") != want:
                    continue
            if smart and smart != "all":
                if smart == "none":
                    if sm is not None:
                        continue
                elif (sm or {}).get("coverage_status") != smart:
                    continue
        out.append(it)
    return out


# ------------------------------------------------ Smart Answers preview
#
# Read-only поверх quiz_v2_acceptance_artifacts (shadow compiler P0,
# integration 43a3cbd3). Артефакты — immutable, keyed by
# (revision_id, question_key, compiler_fingerprint); библиотека только
# читает. Никакого влияния на gameplay/scoring — см. PREVIEW_API.md
# (feat/qt2-smart-answers-p1) и LIBRARY_INTEGRATION.md.

SMART_COVERAGE_STATUSES = (
    "full", "partial_budget", "uncoverable", "budget_overflow")


def _artifact_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            import json as _json
            d = _json.loads(raw)
            return d if isinstance(d, dict) else {}
        except ValueError:
            return {}
    return {}


def smart_summaries(rows: Iterable[dict[str, Any]]
                    ) -> dict[str, dict[str, Any]]:
    """acceptance_artifacts rows -> {question_key: summary}.

    Берём самый свежий артефакт на вопрос (append-only история
    fingerprints — показываем последний compile).
    """
    latest: dict[str, tuple[str, dict[str, Any]]] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        qk = str(row.get("question_key") or "")
        if not qk:
            continue
        art = _artifact_dict(row.get("artifact"))
        cov = art.get("coverage") or {}
        ts = str(row.get("created_at") or "")
        cur = latest.get(qk)
        if cur is not None and cur[0] > ts:
            continue
        latest[qk] = (ts, {
            "coverage_status": str(cov.get("status") or ""),
            "answer_class": str(art.get("answer_class") or ""),
            "answer_kind": str(art.get("answer_kind") or ""),
            "accepted_count": int(cov.get("accepted_alias_count")
                                  or len(art.get("accepted") or [])),
            "rejected_count": len(art.get("rejected") or []),
            "regex_count": int(cov.get("regex_count") or 0),
            "regex_budget": int(cov.get("regex_budget") or 0),
            "compiler_fingerprint": str(
                art.get("compiler_fingerprint")
                or row.get("compiler_fingerprint") or ""),
        })
    return {qk: summ for qk, (_ts, summ) in latest.items()}


async def acceptance_summaries(revision_id: int
                               ) -> dict[str, dict[str, Any]]:
    """Сводки Smart Answers по ревизии — один запрос (anti-N+1)."""
    from storage.quiz_time_v2_store import QuizTimeV2Store
    rows = await QuizTimeV2Store().acceptance_artifacts(int(revision_id))
    return smart_summaries(rows)


def smart_preview(artifact: dict[str, Any] | None) -> dict[str, Any] | None:
    """preview/1 payload из artifact dict (контракт smart-answers)."""
    if not artifact:
        return None
    try:
        from services.quiz_time.v2.smart import preview as SP
        return SP.acceptance_preview(artifact)
    except Exception:  # noqa: BLE001 — preview must not break detail
        return None


def smart_test_verdict(artifact: dict[str, Any] | None,
                       message: str) -> dict[str, Any]:
    """Ожидаемый вердикт shadow-движка для произвольного ответа.

    Whole-message семантика acceptance/1: вход нормализуется тем же
    ``smart.normalize``, что и compiler, и сравнивается по
    norm.key/compact с accepted-множеством артефакта. Это НЕ live
    scoring — shadow_only preview (experimental).
    """
    art = _artifact_dict(artifact)
    out: dict[str, Any] = {
        "shadow_only": True,
        "experimental": True,
        "message": message or "",
        "accepted": False,
        "matched_alias": None,
        "matched_layer": None,
        "normalized_key": "",
        "normalized_surface": "",
        "matching_mode": str(art.get("matching_mode") or ""),
        "compiler_fingerprint": str(
            art.get("compiler_fingerprint") or ""),
    }
    if not art:
        out["error"] = "no_artifact"
        return out
    try:
        from services.quiz_time.v2.smart import normalize as SN
        nf = SN.normalize(message or "")
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"normalize_failed:{type(exc).__name__}"
        return out
    out["normalized_key"] = nf.key
    out["normalized_surface"] = nf.surface
    keys: dict[str, tuple[str, str]] = {}
    for a in (art.get("accepted") or []):
        if not isinstance(a, dict):
            continue
        norm = a.get("norm") or {}
        prov = a.get("provenance") or {}
        for k in (norm.get("key"), norm.get("compact")):
            ks = str(k or "")
            if ks and ks not in keys:
                keys[ks] = (str(a.get("text") or ""),
                            str(prov.get("layer") or ""))
    for cand in (nf.key, nf.compact):
        hit = keys.get(str(cand or ""))
        if hit:
            out["accepted"] = True
            out["matched_alias"], out["matched_layer"] = hit
            break
    return out


# ------------------------------------------------------------- V2 assets

def v2_media_roots() -> tuple[Path, Path]:
    """(originals_root, prepared_root) для V2 media.

    Константы из preparation.py/host.py: originals —
    ``DATA_DIR/quiz_time_v2_media/pack_<id>``, prepared —
    ``DATA_DIR/quiz_time_v2/prepared`` (AssetStore root).
    """
    import config
    base = Path(getattr(config, "DATA_DIR", Path("data")))
    return (base / "quiz_time_v2_media",
            base / "quiz_time_v2" / "prepared")


def v2_asset_entry(revision: dict[str, Any],
                   asset_key: str) -> dict[str, Any] | None:
    """Manifest entry по asset_key из immutable asset_manifest ревизии."""
    for a in (revision.get("asset_manifest") or []):
        if isinstance(a, dict) and str(a.get("key") or "") == asset_key:
            return a
    return None


def v2_asset_candidates(pack_id: int, revision: dict[str, Any],
                        entry: dict[str, Any],
                        variant: str = "auto"
                        ) -> tuple[Path | None, Path | None, str]:
    """Разрешённые (source_path, prepared_path, chosen_variant).

    variant: 'prepared' | 'source' | 'auto' (prepared -> source fallback).
    """
    originals_root, prepared_root = v2_media_roots()
    pack_root = originals_root / f"pack_{int(pack_id)}"
    src = dst = None
    storage_rel = str(entry.get("storage_path") or "")
    prepared_rel = str(entry.get("prepared_path") or "")
    if prepared_rel:
        # prepared — плоское имя в prepared/ (как AssetStore.prepared_path)
        s = safe_rel(prepared_rel)
        if s is not None and "/" not in s \
                and not s.endswith(".meta.json") \
                and ".tmp-" not in s and not s.startswith("."):
            cand = prepared_root / s
            try:
                if cand.is_file():
                    dst = cand
            except OSError:
                dst = None
    if storage_rel:
        src = resolve_within(pack_root, storage_rel)
    if variant == "prepared":
        return src, dst, "prepared"
    if variant == "source":
        return src, dst, "source"
    if dst is not None:
        return src, dst, "prepared"
    return src, dst, "source"


def composed_assets_for_question(
        revision: dict[str, Any], question_key: str
) -> list[dict[str, Any]]:
    """Синтетические composition-записи manifest'а для вопроса.

    Agent 00 (cb54fbcb): prepare пишет seq/au-композиции как
    ``av:{question_key}:{phase}:{group}`` записи с ``extra.qt2_comp``
    (policy=COMPOSITION_POLICY_VERSION, member_keys). Возвращаем
    только записи, чья ``extra.qt2_comp.question_key`` совпадает —
    чужие вопросы/фазы не пересекаются по построению ключа.
    """
    out: list[dict[str, Any]] = []
    for a in (revision.get("asset_manifest") or []):
        if not isinstance(a, dict):
            continue
        extra = a.get("extra") if isinstance(a.get("extra"), dict) else {}
        comp = extra.get("qt2_comp")
        if not isinstance(comp, dict):
            continue
        if str(comp.get("question_key") or "") != question_key:
            continue
        out.append({
            "key": str(a.get("key") or ""),
            "kind": str(a.get("kind") or ""),
            "mime": str(a.get("mime") or ""),
            "size": int(a.get("size") or 0),
            "sha256": str(a.get("sha256") or "")[:16],
            "status": str(a.get("status") or ""),
            "policy": comp.get("policy"),
            "phase": str(comp.get("phase") or ""),
            "group": str(comp.get("group") or ""),
            "member_keys": [str(k) for k in
                            (comp.get("member_keys") or [])],
            "duration_ms": comp.get("duration_ms")
                or extra.get("duration_ms"),
            "prepared_path": str(a.get("prepared_path") or ""),
        })
    return out


def asset_public(entry: dict[str, Any], *,
                 has_source: bool, has_prepared: bool,
                 pack_id: int, revision_id: int) -> dict[str, Any]:
    """Публичная карточка asset'а для question detail (без путей)."""
    return {
        "key": str(entry.get("key") or ""),
        "kind": str(entry.get("kind") or ""),
        "mime": str(entry.get("mime") or ""),
        "size": int(entry.get("size") or 0),
        "status": str(entry.get("status") or "pending"),
        "source_ref": str(entry.get("source_ref") or ""),
        "has_source": has_source,
        "has_prepared": has_prepared,
        "content_url": (
            f"/api/quiz-library/packs/{int(pack_id)}"
            f"/revisions/{int(revision_id)}/assets/content"
            f"?key={_urlq(str(entry.get('key') or ''))}"
            f"&variant=auto"),
        "source_url": (
            f"/api/quiz-library/packs/{int(pack_id)}"
            f"/revisions/{int(revision_id)}/assets/content"
            f"?key={_urlq(str(entry.get('key') or ''))}"
            f"&variant=source"
            if has_source else None),
        "prepared_url": (
            f"/api/quiz-library/packs/{int(pack_id)}"
            f"/revisions/{int(revision_id)}/assets/content"
            f"?key={_urlq(str(entry.get('key') or ''))}"
            f"&variant=prepared"
            if has_prepared else None),
    }


def _urlq(s: str) -> str:
    from urllib.parse import quote
    return quote(s, safe="")


# ------------------------------------------------------------- V1 media

def v1_media_path(pack: dict[str, Any], rel: str) -> Path | None:
    """V1 media: ``pack.media_dir/<relative_path>`` с containment."""
    media_dir = str(pack.get("media_dir") or "")
    if not media_dir:
        return None
    return resolve_within(Path(media_dir), rel)


# -------------------------------------------------------- revision pins

async def revision_pin_counts(revision_ids: Iterable[int]
                              ) -> dict[int, dict[str, int]]:
    """Сколько сессий запинено на ревизию (active = не terminal).

    Read-only SELECT по quiz_v2_session_revisions + quiz_sessions.
    """
    from storage.db import get_pool
    ids = [int(i) for i in revision_ids]
    if not ids:
        return {}
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT sr.revision_id,
                   count(*) AS total,
                   count(*) FILTER (
                       WHERE s.state NOT IN
                           ('finished','cancelled','failed')
                   ) AS active
            FROM quiz_v2_session_revisions sr
            JOIN quiz_sessions s ON s.id = sr.session_id
            WHERE sr.revision_id = ANY($1::bigint[])
            GROUP BY sr.revision_id
            """,
            ids)
    return {int(r["revision_id"]): {
        "total": int(r["total"]), "active": int(r["active"])}
        for r in rows}


async def revisions_for_packs(pack_ids: Iterable[int]
                             ) -> dict[int, list[dict[str, Any]]]:
    """Brief-ревизии для многих пакетов одним запросом (anti-N+1)."""
    from storage.db import get_pool
    ids = [int(p) for p in pack_ids]
    if not ids:
        return {}
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, pack_id, revision, source_format, source_digest,
                   compat_status, compat_verdicts, created_by, created_at
            FROM quiz_v2_revisions
            WHERE pack_id = ANY($1::bigint[])
            ORDER BY pack_id, revision DESC
            """,
            ids)
    import json as _json
    out: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        d = dict(r)
        cv = d.get("compat_verdicts")
        if isinstance(cv, str):
            try:
                d["compat_verdicts"] = _json.loads(cv)
            except ValueError:
                pass
        out.setdefault(int(d["pack_id"]), []).append(d)
    return out


async def pin_counts_for_packs(pack_ids: Iterable[int]
                              ) -> dict[int, dict[int, dict[str, int]]]:
    """pin counts по всем ревизиям набора пакетов одним запросом."""
    from storage.db import get_pool
    ids = [int(p) for p in pack_ids]
    if not ids:
        return {}
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT r.pack_id, sr.revision_id,
                   count(*) AS total,
                   count(*) FILTER (
                       WHERE s.state NOT IN
                           ('finished','cancelled','failed')
                   ) AS active
            FROM quiz_v2_session_revisions sr
            JOIN quiz_sessions s ON s.id = sr.session_id
            JOIN quiz_v2_revisions r ON r.id = sr.revision_id
            WHERE r.pack_id = ANY($1::bigint[])
            GROUP BY r.pack_id, sr.revision_id
            """,
            ids)
    out: dict[int, dict[int, dict[str, int]]] = {}
    for r in rows:
        out.setdefault(int(r["pack_id"]), {})[int(r["revision_id"])] = {
            "total": int(r["total"]), "active": int(r["active"])}
    return out


async def pack_revision_pin_counts(pack_id: int
                                   ) -> dict[int, dict[str, int]]:
    """pin counts по всем ревизиям пакета (для pack detail)."""
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT sr.revision_id,
                   count(*) AS total,
                   count(*) FILTER (
                       WHERE s.state NOT IN
                           ('finished','cancelled','failed')
                   ) AS active
            FROM quiz_v2_session_revisions sr
            JOIN quiz_sessions s ON s.id = sr.session_id
            JOIN quiz_v2_revisions r ON r.id = sr.revision_id
            WHERE r.pack_id = $1
            GROUP BY sr.revision_id
            """,
            int(pack_id))
    return {int(r["revision_id"]): {
        "total": int(r["total"]), "active": int(r["active"])}
        for r in rows}
