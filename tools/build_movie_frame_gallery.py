#!/usr/bin/env python3
"""Build a self-review HTML gallery for the movie_frame catalog.

Reads the contract catalog (``content/events/movie_frame.json``) and the
bundled media manifest, then emits a single HTML file with every frame,
collapsible answer/source/license info and audit flags (asset_pool,
decade, genre, difficulty). Local tooling only.
"""
from __future__ import annotations

import argparse
import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", default=str(ROOT / "content" / "events" /
                                              "movie_frame.json"))
    ap.add_argument("--manifest", default=str(ROOT / "content" / "events" /
                                              "media" / "movie_frame" /
                                              "manifest.json"))
    ap.add_argument("--media-url-prefix",
                    default="../content/events/media/movie_frame")
    ap.add_argument("--out", default=str(ROOT / "tools" /
                                         "movie_frame_gallery.html"))
    args = ap.parse_args()

    catalog = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    assets = manifest.get("assets") or {}

    cards = []
    for i, e in enumerate(catalog.get("entries") or []):
        aid = str((e.get("media") or {}).get("frame") or "")
        meta = assets.get(aid) or {}
        fname = str(meta.get("file") or "")
        rights = meta.get("rights") or {}
        src = html.escape(str(rights.get("source") or ""))
        lic = html.escape(str(rights.get("license") or ""))
        lic_url = html.escape(str(rights.get("license_url") or ""))
        cf = html.escape(str(rights.get("commons_file") or ""))
        cc = html.escape(str(rights.get("commons_category") or ""))
        credit = html.escape(str(e.get("credit") or ""))
        pool = html.escape(str(e.get("asset_pool") or "strict"))
        img = (f'<img loading="lazy" src="{html.escape(args.media_url_prefix)}/'
               f'{html.escape(fname)}" alt="">') if fname else '<div class="noimg">NO IMAGE</div>'
        lic_html = (f'<a href="{lic_url}">{lic}</a>' if lic_url else lic)
        cards.append(f"""
<article class="card{' maybe' if pool == 'maybe' else ''}" data-id="{html.escape(str(e.get('id','')))}">
  <div class="thumb">{img}</div>
  <div class="meta">
    <div class="tags"><span>{html.escape(str(e.get('year','')))}</span>
      <span>{html.escape(str(e.get('genre','')))}</span>
      <span>{html.escape(str(e.get('difficulty','')))}</span>
      <span class="pool">pool:{pool}</span></div>
    <div class="prompt">{html.escape(str(e.get('prompt','')))}</div>
    <details><summary>Ответ / источник</summary>
      <div>Ответ: <b>{html.escape(str(e.get('answer','')))}</b></div>
      <div>Оригинал: {html.escape(str(e.get('original_title','')))}</div>
      <div>Принятые: {html.escape(', '.join(str(a) for a in (e.get('accepted') or [])))}</div>
      <div>Commons file: {cf}</div>
      <div>Commons category: {cc}</div>
      <div>Лицензия: {lic_html}</div>
      <div>Источник: <a href="{src}">{src}</a></div>
      <div>Кредит: {credit}</div>
      <div class="dim">id={html.escape(str(e.get('id','')))} film={html.escape(str(e.get('film_key','')))}</div>
    </details>
  </div>
</article>""")

    page = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<title>movie_frame gallery ({len(cards)})</title>
<style>
body{{font-family:system-ui,sans-serif;background:#14141a;color:#e8e8ee;margin:0;padding:16px}}
h1{{font-size:18px}} .grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:14px}}
.card{{background:#1e1e28;border-radius:10px;overflow:hidden;border:1px solid #333}}
.card.maybe{{border-color:#a66}}
.thumb img{{width:100%;height:150px;object-fit:cover;display:block;background:#000}}
.noimg{{height:150px;display:flex;align-items:center;justify-content:center;color:#888}}
.meta{{padding:10px;font-size:12px}}
.tags span{{display:inline-block;background:#2a2a3a;border-radius:4px;padding:1px 6px;margin:0 4px 4px 0}}
.pool{{background:#4a2a2a!important}}
.prompt{{margin:6px 0;color:#cfd}}
details{{margin-top:6px}} summary{{cursor:pointer;color:#8af}}
.dim{{color:#778;font-size:10px;word-break:break-all}}
a{{color:#8af}}
</style></head><body>
<h1>movie_frame — {len(cards)} кадров (maybe-пул подсвечен)</h1>
<div class="grid">{''.join(cards)}</div></body></html>"""
    Path(args.out).write_text(page, encoding="utf-8")
    print(f"gallery -> {args.out} ({len(cards)} cards)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
