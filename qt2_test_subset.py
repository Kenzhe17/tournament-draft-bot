# -*- coding: utf-8 -*-
"""Test subset для themed V2-запуска: выбрать N playable+media
вопросов по категориям из review bundles, dedup по fingerprint,
посчитать фактический storage (originals + prepared estimate).

Ничего не импортирует — только план/отчёт.
Запуск: python qt2_test_subset.py
Выход: qt2-curate/test_subset.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from services.quiz_categories import (  # noqa: E402
    classify, pack_tags_of)

ROOT = Path(__file__).parent
BUNDLES = ROOT / "data" / "quiz_review_bundles"
OUT = ROOT / "qt2-curate" / "test_subset.json"

# сколько вопросов на категорию в тестовом подмножестве
# (все поддерживаемые категории + запас для random/balanced)
TARGETS = {"anime": 30, "memes": 20, "games": 20, "mobile": 15,
           "music": 15, "kz": 12, "movies": 15}
MIN_TEXT = 0  # media-вопросы могут иметь пустой текст


def main() -> None:
    picked: dict[str, list[dict]] = {s: [] for s in TARGETS}
    seen_fp: set[str] = set()
    bundles_meta = {}
    for bdir in sorted(BUNDLES.iterdir()):
        qf = bdir / "questions.json"
        mf = bdir / "manifest.json"
        meta_f = bdir / "meta.json"
        if not qf.is_file():
            continue
        irf = bdir / "ir.json"
        try:
            questions = json.loads(qf.read_text(encoding="utf-8"))
            manifest = {e["key"]: e for e in json.loads(
                mf.read_text(encoding="utf-8"))} if mf.is_file() else {}
            meta = json.loads(meta_f.read_text(
                encoding="utf-8")) if meta_f.is_file() else {}
            ir = json.loads(irf.read_text(encoding="utf-8")) \
                if irf.is_file() else {}
        except (OSError, ValueError):
            continue
        ir_tags = pack_tags_of(ir)
        bundles_meta[bdir.name] = {
            "name": meta.get("name") or bdir.name,
            "source_url": meta.get("source_url") or "",
            "author": meta.get("author") or "",
        }
        for q in questions:
            adm = q.get("admission") or {}
            if not (adm.get("playable") and q.get("has_media")):
                continue
            if len(str(q.get("text") or "").strip()) < MIN_TEXT:
                continue
            fp = str(q.get("fingerprint") or "")
            if fp and fp in seen_fp:
                continue
            c = classify(text=str(q.get("text") or ""),
                         theme=str(q.get("theme_name") or ""),
                         round_name=str(q.get("round_name") or ""),
                         pack_tags=ir_tags)
            want = [s for s in c["cats"]
                    if s in TARGETS
                    and len(picked[s]) < TARGETS[s]]
            if not want:
                continue
            # Редкие категории в приоритете: вопрос, попадающий
            # в несколько категорий, достаётся той, где пула
            # меньше (mobile не должен «съедаться» games).
            slug = min(want, key=lambda s: (
                len(picked[s]) / TARGETS[s], s))
            keys = list(q.get("media_asset_keys") or [])
            for sect in ("question_media", "answer_media",
                         "explanation_items"):
                for it in (q.get(sect) or []):
                    if isinstance(it, dict) and it.get("asset_key"):
                        keys.append(str(it["asset_key"]))
            paths = {str((manifest.get(k) or {}).get(
                "storage_path") or "")
                for k in dict.fromkeys(keys)} - {""}
            picked[slug].append({
                "bundle": bdir.name,
                "question_key": q["question_key"],
                "fingerprint": fp,
                "text": q.get("text"),
                "answer": (q.get("answer") or {}).get("display"),
                "aliases": (q.get("answer") or {}).get("aliases"),
                "media_paths": sorted(paths),
                "media_kinds": q.get("media_kinds") or [],
                "category": slug,
                "primary": c["primary"],
            })
            if fp:
                seen_fp.add(fp)
    # storage: уникальные media_paths -> bytes из manifest
    all_paths: dict[str, int] = {}
    per_cat_bytes: dict[str, int] = {}
    for slug, items in picked.items():
        b = 0
        for it in items:
            for p in it["media_paths"]:
                if p in all_paths:
                    continue
                # найти size в manifest бандла
                man = {}
                mf = BUNDLES / it["bundle"] / "manifest.json"
                if mf.is_file():
                    man = {e["key"]: e for e in json.loads(
                        mf.read_text(encoding="utf-8"))}
                size = 0
                for e in man.values():
                    if str(e.get("storage_path") or "") == p:
                        size = int(e.get("size") or 0)
                        break
                all_paths[p] = size
                b += size
        per_cat_bytes[slug] = b
    total = sum(all_paths.values())
    out = {
        "generated_by": "qt2_test_subset.py",
        "note": ("Только план. Импорт не выполнялся. Originals bytes; "
                 "prepared A/V derivatives +10-30%. Production volume "
                 "~66MB free — НЕ загружать без расширения volume."),
        "targets": TARGETS,
        "picked": {s: len(v) for s, v in picked.items()},
        "unique_media_files": len(all_paths),
        "originals_bytes": total,
        "originals_mb": round(total / 1e6, 1),
        "prepared_estimate_mb": round(total * 1.2 / 1e6, 1),
        "per_category_bytes_mb": {
            s: round(b / 1e6, 1) for s, b in per_cat_bytes.items()},
        "questions": [it for items in picked.values() for it in items],
        "bundles": bundles_meta,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print(json.dumps({k: out[k] for k in (
        "picked", "unique_media_files", "originals_mb",
        "prepared_estimate_mb", "per_category_bytes_mb")},
        ensure_ascii=False, indent=1))
    print("->", OUT)


if __name__ == "__main__":
    main()
