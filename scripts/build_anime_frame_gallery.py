#!/usr/bin/env python3
"""HTML-галерея каталога anime_frame.

    python scripts/build_anime_frame_gallery.py

Пишет docs/anime_frame_gallery.html: все записи каталога,
изображение (если media-ассет существует), раскрываемые
ответ/алиасы/источники/описание кадра. Для pending_license
записей — заглушка «нет лицензированного кадра».
"""
from __future__ import annotations

import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / 'content' / 'events' / 'anime_frame.json'
MEDIA = ROOT / 'content' / 'events' / 'media' / 'anime_frame'
OUT = ROOT / 'docs' / 'anime_frame_gallery.html'


def _esc(s) -> str:
    return html.escape(str(s or ''), quote=True)


def main() -> int:
    cat = json.loads(CATALOG.read_text(encoding='utf-8'))
    mf = MEDIA / 'manifest.json'
    manifest = (json.loads(mf.read_text(encoding='utf-8'))
                if mf.is_file() else {})
    assets = manifest.get('assets') or {}
    cards = []
    for e in cat['entries']:
        aid = (e.get('media') or {}).get('frame', '')
        meta = assets.get(aid) or {}
        fname = meta.get('file')
        img = ''
        if fname and (MEDIA / fname).is_file():
            rel = f'../content/events/media/anime_frame/{fname}'
            img = (f'<img src="{_esc(rel)}" loading="lazy" '
                   f'alt="frame {aid}">')
        else:
            img = ('<div class="noimg">⏳ нет кадра '
                   '(pending_license)</div>')
        refs = ''.join(f'<li><code>{_esc(r)}</code></li>'
                       for r in e.get('source_refs') or [])
        aliases = ', '.join(_esc(a) for a in
                            (e.get('accepted') or [])[1:])
        cards.append(f'''
<figure class="card {e.get('media_status','')}">
  {img}
  <figcaption>
    <div class="meta">{_esc(e.get('category'))} ·
      {_esc({'tv':'сериал','movie':'фильм',
             'ova_ona':'OVA/ONA'}.get(e.get('format'),''))} ·
      {_esc(e.get('year'))} · {_esc(e.get('difficulty'))} ·
      {_esc(e.get('media_status'))}</div>
    <details><summary>ответ и источники</summary>
      <b>Ответ:</b> {_esc(e.get('answer'))}<br>
      <b>Алиасы:</b> {_esc(aliases) or '—'}<br>
      <b>Кадр (приватно):</b> {_esc(e.get('shot'))}<br>
      <b>Пояснение:</b> {_esc(e.get('explanation'))}<br>
      <b>Источники:</b><ul>{refs}</ul>
    </details>
  </figcaption>
</figure>''')
    page = f'''<!doctype html><html lang="ru"><head><meta charset="utf-8">
<title>anime_frame — галерея ({len(cards)} заданий)</title>
<style>
body{{font-family:system-ui,sans-serif;background:#14141c;color:#ddd;
margin:24px}}
h1{{font-size:22px}} .grid{{display:grid;
grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:16px}}
.card{{background:#1d1d28;border-radius:10px;overflow:hidden;
margin:0}} .card img{{width:100%;display:block}}
.noimg{{height:169px;display:flex;align-items:center;
justify-content:center;color:#888;background:#222}}
figcaption{{padding:10px;font-size:13px}}
.meta{{color:#999;font-size:12px;margin-bottom:6px}}
details summary{{cursor:pointer;color:#8ab4f8}}
.card.pending_license{{opacity:.55}}
ul{{margin:4px 0;padding-left:18px}} code{{font-size:11px}}
</style></head><body>
<h1>anime_frame — «Угадай аниме по кадру»</h1>
<p>{len(cards)} заданий · {len({e['work_id'] for e in cat['entries']})}
произведений · fixture_ready — оригинальные заглушки,
pending_license — кадр не лицензирован.</p>
<div class="grid">{''.join(cards)}</div></body></html>'''
    OUT.write_text(page, encoding='utf-8')
    print(f'wrote {OUT} ({len(cards)} cards)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
