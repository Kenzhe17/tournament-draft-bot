"""Quiz Time V3 — per-topic classification audit (P1).

Join ``classifications.jsonl`` (taxonomy) с ``questions.json``
каждого bundle (fingerprint/status/admission) и считает по каждому
voting topic:

- ``raw`` — все классифицированные вопросы с топиком в ``topics``;
- ``playable`` — ``admission.playable == true``;
- ``unique_playable`` — playable после cross-pack dedup по
  ``fingerprint`` (первая встреча выигрывает);
- ``imported`` — ``status == 'active'`` (вопрос принят в библиотеку
  как активный; rejected/unsupported/excluded не считаются);
- ``available`` — playable ∧ unique ∧ imported ∧ classified —
  фактический voting pool без учёта 30-day history (offline не
  знает публикаций; в VotingBlockSource history применяется
  поверх этого множества).

Дополнительно: разбивка по ``taxonomy.source`` (content vs
pack_tag) — аудит 2 094 pack-tag-классификаций.

Usage::

    python scripts/quiz_v3_audit_topics.py \
        --root ../tdb-events-integration/data/quiz_review_bundles \
        --classifications docs/quiz-time-v3/classifications.jsonl \
        --out docs/quiz-time-v3/topic_audit.json
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.quiz_taxonomy import TOPICS, topic_label  # noqa: E402


def _iter_questions(root: Path):
    for bdir in sorted(p for p in root.iterdir() if p.is_dir()):
        qpath = bdir / "questions.json"
        if not qpath.is_file():
            continue
        try:
            qs = json.loads(qpath.read_text(encoding="utf-8"))
        except Exception:
            continue
        for q in qs:
            yield bdir.name, q


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--classifications", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    # taxonomy по (bundle, question_key)
    tax: dict[tuple[str, str], dict] = {}
    with args.classifications.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            tax[(r["bundle_id"], r["question_key"])] = r["taxonomy"]

    # per-topic accumulators
    stats: dict[str, Counter] = defaultdict(Counter)
    src_stats: dict[str, Counter] = defaultdict(Counter)
    fp_playable_seen: set[str] = set()
    unclassified = 0
    total = 0

    for bid, q in _iter_questions(args.root):
        qkey = str(q.get("question_key") or "")
        t = tax.get((bid, qkey))
        if t is None:
            continue
        total += 1
        topics = [str(x) for x in (t.get("topics") or [])
                  if str(x) in TOPICS]
        if t.get("primary_topic") in TOPICS and \
                t["primary_topic"] not in topics:
            topics = [t["primary_topic"]] + topics
        if not topics:
            if not t.get("classified"):
                unclassified += 1
            continue
        playable = bool((q.get("admission") or {}).get("playable"))
        imported = str(q.get("status") or "") == "active"
        fp = str(q.get("fingerprint") or "")
        src = str(t.get("source") or "")
        for slug in set(topics):
            c = stats[slug]
            c["raw"] += 1
            if playable:
                c["playable"] += 1
            if imported:
                c["imported"] += 1
            if playable and imported:
                c["available_base"] += 1
            src_stats[slug][src] += 1
        # unique playable: fingerprint — глобальная identity
        # вопроса (один fp = один вопрос независимо от топиков).
        # Для per-topic unique считаем fp при первом playable-
        # вхождении; один fp может закрывать unique-слот сразу
        # для нескольких топиков, в которые входит вопрос —
        # это намеренно: runtime dedup глобален, а per-topic
        # метрика показывает ёмкость пула каждого топика.
        if playable and fp and fp not in fp_playable_seen:
            fp_playable_seen.add(fp)
            for slug in set(topics):
                stats[slug]["unique_playable"] += 1

    rows = []
    for slug in TOPICS:
        c = stats.get(slug)
        if c is None or c["raw"] == 0:
            continue
        unique = int(c["unique_playable"])
        available = min(unique, int(c["available_base"]))
        rows.append({
            "topic": slug, "label": topic_label(slug),
            "category": TOPICS[slug]["category"],
            "raw": int(c["raw"]),
            "playable": int(c["playable"]),
            "unique_playable": unique,
            "imported": int(c["imported"]),
            "available": available,
            "by_source": dict(src_stats[slug].most_common()),
        })
    rows.sort(key=lambda r: -r["available"])

    out = {
        "definitions": {
            "raw": "classified questions with topic in topics[]",
            "playable": "admission.playable == true",
            "unique_playable": "playable after global fingerprint "
                               "dedup (first occurrence wins)",
            "imported": "question.status == 'active'",
            "available": "playable ∧ unique ∧ imported (history/"
                         "reservations applied at runtime)",
        },
        "questions_total": total,
        "unclassified": unclassified,
        "topics": rows,
    }
    args.out.write_text(json.dumps(out, ensure_ascii=False,
                                   indent=2), encoding="utf-8")

    # Markdown summary в stdout
    print(f"{'topic':<28} {'raw':>6} {'play':>6} {'uniq':>6} "
          f"{'impt':>6} {'avail':>6}  sources")
    for r in rows:
        srcs = ",".join(f"{k}:{v}" for k, v in
                        r["by_source"].items())
        print(f"{r['topic']:<28} {r['raw']:>6} {r['playable']:>6} "
              f"{r['unique_playable']:>6} {r['imported']:>6} "
              f"{r['available']:>6}  {srcs}")
    print(f"-> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
