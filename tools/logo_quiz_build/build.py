# -*- coding: utf-8 -*-
"""Build logo_quiz catalog + media (Foundation contract layout).

Выход (committed файлы):
- content/events/logo_quiz.json      — bundled-каталог (CatalogSpec)
- content/events/media/logo_quiz/    — PNG <sha256[:16]>.png + manifest.json

Промежуточный fetch-кеш: tools/logo_quiz_build/.cache/
(не коммитится — см. .gitignore).

  python tools/logo_quiz_build/build.py               # полный fetch
  python tools/logo_quiz_build/build.py --catalog-only  # только JSON
    из уже собранных media-ассетов (без сети)

Входные данные: entries.py (кураторский список), si_data.json
(slugs Simple Icons), cm_meta.json (лицензии Commons-файлов).
"""
import json, urllib.request, urllib.parse, time, io, sys, os, re, hashlib
from pathlib import Path
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
import resvg_py
from PIL import Image
import io as _io

HERE = Path(__file__).resolve().parent
WORKTREE = str(HERE.parents[1])
DATA = str(HERE)
CACHE = str(HERE / '.cache')
MEDIA_DIR = WORKTREE + '/content/events/media/logo_quiz'
CATALOG_OUT = WORKTREE + '/content/events/logo_quiz.json'
sys.path.insert(0, WORKTREE)
from services import event_media  # noqa: E402

os.makedirs(CACHE, exist_ok=True)
os.makedirs(MEDIA_DIR, exist_ok=True)
UA = {'User-Agent': 'Riz3LogoQuizResearch/1.0 (content catalog build)'}
SI_VER = '16.39.0'
SI_BASE = f'https://cdn.jsdelivr.net/npm/simple-icons@{SI_VER}/icons'
PNG_MAGIC = bytes.fromhex('89504e470d0a1a0a')


def fetch(url, retries=4):
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            return urllib.request.urlopen(req, timeout=40).read()
        except Exception as e:
            print('retry', url[-60:], e, flush=True)
            time.sleep(5 * (i + 1))
    return None


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def asset_name(key):
    return 'lg_' + sha256(key.encode())[:12] + '.png'


def entry_id(key):
    return 'logo_' + re.sub(r'[^a-z0-9_]', '_', key.lower())[:40]


def norm_key(v):
    import unicodedata as _ud
    s = _ud.normalize('NFKC', v).casefold().replace('ё', 'е')
    return ''.join(ch for ch in s if ch.isalnum())


# ---------- Simple Icons ----------
def render_si(slug):
    raw = fetch(f'{SI_BASE}/{slug}.svg')
    if raw is None:
        return None
    svg = raw.decode('utf-8')
    m = re.search(r'<svg[^>]*>(.*)</svg>', svg, re.S)
    inner = m.group(1) if m else svg
    inner = re.sub(r'<title>.*?</title>', '', inner, flags=re.S)
    hexcol = '#000000'
    hm = re.search(r'fill="(#[0-9A-Fa-f]{6})"', svg)
    if hm:
        hexcol = hm.group(1)
    wrapped = ('<svg xmlns="http://www.w3.org/2000/svg" width="512" '
               'height="512" viewBox="0 0 512 512">'
               '<rect width="512" height="512" fill="#FFFFFF"/>'
               f'<g transform="translate(76,76) scale(15)" '
               f'fill="{hexcol}">{inner}</g></svg>')
    return resvg_py.svg_to_bytes(svg_string=wrapped, width=512,
                                 height=512)


# ---------- Commons ----------
def _cache_get(key):
    p = os.path.join(CACHE, asset_name(key))
    if os.path.isfile(p) and os.path.getsize(p) > 500:
        b = open(p, 'rb').read()
        if b.startswith(PNG_MAGIC):
            return b
    return None


def _cache_put(key, blob):
    with open(os.path.join(CACHE, asset_name(key)), 'wb') as fh:
        fh.write(blob)


def fetch_commons(fname):
    """fname like 'File:X.svg' -> PNG bytes.

    Кеш в .cache/; иначе оригинал через upload.wikimedia.org
    (MD5-путь), Special:FilePath и thumb.php — Wikimedia
    периодически отдаёт 429 на весь домен. SVG растеризуем
    resvg, растр нормализуем PIL на белом фоне 512px."""
    hit = _cache_get('cm:' + fname)
    if hit:
        return hit
    title = fname[5:] if fname.startswith('File:') else fname
    canon = title.replace(' ', '_')
    h = hashlib.md5(canon.encode('utf-8')).hexdigest()
    urls = [
        'https://upload.wikimedia.org/wikipedia/commons/'
        + h[0] + '/' + h[:2] + '/' + urllib.parse.quote(canon),
        'https://commons.wikimedia.org/wiki/Special:FilePath/'
        + urllib.parse.quote(title),
        'https://commons.wikimedia.org/w/thumb.php?f='
        + urllib.parse.quote(canon) + '&width=512',
    ]
    raw = None
    for u in urls:
        for attempt in range(4):
            raw = fetch(u, retries=1)
            if raw:
                break
            time.sleep(10 * (attempt + 1))
        if raw:
            break
    if raw is None:
        return None
    time.sleep(0.5)
    # thumb.php отдаёт готовый PNG — сразу в кеш.
    if raw.startswith(PNG_MAGIC):
        _cache_put('cm:' + fname, raw)
        return raw
    # SVG -> resvg
    if raw[:200].lstrip()[:4] == b'<svg' or b'<svg' in raw[:300]:
        try:
            svg = raw.decode('utf-8')
            # Некоторые Commons-SVG задают размеры в mm
            # (resvg: "invalid size"). При наличии viewBox
            # безопасно заменить width/height корневого <svg>
            # на px — пропорции сохранятся.
            if 'viewBox' in svg:
                svg = re.sub(
                    r'(<svg\b[^>]*?)\swidth\s*=\s*("[^"]*"|\'[^\']*\')',
                    r'\1 width="1024"', svg, count=1)
                svg = re.sub(
                    r'(<svg\b[^>]*?)\sheight\s*=\s*("[^"]*"|\'[^\']*\')',
                    r'\1 height="1024"', svg, count=1)
            png = resvg_py.svg_to_bytes(
                svg_string=svg, width=512, height=512,
                background='#FFFFFF')
            _cache_put('cm:' + fname, png)
            return png
        except Exception as ex:
            print('resvg fail', fname, ex, flush=True)
            return None
    # raster -> PIL normalize
    try:
        im = Image.open(_io.BytesIO(raw))
        im.load()
        if im.mode in ('RGBA', 'LA', 'P'):
            im = im.convert('RGBA')
            bg = Image.new('RGBA', im.size, (255, 255, 255, 255))
            bg.alpha_composite(im)
            im = bg.convert('RGB')
        else:
            im = im.convert('RGB')
        im.thumbnail((512, 512), Image.LANCZOS)
        buf = _io.BytesIO()
        im.save(buf, 'PNG')
        png = buf.getvalue()
        _cache_put('cm:' + fname, png)
        return png
    except Exception as ex:
        print('PIL fail', fname, ex, flush=True)
        return None


# ---------- catalog assembly ----------
sys.path.insert(0, DATA)
import entries as ENTRIES_MOD  # noqa: E402

SI_DATA = json.load(open(DATA + '/si_data.json', encoding='utf-8'))
SI_SLUGS = {e['slug']: e for e in SI_DATA}
CM_META = json.load(open(DATA + '/cm_meta.json', encoding='utf-8'))


def si_refs(slug):
    return ['https://simpleicons.org/' + slug,
            'https://github.com/simpleicons/simple-icons/blob/'
            'develop/icons/' + slug + '.svg']


def cm_file_url(fname):
    t = fname[5:].replace(' ', '_')
    return ('https://commons.wikimedia.org/wiki/Special:FilePath/'
            + urllib.parse.quote(t))


def cm_page_url(fname):
    t = fname[5:].replace(' ', '_')
    return 'https://commons.wikimedia.org/wiki/' + t


def _meta_for(e):
    """(refs, rights) для записи по её источнику."""
    if e['src'] == 'si':
        slug = e['ref']
        refs = si_refs(slug)
        rights = {
            'source': f'https://cdn.jsdelivr.net/npm/'
                      f'simple-icons@{SI_VER}/icons/{slug}.svg',
            'license': 'CC0-1.0',
            'upstream': 'simple-icons.org',
            'attribution': 'Simple Icons (CC0-1.0)',
        }
    else:
        fname = e['ref']
        m = CM_META.get(fname) or {}
        refs = [cm_page_url(fname)] + (e.get('refs') or [])
        rights = {
            'source': cm_file_url(fname),
            'license': m.get('license') or '',
            'upstream': 'Wikimedia Commons',
            'attribution': (m.get('artist')
                            or 'Wikimedia Commons contributor')[:160],
        }
    return refs, rights


def _catalog_entry(e, asset_id, refs):
    """Запись каталога нового (contract) формата: без 'question'
    (подсказка выводится из category), asset.asset_id +
    media.logo → asset_id."""
    acc, seen_acc = [], set()
    for a in [e['answer']] + e['acc']:
        n = norm_key(a)
        if n and n not in seen_acc:
            seen_acc.add(n)
            acc.append(a)
    ne = {
        'id': asset_id,
        'enabled': True,
        'difficulty': e['diff'],
        'category': e['cat'],
        'answer': e['answer'],
        'accepted': acc,
        'source_refs': refs,
        'asset': {'asset_id': asset_id, 'kind': 'logo_png'},
        'media': {'logo': asset_id},
    }
    expl = (e.get('expl') or '').strip()
    if expl:
        ne['explanation'] = expl
    return ne


def _emit(catalog_entries, label=''):
    catalog = {
        'schema_version': 1,
        'content_version': '2026-12-01.1',
        'locale': 'ru',
        'game': 'logo_quiz',
        'entries': catalog_entries,
    }
    with open(CATALOG_OUT, 'w', encoding='utf-8') as fh:
        json.dump(catalog, fh, ensure_ascii=False, indent=1)
    print('WROTE', CATALOG_OUT, len(catalog_entries), label)


def catalog_only():
    """JSON каталога ТОЛЬКО из уже собранных media-ассетов
    (без сети). Читает manifest.json → проверяет файлы."""
    manifest_path = os.path.join(MEDIA_DIR, 'manifest.json')
    manifest = json.load(open(manifest_path, encoding='utf-8'))
    assets = manifest.get('assets') or {}
    catalog_entries, fails = [], []
    for e in ENTRIES_MOD.E:
        aid = entry_id(e['key'])
        meta = assets.get(aid)
        if not meta:
            fails.append((e['key'], aid, 'no manifest asset'))
            continue
        fname = meta.get('file') or ''
        p = os.path.join(MEDIA_DIR, fname)
        if '/' in fname or '\\' in fname or not os.path.isfile(p):
            fails.append((e['key'], aid, 'missing file'))
            continue
        refs, _rights = _meta_for(e)
        catalog_entries.append(_catalog_entry(e, aid, refs))
    _emit(catalog_entries, 'catalog-only')
    print('fails', fails)


def build():
    catalog_entries = []
    stats = {'si_ok': 0, 'si_fail': [], 'cm_ok': 0, 'cm_fail': []}
    files, rights = {}, {}
    for i, e in enumerate(ENTRIES_MOD.E):
        key = e['key']
        aid = entry_id(key)
        if e['src'] == 'si':
            slug = e['ref']
            if slug not in SI_SLUGS:
                stats['si_fail'].append((key, slug))
                continue
            png = render_si(slug)
            if not png:
                stats['si_fail'].append((key, slug))
                continue
            stats['si_ok'] += 1
        else:
            fname = e['ref']
            if fname not in CM_META:
                stats['cm_fail'].append((key, fname, 'no meta'))
                continue
            png = fetch_commons(fname)
            if not png:
                stats['cm_fail'].append((key, fname, 'fetch'))
                continue
            stats['cm_ok'] += 1
        if aid in files:
            print('AID COLLISION', aid, key)
            continue
        files[aid] = png
        _refs, r = _meta_for(e)
        rights[aid] = dict(r, mime='image/png')
        catalog_entries.append(
            _catalog_entry(e, aid, _refs))
        if e['src'] == 'cm':
            time.sleep(0.7)
        if (i + 1) % 20 == 0:
            print('built', i + 1, flush=True)

    # MediaSpec: opaque-имена <sha256[:16]>.png + manifest.json
    built = event_media.build_manifest('logo_quiz', files, rights)
    for fname, blob in built['files'].items():
        with open(os.path.join(MEDIA_DIR, fname), 'wb') as fh:
            fh.write(blob)
    with open(os.path.join(MEDIA_DIR, 'manifest.json'), 'w',
              encoding='utf-8') as fh:
        json.dump(built['manifest'], fh, ensure_ascii=False,
                  indent=1)
    merrs = event_media.validate_manifest(built['manifest'],
                                          'logo_quiz')
    _emit(catalog_entries)
    print('media files', len(built['files']),
          'manifest errors', merrs)
    print('stats', stats['si_ok'], stats['cm_ok'],
          'fails', stats['si_fail'], stats['cm_fail'])


if __name__ == '__main__':
    if '--catalog-only' in sys.argv:
        catalog_only()
    else:
        build()
