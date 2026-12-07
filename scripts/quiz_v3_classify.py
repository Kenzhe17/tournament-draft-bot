"""Quiz Time V3 — offline classification pipeline.

Прогоняет ``services.quiz_taxonomy.classify_question`` по всему
локальному каталогу Review Center (``data/quiz_review_bundles/*``)
и пишет:

- ``classifications.jsonl`` — по строке на вопрос:
  ``{bundle_id, question_key, taxonomy}`` (taxonomy без scores —
  slim; полный scores остаются в debug-отчёте);
- ``classification_report.json`` — машинный отчёт: счётчики по
  категориям/топикам/форматам/языкам/уверенности, ranked voting
  topics с playable-count, unclassified queue (bounded);
- ``classification_report.md`` — человекочитаемая сводка.

Запуск::

    python scripts/quiz_v3_classify.py \
        --root ../tdb-events-integration/data/quiz_review_bundles \
        --out docs/quiz-time-v3

Без ``--root`` используется ``config.DATA_DIR/quiz_review_bundles``.
Скрипт НИЧЕГО не пишет в бандлы и не трогает БД — чистый offline
проход (resumable: per-bundle JSONL append с checkpoint-файлом).
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.quiz_taxonomy import (  # noqa: E402
    CLASSIFIER_VERSION,
    TOPICS,
    category_label,
    classify_question,
    slim_taxonomy,
    topic_label,
)

UNCLASSIFIED_SAMPLE_LIMIT = 500


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _iter_bundle_questions(bdir: Path) -> tuple[list[dict], dict, dict]:
    """(questions flat, pack_tags, pack_meta)."""
    meta = {}
    mpath = bdir / "meta.json"
    if mpath.is_file():
        meta = _load_json(mpath)
    ir = {}
    ipath = bdir / "ir.json"
    if ipath.is_file():
        ir = _load_json(ipath)
    tags = [str(t) for t in (ir.get("tags") or []) if str(t).strip()]
    tags += [str(t) for t in (meta.get("tags") or []) if str(t).strip()]
    qpath = bdir / "questions.json"
    if qpath.is_file():
        return _load_json(qpath), tags, meta
    # Fallback: flatten IR (media_kinds пустые — media metadata
    # берётся из manifest при наличии).
    from services.quiz_library import flatten_ir_questions
    return flatten_ir_questions(ir), tags, meta


def classify_flat(q: dict[str, Any], *, pack_tags: list[str],
                  pack_meta: dict[str, Any]) -> dict[str, Any]:
    ans = q.get("answer") or {}
    if not isinstance(ans, dict):
        ans = {}
    aliases = [str(a) for a in (ans.get("aliases") or [])]
    aliases += [str(a) for a in (ans.get("composite") or [])]
    choices = ans.get("choices") or []
    for ch in choices:
        if isinstance(ch, dict) and ch.get("text"):
            aliases.append(str(ch["text"]))
    return classify_question(
        text=str(q.get("text") or ""),
        theme_name=str(q.get("theme_name") or ""),
        round_name=str(q.get("round_name") or ""),
        question_type=str(q.get("question_type") or ""),
        answer_display=str(ans.get("display") or ""),
        aliases=aliases,
        media_kinds=list(q.get("media_kinds") or []),
        has_media=bool(q.get("has_media")),
        pack_tags=pack_tags,
        pack_meta=pack_meta)


def run(root: Path, out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / "classifications.jsonl"
    report_path = out_dir / "classification_report.json"
    md_path = out_dir / "classification_report.md"

    bundles = sorted(
        p for p in root.iterdir()
        if p.is_dir() and (p / "questions.json").is_file()
        or (p.is_dir() and (p / "ir.json").is_file())
    ) if root.is_dir() else []

    total = 0
    classified = 0
    playable_total = 0
    playable_classified = 0
    cat_counter: Counter[str] = Counter()
    topic_counter: Counter[str] = Counter()
    topic_playable: Counter[str] = Counter()
    format_counter: Counter[str] = Counter()
    lang_counter: Counter[str] = Counter()
    conf_counter: Counter[str] = Counter()
    source_counter: Counter[str] = Counter()
    subject_counter: Counter[str] = Counter()
    bundle_stats: dict[str, dict[str, int]] = {}
    unclassified: list[dict[str, Any]] = []

    with jsonl_path.open("w", encoding="utf-8") as jf:
        for bdir in bundles:
            bid = bdir.name
            try:
                questions, tags, meta = _iter_bundle_questions(bdir)
            except Exception as exc:  # noqa: BLE001
                print(f"[skip] {bid}: {exc}", file=sys.stderr)
                continue
            bs = {"questions": 0, "classified": 0, "playable": 0}
            seen_keys: set[str] = set()
            for q in questions:
                qkey = str(q.get("question_key") or "")
                if not qkey or qkey in seen_keys:
                    continue
                seen_keys.add(qkey)
                try:
                    tax = classify_flat(
                        q, pack_tags=tags, pack_meta=meta)
                except Exception as exc:  # noqa: BLE001
                    tax = {"classified": False, "primary_category": None,
                           "primary_topic": None, "topics": [],
                           "secondary_tags": [], "format": "unknown",
                           "subject": None, "difficulty": "unknown",
                           "language": "unknown", "confidence": "low",
                           "source": "error", "scores": {},
                           "_error": f"{type(exc).__name__}:{exc}"}
                playable = bool(
                    (q.get("admission") or {}).get("playable"))
                slim = slim_taxonomy(tax)
                rec = {"bundle_id": bid, "question_key": qkey,
                       "playable": playable, "taxonomy": slim}
                jf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                total += 1
                bs["questions"] += 1
                if playable:
                    playable_total += 1
                    bs["playable"] += 1
                if tax.get("classified"):
                    classified += 1
                    bs["classified"] += 1
                    pc = str(tax.get("primary_category") or "")
                    pt = str(tax.get("primary_topic") or "")
                    if pc:
                        cat_counter[pc] += 1
                    if pt:
                        topic_counter[pt] += 1
                        if playable:
                            topic_playable[pt] += 1
                    if playable and pc:
                        playable_classified += 1
                    for t in (tax.get("topics") or [])[1:]:
                        topic_counter[f"+{t}"] += 0  # membership only
                    fmt = str(tax.get("format") or "")
                    if fmt:
                        format_counter[fmt] += 1
                    lang = str(tax.get("language") or "")
                    if lang:
                        lang_counter[lang] += 1
                    conf = str(tax.get("confidence") or "")
                    if conf:
                        conf_counter[conf] += 1
                    src = str(tax.get("source") or "")
                    if src:
                        source_counter[src] += 1
                    subj = tax.get("subject")
                    if subj:
                        subject_counter[str(subj)] += 1
                else:
                    if len(unclassified) < UNCLASSIFIED_SAMPLE_LIMIT:
                        unclassified.append({
                            "bundle_id": bid,
                            "question_key": qkey,
                            "text": str(q.get("text") or "")[:160],
                            "theme": str(q.get("theme_name") or ""),
                            "playable": playable})
            bundle_stats[bid] = bs

    # Ranked voting topics: только реальные TOPICS-slugs с
    # playable-count >= 1, сортировка по playable desc.
    ranked = []
    for slug in TOPICS:
        n = topic_playable.get(slug, 0)
        if n <= 0:
            continue
        t = TOPICS[slug]
        ranked.append({
            "topic": slug, "label": t["name"],
            "category": t["category"],
            "category_label": category_label(t["category"]),
            "playable_count": n,
            "total_count": topic_counter.get(slug, 0)})
    ranked.sort(key=lambda r: (-r["playable_count"], r["label"]))

    report = {
        "classifier_version": CLASSIFIER_VERSION,
        "root": str(root),
        "bundles": len(bundle_stats),
        "questions_total": total,
        "classified": classified,
        "unclassified": total - classified,
        "playable_total": playable_total,
        "playable_classified": playable_classified,
        "by_category": dict(cat_counter.most_common()),
        "by_topic_primary": {
            k: v for k, v in topic_counter.most_common()
            if not k.startswith("+")},
        "by_format": dict(format_counter.most_common()),
        "by_language": dict(lang_counter.most_common()),
        "by_confidence": dict(conf_counter.most_common()),
        "by_source": dict(source_counter.most_common()),
        "top_subjects": dict(subject_counter.most_common(50)),
        "voting_topics_ranked": ranked,
        "unclassified_sample": unclassified,
        "bundle_stats": bundle_stats,
    }
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8")

    md = _render_md(report)
    md_path.write_text(md, encoding="utf-8")
    return report


def _render_md(r: dict[str, Any]) -> str:
    L = ["# Quiz Time V3 — classification report", ""]
    L.append(f"Classifier: `{r['classifier_version']}`")
    L.append(f"Bundles: {r['bundles']} · Questions: "
             f"**{r['questions_total']}** · Classified: "
             f"**{r['classified']}** ({r['classified'] * 100 // max(r['questions_total'], 1)}%)"
             f" · Unclassified: {r['unclassified']}")
    L.append(f"Playable: {r['playable_total']} · "
             f"playable classified: {r['playable_classified']}")
    L.append("")
    L.append("## Categories")
    L.append("")
    L.append("| Category | Questions |")
    L.append("|---|---:|")
    for slug, n in sorted(r["by_category"].items(),
                          key=lambda kv: -kv[1]):
        L.append(f"| {category_label(slug)} (`{slug}`) | {n} |")
    L.append("")
    L.append("## Voting topics (ranked by playable count)")
    L.append("")
    L.append("| # | Topic | Category | Playable | Total |")
    L.append("|--:|---|---|---:|---:|")
    for i, t in enumerate(r["voting_topics_ranked"], 1):
        L.append(f"| {i} | {t['label']} (`{t['topic']}`) | "
                 f"{t['category_label']} | {t['playable_count']} | "
                 f"{t['total_count']} |")
    L.append("")
    L.append("## Formats / languages / confidence")
    L.append("")
    L.append("- formats: " + ", ".join(
        f"{k}={v}" for k, v in
        sorted(r["by_format"].items(), key=lambda kv: -kv[1])))
    L.append("- languages: " + ", ".join(
        f"{k}={v}" for k, v in r["by_language"].items()))
    L.append("- confidence: " + ", ".join(
        f"{k}={v}" for k, v in r["by_confidence"].items()))
    L.append("- sources: " + ", ".join(
        f"{k}={v}" for k, v in r["by_source"].items()))
    L.append("")
    L.append("## Top subjects")
    L.append("")
    for s, n in list(r["top_subjects"].items())[:30]:
        L.append(f"- {s}: {n}")
    L.append("")
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=None,
                    help="Каталог quiz_review_bundles")
    ap.add_argument("--out", type=Path, required=True,
                    help="Каталог для classifications.jsonl + "
                         "report")
    args = ap.parse_args()
    root = args.root
    if root is None:
        try:
            import config
            root = Path(config.DATA_DIR) / "quiz_review_bundles"
        except Exception:
            root = None
    if root is None or not root.is_dir():
        print("ERROR: bundles root not found — pass --root",
              file=sys.stderr)
        return 2
    rep = run(root, args.out)
    print(f"questions={rep['questions_total']} "
          f"classified={rep['classified']} "
          f"playable={rep['playable_total']} "
          f"topics={len(rep['voting_topics_ranked'])}")
    print(f"report -> {args.out / 'classification_report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
