#!/usr/bin/env python3
"""Heuristic asset audit for movie_frame (no human vision available).

Computes per-image signals with OpenCV and flags likely-bad assets:

- ``blur``      — Laplacian variance too low (unrecognizable frame)
- ``portrait``  — single large centred face (actor portrait/headshot risk)
- ``dark``      — mean luminance near zero (unusable frame)
- ``tiny``      — effective resolution below game usefulness
- ``maybe``     — came from the relaxed fallback pool (review harder)

Output: JSON report + console summary. Thresholds are deliberately
conservative — borderline assets are kept but listed for spot review.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def hasler_suesstrunk(img: np.ndarray) -> float:
    """Colorfulness metric (Hasler & Suesstrunk 2003), rg/yb opponent space."""
    b, g, r = cv2.split(img.astype(np.float32))
    rg = r - g
    yb = 0.5 * (r + g) - b
    return float(np.sqrt(rg.std() ** 2 + yb.std() ** 2)
                 + 0.3 * np.sqrt(rg.mean() ** 2 + yb.mean() ** 2))


def audit_image(path: Path, face_detector) -> dict:
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if img is None:
        return {"error": "unreadable"}
    h, w = img.shape[:2]
    scale = 640.0 / max(h, w)
    small = cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale))))
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    bright = float(gray.mean())
    colorful = hasler_suesstrunk(small)
    faces = []
    if face_detector is not None:
        sw0, sh0 = small.shape[1], small.shape[0]
        face_detector.setInputSize((sw0, sh0))
        _, det = face_detector.detect(small)
        if det is not None:
            faces = [(float(r[0]), float(r[1]), float(r[2]), float(r[3]))
                     for r in det]
    total_area = small.shape[0] * small.shape[1]
    sw, sh = small.shape[1], small.shape[0]
    max_ratio = 0.0
    portrait_like = False
    for (fx, fy, fw, fh) in faces:
        ratio = (fw * fh) / total_area
        max_ratio = max(max_ratio, ratio)
        cx, cy = fx + fw / 2, fy + fh / 2
        centered = abs(cx - sw / 2) < sw * 0.22 and cy < sh * 0.75
        if len(faces) == 1 and ratio > 0.16 and centered:
            portrait_like = True
    return {
        "w": w, "h": h, "aspect": round(w / h, 3),
        "sharpness": round(sharp, 1),
        "brightness": round(bright, 1),
        "colorfulness": round(colorful, 1),
        "faces": int(len(faces)),
        "max_face_ratio": round(max_ratio, 3),
        "portrait_like": portrait_like,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", default=str(ROOT / "content" / "events" /
                                              "movie_frame.json"))
    ap.add_argument("--asset-dir", default=str(ROOT / "tools" /
                                               "tmp_movie_frame_contract_assets"))
    ap.add_argument("--out", default=str(ROOT / "tools" /
                                         "movie_frame_audit.json"))
    args = ap.parse_args()

    catalog = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
    asset_dir = Path(args.asset_dir)
    model = ROOT / "tools" / "face_detection_yunet.onnx"
    face_detector = (cv2.FaceDetectorYN.create(str(model), "", (320, 320), 0.6)
                     if model.is_file() else None)

    rows = []
    flags: dict[str, list[str]] = {}
    for i, e in enumerate(catalog.get("entries") or []):
        a = e.get("asset") or {}
        rel = str(a.get("file") or "")
        path = asset_dir / rel
        rec = audit_image(path, face_detector) if path.is_file() \
            else {"error": "missing file"}
        fl = []
        if rec.get("error"):
            fl.append("missing")
        else:
            if rec["sharpness"] < 25:
                fl.append("blur")
            if rec["brightness"] < 12:
                fl.append("dark")
            if rec["portrait_like"]:
                fl.append("portrait")
            if min(rec["w"], rec["h"]) < 300:
                fl.append("tiny")
        pool = str(a.get("pool") or "strict")
        if pool == "maybe":
            fl.append("maybe_pool")
        rows.append({
            "index": i, "id": e.get("id"), "film_key": e.get("film_key"),
            "answer": e.get("answer"), "original_title": e.get("original_title"),
            "year": e.get("year"), "genre": e.get("genre"),
            "difficulty": e.get("difficulty"), "pool": pool,
            "asset_file": rel, "commons_file": a.get("commons_file"),
            "license": a.get("license"), **rec, "flags": fl,
        })
        for f in fl:
            flags.setdefault(f, []).append(i)

    report = {"total": len(rows), "flags": {k: v for k, v in flags.items()},
              "rows": rows}
    Path(args.out).write_text(json.dumps(report, ensure_ascii=False,
                                         indent=1), encoding="utf-8")
    print(json.dumps({"total": len(rows),
                      "flagged": {k: len(v) for k, v in flags.items()}},
                     ensure_ascii=False))
    hard = [r for r in rows if {"blur", "dark", "missing"} & set(r["flags"])]
    print(f"hard-flagged (blur/dark/missing): {len(hard)}")
    for r in hard[:30]:
        print(" ", r["index"], r["answer"], r["flags"],
              "sharp", r.get("sharpness"), "bright", r.get("brightness"))
    portraits = [r for r in rows if "portrait" in r["flags"]]
    print(f"portrait-suspect: {len(portraits)}")
    for r in portraits[:30]:
        print(" ", r["index"], r["answer"], "face_ratio",
              r.get("max_face_ratio"), "faces", r.get("faces"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
