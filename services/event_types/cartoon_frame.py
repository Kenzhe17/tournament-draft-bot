"""cartoon_frame — «Угадай мультфильм по кадру» (contract v1).

Не-аниме анимация: полнометражные мультфильмы и мультсериалы.
30 секунд, чат-ответы без лимита попыток, первый точный ответ
побеждает; slowmode 5 c — часть chat_first_correct.

Каталог: ``content/events/cartoon_frame.json`` (CatalogSpec).
Медиа: ``content/events/media/cartoon_frame/`` (MediaSpec,
fail-closed). Записи ``media_status='pending_license'``
ссылаются на несуществующие asset_id и исключаются при
prepare — реальные кадры без подтверждённых прав не
показываются. ``fixture_ready`` — проектные placeholder-кадры
(generator tools/build_cartoon_frame_catalog.py), честно
помеченные в manifest как НЕ реальный контент произведения.

Секреты (answer/accepted/shot/source_refs) живут только в
config — public_payload их не возвращает.
"""
from __future__ import annotations

import json
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from services.event_types import (
    ActionContext, ActionVerdict, CatalogSpec, GameSpec,
    InputMode, MediaSpec, UiSpec, register)

GAME = 'cartoon_frame'
CATALOG_PATH = (Path(__file__).resolve().parents[2]
                / 'content' / 'events' / 'cartoon_frame.json')
MEDIA_MANIFEST = 'content/events/media/cartoon_frame/manifest.json'

TITLE = 'Угадай мультфильм по кадру'
DURATION = 30.0
SLOWMODE = 5
DIFFICULTIES = ('easy', 'medium', 'hard')
TECHNIQUES = ('2d', '3d', 'stop_motion', 'other')
TECH_RU = {'2d': '2D', '3d': '3D', 'stop_motion': 'stop-motion',
           'other': 'другая техника'}
FORMATS = ('movie', 'tv')
MEDIA_FIXTURE = 'fixture_ready'
MEDIA_LICENSED = 'licensed_frame'
MEDIA_PENDING = 'pending_license'
READY_MEDIA = (MEDIA_FIXTURE, MEDIA_LICENSED)
MEDIA_STATUSES = READY_MEDIA + (MEDIA_PENDING,)

FMT_RU = {'movie': 'фильм', 'tv': 'мультсериал'}
_KIND_CAT = {'movie': 'Мультфильм', 'tv': 'Мультсериал'}
_SCENE_KIND = {'movie': 'мультфильма', 'tv': 'мультсериала'}

_SCHEMA_KEYS = {'schema_version', 'content_version', 'locale',
                'game', 'entries'}
_ENTRY_REQUIRED = {'id', 'work_id', 'answer', 'accepted',
                   'scene', 'difficulty', 'category',
                   'source_refs', 'enabled', 'media_status'}
_UNSAFE = ('<@', '@everyone', '@here', '```')
_YEAR_MIN, _YEAR_MAX = 1900, 2100


def normalize(value: Any) -> str:
    """NFKC/casefold; ё→е; любой не-буквенно-цифровой символ
    → пробел. Строгое точное сравнение — без fuzzy/substring;
    кириллица и латиница не смешиваются без явного алиаса."""
    if not isinstance(value, str):
        return ''
    s = unicodedata.normalize('NFKC', value)
    s = s.casefold().strip().replace('ё', 'е')
    out = []
    for ch in s:
        out.append(ch if ch.isalnum() else ' ')
    return ' '.join(''.join(out).split())


def answer_matches(text: str, accepted: Any) -> bool:
    n = normalize(text)
    if not n or not isinstance(accepted, (list, tuple)):
        return False
    return any(n == normalize(a) for a in accepted)


def _text_ok(value: Any) -> bool:
    return isinstance(value, str) and not any(
        u in value for u in _UNSAFE)


def _expected_category(entry: Mapping[str, Any]) -> str:
    fmt = str(entry.get('format') or '')
    tech = str(entry.get('technique') or '')
    return f"{_KIND_CAT.get(fmt, 'Мультфильм')} · {TECH_RU.get(tech, '')}".rstrip(' ·')


def validate_catalog(data: Any) -> list[str]:
    """Contract-side catalog validation for cartoon_frame.

    Manifest/asset existence is enforced separately by MediaSpec;
    здесь — схема, приватность (answer не утекает в публичный
    scene), media_status-консистентность и уникальность
    канонического ответа внутри work_id.
    """
    if not isinstance(data, dict):
        return ['catalog: object required']
    errors: list[str] = []
    if not _SCHEMA_KEYS <= set(data):
        errors.append('catalog: missing root keys')
    if data.get('game') != GAME:
        errors.append(f'catalog: game mismatch {data.get("game")!r}')
    if data.get('locale') != 'ru':
        errors.append("catalog: locale must be 'ru'")
    if data.get('schema_version') != 1:
        errors.append('catalog: schema_version must be 1')
    if not isinstance(data.get('content_version', ''), str):
        errors.append('catalog: invalid content_version')
    if data.get('media_policy', 'fail_closed_pending') \
            != 'fail_closed_pending':
        errors.append(
            'catalog: media_policy must be fail_closed_pending')
    entries = data.get('entries')
    if not isinstance(entries, list) or not entries:
        return errors + ['catalog: entries must be non-empty list']

    seen_ids: set[str] = set()
    canon: dict[str, str] = {}
    for idx, e in enumerate(entries):
        tag = f"entries[{idx}]({e.get('id') if isinstance(e, dict) else '?'})"
        if not isinstance(e, dict):
            errors.append(f'{tag}: not an object')
            continue
        if not _ENTRY_REQUIRED <= set(e):
            errors.append(f'{tag}: missing required keys')
        eid = e.get('id')
        if not isinstance(eid, str) or not eid:
            errors.append(f'{tag}: bad id')
        elif eid in seen_ids:
            errors.append(f'{tag}: duplicate id')
        else:
            seen_ids.add(eid)

        answer = e.get('answer')
        accepted = e.get('accepted')
        scene = e.get('scene')
        shot = e.get('shot')
        if not _text_ok(answer) or not isinstance(answer, str) \
                or not answer.strip() or len(answer.strip()) > 160:
            errors.append(f'{tag}: bad answer')
        if not isinstance(accepted, list) or not accepted \
                or not all(_text_ok(a) and isinstance(a, str)
                           and a.strip() for a in accepted):
            errors.append(f'{tag}: bad accepted')
        else:
            norms = [normalize(a) for a in accepted]
            if len(set(norms)) != len(norms):
                errors.append(f'{tag}: duplicate accepted')
            if norms[0] != normalize(answer):
                errors.append(f'{tag}: accepted[0] must equal answer')
        for field, val, lo, hi in (
                ('scene', scene, 10, 200),
                ('shot', shot, 10, 500)):
            if not isinstance(val, str) or not lo <= len(
                    val.strip()) <= hi or not _text_ok(val):
                errors.append(f'{tag}: bad {field}')
        # Приватность: публичный scene не содержит ответ/алиасы.
        ns = normalize(scene)
        for a in ([answer] if isinstance(answer, str) else []) \
                + (accepted if isinstance(accepted, list) else []):
            na = normalize(a)
            if na and na in ns:
                errors.append(
                    f'{tag}: scene leaks answer/alias {a!r}')
                break
        if e.get('non_anime') is not True:
            errors.append(f'{tag}: non_anime must be true '
                          '(cartoon_frame — только не-аниме)')
        if e.get('format') not in FORMATS:
            errors.append(f'{tag}: bad format {e.get("format")!r}')
        if e.get('technique') not in TECHNIQUES:
            errors.append(
                f'{tag}: bad technique {e.get("technique")!r}')
        cat = e.get('category')
        if not isinstance(cat, str) or not cat.strip():
            errors.append(f'{tag}: bad category')
        elif isinstance(e.get('format'), str) \
                and e.get('technique') in TECHNIQUES:
            if cat != _expected_category(e):
                errors.append(
                    f'{tag}: category {cat!r} != expected '
                    f'{_expected_category(e)!r}')
        if e.get('difficulty') not in DIFFICULTIES:
            errors.append(f'{tag}: bad difficulty')
        year = e.get('year')
        if not isinstance(year, int) \
                or isinstance(year, bool) \
                or not _YEAR_MIN <= year <= _YEAR_MAX:
            errors.append(f'{tag}: bad year')
        country = e.get('country')
        if country is not None and not (
                isinstance(country, str)
                and len(country) == 2
                and country.isupper()):
            errors.append(f'{tag}: bad country')
        if not isinstance(e.get('source_refs'), list) \
                or not e['source_refs'] \
                or any(not isinstance(r, str) or not r.strip()
                       for r in e['source_refs']):
            errors.append(f'{tag}: bad source_refs')
        expl = e.get('explanation')
        if expl is not None and (not isinstance(expl, str)
                                 or not _text_ok(expl)):
            errors.append(f'{tag}: bad explanation')
        if e.get('enabled') is not True and e.get('enabled') is not False:
            errors.append(f'{tag}: bad enabled')
        ms = e.get('media_status')
        if ms not in MEDIA_STATUSES:
            errors.append(f'{tag}: bad media_status {ms!r}')
        asset = e.get('asset') if isinstance(e.get('asset'), dict) else {}
        media = e.get('media') if isinstance(e.get('media'), dict) else {}
        if ms in READY_MEDIA:
            aid = asset.get('asset_id')
            if not aid or media.get('frame') != aid:
                errors.append(
                    f'{tag}: ready media missing asset_id/frame')
        if isinstance(answer, str) and answer.strip():
            na = normalize(answer)
            wid = str(e.get('work_id') or '')
            if na in canon and canon[na] != wid:
                errors.append(
                    f'{tag}: canonical answer shared by '
                    f'{canon[na]} and {wid}')
            canon.setdefault(na, wid)
    return errors


# ------------------------------------------------------------------
# Хуки GameSpec (чистые функции, без I/O)
# ------------------------------------------------------------------

def _payout(prize: Mapping[str, Any]) -> int | None:
    """Числовая выплата; для item — None (выдаётся предмет)."""
    if (prize or {}).get('type') == 'item':
        return None
    return int((prize or {}).get('amount') or 0)


def _content_media(content: Mapping[str, Any] | None
                   ) -> dict[str, str]:
    """config["media"] из записи каталога (slot → asset_id)."""
    media = (content or {}).get('media')
    if isinstance(media, dict):
        return {str(k): str(v) for k, v in media.items() if v}
    if isinstance(media, str) and media:
        return {'frame': media}
    assets = (content or {}).get('assets')
    if isinstance(assets, list) and assets:
        return {'frame': str(assets[0])}
    return {}


def make_config(prize: Mapping[str, Any], settings: Mapping[str, Any],
                rng, *, content: Mapping[str, Any] | None = None
                ) -> dict[str, Any]:
    """Скрытая конфигурация события (секреты — только здесь)."""
    content = content or {}
    return {
        'game': GAME,
        'answer_mode': 'chat',
        'prize': dict(prize or {}),
        'content_id': str(content.get('id') or ''),
        'work_id': str(content.get('work_id') or ''),
        'scene': str(content.get('scene') or ''),
        'shot': str(content.get('shot') or ''),
        'year': content.get('year'),
        'format': str(content.get('format') or ''),
        'kind': str(content.get('kind') or ''),
        'technique': str(content.get('technique') or ''),
        'country': str(content.get('country') or ''),
        'studio': str(content.get('studio') or ''),
        'title_en': str(content.get('title_en') or ''),
        'original_title': str(content.get('original_title') or ''),
        'answer': str(content.get('answer') or ''),
        'accepted': [str(a) for a in
                     content.get('accepted') or []],
        'explanation': str(content.get('explanation') or ''),
        'media_status': str(content.get('media_status') or ''),
        'media': _content_media(content),
    }


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная карточка: тип произведения + год, без ответа."""
    scene = str(config.get('scene') or '')
    if not scene:
        return {}
    fmt = FMT_RU.get(str(config.get('format') or ''), '')
    year = config.get('year')
    hint = ' · '.join(p for p in (
        fmt, str(year) if year else '') if p)
    return {
        'puzzle': scene,
        'hint': hint or None,
        'status': 'Угадайте произведение по кадру!',
    }


def validate_action(ctx: ActionContext) -> ActionVerdict | None:
    """chat_first_correct: первый точный ответ завершает игру."""
    if ctx.kind != 'chat':
        return None
    actions = ctx.actions or {}
    if actions.get('winner') is not None:
        return None
    accepted = (ctx.config or {}).get('accepted') or []
    if not answer_matches(ctx.text or '', accepted):
        return None
    return ActionVerdict(
        ok=True,
        patch={'winner': ctx.user_id, 'winner_ts': ctx.now},
        finish='correct_answer')


def compute_outcome(config: Mapping[str, Any],
                    actions: Mapping[str, Any],
                    prize: Mapping[str, Any], now) -> dict[str, Any]:
    """Детерминированный итог по снимку actions."""
    w = (actions or {}).get('winner')
    if w is None:
        return {'winners': [], 'reason': 'timeout',
                'payout': None, 'detail': 'время вышло'}
    try:
        uid = int(w)
    except (TypeError, ValueError):
        return {'winners': [], 'reason': 'no_winner',
                'payout': None, 'detail': 'битый winner'}
    return {'winners': [uid], 'reason': 'correct_answer',
            'payout': _payout(prize), 'detail': ''}


def reveal(config: Mapping[str, Any]) -> str | None:
    """Ответ для финальной карточки — только после финала."""
    answer = str(config.get('answer') or '').strip()
    if not answer:
        return None
    year = config.get('year')
    base = f"{answer} ({year})" if isinstance(year, int) else answer
    original = str(config.get('original_title') or '').strip()
    if original and normalize(original) != normalize(answer):
        return f"{base} — {original}"
    return base


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Доп. строки финала: объяснение и студия/год."""
    out: list[str] = []
    expl = str(config.get('explanation') or '').strip()
    if expl:
        out.append(expl)
    parts = [str(config.get('studio') or '').strip(),
             str(config.get('year') or '')]
    meta = ' · '.join(p for p in parts if p)
    if meta:
        out.append(meta)
    return out[:2]


def attempt_shaped(text: str) -> bool:
    t = (text or '').strip()
    return 0 < len(t) <= 200


def catalog_stats(data: Mapping[str, Any] | None) -> dict[str, Any]:
    entries = [e for e in (data or {}).get('entries') or []
               if isinstance(e, dict)]
    works = {e.get('work_id') for e in entries if e.get('work_id')}
    by_diff = {d: 0 for d in DIFFICULTIES}
    by_fmt = {f: 0 for f in FORMATS}
    by_tech: dict[str, int] = {}
    by_status: dict[str, int] = {}
    for e in entries:
        d = e.get('difficulty')
        if d in by_diff:
            by_diff[d] += 1
        f = e.get('format')
        if f in by_fmt:
            by_fmt[f] += 1
        t = e.get('technique')
        if t:
            by_tech[t] = by_tech.get(t, 0) + 1
        ms = e.get('media_status')
        if ms:
            by_status[ms] = by_status.get(ms, 0) + 1
    return {'tasks': len(entries), 'works': len(works),
            'by_difficulty': by_diff, 'by_format': by_fmt,
            'by_technique': by_tech, 'by_media_status': by_status}


# ------------------------------------------------------------------
# Каталог (CatalogSpec)
# ------------------------------------------------------------------

@lru_cache(maxsize=1)
def _bundled() -> dict[str, Any] | None:
    try:
        return json.loads(CATALOG_PATH.read_text(encoding='utf-8'))
    except Exception:
        return None


def _catalog_validate(data: Any) -> list[str]:
    return validate_catalog(data)


SPEC = GameSpec(
    game_id=GAME,
    title=TITLE,
    category='Мультфильмы',
    duration=float(DURATION),
    input_mode=InputMode.CHAT_FIRST_CORRECT,
    difficulty='medium',
    actions=(),
    ui=UiSpec(
        icon='🎞️',
        title=TITLE,
        accent=0x8E6FD8,
        rule='Кадр из не-аниме анимации — назовите произведение '
             'в чат. Первый точный ответ побеждает.',
        chat_hint='Пишите ответ обычным сообщением: точное '
                  'название фильма или сериала (RU/EN).'),
    catalog=CatalogSpec(
        validate=_catalog_validate,
        bundled=_bundled,
        bundled_version=lambda: 'cartoon_frame-2026-12-01.1',
        entry_fields=('answer', 'accepted', 'scene', 'shot',
                      'year', 'format', 'kind', 'technique',
                      'country', 'studio', 'title_en',
                      'original_title', 'explanation',
                      'source_refs', 'media_status', 'media',
                      'asset', 'non_anime'),
        required_fields=('answer', 'accepted', 'scene'),
        locale='ru'),
    media=MediaSpec(manifest=MEDIA_MANIFEST),
    make_config=make_config,
    public_payload=public_payload,
    validate_action=validate_action,
    compute_outcome=compute_outcome,
    reveal=reveal,
    attempt_shaped=attempt_shaped,
    result_extra=result_extra,
)

register(SPEC)
