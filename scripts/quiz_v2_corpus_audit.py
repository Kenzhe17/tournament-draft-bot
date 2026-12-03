"""Quiz Time V2 — real SIQ corpus audit (Agent 07).

Прогоняет настоящие .siq архивы через canonical pipeline:

    SIQ -> importer (Agent 01) -> IR + asset manifest
        -> AssetPipeline.prepare_package (Agent 02, ffmpeg)
        -> admission_report / classify_admission (Agent 07, §12)
        -> engine session plan (Agent 04, runtime level)

Для каждого вопроса сохраняются reason codes, primary reason,
stage, content classification, source mechanic, answer kind,
timeline duration и media outcomes. Пакет без успешного импорта
фиксируется как download/import failure — НЕ засчитывается.

Выход (machine-readable):
    quiz_v2_corpus_packs.csv
    quiz_v2_corpus_questions.csv
    quiz_v2_corpus_summary.json
    QUIZ_TIME_V2_CORPUS_REPORT.md

Использование:
    python scripts/quiz_v2_corpus_audit.py --corpus <dir> \
        --out <dir> [--prepare] [--prepare-limit N] [--work <dir>]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import tempfile
import time
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from services.quiz_time.v2 import contracts as C  # noqa: E402
from services.quiz_time.v2 import preflight  # noqa: E402


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_siq_version(path: Path) -> tuple[int | None, str]:
    """Версия SIQ по XML внутри архива (content.xml/questions.xml)."""
    try:
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist()
                     if n.lower().endswith(".xml")]
            import re
            ver_re = re.compile(
                r'<(?:package|svoyPackage|quiz|siq)\b[^>]*?'
                r'\bversion\s*=\s*"([\d.]+)"', re.I)
            for cand in ("content.xml", "questions.xml", "quiz.xml"):
                hit = [n for n in names
                       if n.replace("\\", "/").lower() == cand]
                if hit:
                    head = zf.read(hit[0])[:8192].decode(
                        "utf-8", "replace")
                    m = ver_re.search(head)
                    if m:
                        try:
                            return int(float(m.group(1))), "xml_attr"
                        except ValueError:
                            pass
            # fallback: любой xml с version= на корневом элементе
            for n in names[:20]:
                if not n.lower().endswith(".xml"):
                    continue
                head = zf.read(n)[:8192].decode("utf-8", "replace")
                m = ver_re.search(head)
                if m:
                    try:
                        return int(float(m.group(1))), "xml_scan"
                    except ValueError:
                        pass
    except Exception as e:
        return None, f"zip_error:{e}"
    return None, "no_xml"


def _load_manifest(corpus: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    mf = corpus / "manifest.jsonl"
    if mf.exists():
        for line in mf.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except Exception:
                continue
            f = rec.get("file")
            if f:
                out[f] = rec
    return out


def audit_pack(path: Path, meta: dict[str, Any], *, do_prepare: bool,
               work_root: Path, ffmpeg_ok: bool) -> dict[str, Any]:
    """Полный аудит одного пакета. Возвращает pack record."""
    t0 = time.time()
    rec: dict[str, Any] = {
        "file": path.name,
        "source_url": meta.get("source_url", ""),
        "page_url": meta.get("page_url", ""),
        "title": meta.get("title", ""),
        "sha256": meta.get("sha256") or _sha256(path),
        "size_bytes": path.stat().st_size,
        "siq_version": None,
        "version_detect": "",
        "question_count": 0,
        "import_status": "ok",
        "import_error": "",
        "compat_status": "",
        "prepare_status": "not_tested",
        "prepare_error": "",
        "admission_status": "",
        "counts": {},
        "reason_counts": {},
        "asset_count": 0,
        "asset_status_counts": {},
        "elapsed_s": 0.0,
        "questions": [],
    }
    ver, how = detect_siq_version(path)
    rec["siq_version"] = ver
    rec["version_detect"] = how
    if ver not in (4, 5):
        rec["import_status"] = ("unsupported_version"
                                if ver is not None else "no_version")
        rec["elapsed_s"] = round(time.time() - t0, 2)
        return rec

    from services.quiz_time.v2.importer import import_siq_v2
    try:
        data = path.read_bytes()
    except Exception as e:
        rec["import_status"] = f"read_error:{e}"
        rec["elapsed_s"] = round(time.time() - t0, 2)
        return rec
    try:
        res = import_siq_v2(data, source_name=path.name)
    except Exception as e:
        rec["import_status"] = f"import_error:{type(e).__name__}:{e}"
        rec["elapsed_s"] = round(time.time() - t0, 2)
        return rec
    questions = list(res.package.iter_questions())
    rec["question_count"] = len(questions)
    rec["compat_status"] = (
        res.report.status.value if res.report is not None else "")

    # ---- media prepare (Agent 02 real pipeline) -------------------
    entries = list(res.assets)
    rec["asset_count"] = len(entries)
    prepared_entries = entries
    if do_prepare:
        if not ffmpeg_ok:
            rec["prepare_status"] = "skipped:no_ffmpeg"
        else:
            try:
                from services.quiz_time.v2 import assets as assets_mod
                media_root = work_root / "media"
                media_root.mkdir(parents=True, exist_ok=True)
                # Windows MAX_PATH: archive_path в .siq может быть
                # >200 символов — используйте короткий --work root
                # (напр. C:\q); длинные имена всё равно упадут в
                # asset_not_ready (fail-safe, не false-positive).
                # media_files ключи — storage_path; pipeline резолвит
                # entry.archive_path/source_ref — раскладываем по
                # manifest-relative путям.
                blobs = dict(res.media_files or {})
                import urllib.parse as _up
                for e in entries:
                    # media_files ключи = storage_path (decoded names);
                    # pipeline резолвит archive_path (zip-internal,
                    # может быть percent-encoded) — пишем по
                    # archive_path-совместимому rel-пути.
                    rel = e.archive_path or e.source_ref
                    data = blobs.get(getattr(e, "storage_path", "") or "")
                    if data is None:
                        dec = _up.unquote(str(rel))
                        data = blobs.get(dec) or next(
                            (d for a, d in blobs.items()
                             if a.endswith("/" + dec)
                             or a.endswith("/" + str(rel))), None)
                    if data is None:
                        continue
                    dest = media_root / rel
                    try:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(data)
                    except OSError:
                        # MAX_PATH/invalid chars — файл не будет
                        # найден pipeline'ом -> asset missing ->
                        # честный asset_not_ready, не false-positive.
                        continue
                store = assets_mod.AssetStore(work_root / "store")
                pipe = assets_mod.AssetPipeline(store)
                prep = pipe.prepare_package(
                    res.package, entries, media_root)
                prepared_entries = list(prep.entries)
                rec["prepare_status"] = "ok"
                rec["asset_status_counts"] = dict(Counter(
                    getattr(e.status, "value", str(e.status))
                    for e in prepared_entries))
                if prep.issues:
                    rec["prepare_error"] = ";".join(
                        str(i)[:120] for i in prep.issues[:5])
            except Exception as e:
                rec["prepare_status"] = f"error:{type(e).__name__}:{e}"
                rec["prepare_error"] = str(e)[:300]
                # prepared entries могут быть частичными — используем
                # исходный manifest: admission покажет PENDING/failed.
    else:
        rec["prepare_status"] = "not_tested"

    # ---- canonical admission gate (§12) ---------------------------
    try:
        rep = preflight.admission_report(
            res.package, prepared_entries, revision_id=None)
        rec["admission_status"] = rep.status
        rec["counts"] = rep.counts
        rec["reason_counts"] = rep.reason_counts()
        rec["questions"] = [q.to_dict() for q in rep.questions]
    except Exception as e:
        rec["admission_status"] = f"error:{type(e).__name__}:{e}"
        rec["questions"] = []

    rec["elapsed_s"] = round(time.time() - t0, 2)
    return rec


def _sum_status_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows:
        for k, v in (r.get("asset_status_counts") or {}).items():
            out[k] = out.get(k, 0) + int(v)
    return out


def _ffmpeg_ok() -> bool:
    try:
        from services.quiz_time.v2 import assets as assets_mod
        return assets_mod.MediaTools().av_available
    except Exception:
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prepare", action="store_true",
                    help="реальный media prepare через ffmpeg")
    ap.add_argument("--prepare-limit", type=int, default=0,
                    help="макс. пакетов с prepare (0 = все)")
    ap.add_argument("--work", default="")
    args = ap.parse_args()

    corpus = Path(args.corpus)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    work = Path(args.work) if args.work else Path(
        tempfile.mkdtemp(prefix="qt2corpus_"))
    work.mkdir(parents=True, exist_ok=True)

    manifest = _load_manifest(corpus)
    packs = sorted(corpus.glob("*.siq"))
    # + packs, упомянутые в manifest но с другими именами
    seen_files = {p.name for p in packs}
    extra = [corpus / f for f in manifest
             if f.endswith(".siq") and f not in seen_files]
    packs += [p for p in extra if p.exists()]

    ffmpeg_ok = _ffmpeg_ok()
    print(f"corpus: {len(packs)} packs, ffmpeg={'yes' if ffmpeg_ok else 'no'}",
          flush=True)

    pack_rows: list[dict[str, Any]] = []
    q_rows: list[dict[str, Any]] = []
    prepare_done = 0
    prepare_limit = args.prepare_limit or 10 ** 9
    for i, p in enumerate(packs):
        meta = manifest.get(p.name, {})
        do_prepare = bool(args.prepare) and prepare_done < prepare_limit
        rec = audit_pack(p, meta, do_prepare=do_prepare,
                         work_root=work / p.stem, ffmpeg_ok=ffmpeg_ok)
        if do_prepare:
            prepare_done += 1
        pack_rows.append({k: v for k, v in rec.items()
                          if k != "questions"})
        for q in rec.get("questions") or []:
            q_rows.append({
                "pack_file": p.name,
                "sha256": rec["sha256"],
                "siq_version": rec["siq_version"],
                "package_key": "",
                **{k: (json.dumps(v, ensure_ascii=False)
                       if isinstance(v, (list, dict)) else v)
                   for k, v in q.items()},
            })
        print(f"[{i+1}/{len(packs)}] {p.name} v{rec['siq_version']} "
              f"q={rec['question_count']} imp={rec['import_status']} "
              f"adm={rec['admission_status']} prep={rec['prepare_status']} "
              f"counts={rec['counts']}", flush=True)

    # ---- packs csv -------------------------------------------------
    pack_fields = ["file", "source_url", "page_url", "title", "sha256",
                   "size_bytes", "siq_version", "version_detect",
                   "question_count", "import_status", "import_error",
                   "compat_status", "prepare_status", "prepare_error",
                   "asset_count", "asset_status_counts",
                   "admission_status", "counts", "reason_counts",
                   "elapsed_s"]
    with (out / "quiz_v2_corpus_packs.csv").open(
            "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=pack_fields,
                           extrasaction="ignore")
        w.writeheader()
        for r in pack_rows:
            w.writerow({k: (json.dumps(v, ensure_ascii=False)
                            if isinstance(v, (dict, list)) else v)
                        for k, v in r.items()})

    # ---- questions csv ---------------------------------------------
    q_fields = ["pack_file", "sha256", "siq_version", "question_key",
                "ordinal", "status", "primary_reason", "primary_stage",
                "structural_ok", "structural_reason", "technical_ok",
                "technical_reason", "runtime_ok", "runtime_reason",
                "answer_kind", "media_kinds", "mechanism", "playback_ms",
                "window_ms", "playable", "engine_reason"]
    with (out / "quiz_v2_corpus_questions.csv").open(
            "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=q_fields,
                           extrasaction="ignore")
        w.writeheader()
        for r in q_rows:
            w.writerow(r)

    # ---- summary json ----------------------------------------------
    total_q = len(q_rows)
    status_counts = Counter(r["status"] for r in q_rows)
    reason_counts = Counter(r["primary_reason"] for r in q_rows
                            if r.get("primary_reason"))
    stage_counts = Counter(r["primary_stage"] for r in q_rows
                           if r.get("primary_stage"))
    media_counts = Counter()
    mech_counts = Counter()
    kind_counts = Counter()
    for r in q_rows:
        for mk in json.loads(r.get("media_kinds") or "[]"):
            media_counts[mk] += 1
        mech_counts[r.get("mechanism") or "?"] += 1
        kind_counts[r.get("answer_kind") or "?"] += 1
    v_counts = Counter(r["siq_version"] for r in pack_rows
                       if r["import_status"] == "ok")
    summary = {
        "generated_by": "scripts/quiz_time_v2_corpus_audit.py",
        "corpus_dir": str(corpus),
        "ffmpeg_available": ffmpeg_ok,
        "prepare_runs": prepare_done,
        "packs_total": len(pack_rows),
        "packs_imported": sum(1 for r in pack_rows
                              if r["import_status"] == "ok"),
        "packs_failed": [r["file"] for r in pack_rows
                         if r["import_status"] != "ok"],
        "questions_total": total_q,
        "siq_version_pack_counts": {str(k): v for k, v in v_counts.items()},
        "question_status_counts": dict(status_counts),
        "primary_reason_counts": dict(reason_counts.most_common()),
        "primary_stage_counts": dict(stage_counts),
        "media_kind_counts": dict(media_counts),
        "mechanism_counts": dict(mech_counts.most_common(30)),
        "answer_kind_counts": dict(kind_counts),
        "total_elapsed_s": round(
            sum(float(r.get("elapsed_s") or 0) for r in pack_rows), 1),
        "total_size_bytes": sum(int(r.get("size_bytes") or 0)
                                for r in pack_rows),
        "asset_count_total": sum(int(r.get("asset_count") or 0)
                                 for r in pack_rows),
        "asset_status_totals": _sum_status_counts(pack_rows),
        "pack_rows": pack_rows,
    }
    (out / "quiz_v2_corpus_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8")

    # ---- markdown report -------------------------------------------
    lines = [
        "# Quiz Time V2 — Real SIQ Corpus Audit",
        "",
        f"Corpus: `{corpus}` | packs: {len(pack_rows)} | "
        f"imported: {summary['packs_imported']} | "
        f"questions: {total_q} | ffmpeg: {ffmpeg_ok}",
        "",
        "## Pack counts by SIQ version",
        "",
        "| version | packs |",
        "|---|---|",
    ]
    for v, n in sorted(v_counts.items(), key=lambda x: str(x[0])):
        lines.append(f"| {v} | {n} |")
    lines += [
        "",
        "## Question status counts",
        "",
        "| status | count | % of total |",
        "|---|---|---|",
    ]
    for s, n in status_counts.most_common():
        pct = f"{100*n/total_q:.1f}%" if total_q else "-"
        lines.append(f"| {s} | {n} | {pct} (denominator {total_q}) |")
    lines += [
        "",
        "## Primary reason frequency",
        "",
        "| reason | count |",
        "|---|---|",
    ]
    for r, n in reason_counts.most_common(30):
        lines.append(f"| `{r}` | {n} |")
    lines += [
        "",
        "## Loss by pipeline stage",
        "",
        "| stage | count |",
        "|---|---|",
    ]
    for s, n in stage_counts.most_common():
        lines.append(f"| {s} | {n} |")
    lines += [
        "",
        "## Media kinds / mechanisms / answer kinds",
        "",
        f"- media: `{dict(media_counts)}`",
        f"- mechanisms: `{dict(mech_counts.most_common(15))}`",
        f"- answer kinds: `{dict(kind_counts)}`",
        "",
        "## Pack detail",
        "",
        "| file | ver | q | import | prepare | admission |",
        "|---|---|---|---|---|---|",
    ]
    for r in pack_rows:
        lines.append(
            f"| {r['file']} | {r['siq_version']} | {r['question_count']} "
            f"| {r['import_status']} | {r['prepare_status']} "
            f"| {r['admission_status']} {r['counts']} |")
    lines.append("")
    (out / "QUIZ_TIME_V2_CORPUS_REPORT.md").write_text(
        "\n".join(lines), encoding="utf-8")
    print(f"wrote {out}/quiz_v2_corpus_* + QUIZ_TIME_V2_CORPUS_REPORT.md",
          flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
