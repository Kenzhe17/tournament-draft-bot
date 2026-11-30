"""Offline «Ассоциации» (association_quiz) event module. No Discord/PG deps.

Autonomous module prepared by Session 17 ahead of the foundation contract.
Integration into the shared engine (GAME_DEFS / event_content store / card UI)
is intentionally NOT done here — it requires the agreed foundation API.

Game rules (per assignment):
- 30 seconds, chat-first-correct, unlimited attempts until deadline.
- Three short hints are shown; all three point at ONE common answer.
- Unlike Крокодил: the task is three associations, not a definition/description.
- Server-side exact-match evaluation over curated aliases only.
"""
from __future__ import annotations
import hashlib
import json
import re
import unicodedata
from pathlib import Path
from functools import lru_cache
from typing import Any

GAME = 'association_quiz'
TITLE = 'Ассоциации'
DURATION = 30
SLOWMODE = 5
DIFFICULTIES = ('easy', 'medium', 'hard')
CATEGORIES = ('everyday', 'nature', 'technology', 'sport', 'culture')
CATEGORY_LABELS = {
    'everyday': 'Вещи и быт',
    'nature': 'Природа',
    'technology': 'Технологии',
    'sport': 'Спорт',
    'culture': 'Культура',
}
DIFFICULTY_LABELS = {'easy': 'Лёгкий', 'medium': 'Средний', 'hard': 'Сложный'}
MIN_PER_CATEGORY = 50
HINT_COUNT = 3
CATALOG_PATH = Path(__file__).resolve().parents[1] / 'content' / 'events' / 'association_quiz.json'
DASHES = str.maketrans({'–': '-', '—': '-', '‑': '-', '−': '-', '‐': '-'})


def normalize(value: str) -> str:
    """NFKC-ish normalization: casefold, dash unification, whitespace collapse.
    Keeps Cyrillic/Latin distinct (no transliteration) — aliases must be
    explicitly listed for cross-script answers."""
    if not isinstance(value, str):
        return ''
    s = unicodedata.normalize('NFKC', value).casefold().strip().translate(DASHES)
    s = re.sub(r'\s+', ' ', s)
    s = re.sub(r' *- *', '-', s)
    return s


def answer_matches(text: str, accepted: list[str]) -> bool:
    """Exact normalized match only — no fuzzy/substring matching."""
    n = normalize(text)
    return bool(n and any(n == normalize(a) for a in accepted))


def _check_text(tag: str, field: str, value: Any, errors: list[str],
                lo: int, hi: int) -> str:
    if not isinstance(value, str) or not lo <= len(value.strip()) <= hi:
        errors.append(f'{tag}: invalid {field}')
        return ''
    if any(x in value for x in ('<@', '@everyone', '@here', '```')):
        errors.append(f'{tag}: unsafe {field}')
    return value


def _contains_answer_root(hint: str, answer: str) -> bool:
    """Reject a hint that literally contains the normalized answer (or a
    >=4-char prefix of it) — guards against leaking the sought word."""
    nh, na = normalize(hint), normalize(answer)
    if not nh or not na:
        return False
    if na in nh or nh in na:
        return True
    # shared long stem (e.g. 'садоводство' vs 'садовод')
    for w in na.split():
        if len(w) >= 4 and w in nh.split():
            return True
    return False


def validate_catalog(data: Any) -> list[str]:
    if not isinstance(data, dict):
        return ['catalog: object required']
    errors = []
    if data.get('game') != GAME or data.get('locale') != 'ru' \
            or data.get('schema_version') != 1:
        errors.append('catalog: invalid game/locale/schema_version')
    if not isinstance(data.get('content_version'), str) \
            or not data['content_version']:
        errors.append('catalog: invalid content_version')
    entries = data.get('entries')
    if not isinstance(entries, list):
        return errors + ['catalog: entries must list']
    seen_ids, seen_answers = set(), {}
    per_cat: dict[str, int] = {c: 0 for c in CATEGORIES}
    per_diff: dict[str, int] = {d: 0 for d in DIFFICULTIES}
    for i, e in enumerate(entries):
        tag = f'entries[{i}]'
        if not isinstance(e, dict):
            errors.append(tag + ': object required'); continue
        eid = e.get('id')
        if not isinstance(eid, str) or not re.fullmatch(r'aq_[a-f0-9]{16}', eid):
            errors.append(tag + ': invalid id')
        elif eid in seen_ids:
            errors.append(tag + ': duplicate id')
        else:
            seen_ids.add(eid); tag = eid
        cat = e.get('category')
        if cat not in CATEGORIES:
            errors.append(tag + ': invalid category')
        else:
            per_cat[cat] += 1
        if e.get('difficulty') not in DIFFICULTIES:
            errors.append(tag + ': invalid difficulty')
        else:
            per_diff[e['difficulty']] += 1
        ans = _check_text(tag, 'answer', e.get('answer'), errors, 1, 60)
        hints = e.get('hints')
        if not isinstance(hints, list) or len(hints) != HINT_COUNT \
                or any(not isinstance(h, str)
                       or not 1 <= len(h.strip()) <= 80 for h in hints):
            errors.append(tag + ': invalid hints')
            hints = []
        elif len({normalize(h) for h in hints}) != HINT_COUNT:
            errors.append(tag + ': duplicate hints')
        if ans and hints:
            if _contains_answer_root(ans, ' '.join(hints)) or any(
                    _contains_answer_root(h, ans) for h in hints):
                errors.append(tag + ': hint leaks answer root')
        accepted = e.get('accepted')
        if not isinstance(accepted, list) or not 1 <= len(accepted) <= 12 \
                or any(not isinstance(a, str) or not 1 <= len(a.strip()) <= 60
                       for a in accepted):
            errors.append(tag + ': invalid accepted')
        else:
            norms = [normalize(a) for a in accepted]
            if len(set(norms)) != len(norms):
                errors.append(tag + ': duplicate accepted')
            if norms and norms[0] != normalize(ans):
                errors.append(tag + ': accepted[0] must equal answer')
            for a in accepted:
                if any(x in a for x in ('<@', '@everyone', '@here', '```')):
                    errors.append(tag + ': unsafe accepted')
                    break
        if ans:
            key = normalize(ans)
            if key in seen_answers:
                errors.append(tag + f': duplicate answer ({seen_answers[key]})')
            else:
                seen_answers[key] = tag
        expl = e.get('explanation')
        if not isinstance(expl, str) or not 1 <= len(expl.strip()) <= 400 \
                or any(x in expl for x in ('<@', '@everyone', '@here', '```')):
            errors.append(tag + ': invalid explanation')
        if e.get('origin') not in ('original_adapted', 'editorial'):
            errors.append(tag + ': invalid origin')
        if e.get('review_status') != 'editorial_reviewed':
            errors.append(tag + ': invalid review_status')
        if type(e.get('enabled')) is not bool:
            errors.append(tag + ': invalid enabled')
        refs = e.get('source_refs')
        if not isinstance(refs, list) or not refs \
                or any(not isinstance(r, str) or not r for r in refs):
            errors.append(tag + ': missing source references')
    for c in CATEGORIES:
        if per_cat[c] < MIN_PER_CATEGORY:
            errors.append(f'catalog: category {c} has {per_cat[c]} '
                          f'entries (< {MIN_PER_CATEGORY})')
    return errors


@lru_cache(maxsize=1)
def load_catalog() -> dict:
    data = json.loads(CATALOG_PATH.read_text(encoding='utf-8'))
    errors = validate_catalog(data)
    if errors:
        raise ValueError('; '.join(errors[:10]))
    return data


def select_entries(category: str | None = None,
                   difficulty: str | None = None,
                   exclude_ids: set[str] | frozenset[str] = frozenset()
                   ) -> list[dict]:
    """Enabled catalog entries filtered by runtime category/difficulty
    settings. Pure read; caller handles PG reservation/no-repeat."""
    out = []
    for e in load_catalog()['entries']:
        if not e.get('enabled') or e['id'] in exclude_ids:
            continue
        if category and e['category'] != category:
            continue
        if difficulty and e['difficulty'] != difficulty:
            continue
        out.append(e)
    return out


def make_config(entry: dict) -> dict:
    """Freeze selected entry; call only after durable PG reservation."""
    return {'answer_mode': 'chat', 'content_id': entry['id'],
            'category': entry['category'], 'difficulty': entry['difficulty'],
            'hints': list(entry['hints']), 'answer': entry['answer'],
            'accepted': list(entry['accepted']),
            'explanation': str(entry.get('explanation') or '')}


def public_task(config: dict) -> str:
    """Public card text: three hints + category/difficulty labels.
    Never exposes answer, aliases, sources or config internals."""
    parts = [' · '.join(str(h) for h in config.get('hints') or [])]
    cat = CATEGORY_LABELS.get(config.get('category'), '')
    diff = DIFFICULTY_LABELS.get(config.get('difficulty'), '')
    meta = ' · '.join(x for x in (cat, diff) if x)
    if meta:
        parts.append(meta)
    return '\n'.join(parts)


def correct(config: dict, text: str) -> bool:
    """Pure evaluator: exact normalized match over curated aliases.
    No I/O, no timers, no network — safe for future Event Rush reuse."""
    return answer_matches(text, config.get('accepted') or [])


def stable_id(answer: str, hints: list[str]) -> str:
    seed = normalize(answer) + '|' + '|'.join(normalize(h) for h in hints)
    return 'aq_' + hashlib.sha256(seed.encode()).hexdigest()[:16]


def active_text(config: dict, reward_label: str, deadline: int, *,
                slowmode_applied: bool = False) -> dict:
    """Presentation only. Never returns answers or source metadata."""
    return {'title': '🔗 Ассоциации', 'accent': 0x9B59B6,
            'task': public_task(config),
            'instruction': 'Какое слово объединяет все три подсказки? '
                            'Первый правильный ответ в чат побеждает!',
            'reward': reward_label, 'deadline': f'<t:{int(deadline)}:R>',
            'meta': '30 сек · Ответов сколько угодно · Баяу режим: 5 сек.'
                    if slowmode_applied else '30 сек · Ответов сколько угодно'}


def final_text(config: dict, winner_id: int | None,
               actual_reward: str = '', elapsed: float | None = None
               ) -> dict:
    """Presentation only. actual_reward must come from grant settlement."""
    answer = str(config.get('answer') or '')
    expl = str(config.get('explanation') or '')
    if winner_id is None:
        return {'title': TITLE, 'status': 'Время вышло — никто не ответил',
                'answer': answer, 'explanation': expl, 'winner': None,
                'reward': '', 'accent': 0x747F8D}
    return {'title': '🏆 Победитель найден', 'game': TITLE,
            'winner': f'<@{int(winner_id)}>', 'answer': answer,
            'explanation': expl, 'reward': actual_reward,
            'elapsed': f'{max(0, elapsed):.1f}'.replace('.', ',') + ' сек.'
            if elapsed is not None else '', 'accent': 0xF1C40F}
