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
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

from services import anime_frame as af
from services.event_types import (
    ActionContext, ActionVerdict, CatalogSpec, GameSpec,
    InputMode, MediaSpec, UiSpec, register)

GAME = 'anime_frame'
CATALOG_PATH = (Path(__file__).resolve().parents[2]
                / 'content' / 'events' / 'anime_frame.json')
MEDIA_MANIFEST = 'content/events/media/anime_frame/manifest.json'

FMT_RU = {'tv': 'сериал', 'movie': 'фильм', 'ova_ona': 'OVA/ONA'}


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
    if not af.answer_matches(ctx.text or '', accepted):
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
    return af.validate_catalog(data)


SPEC = GameSpec(
    game_id=GAME,
    title=af.TITLE,
    category='quiz',
    duration=float(af.DURATION),
    input_mode=InputMode.CHAT_FIRST_CORRECT,
    difficulty='medium',
    actions=(),
    ui=UiSpec(
        icon='🎬',
        title=af.TITLE,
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
