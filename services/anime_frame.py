"""Offline anime-frame event content. No Discord/PG dependencies.

Session 01 (anime_frame): «Угадай аниме по кадру» — чат-ивент,
30 секунд, первый правильный ответ в чат, slowmode 5 c.

Модуль самодостаточен и НЕ изменяет общий engine:
- ``content/events/anime_frame.json`` — каталог заданий
  (metadata + ссылки на ассеты);
- ``content/events/anime_frame_assets.json`` — манифест медиа
  (происхождение, лицензия, checksum);
- ``assets/events/anime_frame/*.svg`` — исходные иллюстрации-
  fixtures (НЕ кадры аниме; реальные кадры — отдельный
  лицензионный пайплайн, см. docs/ANIME_FRAME.md).

Интеграция с общим движком — только через утверждённый
Foundation contract (EVENT_EXTENSION_CONTRACT.md). До его
появления тип считается НЕАКТИВНЫМ: записи каталога со
``media_status == "pending_license"`` не выбираются.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

GAME = 'anime_frame'
TITLE = 'Угадай аниме по кадру'
DURATION = 30
SLOWMODE = 5
DIFFICULTIES = ('easy', 'medium', 'hard')
WEIGHTS = {'easy': 40, 'medium': 45, 'hard': 15}
CATEGORIES = ('Аниме-сериалы', 'Аниме-фильмы', 'OVA и ONA')
MAX_FRAMES_PER_WORK = 3
CATALOG_PATH = (Path(__file__).resolve().parents[1]
                / 'content' / 'events' / 'anime_frame.json')
ASSETS_PATH = (Path(__file__).resolve().parents[1]
               / 'content' / 'events' / 'anime_frame_assets.json')
ASSETS_DIR = (Path(__file__).resolve().parents[1]
              / 'assets' / 'events' / 'anime_frame')

# Медиа-статусы записи каталога:
#   fixture_ready   — есть исходная иллюстрация-фикстура
#                     (рабочая механика, но это НЕ кадр аниме);
#   licensed_frame — реальный кадр с подтверждённой лицензией;
#   pending_license— кадр нужен, права не подтверждены →
#                     запись НЕ участвует в выборе.
MEDIA_FIXTURE = 'fixture_ready'
MEDIA_LICENSED = 'licensed_frame'
MEDIA_PENDING = 'pending_license'
READY_MEDIA = (MEDIA_FIXTURE, MEDIA_LICENSED)

# media_policy не входит: контрактный pseudo-каталог
# (event_content_store) собирается без этого ключа.
_SCHEMA_KEYS = {'schema_version', 'content_version', 'locale',
                'game', 'entries'}
_ENTRY_KEYS_REQUIRED = {'id', 'work_id', 'answer', 'accepted',
                        'scene', 'difficulty', 'category',
                        'source_refs', 'enabled', 'media_status'}
_FORMATS = ('tv', 'movie', 'ova_ona')
_UNSAFE = ('<@', '@everyone', '@here', '```')


# ---------------------------------------------------------- нормализация

def normalize(text: str) -> str:
    """Каноническая форма ответа: NFKC + casefold, ё→е,
    пунктуация → разделитель, схлопывание пробелов.

    - ``:``/``-``/``'``/``/`` и прочая пунктуация → пробел
      (``Re:Zero`` == ``Re Zero``, ``JoJo's`` == ``jojos``);
    - ``×``/``✕`` → ``x`` (Hunter x Hunter);
    - ``½``/``¹/₂`` через NFKC → цифры (Ranma 1/2 == Ranma ½);
    - латиница и кириллица НЕ смешиваются: ``х`` ≠ ``x`` —
      варианты с разными алфавитами покрываются алиасами.
    """
    if not isinstance(text, str):
        return ''
    s = unicodedata.normalize('NFKC', text)
    s = s.casefold().strip().replace('ё', 'е')
    s = (s.replace('×', ' x ').replace('✕', ' x ')
          .replace('✖', ' x '))
    out = []
    for ch in s:
        if ch.isalnum():
            out.append(ch)
        else:
            out.append(' ')
    return ' '.join(''.join(out).split())


def answer_matches(text: str, accepted: list[str] | tuple[str, ...]
                   ) -> bool:
    """Точное совпадение после нормализации — без fuzzy,
    без substring. Пустой ввод не засчитывается."""
    n = normalize(text)
    if not n:
        return False
    return any(n == normalize(a) for a in accepted)


# ---------------------------------------------------------- манифест медиа

def load_assets_manifest() -> dict[str, Any] | None:
    """Манифест ассетов (лицензии/checksum) или None."""
    try:
        return json.loads(ASSETS_PATH.read_text(encoding='utf-8'))
    except Exception:
        return None


def asset_manifest_index() -> dict[str, dict[str, Any]]:
    """asset_id → запись манифеста."""
    data = load_assets_manifest()
    out: dict[str, dict[str, Any]] = {}
    for a in (data or {}).get('assets') or []:
        if isinstance(a, dict) and a.get('asset_id'):
            out[str(a['asset_id'])] = a
    return out


def asset_ready(entry: dict[str, Any]) -> bool:
    """Запись доступна для выбора: media_status готов И
    ассет реально описан в манифесте."""
    if entry.get('media_status') not in READY_MEDIA:
        return False
    aid = (entry.get('asset') or {}).get('asset_id')
    if not aid:
        return False
    rec = asset_manifest_index().get(str(aid))
    return bool(rec and rec.get('status') == 'ready')


def playable_entries(entries: list[dict[str, Any]] | None = None
                     ) -> list[dict[str, Any]]:
    """Enabled-записи с реально готовым медиа."""
    src = entries if entries is not None else catalog_entries()
    return [e for e in src
            if e.get('enabled') is True and asset_ready(e)]


def asset_file_path(asset_id: str) -> Path | None:
    """Путь к файлу ассета внутри репозитория (fixtures)."""
    rec = asset_manifest_index().get(asset_id)
    if not rec or rec.get('status') != 'ready':
        return None
    rel = str(rec.get('file') or '')
    if not rel or '..' in rel or rel.startswith(('/', '\\')):
        return None
    p = ASSETS_DIR / rel
    return p if p.is_file() else None


# ---------------------------------------------------------- каталог

@lru_cache(maxsize=1)
def load_catalog() -> dict[str, Any]:
    data = json.loads(CATALOG_PATH.read_text(encoding='utf-8'))
    errors = validate_catalog(data)
    if errors:
        raise ValueError('; '.join(errors[:10]))
    return data


def catalog_entries() -> list[dict[str, Any]]:
    return [dict(e) for e in load_catalog().get('entries') or []
            if isinstance(e, dict)]


def stable_id(work_id: str, frame_idx: int) -> str:
    """Детерминированный id задания: один work_id + номер кадра
    всегда дают один id (идемпотентный импорт)."""
    return 'af_' + hashlib.sha256(
        f'{work_id}#{frame_idx}'.encode('utf-8')).hexdigest()[:16]


def _entry_errors(idx: int, e: Any, tag: str,
                  seen_ids: set, seen_answers: dict,
                  work_frames: dict,
                  manifest_ids: set) -> list[str]:
    errors: list[str] = []
    if not isinstance(e, dict):
        return [f'entries[{idx}]: object required']
    missing = _ENTRY_KEYS_REQUIRED - set(e)
    if missing:
        errors.append(f'{tag}: missing keys {sorted(missing)}')
    eid = e.get('id')
    if not isinstance(eid, str) or not re.fullmatch(
            r'af_[a-f0-9]{16}', eid or ''):
        errors.append(f'{tag}: invalid id {eid!r}')
    elif eid in seen_ids:
        errors.append(f'{tag}: duplicate id {eid}')
    else:
        seen_ids.add(eid)
    wid = e.get('work_id')
    if not isinstance(wid, str) or not re.fullmatch(
            r'[a-z0-9][a-z0-9\-]{1,60}', wid or ''):
        errors.append(f'{tag}: invalid work_id {wid!r}')
    elif wid in work_frames:
        work_frames[wid] += 1
        if work_frames[wid] > MAX_FRAMES_PER_WORK:
            errors.append(f'{tag}: work {wid} exceeds '
                          f'{MAX_FRAMES_PER_WORK} frames')
    else:
        work_frames[wid] = 1
    answer = e.get('answer')
    if not isinstance(answer, str) or not 1 <= len(
            answer.strip()) <= 120:
        errors.append(f'{tag}: invalid answer')
    accepted = e.get('accepted')
    if not isinstance(accepted, list) or not 1 <= len(
            accepted) <= 30 or any(
            not isinstance(a, str) or not 1 <= len(a.strip())
            <= 160 for a in accepted):
        errors.append(f'{tag}: accepted must be 1..30 non-empty '
                      'strings')
    else:
        norms = [normalize(a) for a in accepted]
        if len(set(norms)) != len(norms):
            errors.append(f'{tag}: duplicate normalized accepted')
        if isinstance(answer, str) and \
                norms and norms[0] != normalize(answer):
            errors.append(f'{tag}: accepted[0] != answer')
        # Ответ work_id не должен совпадать с каноническим
        # ответом ДРУГОГО произведения (неоднозначность).
        for a in accepted:
            na = normalize(a)
            if not na:
                continue
            owner = seen_answers.get(na)
            if owner is not None and owner != wid:
                errors.append(
                    f'{tag}: alias {a!r} collides with work '
                    f'{owner}')
            elif isinstance(wid, str):
                seen_answers.setdefault(na, wid)
        # Короткие generic-алиасы (<4 нормализованных символов
        # или совпадающие с именем work) не принимаем.
        for a in accepted:
            na = normalize(a)
            if na and len(na.replace(' ', '')) < 3:
                errors.append(f'{tag}: alias too short {a!r}')
    scene = e.get('scene')
    if not isinstance(scene, str) or not 5 <= len(
            scene.strip()) <= 300:
        errors.append(f'{tag}: invalid scene')
    else:
        # Публичное описание кадра не должно содержать ответ.
        if isinstance(answer, str):
            na = normalize(answer)
            ns = normalize(scene)
            if na and na in ns:
                errors.append(f'{tag}: scene contains answer')
        for bad in _UNSAFE:
            if bad in scene:
                errors.append(f'{tag}: unsafe scene')
                break
    shot = e.get('shot')
    if shot is not None:
        if not isinstance(shot, str) or not 5 <= len(
                shot.strip()) <= 300:
            errors.append(f'{tag}: invalid shot')
        elif isinstance(answer, str):
            na, ns = normalize(answer), normalize(shot)
            if na and na in ns:
                errors.append(f'{tag}: shot contains answer')
    year = e.get('year')
    if year is not None and (not isinstance(year, int)
                             or isinstance(year, bool)
                             or not 1950 <= year <= 2030):
        errors.append(f'{tag}: invalid year {year!r}')
    fmt = e.get('format')
    if fmt is not None and fmt not in _FORMATS:
        errors.append(f'{tag}: invalid format {fmt!r}')
    if e.get('difficulty') not in DIFFICULTIES:
        errors.append(f'{tag}: bad difficulty {e.get("difficulty")!r}')
    if e.get('category') not in CATEGORIES:
        errors.append(f'{tag}: bad category {e.get("category")!r}')
    refs = e.get('source_refs')
    if not isinstance(refs, list) or not refs or any(
            not isinstance(r, str) or not r.strip()
            for r in refs):
        errors.append(f'{tag}: missing source_refs')
    if type(e.get('enabled')) is not bool:
        errors.append(f'{tag}: enabled must be bool')
    ms = e.get('media_status')
    if ms not in READY_MEDIA + (MEDIA_PENDING,):
        errors.append(f'{tag}: bad media_status {ms!r}')
    asset = e.get('asset')
    if ms in READY_MEDIA:
        if not isinstance(asset, dict) or not asset.get(
                'asset_id'):
            errors.append(f'{tag}: ready media requires asset')
        elif str(asset['asset_id']) not in manifest_ids:
            errors.append(f'{tag}: asset_id not in manifest: '
                          f'{asset["asset_id"]}')
        elif asset.get('kind') not in ('fixture_svg',
                                       'licensed_frame'):
            errors.append(f'{tag}: bad asset kind')
    elif ms == MEDIA_PENDING and asset is not None and \
            isinstance(asset, dict) and asset.get('asset_id'):
        # pending с asset_id — допустимо (заготовка под будущий
        # кадр), но статус записи не даёт выбрать её.
        pass
    expl = e.get('explanation')
    if expl is not None and (not isinstance(expl, str) or not 1
                             <= len(expl.strip()) <= 400
                             or any(b in expl for b in _UNSAFE)):
        errors.append(f'{tag}: invalid explanation')
    return errors


def validate_catalog(data: Any) -> list[str]:
    """Структурная валидация каталога. Пустой список = валиден.

    Проверяет: схему, уникальность id/ответов между РАЗНЫМИ
    произведениями, лимит кадров на work_id, приватность
    (ответ не в scene), согласованность media_status с
    манифестом ассетов, безопасный текст."""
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
    # content_version/media_policy проверяются только когда
    # ключ присутствует: контрактный pseudo-каталог
    # (event_content_store) собирается без media_policy и с
    # version="" при CRUD-операциях Control Center.
    if not isinstance(data.get('content_version', ''), str):
        errors.append('catalog: invalid content_version')
    if data.get('media_policy', 'fail_closed_pending') != \
            'fail_closed_pending':
        errors.append('catalog: media_policy must be '
                      'fail_closed_pending')
    entries = data.get('entries')
    if not isinstance(entries, list) or not entries:
        return errors + ['catalog: entries must be non-empty list']
    manifest_ids = set(asset_manifest_index())
    seen_ids: set[str] = set()
    seen_answers: dict[str, str] = {}
    work_frames: dict[str, int] = {}
    for idx, e in enumerate(entries):
        tag = (f'entries[{idx}]({e.get("id")})'
               if isinstance(e, dict) and e.get('id') else
               f'entries[{idx}]')
        errors.extend(_entry_errors(idx, e, tag, seen_ids,
                                    seen_answers, work_frames,
                                    manifest_ids))
    # Уникальность канонических ответов между произведениями.
    canon: dict[str, str] = {}
    for e in entries:
        if not isinstance(e, dict):
            continue
        wid, ans = e.get('work_id'), e.get('answer')
        if isinstance(ans, str) and isinstance(wid, str):
            na = normalize(ans)
            if na in canon and canon[na] != wid:
                errors.append(
                    f'entries: canonical answer {ans!r} shared by '
                    f'{canon[na]} and {wid}')
            canon.setdefault(na, wid)
    return errors


# ---------------------------------------------------------- runtime

def make_config(entry: dict[str, Any]) -> dict[str, Any]:
    """Заморозить выбранную запись в config события.

    Вызывается ПОСЛЕ durable-резервации записи в PG.
    Секрет (answer/accepted/source_refs) живёт только в
    config и никогда не попадает в публичную карточку."""
    asset = entry.get('asset') or {}
    return {
        'answer_mode': 'chat',
        'content_id': str(entry['id']),
        'content_difficulty': str(entry.get('difficulty') or ''),
        'content_category': str(entry.get('category') or ''),
        'work_id': str(entry.get('work_id') or ''),
        'scene': str(entry.get('scene') or ''),
        'shot': str(entry.get('shot') or ''),
        'year': entry.get('year'),
        'format': str(entry.get('format') or ''),
        'answer': str(entry.get('answer') or ''),
        'accepted': [str(a) for a in entry.get('accepted') or []],
        'explanation': str(entry.get('explanation') or ''),
        'media_status': str(entry.get('media_status') or ''),
        'asset_id': str(asset.get('asset_id') or ''),
        'asset_kind': str(asset.get('kind') or ''),
    }


def public_scene(config: dict[str, Any]) -> str:
    """Публичная строка задания — БЕЗ ответа и алиасов."""
    return str(config.get('scene') or '')


def correct(config: dict[str, Any], text: str) -> bool:
    return answer_matches(text, config.get('accepted') or [])


def active_text(config: dict[str, Any], reward_label: str,
                deadline: int, *, slowmode_applied: bool = False
                ) -> dict[str, Any]:
    """Presentation-only активная карточка (V2-совместимый dict).

    Никогда не возвращает answer/accepted/source_refs.
    """
    return {
        'title': '🎬 Угадай аниме по кадру',
        'accent': 0x8E44AD,
        'task': public_scene(config),
        'instruction': 'Назови произведение в чат!',
        'reward': reward_label,
        'deadline': f'<t:{int(deadline)}:R>',
        'meta': ('Ответы без лимита · База: RU/EN/romaji'
                 + (' · Баяу режим: 5 сек.'
                    if slowmode_applied else '')),
    }


def final_text(config: dict[str, Any], winner_id: int | None,
               actual_reward: str = '', elapsed: float | None = None
               ) -> dict[str, Any]:
    """Presentation-only финальная карточка."""
    answer = str(config.get('answer') or '')
    if winner_id is None:
        return {'title': TITLE, 'status': 'Время вышло',
                'answer': answer, 'winner': None,
                'reward': '', 'accent': 0x747F8D}
    return {
        'title': '🏆 Победитель найден',
        'game': TITLE,
        'winner': f'<@{int(winner_id)}>',
        'answer': answer,
        'reward': actual_reward,
        'elapsed': (f'{max(0.0, elapsed):.1f}'.replace('.', ',')
                    + ' сек.') if elapsed is not None else '',
        'accent': 0xF1C40F,
    }
