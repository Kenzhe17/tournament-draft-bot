"""Offline «Скоростная печать» (speed_typing) event content/mechanics.

Autonomous module prepared by Session 19 ahead of the foundation
contract. No Discord/PG dependencies — pure catalog loading,
validation, normalization and answer evaluation. Integration into the
shared engine (GAME_DEFS / event_content store / card UI / coin_drop
chat-answer dispatch) is intentionally NOT done here; it requires the
approved foundation SHA and EVENT_EXTENSION_CONTRACT.md.

Game rules (spec 19_speed_typing):
- duration 25 s, chat input mode, first exact answer wins;
- the public card shows one short neutral phrase in a plain
  TextDisplay; the player repeats the whole phrase in chat;
- comparison: Unicode NFKC, casefold, strip format (Cf) chars such as
  zero-width spaces, unify dash variants to '-', collapse all
  whitespace runs to a single space and strip ends. Significant
  punctuation, letters, digits and word order are preserved — no
  substring/fuzzy matching;
- copying the phrase is allowed: the game honestly measures typing/
  sending speed, no clipboard detection or input guessing;
- catalog: 300 enabled own phrases (RU/EN fully reviewed, KK pending
  native editorial review — disabled until reviewed).
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

GAME = 'speed_typing'
TITLE = 'Скоростная печать'
DURATION = 25
SLOWMODE = 5
DIFFICULTIES = ('easy', 'medium', 'hard')
DIFFICULTY_LABELS = {'easy': 'Лёгкий', 'medium': 'Средний',
                     'hard': 'Сложный'}
LANGS = ('ru', 'en', 'kk')
LANG_LABELS = {'ru': 'Русский', 'en': 'English', 'kk': 'Қазақша'}
CATEGORIES = (
    'Быт и предметы', 'Еда и напитки', 'Природа и погода',
    'Город и транспорт', 'Время и числа', 'Животные',
    'Цвета и формы', 'Общие фразы', 'Праздники',
    'Наука и техника',
)
CATALOG_PATH = Path(__file__).resolve().parents[1] \
    / 'content' / 'events' / 'speed_typing.json'

REVIEW_STATUSES = ('editorial_reviewed', 'pending_review')
ORIGINS = ('original', 'adapted', 'public_domain')

# Нормализованная длина фразы по сложности (символы после normalize).
LEN_LIMITS = {'easy': (3, 45), 'medium': (10, 100), 'hard': (35, 180)}
# easy — только буквы и пробелы (без цифр и пунктуации).
_EASY_RE = re.compile(r"^[^\W\d_]+(?: [^\W\d_]+)*$")
# Максимальная длина сырого ввода игрока: длиннее — malformed,
# не ответ (spec: «длинная строка»).
MAX_INPUT_LEN = 600
MIN_TOTAL = 300
MIN_ENABLED = 300
MIN_ENABLED_PER_LANG = {'ru': 140, 'en': 140}
MIN_ENABLED_PER_DIFFICULTY = {'easy': 75, 'medium': 75, 'hard': 75}
MIN_PER_CATEGORY = 5
# Казахские специфические буквы — маркер kk-контента.
KZ_EXTRA = frozenset('әғқңөұүһіӘҒҚҢӨҰҮҺІ')
DASHES = str.maketrans({'–': '-', '—': '-', '‑': '-', '−': '-',
                        '‐': '-', '―': '-'})
_UNSAFE = ('<@', '@everyone', '@here', '```', 'http://', 'https://',
           'www.', 'discord.')
_ID_RE = re.compile(r'st_[a-f0-9]{16}')


def normalize(value: str) -> str:
    """Явное правило сравнения speed_typing.

    NFKC → casefold → удалить Cf (zero-width и прочие format-символы)
    → унифицировать тире к '-' → все пробельные последовательности
    (включая \\n, \\t, неразрывные) в один пробел → strip.
    Пунктуация, буквы, цифры и порядок слов сохраняются.
    Ё/Е НЕ сливаются — это значимые буквы; варианты с ё→е
    допускаются только как явные алиасы записи каталога.
    """
    if not isinstance(value, str):
        return ''
    s = unicodedata.normalize('NFKC', value)
    s = ''.join(ch for ch in s if unicodedata.category(ch) != 'Cf')
    s = s.casefold().translate(DASHES)
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def _script_errors(tag: str, phrase_n: str, lang: str,
                   errors: list[str]) -> None:
    """Проверка письменности: ru/kk — кириллица, en — латиница.
    Цифры, пробелы и пунктуация разрешены во всех языках."""
    has_cyr = any('Ѐ' <= ch <= 'ӿ' for ch in phrase_n)
    has_lat = any('a' <= ch <= 'z' for ch in phrase_n)
    if lang == 'en' and has_cyr:
        errors.append(f'{tag}: en phrase contains cyrillic')
    if lang in ('ru', 'kk') and has_lat:
        errors.append(f'{tag}: {lang} phrase contains latin')
    if lang == 'kk' and not any(ch in KZ_EXTRA for ch in phrase_n):
        errors.append(f'{tag}: kk phrase lacks kazakh letters')


def _unsafe(tag: str, field: str, value: str, errors: list[str]
            ) -> None:
    if any(tok in value for tok in _UNSAFE):
        errors.append(f'{tag}: unsafe {field}')


def validate_catalog(data: Any) -> list[str]:
    """Структурная валидация каталога. Пустой список = валиден."""
    if not isinstance(data, dict):
        return ['catalog: object required']
    errors: list[str] = []
    if data.get('game') != GAME or data.get('locale') != 'mixed' \
            or data.get('schema_version') != 1:
        errors.append('catalog: invalid game/locale/schema_version')
    if not isinstance(data.get('content_version'), str) \
            or not data['content_version']:
        errors.append('catalog: invalid content_version')
    entries = data.get('entries')
    if not isinstance(entries, list):
        return errors + ['catalog: entries must be list']
    seen_ids: set[str] = set()
    seen_phrases: set[str] = set()
    seen_answers: set[str] = set()
    per_cat = {c: 0 for c in CATEGORIES}
    enabled_lang: dict[str, int] = {l: 0 for l in LANGS}
    enabled_diff: dict[str, int] = {d: 0 for d in DIFFICULTIES}
    n_enabled = 0
    for i, e in enumerate(entries):
        tag = f'entries[{i}]'
        if not isinstance(e, dict):
            errors.append(tag + ': object required')
            continue
        eid = e.get('id')
        if not isinstance(eid, str) or not _ID_RE.fullmatch(eid):
            errors.append(tag + ': invalid id')
        elif eid in seen_ids:
            errors.append(tag + ': duplicate id')
        else:
            seen_ids.add(eid)
            tag = eid
        phrase = e.get('phrase')
        pn = ''
        if not isinstance(phrase, str) or not phrase.strip():
            errors.append(f'{tag}: missing phrase')
        else:
            _unsafe(tag, 'phrase', phrase, errors)
            # Разрешаем буквы/цифры/пунктуацию/пробелы; отклоняем
            # emoji/символы/управляющие и format-символы
            # (invisible Unicode-ловушки в контенте запрещены).
            bad = [ch for ch in phrase
                   if not (unicodedata.category(ch).startswith(
                           ('L', 'N', 'P'))
                           or unicodedata.category(ch) == 'Zs')]
            if bad:
                errors.append(
                    f'{tag}: phrase has disallowed chars '
                    f'{[hex(ord(c)) for c in bad[:5]]}')
            pn = normalize(phrase)
            if not pn:
                errors.append(f'{tag}: phrase normalizes to empty')
            elif pn != phrase.strip():
                # Фраза хранится уже в нормализованном виде:
                # одинарные пробелы, casefold, без Cf/необычных
                # символов — каноническая строка для печати.
                errors.append(f'{tag}: phrase not in canonical '
                              'normalized form')
        diff = e.get('difficulty')
        lang = e.get('lang')
        if diff not in DIFFICULTIES:
            errors.append(f'{tag}: invalid difficulty')
        if lang not in LANGS:
            errors.append(f'{tag}: invalid lang')
        if pn:
            if pn in seen_phrases:
                errors.append(f'{tag}: duplicate phrase')
            seen_phrases.add(pn)
            if diff in LEN_LIMITS:
                lo, hi = LEN_LIMITS[diff]
                if not lo <= len(pn) <= hi:
                    errors.append(
                        f'{tag}: phrase length {len(pn)} out of '
                        f'{diff} range {lo}..{hi}')
            if diff == 'easy' and not _EASY_RE.match(pn):
                errors.append(f'{tag}: easy phrase has punctuation/'
                              'digits')
            if lang in LANGS:
                _script_errors(tag, pn, lang, errors)
        cat = e.get('category')
        if cat not in CATEGORIES:
            errors.append(f'{tag}: invalid category')
        elif isinstance(cat, str):
            per_cat[cat] += 1
        # accepted: строго [phrase] + необязательный вариант
        # ё→е (значимые буквы не сливаются в normalize).
        accepted = e.get('accepted')
        if not isinstance(accepted, list) or not accepted \
                or len(accepted) > 3:
            errors.append(f'{tag}: accepted must be list 1..3')
        elif pn:
            pn_e = pn.replace('ё', 'е')
            allowed = {pn, pn_e} if pn_e != pn else {pn}
            norms = []
            for a in accepted:
                if not isinstance(a, str) or not a.strip():
                    errors.append(f'{tag}: bad accepted item')
                    continue
                _unsafe(tag, 'accepted', a, errors)
                norms.append(normalize(a))
            if norms:
                if norms[0] != pn:
                    errors.append(
                        f'{tag}: accepted[0] must equal phrase')
                if len(set(norms)) != len(norms):
                    errors.append(f'{tag}: duplicate accepted')
                for n in norms:
                    if n not in allowed:
                        errors.append(
                            f'{tag}: alias {n!r} is not the '
                            'phrase or its ё→е variant')
                    if n in seen_answers:
                        errors.append(
                            f'{tag}: accepted collides with '
                            'another entry')
                    seen_answers.add(n)
        if type(e.get('enabled')) is not bool:
            errors.append(f'{tag}: invalid enabled')
        elif e.get('enabled') is True:
            n_enabled += 1
            if lang in enabled_lang:
                enabled_lang[lang] += 1
            if diff in enabled_diff:
                enabled_diff[diff] += 1
        if e.get('review_status') not in REVIEW_STATUSES:
            errors.append(f'{tag}: invalid review_status')
        # pending_review записи не участвуют в выборе до ревизии.
        if e.get('review_status') == 'pending_review' \
                and e.get('enabled') is True:
            errors.append(
                f'{tag}: pending_review entry must be disabled')
        if e.get('origin') not in ORIGINS:
            errors.append(f'{tag}: invalid origin')
        refs = e.get('source_refs')
        if not isinstance(refs, list) or not refs \
                or any(not isinstance(r, str) or not r for r in refs):
            errors.append(f'{tag}: missing source references')
        expl = e.get('explanation')
        if expl is not None and (not isinstance(expl, str)
                                 or not 1 <= len(expl.strip()) <= 300
                                 or any(x in expl for x in _UNSAFE)):
            errors.append(f'{tag}: invalid explanation')
    # Объёмные критерии приёмки (spec: 300 фраз).
    if len(entries) < MIN_TOTAL:
        errors.append(f'catalog: only {len(entries)} entries '
                      f'(< {MIN_TOTAL})')
    if n_enabled < MIN_ENABLED:
        errors.append(f'catalog: only {n_enabled} enabled entries '
                      f'(< {MIN_ENABLED})')
    for lang, minimum in MIN_ENABLED_PER_LANG.items():
        if enabled_lang.get(lang, 0) < minimum:
            errors.append(f'catalog: enabled {lang} '
                          f'{enabled_lang.get(lang, 0)} < {minimum}')
    for diff, minimum in MIN_ENABLED_PER_DIFFICULTY.items():
        if enabled_diff.get(diff, 0) < minimum:
            errors.append(f'catalog: enabled {diff} '
                          f'{enabled_diff.get(diff, 0)} < {minimum}')
    for cat, cnt in per_cat.items():
        if cnt < MIN_PER_CATEGORY:
            errors.append(f'catalog: category {cat!r} has {cnt} '
                          f'entries (< {MIN_PER_CATEGORY})')
    return errors


@lru_cache(maxsize=1)
def load_catalog() -> dict:
    data = json.loads(CATALOG_PATH.read_text(encoding='utf-8'))
    errors = validate_catalog(data)
    if errors:
        raise ValueError('; '.join(errors[:10]))
    return data


def enabled_entries(data: dict | None = None) -> list[dict]:
    """Только enabled записи (pending_review уже disabled)."""
    data = data if data is not None else load_catalog()
    return [dict(e) for e in data.get('entries') or []
            if isinstance(e, dict) and e.get('enabled') is True]


def catalog_stats(data: dict | None = None) -> dict:
    """Счётчики для отчёта/тестов: по языкам и сложностям."""
    data = data if data is not None else load_catalog()
    stats = {'total': 0, 'enabled': 0,
             'by_lang': {l: 0 for l in LANGS},
             'enabled_by_lang': {l: 0 for l in LANGS},
             'by_difficulty': {d: 0 for d in DIFFICULTIES},
             'enabled_by_difficulty': {d: 0 for d in DIFFICULTIES},
             'pending_review': 0}
    for e in data.get('entries') or []:
        if not isinstance(e, dict):
            continue
        stats['total'] += 1
        lang, diff = e.get('lang'), e.get('difficulty')
        if lang in stats['by_lang']:
            stats['by_lang'][lang] += 1
        if diff in stats['by_difficulty']:
            stats['by_difficulty'][diff] += 1
        if e.get('enabled') is True:
            stats['enabled'] += 1
            if lang in stats['enabled_by_lang']:
                stats['enabled_by_lang'][lang] += 1
            if diff in stats['enabled_by_difficulty']:
                stats['enabled_by_difficulty'][diff] += 1
        if e.get('review_status') == 'pending_review':
            stats['pending_review'] += 1
    return stats


def pick_entry(entries: list[dict], rng, *,
               lang: str | None = None,
               difficulty: str | None = None) -> dict | None:
    """Случайная enabled-запись с опциональными фильтрами.
    None, если подходящих нет — движок обязан исключить тип
    из выбора, а не зациклиться."""
    pool = [e for e in entries
            if isinstance(e, dict) and e.get('enabled') is True
            and (lang is None or e.get('lang') == lang)
            and (difficulty is None
                 or e.get('difficulty') == difficulty)]
    if not pool:
        return None
    return rng.choice(pool)


def make_config(entry: dict) -> dict:
    """Зафиксировать выбранную запись в config события.
    Вызывать только после durable PG reservation — config
    является снимком, поздние правки каталога не влияют."""
    return {'answer_mode': 'chat',
            'content_id': str(entry['id']),
            'content_difficulty': str(entry.get('difficulty') or ''),
            'content_lang': str(entry.get('lang') or ''),
            'content_category': str(entry.get('category') or ''),
            'phrase': str(entry['phrase']),
            'accepted': [str(a) for a in entry.get('accepted') or []],
            'explanation': str(entry.get('explanation') or '')}


def public_question(config: dict) -> str:
    """Публичный текст задания: сама фраза. Никогда не возвращает
    accepted/source_refs/config internals."""
    return str(config.get('phrase') or '')


def correct(config: dict, text: Any) -> bool:
    """Точный ответ: чистая функция, без I/O/наград/таймеров.
    Пригодна и для будущего Event Rush evaluator-контракта."""
    if not isinstance(text, str) or len(text) > MAX_INPUT_LEN:
        return False
    return answer_matches(text, config.get('accepted') or [])


def answer_matches(text: str, accepted: list[str] | tuple[str, ...]
                   ) -> bool:
    """Точное совпадение после normalize — без substring/fuzzy.
    Подстрока, лишние слова, изменённая пунктуация, порядок
    слов и подмена письменности НЕ засчитываются."""
    n = normalize(text)
    if not n:
        return False
    return any(n == normalize(a) for a in accepted)


def stable_id(phrase: str) -> str:
    return 'st_' + hashlib.sha256(
        normalize(phrase).encode('utf-8')).hexdigest()[:16]


ACCENT = 0x3498DB


def active_text(config: dict, reward_label: str, deadline: int, *,
                slowmode_applied: bool = False) -> dict:
    """Presentation only. Никогда не возвращает answers/источники.
    Фраза показывается как обычный текст — без image CAPTCHA."""
    return {'title': '⌨️ Скоростная печать', 'accent': ACCENT,
            'task': public_question(config),
            'instruction': 'Повтори фразу целиком — побеждает '
                           'первый точный ответ!',
            'reward': reward_label,
            'deadline': f'<t:{int(deadline)}:R>',
            'meta': 'Ответов сколько угодно · Баяу режим: 5 сек.'
                    if slowmode_applied
                    else 'Ответов сколько угодно'}


def final_text(config: dict, winner_id: int | None,
               actual_reward: str = '', elapsed: float | None = None
               ) -> dict:
    """Presentation only. actual_reward — только из grant
    settlement; фраза публична и показывается в обоих исходах."""
    phrase = str(config.get('phrase') or '')
    if winner_id is None:
        return {'title': TITLE,
                'status': 'Время вышло — никто не повторил фразу',
                'answer': phrase, 'winner': None, 'reward': '',
                'accent': 0x747F8D}
    return {'title': '🏆 Победитель найден', 'game': TITLE,
            'winner': f'<@{int(winner_id)}>', 'answer': phrase,
            'reward': actual_reward,
            'elapsed': f'{max(0, elapsed):.1f}'.replace('.', ',')
            + ' сек.' if elapsed is not None else '',
            'accent': 0xF1C40F}
