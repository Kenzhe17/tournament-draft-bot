"""anime_frame — «Угадай аниме по кадру» (EVENT EXTENSION CONTRACT v1).

Чат-ивент: движок показывает кадр (media-вложение карточки),
игроки 30 секунд называют произведение в чат, побеждает первый
правильный ответ. Slowmode 5 c — обязательная часть
chat_first_correct.

Каталог: ``content/events/anime_frame.json`` (bundled,
CatalogSpec). Медиа: ``content/events/media/anime_frame/``
(MediaSpec, fail-closed). Записи ``media_status=
pending_license`` ссылаются на несуществующие asset_id и
исключаются при prepare — нелицензированные кадры не
показываются.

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

GAME = 'anime_frame'
CATALOG_PATH = (Path(__file__).resolve().parents[2]
                / 'content' / 'events' / 'anime_frame.json')
MEDIA_MANIFEST = 'content/events/media/anime_frame/manifest.json'

TITLE = 'Угадай аниме по кадру'
DURATION = 30.0
SLOWMODE = 5
DIFFICULTIES = ('easy', 'medium', 'hard')
CATEGORIES = ('Аниме-сериалы', 'Аниме-фильмы', 'OVA и ONA')
MEDIA_FIXTURE = 'fixture_ready'
MEDIA_LICENSED = 'licensed_frame'
MEDIA_PENDING = 'pending_license'
READY_MEDIA = (MEDIA_FIXTURE, MEDIA_LICENSED)
_SCHEMA_KEYS = {'schema_version', 'content_version', 'locale',
                'game', 'entries'}
_ENTRY_REQUIRED = {'id', 'work_id', 'answer', 'accepted',
                   'scene', 'difficulty', 'category',
                   'source_refs', 'enabled', 'media_status'}
_FORMATS = ('tv', 'movie', 'ova_ona')
_UNSAFE = ('<@', '@everyone', '@here', '```')

FMT_RU = {'tv': 'сериал', 'movie': 'фильм', 'ova_ona': 'OVA/ONA'}


def _norm(text: Any) -> str:
    if not isinstance(text, str):
        return ''
    s = unicodedata.normalize('NFKC', text)
    s = s.casefold().strip().replace('ё', 'е')
    s = s.replace('×', ' x ').replace('✕', ' x ').replace('✖', ' x ')
    out = []
    for ch in s:
        out.append(ch if ch.isalnum() else ' ')
    return ' '.join(''.join(out).split())


normalize = _norm


def answer_matches(text: str, accepted: Any) -> bool:
    n = _norm(text)
    if not n or not isinstance(accepted, (list, tuple)):
        return False
    return any(n == _norm(a) for a in accepted)


def _text_ok(value: Any) -> bool:
    return isinstance(value, str) and not any(u in value for u in _UNSAFE)


def validate_catalog(data: Any) -> list[str]:
    """Contract-side catalog validation for anime_frame.

    Manifest/asset existence is enforced separately by MediaSpec; here we
    validate schema, privacy (answer must not leak into public scene),
    media_status consistency and duplicate canonical answers.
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
    if data.get('media_policy', 'fail_closed_pending') != 'fail_closed_pending':
        errors.append('catalog: media_policy must be fail_closed_pending')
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
        if not _text_ok(answer) or not isinstance(answer, str) or not answer.strip():
            errors.append(f'{tag}: bad answer')
        if not isinstance(accepted, list) or not accepted or not all(_text_ok(a) for a in accepted):
            errors.append(f'{tag}: bad accepted')
        if not _text_ok(scene):
            errors.append(f'{tag}: bad scene')
        elif isinstance(answer, str) and _norm(answer) and _norm(answer) in _norm(scene):
            errors.append(f'{tag}: answer leaks into scene')
        if e.get('difficulty') not in DIFFICULTIES:
            errors.append(f'{tag}: bad difficulty')
        if e.get('category') not in CATEGORIES:
            errors.append(f'{tag}: bad category')
        if e.get('format') not in _FORMATS:
            errors.append(f'{tag}: bad format')
        if not isinstance(e.get('source_refs'), list):
            errors.append(f'{tag}: bad source_refs')
        if e.get('enabled') is not True and e.get('enabled') is not False:
            errors.append(f'{tag}: bad enabled')
        ms = e.get('media_status')
        if ms not in READY_MEDIA + (MEDIA_PENDING,):
            errors.append(f'{tag}: bad media_status {ms!r}')
        asset = e.get('asset') if isinstance(e.get('asset'), dict) else {}
        media = e.get('media') if isinstance(e.get('media'), dict) else {}
        if ms in READY_MEDIA:
            aid = asset.get('asset_id')
            if not aid or media.get('frame') != aid:
                errors.append(f'{tag}: ready media missing asset_id/frame')
        if isinstance(answer, str) and answer.strip():
            na = _norm(answer)
            wid = str(e.get('work_id') or '')
            if na in canon and canon[na] != wid:
                errors.append(f'{tag}: canonical answer shared by {canon[na]} and {wid}')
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
        'answer': str(content.get('answer') or ''),
        'accepted': [str(a) for a in
                     content.get('accepted') or []],
        'explanation': str(content.get('explanation') or ''),
        'media_status': str(content.get('media_status') or ''),
        'media': _content_media(content),
    }


def public_payload(config: Mapping[str, Any], *, now=None,
                   start_ts=None) -> dict[str, Any]:
    """Публичная часть карточки — без ответа и алиасов."""
    scene = str(config.get('scene') or '')
    year = config.get('year')
    fmt = FMT_RU.get(str(config.get('format') or ''), '')
    puzzle = scene or 'Кадр из аниме — угадайте произведение!'
    hint = ' · '.join(p for p in (
        str(year) if year else '', fmt) if p)
    return {
        'puzzle': puzzle,
        'hint': hint or None,
        'status': 'Угадайте аниме по кадру!',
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
    """Ответ для финальной карточки (только после финала)."""
    answer = str(config.get('answer') or '')
    return f'Ответ: {answer}' if answer else None


def result_extra(config: Mapping[str, Any],
                 outcome: Mapping[str, Any]) -> list[str]:
    """Доп. строки финала: год/формат и объяснение."""
    out: list[str] = []
    year = config.get('year')
    fmt = FMT_RU.get(str(config.get('format') or ''), '')
    meta = ' · '.join(p for p in (
        str(year) if year else '', fmt) if p)
    if meta:
        out.append(meta)
    expl = str(config.get('explanation') or '').strip()
    if expl:
        out.append(expl)
    return out[:2]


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
    category='quiz',
    duration=float(DURATION),
    input_mode=InputMode.CHAT_FIRST_CORRECT,
    difficulty='medium',
    actions=(),
    ui=UiSpec(
        icon='🎬',
        title=TITLE,
        accent=0x8E44AD,
        rule='Первый правильный ответ в чат забирает приз!',
        chat_hint='Назови произведение — RU/EN/romaji/JP.'),
    catalog=CatalogSpec(
        validate=_catalog_validate,
        bundled=_bundled,
        bundled_version=lambda: 'anime_frame-2026-11-30.1',
        entry_fields=('answer', 'accepted', 'scene', 'shot',
                      'year', 'format', 'explanation',
                      'source_refs', 'media_status', 'media'),
        required_fields=('answer', 'accepted', 'scene'),
        locale='ru'),
    media=MediaSpec(manifest=MEDIA_MANIFEST),
    make_config=make_config,
    public_payload=public_payload,
    validate_action=validate_action,
    compute_outcome=compute_outcome,
    reveal=reveal,
    result_extra=result_extra,
)

register(SPEC)
