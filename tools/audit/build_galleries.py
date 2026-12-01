#!/usr/bin/env python3
"""Build HTML galleries + contact sheets for the 23-event content audit (Quality Gate 2.0).

Reads catalogs from C:/tmp/audit3 (git-extracted at branch tips) plus the
uncommitted outline_quiz worktree catalog, resolves media via each game's
manifest.json, copies assets into per-game gallery folders and emits a
self-contained index.html per game (question hidden -> click to reveal
answer + accepted variants + explanation + source).

Usage: python tools/audit/build_galleries.py
"""
import json, os, re, shutil, subprocess, sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')

REPO = Path(r'C:/Users/2006k/Downloads/tournament-draft-bot-main')
A3 = Path(r'C:/tmp/audit3')
MEDIA = Path(r'C:/Users/2006k/AppData/Local/Temp/mediachk')
OUT = Path(r'C:/Users/2006k/Downloads/tdb-audit-events/audit/events_content_2026-11-30/galleries')
PER_GAME = 24

# dir in audit3 -> (catalog filename, media source description)
GAMES = {
    'anime_frame':   ('anime_frame.json',   'git:feat/event-anime-frame'),
    'association_quiz': ('association_quiz.json', 'none'),
    'cartoon_frame': ('cartoon_frame.json', 'git:feat/event-cartoon-frame-v2'),
    'character_guess': ('character_guess.json', 'none'),
    'closest_guess': ('closest_guess.json', 'none'),
    'emoji_quiz':    ('emoji_quiz.json',    'none'),
    'flag_quiz':     ('flag_quiz.json',     'disk:flag'),
    'freefire_quiz': ('freefire_quiz.json', 'none'),
    'geo_guess':     ('geo_guess.json',     'none'),
    'logo_quiz':     ('logo_quiz.json',     'git:feat/event-logo-quiz-contract'),
    'missing_letters': ('missing_letters.json', 'none'),
    'movie_frame':   ('movie_frame.json',   'disk:movie'),
    'odd_one_out':   ('odd_one_out.json',   'none'),
    'outline_quiz':  ('outline_quiz.json',  'worktree:tdb-outline-quiz'),
    'riddle_quiz':   ('riddle_quiz.json',   'none'),
    'speed_typing':  ('speed_typing.json',  'none'),
    'true_false':    ('true_false.json',    'none'),
    'word_chain':    ('word_chain_ru.json', 'none'),
}
NO_CATALOG = {
    'memory_quiz': 'Модуль есть, контентного каталога content/events/*.json нет — игра генерирует контент кодом.',
    'pattern_quiz': 'Модуль есть, отдельного каталога нет (проверено на feat/event-pattern-quiz-v2 f2f5ffb2).',
    'game_guess': 'Каталог не закоммичен: ветка feat/event-game-guess = cda95e37 без контента.',
    'plot_guess': 'Каталог не закоммичен: feat/event-plot-guess-v2 = cda95e37 без контента.',
    'translation_quiz': 'Контент не закоммичен: только untracked services/translation_quiz.py в worktree.',
}

MEDIA_DIRS = {  # already-extracted media roots under /tmp/mediachk
    'flag_quiz': MEDIA / 'flag/content/events/media/flag_quiz',
    'movie_frame': MEDIA / 'movie/content/events/media/movie_frame',
    'anime_frame': MEDIA / 'anime/content/events/media/anime_frame',
}

def git_show(ref, path):
    r = subprocess.run(['git', '-C', str(REPO), 'show', f'{ref}:{path}'], capture_output=True)
    return r.stdout if r.returncode == 0 else None

def load_json_maybe(p):
    try:
        return json.loads(Path(p).read_text(encoding='utf-8'))
    except Exception:
        return None

def question_text(e):
    for k in ('question', 'prompt', 'riddle', 'text', 'phrase'):
        v = e.get(k)
        if isinstance(v, str) and v.strip():
            return v
    parts = [str(e[k]) for k in ('scene', 'shot', 'title', 'word', 'pair') if e.get(k)]
    return ' · '.join(parts) if parts else '(без текста вопроса — см. медиа)'

def entry_media_ref(e):
    """Return candidate manifest asset keys / direct filenames for an entry."""
    refs = []
    m = e.get('media') or {}
    if isinstance(m, dict):
        refs += [v for v in m.values() if isinstance(v, str)]
    a = e.get('asset')
    if isinstance(a, dict):
        if isinstance(a.get('asset_id'), str):
            refs.append(a['asset_id'])
        if isinstance(a.get('file'), str):
            refs.append('FILE:' + a['file'])
    return refs

def select_entries(es, n=PER_GAME):
    en = [e for e in es if e.get('enabled', True)] or es
    by_dif = {}
    for e in en:
        by_dif.setdefault(e.get('difficulty', '?'), []).append(e)
    diffs = sorted(by_dif)
    picked, i = [], 0
    while len(picked) < min(n, len(en)) and any(by_dif[d] for d in diffs):
        d = diffs[i % len(diffs)]
        if by_dif[d]:
            picked.append(by_dif[d].pop(0))
        i += 1
        if i > n * len(diffs) * 2:
            break
    return picked[:n]

def esc(s):
    return (str(s) if s is not None else '').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')

CSS = """
body{font-family:Segoe UI,Arial,sans-serif;background:#14161a;color:#e8e8e8;margin:0;padding:20px}
h1{font-size:22px} h2{font-size:16px;color:#9fb4d8}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px}
.card{background:#1e2229;border:1px solid #2c3340;border-radius:10px;padding:12px}
.card img{max-width:100%;border-radius:6px;display:block;margin-bottom:8px;background:#000}
.q{font-size:15px;margin:6px 0;white-space:pre-wrap}
.badge{display:inline-block;font-size:11px;padding:2px 8px;border-radius:10px;margin-right:6px}
.b-easy{background:#1d4d2b}.b-medium{background:#6b5316}.b-hard{background:#6b1d1d}
button{background:#2f6fed;color:#fff;border:0;border-radius:6px;padding:5px 12px;cursor:pointer;font-size:13px}
.ans{display:none;margin-top:8px;padding:8px;background:#10233a;border-radius:6px;font-size:14px}
.ans b{color:#7fd4ff}.src{font-size:11px;color:#8a93a3;margin-top:6px;word-break:break-all}
.meta{font-size:11px;color:#8a93a3}
"""

def build_game_html(game, cat_path, entries, media_map, assets_dir, title):
    picked = select_entries(entries)
    cards = []
    for e in picked:
        dif = e.get('difficulty', '?')
        q = esc(question_text(e))
        ans = esc(e.get('answer', ''))
        acc = e.get('accepted') or e.get('names') or []
        if isinstance(acc, dict):
            acc = list(acc.values())
        acc_s = ', '.join(esc(x) for x in acc if x != e.get('answer'))
        expl = esc(e.get('explanation') or e.get('hint') or '')
        srcs = e.get('source_refs') or e.get('sources') or []
        if isinstance(srcs, str):
            srcs = [srcs]
        lic = e.get('license_label') or e.get('license') or ''
        src_s = '; '.join(esc(x) for x in list(srcs)[:4])
        if lic:
            src_s += (' · ' if src_s else '') + 'license: ' + esc(lic)
        img = ''
        for ref in entry_media_ref(e):
            fn = media_map.get(ref)
            if fn:
                img = f'<img src="assets/{esc(fn)}" loading="lazy">'
                break
        cards.append(f"""
<div class="card">
{img}
<div><span class="badge b-{esc(dif)}">{esc(dif)}</span><span class="badge">{esc(e.get('category',''))}</span></div>
<div class="q">{q}</div>
<div class="meta">id: {esc(e.get('id',''))} · enabled={e.get('enabled', True)} · media_status={esc(e.get('media_status',''))}</div>
<button onclick="this.nextElementSibling.style.display='block';this.style.display='none'">Показать ответ</button>
<div class="ans"><b>Ответ: {ans}</b><br>{('Варианты: ' + acc_s) if acc_s else ''}<br>{expl}<div class="src">{src_s}</div></div>
</div>""")
    html = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<title>{esc(title)}</title><style>{CSS}</style></head><body>
<h1>{esc(title)}</h1>
<p>Каталог: {esc(cat_path)} · показано {len(picked)} из {len(entries)} (стратифицировано по сложности). Нажмите «Показать ответ» для раскрытия.</p>
<div class="grid">{''.join(cards)}</div></body></html>"""
    return html

def contact_sheet(media_dir, out_path, cols=8, cell=180):
    try:
        from PIL import Image, ImageDraw
        import numpy as np
    except ImportError:
        return False
    files = sorted([p for p in Path(media_dir).iterdir()
                    if p.suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp')])
    if not files:
        return False
    rows = (len(files) + cols - 1) // cols
    sheet = Image.new('RGB', (cols * cell, rows * (cell + 18)), (30, 30, 34))
    dr = ImageDraw.Draw(sheet)
    for i, f in enumerate(files):
        try:
            im = Image.open(f).convert('RGB')
            im.thumbnail((cell - 8, cell - 8))
        except Exception:
            continue
        x = (i % cols) * cell + 4
        y = (i // cols) * (cell + 18) + 4
        sheet.paste(im, (x, y))
        dr.text((x, y + cell - 2), f.name[:24], fill=(200, 200, 200))
    sheet.save(out_path, quality=88)
    return True

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    index_rows = []
    for game, (fn, msrc) in GAMES.items():
        cat = A3 / game / 'content/events' / fn
        if game == 'outline_quiz':
            cat = Path(r'C:/Users/2006k/Downloads/tdb-outline-quiz/content/events/outline_quiz.json')
        if not cat.exists():
            index_rows.append((game, 'NO CATALOG', ''))
            continue
        data = load_json_maybe(cat)
        if not data or 'entries' not in data:
            index_rows.append((game, 'UNREADABLE', str(cat)))
            continue
        entries = data['entries']
        gdir = OUT / game
        (gdir / 'assets').mkdir(parents=True, exist_ok=True)

        # media manifest resolution
        media_map = {}   # manifest key -> filename
        media_files_src = None
        man = None
        cands = [
            A3 / game / 'content/events/media' / game / 'manifest.json',
            Path(rf'C:/Users/2006k/Downloads/tdb-{game.replace("_quiz","")}-quiz/content/events/media/{game}/manifest.json'),
            Path(r'C:/Users/2006k/Downloads/tdb-outline-quiz/content/events/media/outline_quiz/manifest.json'),
            Path(r'C:/Users/2006k/Downloads/tdb-logo-quiz/content/events/media/logo_quiz/manifest.json'),
        ]
        if game == 'outline_quiz':
            man_p = Path(r'C:/Users/2006k/Downloads/tdb-outline-quiz/content/events/media/outline_quiz/manifest.json')
        elif game == 'logo_quiz':
            man_p = Path(r'C:/Users/2006k/Downloads/tdb-logo-quiz/content/events/media/logo_quiz/manifest.json')
        else:
            man_p = next((p for p in cands if p.exists()), None)
        if man_p and man_p.exists():
            man = load_json_maybe(man_p)
            if man and 'assets' in man:
                for k, v in man['assets'].items():
                    media_map[k] = v.get('file')

        # locate media file source dir
        if msrc.startswith('disk:'):
            key = msrc.split(':')[1]
            media_files_src = MEDIA_DIRS.get({'flag': 'flag_quiz', 'movie': 'movie_frame', 'anime': 'anime_frame'}.get(key, game))
        elif msrc.startswith('worktree:'):
            media_files_src = Path(r'C:/Users/2006k/Downloads/tdb-outline-quiz/content/events/media/outline_quiz')
        elif msrc.startswith('git:'):
            ref = msrc.split(':', 1)[1]
            sub = f'content/events/media/{game}'
            # cache extraction
            cache = Path(r'C:/tmp/gallery_media') / game
            if not cache.exists():
                cache.mkdir(parents=True, exist_ok=True)
                subprocess.run(['git', '-C', str(REPO), 'archive', ref, sub],
                               stdout=open(cache / '_a.tar', 'wb'), check=False)
                subprocess.run(['tar', '-xf', str(cache / '_a.tar'), '-C', str(cache)], check=False)
            media_files_src = cache / sub[len('content/events/media/'):]
            if not media_files_src.exists():
                # archive extracts full path
                media_files_src = cache / 'content/events/media' / game

        # fallback: manifest inside resolved media source dir
        if not media_map and media_files_src and media_files_src.exists():
            mp2 = media_files_src / 'manifest.json'
            m2 = load_json_maybe(mp2) if mp2.exists() else None
            if m2 and 'assets' in m2:
                for k, v in m2['assets'].items():
                    media_map[k] = v.get('file')

        # copy referenced assets (limit to those used by picked entries + all for contact sheet)
        copied = 0
        needed = set()
        for e in select_entries(entries, PER_GAME * 4):
            for ref in entry_media_ref(e):
                if ref.startswith('FILE:'):
                    needed.add(ref[5:])
                elif ref in media_map:
                    needed.add(media_map[ref])
        # also add every manifest file for contact sheet completeness if dir small
        if media_files_src and media_files_src.exists():
            all_files = {p.name for p in media_files_src.iterdir() if p.is_file()}
            want = needed | (all_files if len(all_files) <= 220 else needed)
            for fn2 in want:
                src = media_files_src / fn2
                dst = gdir / 'assets' / fn2
                if src.exists() and not dst.exists():
                    try:
                        shutil.copy2(src, dst); copied += 1
                    except Exception:
                        pass
            # contact sheet of ALL media files (downscaled copy set already limited); build from src dir
            sheet = gdir / 'contact_sheet.jpg'
            if not sheet.exists():
                contact_sheet(media_files_src, sheet)
        else:
            sheet = None

        html = build_game_html(game, str(cat), entries, media_map, gdir / 'assets',
                               f'{game} — gallery ({len(entries)} entries)')
        (gdir / 'index.html').write_text(html, encoding='utf-8')
        index_rows.append((game, f'{len(entries)} entries, {len(select_entries(entries))} shown, assets copied={copied}',
                           f'<a href="{game}/index.html">gallery</a>' + (f' · <a href="{game}/contact_sheet.jpg">contact sheet</a>' if (gdir/'contact_sheet.jpg').exists() else '')))

    # games without catalogs
    for g, note in NO_CATALOG.items():
        gdir = OUT / g; gdir.mkdir(parents=True, exist_ok=True)
        (gdir / 'index.html').write_text(
            f'<!doctype html><meta charset="utf-8"><h1>{g}</h1><p>{esc(note)}</p>', encoding='utf-8')
        index_rows.append((g, 'NO CATALOG', note))

    rows = ''.join(f'<tr><td>{esc(g)}</td><td>{esc(s)}</td><td>{l}</td></tr>' for g, s, l in index_rows)
    (OUT / 'index.html').write_text(
        f'<!doctype html><meta charset="utf-8"><style>{CSS}table{{border-collapse:collapse}}td,th{{border:1px solid #333;padding:6px 10px}}</style>'
        f'<h1>Audit galleries — 23 events</h1><table><tr><th>game</th><th>status</th><th>links</th></tr>{rows}</table>',
        encoding='utf-8')
    print('galleries written to', OUT)
    for g, s, l in index_rows:
        print(f'  {g:18} {s}')

if __name__ == '__main__':
    main()
