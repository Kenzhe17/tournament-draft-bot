#!/usr/bin/env python3
"""Contact-sheet generator for manual movie_frame asset audit.

Reads the provisional builder catalog + asset dir and emits labelled
thumbnail sheets (tools/audit_sheets/sheet_NN.jpg) plus a JSON map
cell -> entry id / asset file / film title, so flagged cells can be
traced back to catalog entries.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", default=str(ROOT / "content" / "events" /
                                              "movie_frame.json"))
    ap.add_argument("--asset-dir", default=str(ROOT / "tools" /
                                               "tmp_movie_frame_contract_assets"))
    ap.add_argument("--out-dir", default=str(ROOT / "tools" / "audit_sheets"))
    ap.add_argument("--cols", type=int, default=4)
    ap.add_argument("--rows", type=int, default=3)
    ap.add_argument("--thumb-w", type=int, default=420)
    ap.add_argument("--thumb-h", type=int, default=240)
    args = ap.parse_args()

    catalog = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
    asset_dir = Path(args.asset_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for p in out_dir.glob("sheet_*.jpg"):
        p.unlink()

    entries = [e for e in catalog.get("entries") or [] if isinstance(e, dict)]
    per_sheet = args.cols * args.rows
    mapping: dict[str, dict] = {}
    sheet_no = 0
    for start in range(0, len(entries), per_sheet):
        chunk = entries[start:start + per_sheet]
        sheet = Image.new("RGB", (args.cols * args.thumb_w,
                                  args.rows * (args.thumb_h + 22)),
                          (24, 24, 28))
        draw = ImageDraw.Draw(sheet)
        for i, e in enumerate(chunk):
            a = e.get("asset") or {}
            rel = str(a.get("file") or "")
            path = asset_dir / rel
            col, row = i % args.cols, i // args.cols
            x, y = col * args.thumb_w, row * (args.thumb_h + 22)
            label = f"#{start + i} {str(e.get('film_key',''))[-6:]} {str(e.get('answer',''))[:28]}"
            draw.text((x + 4, y + 2), label, fill=(230, 230, 240))
            try:
                im = Image.open(path).convert("RGB")
                im.thumbnail((args.thumb_w - 8, args.thumb_h - 4))
                sheet.paste(im, (x + 4 + (args.thumb_w - 8 - im.width) // 2,
                                 y + 20 + (args.thumb_h - 4 - im.height) // 2))
            except Exception as exc:
                draw.text((x + 8, y + args.thumb_h // 2),
                          f"ERR {exc}"[:60], fill=(255, 120, 120))
            mapping[f"sheet_{sheet_no:02d}_cell_{i}"] = {
                "index": start + i,
                "id": e.get("id"),
                "film_key": e.get("film_key"),
                "answer": e.get("answer"),
                "original_title": e.get("original_title"),
                "year": e.get("year"),
                "asset_file": rel,
                "commons_file": a.get("commons_file"),
                "pool": a.get("pool") or "strict",
                "license": a.get("license"),
            }
        sheet.save(out_dir / f"sheet_{sheet_no:02d}.jpg", quality=88)
        sheet_no += 1

    (out_dir / "map.json").write_text(
        json.dumps(mapping, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(entries)} entries -> {sheet_no} sheets in {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
