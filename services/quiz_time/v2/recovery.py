"""Quiz Time V2 — reimport & recovery orchestration (Agent 06).

Слой между .siq-архивом и ``QuizTimeV2Store``: оркестрация
``create_revision`` с идемпотентностью и без разрушения истории.

Два пути импорта:

1. **Canonical** — ``services.quiz_time.v2.importer`` (Agent 01,
   ``import_siq_v2_file``): полный SIQ v4/v5 → PackageIR +
   AssetManifestEntry + CompatReport, ``parser_version='siq-importer/1'``.
   Используется автоматически, когда модуль доступен; результат
   конвертируется в store-формат через контракты ``contracts.py``.

2. **Legacy adapter** — ``siq_pack_to_ir`` (siq.py → migration-grade
   IR): консервативный fallback для инспекции/rollback-референса.
   ЯВНО НЕ playable: ``compat_status='unsupported'`` + error-issue
   ``awaiting_canonical_import`` — до canonical parsing и подготовки
   media (Agent 02) ревизия не должна считаться playable. Нет
   ANSWER/EXPLANATION-фаз, ответы — только aliases, оригинальная
   последовательность rounds/themes сохранена лишь приближённо,
   media — 'pending' (существование файла в legacy media_dir НЕ
   означает prepared asset).

Миграция pack #N читает сохранённый локальный .siq
(``quiz_packs.zip_path``) — владельцу не нужно загружать файл
повторно. Оригинальный архив и legacy media НЕ изменяются и не
удаляются; legacy ``quiz_questions`` не трогаются. Синхронный
парсинг выполняется через ``asyncio.to_thread`` — event loop не
блокируется; суммарный объём media ограничен ``max_media_bytes``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from services.quiz_time.siq import SiqImportError, SiqPack, import_siq_file

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = "quiz-time-v2.ir/1"

#: parser_version legacy-адаптера — отдельный от canonical importer,
#: поэтому reimport canonical-парсером того же digest создаст НОВУЮ
#: ревизию (без разрушения adapter-ревизии).
ADAPTER_PARSER_VERSION = "qt2-agent06-siq-adapter/1"

_KIND_MAP = {
    "image": "image",
    "audio": "audio",
    "video": "video",
    "html": "html",
}


def _package_key(pack: SiqPack) -> str:
    """Стабильный package_key: @id пакета, иначе sha256 архива."""
    pid = (pack.package_id or "").strip()
    if pid:
        return pid
    return f"sha256:{pack.zip_sha256}"


def _src_ref(raw: dict[str, Any], kind: str) -> dict[str, Any]:
    """SiqPack authors/sources → SourceRef dict (linked-ref семантика
    сохраняется в ``raw``/``unresolved``/``resolved``)."""
    raw_str = str(raw.get("raw") or "")
    ref_id = str(raw.get("id") or raw.get("ref") or "")
    out = {
        "kind": kind,
        "raw": raw_str or json.dumps(raw, ensure_ascii=False),
        "ref_id": ref_id,
        "spec": str(raw.get("spec") or ""),
        "resolved": {k: v for k, v in raw.items()
                     if k not in ("raw", "id", "ref", "spec")},
        "unresolved": bool(raw.get("unresolved")),
    }
    return out


def _question_ir(pack_key: str, q: Any, media_keys: list[str],
                 source_format: str) -> dict[str, Any]:
    """SiqQuestion → QuestionIR dict (migration-grade).

    PUBLIC-фаза QUESTION содержит только текст вопроса и media items;
    правильные ответы — в серверном ``answer.aliases``, showman-комменты
    — в ``showman_comments`` (не в phases → RenderPlan leak-free по
    построению). Неразобранное (wrong_answers, siq-специфика) — в
    ``extra`` без интерпретации.
    """
    question_key = f"{pack_key}#{q.ordinal}"
    items: list[dict[str, Any]] = []
    if q.text:
        items.append({"kind": "text", "value": q.text,
                      "placement": "screen", "wait_for_finish": True})
    for i, mk in enumerate(media_keys):
        m = q.media[i] if i < len(q.media) else None
        kind = _KIND_MAP.get(getattr(m, "kind", "image"), "image")
        items.append({
            "kind": kind,
            "value": (getattr(m, "original_name", "")
                      or getattr(m, "relative_path", "") or ""),
            "asset_key": mk,
            "placement": "screen",
            "wait_for_finish": True,
        })
    phases = [{"kind": "question", "items": items}]
    return {
        "question_key": question_key,
        "ordinal": int(q.ordinal),
        "fingerprint": q.fingerprint or "",
        "source_format": source_format,
        "question_type": q.question_type or "",
        "round_name": q.round_name or "",
        "theme_name": q.theme_name or "",
        "phases": phases,
        "answer": {"kind": "aliases",
                   "aliases": list(q.right_answers or []),
                   "case_sensitive": False},
        "cost": q.cost,
        "comments": q.comments or "",
        "showman_comments": q.showman_comments or "",
        "sources": [_src_ref(s, "source") for s in (q.sources or [])],
        "media_asset_keys": list(media_keys),
        "status": q.status or "active",
        "exclude_reason": q.exclude_reason,
        "diagnostics": ([q.exclude_reason] if q.exclude_reason else []),
        "extra": {
            "migration": "qt2-agent06-siq-adapter",
            "wrong_answers": list(q.wrong_answers or []),
            "siq_cost": q.cost,
        },
    }


def siq_pack_to_ir(
    pack: SiqPack,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """SiqPack → (PackageIR dict, asset manifest, compat report dict).

    MIGRATION-GRADE, НЕ playable: compat_status всегда 'unsupported'
    с error-issue ``awaiting_canonical_import`` — adapter теряет
    ANSWER/EXPLANATION-фазы (все ответы — aliases), не строит
    оригинальную иерархию при повторяющихся именах и не готовит
    media. Canonical playable-ревизия создаётся importer'ом Agent 01
    (``siq-importer/1``) — см. ``migrate_pack_archive``.

    Детерминировано: одинаковый SiqPack → одинаковый IR.
    """
    pack_key = _package_key(pack)
    source_format = f"siq{pack.version}"

    manifest: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    active = 0
    # (round_name, theme_name, QuestionIR-dict) в исходном порядке.
    flat: list[tuple[str, str, dict[str, Any]]] = []
    for q in pack.questions:
        question_key = f"{pack_key}#{q.ordinal}"
        media_keys: list[str] = []
        for i, m in enumerate(q.media or []):
            akey = f"{question_key}/media/{i}"
            media_keys.append(akey)
            kind = _KIND_MAP.get(getattr(m, "kind", "image"), "image")
            rel = getattr(m, "relative_path", "") or ""
            ext = getattr(m, "external_url", None)
            if ext:
                # Внешние ссылки из пакетов НЕ скачиваются — rejected.
                status = "rejected"
            elif rel:
                # Локальный media — ТОЛЬКО 'pending': существование
                # файла в legacy media_dir не равно prepared asset
                # (подготовка — pipeline Agent 02).
                status = "pending"
            else:
                status = "missing"
            manifest.append({
                "key": akey,
                "kind": kind,
                "source_ref": (ext
                               or getattr(m, "original_name", "")
                               or rel),
                "archive_path": rel,
                "storage_path": "",
                "mime": getattr(m, "mime", "") or "",
                "size": int(getattr(m, "size", 0) or 0),
                "sha256": getattr(m, "sha256", "") or "",
                "status": status,
            })
            if status == "rejected":
                issues.append({
                    "code": "external_media",
                    "severity": "warning",
                    "detail": f"asset {akey}: external URL not fetched",
                    "question_key": question_key,
                })
        ir_q = _question_ir(pack_key, q, media_keys, source_format)
        if (q.status or "active") == "active":
            active += 1
        else:
            issues.append({
                "code": q.exclude_reason or "excluded",
                "severity": "warning",
                "detail": (q.exclude_reason or "question excluded "
                           "by siq parser"),
                "question_key": question_key,
            })
        flat.append(((q.round_name or "").strip() or "round",
                     (q.theme_name or "").strip() or "theme",
                     ir_q))

    total = len(pack.questions)
    # Adapter не является playable-представлением: даже при всех
    # active-вопросах статус 'unsupported' + error-issue. Это честный
    # маркер «ждём canonical importer», а не silent partial-play.
    compat_status = "unsupported"
    issues.insert(0, {
        "code": "awaiting_canonical_import",
        "severity": "error",
        "detail": ("qt2-agent06-siq-adapter is migration-grade: "
                   "no ANSWER/EXPLANATION phases, aliases-only "
                   "answers, pending assets — not playable until "
                   "siq-importer reimport"),
        "question_key": "",
    })
    if total == 0:
        issues.insert(0, {"code": "empty_package", "severity": "error",
                          "detail": "no questions", "question_key": ""})

    # Иерархия round → theme → questions. Группировка по
    # НЕПРЕРЫВНЫМ (round_name, theme_name) парам: одинаковые имена в
    # разных местах пакета НЕ объединяются ошибочно — каждый новый
    # «блок» получает собственные round_key/theme_key в порядке
    # появления, оригинальная последовательность сохраняется.
    ir_rounds: list[dict[str, Any]] = []
    cur_round: dict[str, Any] | None = None
    cur_round_name = ""
    cur_theme: dict[str, Any] | None = None
    cur_theme_name = ""
    for rname, tname, ir_q in flat:
        if rname != cur_round_name or cur_round is None:
            cur_round = {
                "round_key": f"{pack_key}/round/{len(ir_rounds)}",
                "name": rname, "themes": []}
            ir_rounds.append(cur_round)
            cur_round_name = rname
            cur_theme = None
            cur_theme_name = ""
        if tname != cur_theme_name or cur_theme is None:
            cur_theme = {
                "theme_key": (f"{cur_round['round_key']}"
                              f"/theme/{len(cur_round['themes'])}"),
                "name": tname, "questions": []}
            cur_round["themes"].append(cur_theme)
            cur_theme_name = tname
        cur_theme["questions"].append(ir_q)

    ir = {
        "package_key": pack_key,
        "name": pack.name or "",
        "siq_version": int(pack.version or 5),
        "language": pack.language or "",
        "difficulty": pack.difficulty,
        "publisher": pack.publisher or "",
        "restriction": pack.restriction or "",
        "date": pack.date or "",
        "authors": [_src_ref(a, "author") for a in (pack.authors or [])],
        "sources": [_src_ref(s, "source") for s in (pack.sources or [])],
        "comments": pack.comments or "",
        "tags": list(pack.tags or []),
        "rounds": ir_rounds,
        "warnings": list(pack.warnings or []),
        "source_digest": pack.zip_sha256 or "",
        "extra": {"migration": "qt2-agent06-siq-adapter"},
    }
    compat = {"status": compat_status, "issues": issues}
    return ir, manifest, compat


def _enum_value(v: Any) -> Any:
    return getattr(v, "value", v)


def _jsonable(v: Any) -> Any:
    """dataclass/enum → JSON-совместимый dict/list/scalar."""
    if is_dataclass(v) and not isinstance(v, type):
        return {k: _jsonable(x) for k, x in asdict(v).items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    return _enum_value(v)


def _canonical_import(zip_path: Path) -> dict[str, Any]:
    """Canonical importer Agent 01 → store-shaped import result.

    Возвращает dict: ir, asset_manifest, compat_status,
    compat_reasons, source_format, source_digest, parser_version,
    media_files, question_count. Синхронный — вызывать через
    ``asyncio.to_thread``.
    """
    from services.quiz_time.v2 import contracts as C
    from services.quiz_time.v2 import importer as imp

    res = imp.import_siq_v2_file(zip_path, media_dir=None)
    ir = C.ir_package_to_dict(res.package)
    manifest = [_jsonable(a) for a in (res.assets or ())]
    report = _jsonable(res.report)
    # §12.2: трёхуровневые verdicts — если importer их выставил
    # (поле report.verdicts / dict-ключ), сохраняем снимок; иначе {}
    # — классификатор Agent 07/01 владеет семантикой.
    verdicts = (report.get("verdicts")
                if isinstance(report, dict) else None)
    if verdicts is None:
        verdicts = getattr(res.report, "verdicts", None)
    digest = (res.package.source_digest
              or hashlib.sha256(zip_path.read_bytes()).hexdigest())
    return {
        "ir": ir,
        "asset_manifest": manifest,
        "compat_status": str(report.get("status") or "unsupported"),
        "compat_reasons": list(report.get("issues") or []),
        "compat_verdicts": _jsonable(verdicts) if verdicts else {},
        "source_format": f"siq{res.package.siq_version}",
        "source_digest": digest,
        "parser_version": getattr(imp, "PARSER_VERSION",
                                  "siq-importer/1"),
        "media_files": dict(res.media_files or {}),
        "question_count": sum(1 for _ in res.package.iter_questions()),
        "source_name": res.source_name or "",
        "canonical": True,
    }


def _legacy_import(zip_path: Path,
                   max_archive_bytes: int | None) -> dict[str, Any]:
    """Fallback: siq.py → migration-grade adapter (НЕ playable)."""
    pack = import_siq_file(str(zip_path), media_dir=None,
                           max_archive_bytes=max_archive_bytes)
    ir, manifest, compat = siq_pack_to_ir(pack)
    # §12.2 snapshot для adapter-ревизии: structural — lossy IR
    # (нет ANSWER/EXPLANATION → missing_phase), technical — media
    # pending до Agent 02, runtime — НЕ playable до canonical
    # importer. Честные вердикты, не маскируем под supported.
    verdicts = {
        "structural": {"status": "partial",
                       "codes": ["missing_phase"],
                       "detail": "adapter_ir_lossy"},
        "technical": {"status": "unknown",
                      "codes": [],
                      "detail": "assets_pending_agent02"},
        "runtime": {"status": "unsupported",
                    "codes": [],
                    "detail": "awaiting_canonical_import"},
    }
    return {
        "ir": ir,
        "asset_manifest": manifest,
        "compat_status": compat["status"],
        "compat_reasons": compat["issues"],
        "compat_verdicts": verdicts,
        "source_format": f"siq{pack.version}",
        "source_digest": pack.zip_sha256,
        "parser_version": ADAPTER_PARSER_VERSION,
        "media_files": {},
        "question_count": len(pack.questions),
        "source_name": pack.name or "",
        "canonical": False,
    }


def _canonical_importer_available() -> bool:
    try:
        from services.quiz_time.v2 import importer  # noqa: F401
    except ImportError:
        return False
    return True


async def reimport_revision(
    v2store: Any, *, pack_id: int, ir: dict[str, Any],
    asset_manifest: list[dict[str, Any]] | None = None,
    compat_status: str = "unsupported",
    compat_reasons: list[dict[str, Any]] | None = None,
    compat_verdicts: dict[str, Any] | None = None,
    source_format: str = "siq5",
    source_digest: str = "",
    parser_version: str = "siq-importer/1",
    ir_schema_version: str = _SCHEMA_VERSION,
    created_by: int | None = None,
) -> dict[str, Any]:
    """Idempotent reimport: та же (digest, parser_version) →
    существующая ревизия; исправленный parser (новый
    parser_version) для того же digest → новая immutable ревизия."""
    return await v2store.create_revision(
        pack_id=pack_id, ir=ir, asset_manifest=asset_manifest,
        compat_status=compat_status, compat_reasons=compat_reasons,
        compat_verdicts=compat_verdicts,
        source_format=source_format, source_digest=source_digest,
        parser_version=parser_version,
        ir_schema_version=ir_schema_version, created_by=created_by)


async def migrate_pack_archive(
    legacy_store: Any, v2store: Any, *, pack_id: int,
    created_by: int | None = None,
    max_archive_bytes: int | None = None,
    max_media_bytes: int = 512 * 1024 * 1024,
    asset_root: str | Path | None = None,
    producer: Callable[[Path], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Мигрировать legacy pack #N в V2-ревизию из его локального
    .siq-архива — владельцу НЕ нужно загружать файл повторно.

    - Оригинальный .siq и существующие media НЕ изменяются и не
      удаляются; legacy ``quiz_questions`` не трогаются.
    - Canonical путь — ``services.quiz_time.v2.importer`` Agent 01
      (когда доступен): полный IR, ``parser_version='siq-importer/1'``.
      Fallback — ``siq_pack_to_ir`` adapter с
      ``parser_version='qt2-agent06-siq-adapter/1'`` и
      ``compat_status='unsupported'`` (НЕ playable).
    - ``producer`` — инъекция альтернативного импорта
      (тесты/интеграция до merge importer'а): sync callable
      ``Path -> dict`` в формате ``_canonical_import``.
    - ``asset_root`` — необязательный staging-каталог для байтов
      ``media_files`` canonical-импорта (``asset_root/<pack_id>/
      <archive_path>``). Это НЕ legacy media_dir и НЕ destination
      повторной распаковки legacy-архива; без asset_root байты
      отбрасываются — они воспроизводимы из исходного .siq,
      подготовка media — зона Agent 02.
    - ``max_media_bytes`` — квота RAM/disk на сумму media_files.
    - Синхронный парсинг — в ``asyncio.to_thread``.
    - Повторный запуск идемпотентен (тот же digest+parser_version →
      created=False); canonical reimport после adapter-ревизии —
      новая ревизия без потери истории.
    """
    pack_row = await legacy_store.get_pack(pack_id)
    if pack_row is None:
        raise SiqImportError(f"pack_not_found:{pack_id}")
    zip_path = str(pack_row.get("zip_path") or "")
    if not zip_path or not Path(zip_path).is_file():
        raise SiqImportError(
            f"archive_missing:{pack_id}:{zip_path or '<empty>'}")

    zp = Path(zip_path)
    if producer is not None:
        imported = await asyncio.to_thread(producer, zp)
    elif _canonical_importer_available():
        imported = await asyncio.to_thread(_canonical_import, zp)
    else:
        imported = await asyncio.to_thread(
            _legacy_import, zp, max_archive_bytes)

    media_files = dict(imported.get("media_files") or {})
    media_written = 0
    if media_files:
        total = sum(len(b) for b in media_files.values())
        if total > int(max_media_bytes):
            raise SiqImportError(
                f"media_quota_exceeded:{total}>{max_media_bytes}")
        if asset_root is not None:
            root = Path(asset_root) / str(pack_id)
            for arc, data in media_files.items():
                # archive_path уже валидирован импортёром (safe zip
                # entries); дополнительная защита от traversal.
                dest = (root / arc).resolve()
                if root.resolve() not in dest.parents:
                    raise SiqImportError(f"unsafe_archive_path:{arc}")
                dest.parent.mkdir(parents=True, exist_ok=True)
                if not dest.exists():
                    dest.write_bytes(data)
                media_written += 1

    result = await reimport_revision(
        v2store, pack_id=pack_id, ir=imported["ir"],
        asset_manifest=imported.get("asset_manifest"),
        compat_status=imported["compat_status"],
        compat_reasons=imported.get("compat_reasons"),
        compat_verdicts=imported.get("compat_verdicts"),
        source_format=imported["source_format"],
        source_digest=imported["source_digest"],
        parser_version=imported["parser_version"],
        created_by=created_by)
    rev = result["revision"]
    return {
        "pack_id": pack_id,
        "pack_name": pack_row.get("name") or imported.get("source_name"),
        "created": result["created"],
        "revision_id": rev["id"],
        "revision": rev["revision"],
        "source_digest": imported["source_digest"],
        "parser_version": imported["parser_version"],
        "canonical": bool(imported.get("canonical")),
        "questions": int(imported.get("question_count")
                         or _count_questions(imported["ir"])),
        "assets": len(imported.get("asset_manifest") or []),
        "compat_status": imported["compat_status"],
        "media_files": len(media_files),
        "media_written": media_written,
    }


def _count_questions(ir: dict[str, Any]) -> int:
    n = 0
    for r in ir.get("rounds") or []:
        for t in r.get("themes") or []:
            n += len(t.get("questions") or [])
    return n


def _iter_questions(ir: dict[str, Any]):
    for r in ir.get("rounds") or []:
        for t in r.get("themes") or []:
            yield from t.get("questions") or []


# ================================================ publish recovery (restart)
#
# Оркестрация §5.1 поверх durable publish_events/messages Agent 06.
# Принципы:
# - НИКАКИХ автоматических resend: 'safe_retry'/'resume' — это ПЛАН
#   для engine (Agent 04), recovery сам Discord не вызывает.
# - Неоднозначная доставка (msg 'sending'/'unknown') → безопасный
#   abort: событие → cancelled/partial, playback → failed, частичные
#   message_ids возвращаются для verified cleanup. Никогда не
#   «дошлём ещё раз наугад».
# - Reconciled publication: evidence_fn (Discord-side проверка
#   вызывателем) может доказать доставку → reconcile 'published'
#   с message_ids; publish_journal фиксируется той же транзакцией.
# - «Не раскрывать будущие этапы»: intents существуют только для
#   реально начатых шагов; recovery не создаёт intents и не
#   публикует шаги, для которых intent не был записан.

_PUB_TERMINAL = ("published", "cancelled", "partial")
_PUB_AMBIGUOUS_MSG = ("sending", "unknown")


def _pub_msgs(event: dict[str, Any]) -> list[dict[str, Any]]:
    return [m for m in (event.get("messages") or [])
            if isinstance(m, dict)]


def classify_publish_event(event: dict[str, Any]) -> str:
    """Классификация publish event БЕЗ побочных эффектов.

    Возвращает одно из:
    - ``'done'`` — terminal (published/cancelled/partial), делать
      нечего;
    - ``'confirmed'`` — все msgs published, но derive не завершился
      (крайний случай) — reconcile 'published' по собственным
      message_ids;
    - ``'safe_retry'`` — доказуемо НИЧЕГО не отправлено (intent
      никогда не claim'ился / все msgs intent|failed без
      published): повторная отправка допустима движком через
      обычный CAS claim;
    - ``'resume'`` — часть msgs published, остальные доказуемо не
      отправлены (intent|failed): шаг можно продолжить ТОЛЬКО по
      remaining ordinals, опубликованные не пересылаются;
    - ``'abort'`` — есть ambiguous msg (sending|unknown): исход
      доставки неизвестен → только abort + cleanup, НИКАКОГО resend.
    """
    state = str(event.get("state") or "")
    if state in _PUB_TERMINAL:
        return "done"
    msgs = _pub_msgs(event)
    if not msgs:
        # Нет per-message строк (теоретически) — решение по
        # event-level state: intent/failed безопасны, остальное
        # ambiguous.
        return ("safe_retry" if state in ("intent", "failed")
                else "abort")
    published = [m for m in msgs
                 if str(m.get("state")) == "published"
                 and m.get("message_id") is not None]
    ambiguous = any(str(m.get("state")) in _PUB_AMBIGUOUS_MSG
                    for m in msgs)
    if ambiguous:
        return "abort"
    if published and len(published) == len(msgs):
        return "confirmed"
    if published:
        return "resume"
    # Ни одно сообщение не published и ничего не в полёте —
    # send доказуемо не состоялся (msg claim — единственный
    # send-gate), даже если event-level state 'sending'/'unknown'
    # устарел: повторная отправка безопасна.
    return "safe_retry"


def _published_msg_ids(event: dict[str, Any]) -> list[int]:
    """message_ids подтверждённых сообщений события (cleanup set)."""
    ids = []
    for m in _pub_msgs(event):
        if str(m.get("state")) == "published" \
                and m.get("message_id") is not None:
            ids.append(int(m["message_id"]))
    return ids


async def recover_round_publishes(
    v2store: Any, session_id: Any, round_id: Any, *,
    evidence_fn: Callable[[dict[str, Any]], Any] | None = None,
    fail_playback: bool = True,
) -> dict[str, Any]:
    """Завершить recovery публикаций раунда после рестарта.

    Для каждого unresolved publish event раунда:

    - ``done`` — пропуск;
    - ``confirmed`` — reconcile 'published' по подтверждённым
      message_ids (self-heal derive, journal в той же транзакции);
    - ``safe_retry``/``resume`` — БЕЗ отправки: возвращаются в
      ``report['retryable']``/``report['resumable']`` — engine
      (Agent 04) решает, переоткрывать ли шаг; recovery никогда
      не шлёт Discord сам;
    - ``abort`` — ``evidence_fn(event)`` (async, Discord-side
      проверка вызывателем) может вернуть reconcile-evidence
      ``{"messages":[{ordinal,message_id,channel_id}]}`` →
      'published'; иначе ``reconcile_publish_event('cancelled')``
      → 'partial' при наличии published msgs. Опубликованные
      message_ids попадают в ``cleanup_message_ids`` — verified
      cleanup для Agent 03/04/07 (удаление/пометка в Discord).

    Если ``fail_playback`` и раунд имеет aborted/failed шаги —
    playback переводится в 'failed' через ``save_playback``
    (fencing expected_states сохраняет immutable revision/key).
    Отчёт ``resumed``/``retried`` всегда пуст по отправкам —
    recovery ничего не публикует и не раскрывает будущие этапы.
    """
    events = await v2store.list_publish_events(session_id, round_id)
    report: dict[str, Any] = {
        "session_id": str(session_id),
        "round_id": str(round_id),
        "events": [],
        "retryable": [],
        "resumable": [],
        "aborted": [],
        "cleanup_message_ids": [],
        "playback_failed": False,
    }
    needs_fail = False
    for ev in events:
        key = str(ev.get("idempotency_key") or "")
        if not key:
            continue
        full = await v2store.publish_event(key)
        if full is None:
            continue
        action = classify_publish_event(full)
        entry = {
            "idempotency_key": key,
            "state": str(full.get("state") or ""),
            "action": action,
            "step_seq": full.get("step_seq"),
            "question_key": full.get("question_key"),
        }
        report["events"].append(entry)
        if action == "done":
            continue
        if action == "confirmed":
            msgs = _pub_msgs(full)
            await v2store.reconcile_publish_event(
                key, state="published",
                evidence={"messages": [
                    {"ordinal": int(m["ordinal"]),
                     "message_id": int(m["message_id"]),
                     "channel_id": m.get("channel_id")}
                    for m in msgs
                    if str(m.get("state")) == "published"
                    and m.get("message_id") is not None]})
            entry["action"] = "reconciled_published"
            continue
        if action in ("safe_retry", "resume"):
            # План для engine — recovery НЕ отправляет.
            entry["action"] = action
            (report["resumable"] if action == "resume"
             else report["retryable"]).append(key)
            continue
        # abort: сначала пробуем доказать доставку через evidence_fn.
        evidence = None
        if evidence_fn is not None:
            evidence = await evidence_fn(full)
        if evidence:
            await v2store.reconcile_publish_event(
                key, state="published", evidence=evidence)
            entry["action"] = "reconciled_published"
            continue
        await v2store.reconcile_publish_event(
            key, state="cancelled",
            error="recovery_abort:ambiguous_delivery")
        ids = _published_msg_ids(full)
        if ids:
            report["cleanup_message_ids"].extend(ids)
        report["aborted"].append(key)
        needs_fail = True
    # Ambiguous/failed шаги → playback 'failed': раунд не продолжается,
    # история (journal/events/msgs) сохраняется. save_playback fencing
    # не даст stale worker'у перезаписать обратно.
    if needs_fail and fail_playback:
        pb = await v2store.get_playback(session_id, round_id)
        if pb is not None and str(pb.get("phase_state")) not in (
                "done", "failed"):
            try:
                await v2store.save_playback(
                    session_id=session_id, round_id=round_id,
                    revision_id=int(pb["revision_id"]),
                    question_key=str(pb.get("question_key") or ""),
                    phase_index=int(pb.get("phase_index") or 0),
                    phase_kind=str(pb.get("phase_kind") or "question"),
                    phase_state="failed",
                    last_error="recovery_abort",
                    expected_states=("pending", "publishing",
                                     "published"))
                report["playback_failed"] = True
            except Exception as e:  # noqa: BLE001 — fence/DB ошибка не
                # должна терять уже собранный recovery report;
                # caller видит playback_failed=False и решает retry.
                logger.warning(
                    "recover_round_publishes: playback fail write "
                    "rejected session=%s round=%s: %s",
                    session_id, round_id, e)
    return report
