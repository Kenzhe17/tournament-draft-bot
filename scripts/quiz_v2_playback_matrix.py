"""Quiz Time V2 — real question playback matrix (Phase C).

Прогоняет реальную выборку вопросов из SIQ-корпуса через полный
локальный pipeline БЕЗ Discord-транспорта:

    import -> asset prepare (ffmpeg) -> admission gate ->
    build_session_plan -> public RenderPlans (QUESTION/ANSWER) ->
    answer matching (aliases / case / punctuation / wrong) ->
    playback/window/hints

Для каждого вопроса фиксируется expected vs actual по каждому этапу.
Результат: CSV + MD отчёт в --out.

Использование:
    python scripts/quiz_v2_playback_matrix.py \
        --corpus C:\\path\\to\\corpus --out reports/quiz_v2_playback \
        --sample 120 --work C:\\qwork
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import urllib.parse as up
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.quiz_time.v2 import contracts as C
from services.quiz_time.v2 import preflight
from services.quiz_time.v2 import session as S
from services.quiz_time.v2.importer import import_siq_v2


def _media_sig(q: C.QuestionIR) -> str:
    """Сигнатура медиасостава вопроса для стратификации выборки."""
    kinds: list[str] = []
    has_text = False
    for p in q.phases:
        for it in p.items:
            if it.kind is C.ItemKind.TEXT:
                has_text = True
            else:
                kinds.append(it.kind.value)
    kc = Counter(kinds)
    n = sum(kc.values())
    if n == 0:
        return "text_only" if has_text else "empty"
    base = "+".join(sorted(kc.elements()))
    if n > 1:
        base += f"x{n}"
    if has_text:
        base = "text+" + base
    return base


def _answer_texts(q: C.QuestionIR) -> list[str]:
    spec = q.answer
    if spec is None:
        return []
    return [str(a) for a in spec.aliases if str(a).strip()]


def _question_asset_keys(q: C.QuestionIR) -> set[str]:
    keys: set[str] = set()
    for k in getattr(q, "media_asset_keys", ()) or ():
        if k:
            keys.add(str(k))
    for p in q.phases:
        for it in p.items:
            if it.asset_key:
                keys.add(str(it.asset_key))
    return keys


def _write_media(res, entries, media_root: Path) -> None:
    """Разложить blob'ы архива по manifest-relative путям (как audit)."""
    blobs = dict(res.media_files or {})
    for e in entries:
        rel = e.archive_path or e.source_ref
        data = blobs.get(getattr(e, "storage_path", "") or "")
        if data is None:
            dec = up.unquote(str(rel))
            data = blobs.get(dec) or next(
                (d for a, d in blobs.items()
                 if a.endswith("/" + dec) or a.endswith("/" + str(rel))),
                None)
        if data is None:
            continue
        dest = media_root / rel
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        except OSError:
            continue


def _prepare_entries(entries, media_root: Path, store_root: Path):
    from services.quiz_time.v2 import assets as assets_mod
    store = assets_mod.AssetStore(store_root)
    pipe = assets_mod.AssetPipeline(store)
    out = []
    for e in entries:
        try:
            out.append(pipe.prepare_entry(e, media_root))
        except Exception as exc:  # noqa: BLE001
            from dataclasses import replace
            out.append(replace(
                e, status=C.AssetStatus.REJECTED,
                extra={**(e.extra or {}),
                       "reject_reason": f"prepare_exc:{type(exc).__name__}"}))
    return out


def _variant(text: str) -> str:
    """Вариант с другим регистром/пунктуацией для match-проверки."""
    return "  " + text.upper().replace(".", "!") + "  "


def run_question(q: C.QuestionIR, prepared: dict[str, C.AssetManifestEntry],
                 config) -> dict:
    row = {
        "question_key": q.question_key,
        "sig": _media_sig(q),
        "status_ir": q.status,
        "answer_kind": q.answer.kind.value if q.answer else "",
        "aliases": len(_answer_texts(q)),
    }
    t0 = time.time()
    # 1) session plan — реальный engine admission
    try:
        plan = S.build_session_plan([q], config=config,
                                     assets=prepared)
        qp = plan.questions[0]
        row["plan_usable"] = bool(qp.usable)
        row["plan_skip"] = qp.skipped_reason or ""
        row["stages"] = len(qp.stages)
        row["hints"] = len(qp.hints)
        row["window_ms"] = qp.window_ms
        row["playback_ms"] = S.playback_ms_for(q)
    except Exception as exc:  # noqa: BLE001
        row["plan_usable"] = False
        row["plan_error"] = f"{type(exc).__name__}:{exc}"
        return row
    if not qp.usable:
        row["elapsed_ms"] = round((time.time() - t0) * 1000, 1)
        return row
    # 2) public render plans — QUESTION не должен течь answer
    try:
        pub = S.public_question(q)
        qplan = C.build_render_plan(q, C.PhaseKind.QUESTION)
        aplan = C.build_render_plan(q, C.PhaseKind.ANSWER)
        row["qplan_public"] = bool(C.plan_is_public(qplan))
        row["aplan_public"] = bool(C.plan_is_public(aplan))
        # утечка: текст alias не должен быть в QUESTION-плане
        qtext = " ".join(
            str(it.value) for it in qplan.items
            if it.kind is C.ItemKind.TEXT).lower()
        leak = any(a.lower() in qtext
                   for a in _answer_texts(q) if len(a) >= 4)
        row["answer_leak"] = leak
    except Exception as exc:  # noqa: BLE001
        row["render_error"] = f"{type(exc).__name__}:{exc}"
        return row
    # 3) answer matching — correct alias, variant, wrong
    spec = q.answer
    aliases = _answer_texts(q)
    if spec is not None and spec.kind in C.PLAYABLE_ANSWER_KINDS:
        try:
            row["match_exact"] = (
                S.match_answer_spec(spec, aliases[0]) is not None
                if aliases else None)
            if aliases:
                row["match_variant"] = (
                    S.match_answer_spec(spec, _variant(aliases[0]))
                    is not None)
            row["match_wrong"] = (
                S.match_answer_spec(
                    spec, "definitely-not-the-answer-zzz") is None)
        except Exception as exc:  # noqa: BLE001
            row["match_error"] = f"{type(exc).__name__}:{exc}"
    row["elapsed_ms"] = round((time.time() - t0) * 1000, 1)
    return row


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--sample", type=int, default=120)
    ap.add_argument("--work", default="qt2_matrix_work")
    ap.add_argument("--packs", type=int, default=14,
                    help="сколько паков брать в выборку")
    args = ap.parse_args()

    corpus = Path(args.corpus)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)

    # Pass 1: импорт всех паков, собираем playable-кандидатов
    # по медиасигнатурам (дешёвый проход без prepare).
    by_sig: dict[str, list[tuple[str, C.QuestionIR]]] = defaultdict(list)
    pack_data: dict[str, tuple] = {}
    pack_order: list[str] = []
    for path in sorted(corpus.glob("*.siq")):
        try:
            res = import_siq_v2(path.read_bytes(), source_name=path.name)
        except Exception:
            continue
        qs = [q for q in res.package.iter_questions()
              if q.status == "active"]
        if not qs:
            continue
        pack_order.append(path.name)
        pack_data[path.name] = res
        for q in qs:
            by_sig[_media_sig(q)].append((path.name, q))

    # Стратифицированная выборка: round-robin по сигнатурам,
    # чтобы покрыть все комбинации media.
    sigs = sorted(by_sig)
    picked: list[tuple[str, C.QuestionIR]] = []
    idx = {s: 0 for s in sigs}
    while len(picked) < args.sample:
        progressed = False
        for s in sigs:
            lst = by_sig[s]
            if idx[s] < len(lst):
                picked.append(lst[idx[s]])
                idx[s] += 1
                progressed = True
                if len(picked) >= args.sample:
                    break
        if not progressed:
            break

    # Группируем по паку — готовим media только нужных паков.
    need_packs = []
    seen = set()
    for pname, _q in picked:
        if pname not in seen:
            seen.add(pname)
            need_packs.append(pname)
        if len(need_packs) >= args.packs:
            break
    picked = [(p, q) for p, q in picked if p in set(need_packs)]

    rows: list[dict] = []
    pack_stats = []
    config = S.V2SessionConfig.from_dict(None)
    for pi, pname in enumerate(need_packs, 1):
        res = pack_data[pname]
        pack_qs = [(p, q) for p, q in picked if p == pname]
        if not pack_qs:
            continue
        t0 = time.time()
        wanted = set()
        for _p, q in pack_qs:
            wanted |= _question_asset_keys(q)
        entries = [e for e in res.assets
                   if e.key in wanted or e.key.split("/")[-1] in wanted]
        media_root = work / f"media_{pi}"
        store_root = work / f"store_{pi}"
        media_root.mkdir(parents=True, exist_ok=True)
        _write_media(res, entries, media_root)
        prepared_list = _prepare_entries(entries, media_root, store_root)
        prepared = {e.key: e for e in prepared_list}
        prep_counts = Counter(
            getattr(e.status, "value", str(e.status))
            for e in prepared_list)
        for _p, q in pack_qs:
            rows.append(run_question(q, prepared, config))
        pack_stats.append({
            "pack": pname, "questions": len(pack_qs),
            "assets_needed": len(entries),
            "asset_status": dict(prep_counts),
            "elapsed_s": round(time.time() - t0, 1)})
        print(f"[{pi}/{len(need_packs)}] {pname}: "
              f"{len(pack_qs)}q assets={dict(prep_counts)}",
              flush=True)

    # ---- summary ----------------------------------------------------
    fields = ["question_key", "sig", "status_ir", "answer_kind",
              "aliases", "plan_usable", "plan_skip", "stages", "hints",
              "window_ms", "playback_ms", "qplan_public",
              "aplan_public", "answer_leak", "match_exact",
              "match_variant", "match_wrong", "elapsed_ms",
              "plan_error", "render_error", "match_error"]
    with open(out_dir / "playback_matrix.csv", "w", newline="",
              encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    summary = {
        "sampled": len(rows),
        "packs": pack_stats,
        "plan_usable": sum(1 for r in rows if r.get("plan_usable")),
        "answer_leak": sum(1 for r in rows if r.get("answer_leak")),
        "match_exact_fail": sum(
            1 for r in rows if r.get("match_exact") is False),
        "match_variant_fail": sum(
            1 for r in rows if r.get("match_variant") is False),
        "match_wrong_leak": sum(
            1 for r in rows if r.get("match_wrong") is False),
        "by_sig": dict(Counter(r["sig"] for r in rows)),
        "skip_reasons": dict(Counter(
            r.get("plan_skip", "") for r in rows if not r.get("plan_usable"))),
    }
    (out_dir / "playback_matrix.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "packs"},
                     ensure_ascii=False, indent=2)[:3000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
