"""Offline Kazakh history event content. No Discord/PG dependencies.
Copy into target repository as services/history_kz.py; integration in TZ.md.
"""
from __future__ import annotations
import hashlib
import json
import re
import unicodedata
from pathlib import Path
from functools import lru_cache
from typing import Any

GAME = 'history_kz'
TITLE = 'Қазақстан тарихы'
DURATION = 30
SLOWMODE = 5
DIFFICULTIES = ('easy', 'medium', 'hard')
WEIGHTS = {'easy': 40, 'medium': 45, 'hard': 15}
CATEGORIES = {'ancient','medieval','khanate','colonial','culture','soviet','independence'}
CATALOG_PATH = Path(__file__).resolve().parents[1] / 'content' / 'events' / 'history_kz.json'
DASHES = str.maketrans({'–':'-', '—':'-', '‑':'-', '−':'-', '‐':'-'})


def normalize(value: str) -> str:
    """Do not collapse Kazakh letters or strip arbitrary punctuation."""
    if not isinstance(value, str):
        return ''
    s = unicodedata.normalize('NFC', value).casefold().strip().translate(DASHES)
    s = re.sub(r'\s+', ' ', s)
    s = re.sub(r' *- *', '-', s)
    return s


def answer_matches(text: str, accepted: list[str]) -> bool:
    n = normalize(text)
    return bool(n and any(n == normalize(a) for a in accepted))


def validate_catalog(data: Any) -> list[str]:
    if not isinstance(data, dict):
        return ['catalog: object required']
    errors = []
    if data.get('game') != GAME or data.get('locale') != 'kk' or data.get('schema_version') != 1:
        errors.append('catalog: invalid game/locale/schema_version')
    if not isinstance(data.get('content_version'), str) or not data['content_version']:
        errors.append('catalog: invalid content_version')
    entries = data.get('entries')
    if not isinstance(entries, list):
        return errors + ['catalog: entries must be list']
    seen_ids, seen_q = set(), set()
    for i, e in enumerate(entries):
        tag = f'entries[{i}]'
        if not isinstance(e, dict):
            errors.append(tag + ': object required'); continue
        eid = e.get('id')
        if not isinstance(eid, str) or not re.fullmatch(r'hist_[a-f0-9]{16}', eid):
            errors.append(tag + ': invalid id')
        elif eid in seen_ids:
            errors.append(tag + ': duplicate id')
        else:
            seen_ids.add(eid); tag = eid
        q, ans, accepted = e.get('question'), e.get('answer'), e.get('accepted')
        if not isinstance(q, str) or not 10 <= len(q.strip()) <= 260:
            errors.append(tag + ': invalid question')
        else:
            nq = normalize(q)
            if nq in seen_q: errors.append(tag + ': duplicate question')
            seen_q.add(nq)
            if any(x in q for x in ('<@','@everyone','@here','```')):
                errors.append(tag + ': unsafe question')
        if not isinstance(ans, str) or not 1 <= len(ans.strip()) <= 100:
            errors.append(tag + ': invalid answer')
        if not isinstance(accepted, list) or not 1 <= len(accepted) <= 20 or any(not isinstance(a,str) or not 1 <= len(a.strip()) <= 100 for a in accepted):
            errors.append(tag + ': invalid accepted')
        else:
            norms = [normalize(a) for a in accepted]
            if len(set(norms)) != len(norms): errors.append(tag + ': duplicate accepted')
            if norms[0] != normalize(ans): errors.append(tag + ': accepted[0] must equal answer')
            if any(any(t in a for t in ('<@','@everyone','@here','```')) for a in accepted): errors.append(tag + ': unsafe answer')
        if e.get('difficulty') not in DIFFICULTIES: errors.append(tag + ': invalid difficulty')
        if not isinstance(e.get('category'), str) or e['category'] not in CATEGORIES: errors.append(tag + ': invalid category')
        if type(e.get('enabled')) is not bool: errors.append(tag + ': invalid enabled')
        if not isinstance(e.get('source_refs'), list) or not e['source_refs'] or any(not isinstance(r,str) for r in e['source_refs']): errors.append(tag + ': missing source references')
        expl = e.get('explanation')
        if expl is not None and (not isinstance(expl, str) or not 1 <= len(expl.strip()) <= 400 or any(x in expl for x in ('<@','@everyone','@here','```'))):
            errors.append(tag + ': invalid explanation')
    return errors


@lru_cache(maxsize=1)
def load_catalog() -> dict:
    data = json.loads(CATALOG_PATH.read_text(encoding='utf-8'))
    errors = validate_catalog(data)
    if errors:
        raise ValueError('; '.join(errors[:10]))
    return data


def make_config(entry: dict) -> dict:
    """Freeze selected entry; call only after durable PG reservation."""
    return {'answer_mode':'chat', 'content_id':entry['id'],
            'content_difficulty':entry['difficulty'], 'content_category':entry['category'],
            'question':entry['question'], 'answer':entry['answer'], 'accepted':list(entry['accepted']),
            'explanation':str(entry.get('explanation') or '')}


def public_question(config: dict) -> str:
    return str(config['question'])


def correct(config: dict, text: str) -> bool:
    return answer_matches(text, config.get('accepted') or [])


def stable_id(question: str) -> str:
    return 'hist_' + hashlib.sha256(normalize(question).encode()).hexdigest()[:16]

CATEGORY_LABELS = {'ancient':'Ежелгі Қазақстан','medieval':'Орта ғасырлар','khanate':'Қазақ хандығы','colonial':'Отарлау және ұлт-азаттық күрес','culture':'Мәдениет пен ғылым','soviet':'Кеңестік кезең','independence':'Тәуелсіз Қазақстан'}
DIFFICULTY_LABELS = {'easy':'Жеңіл','medium':'Орташа','hard':'Күрделі'}
ACCENT = 0x00AFCA


def active_text(config: dict, reward_label_kk: str, deadline: int, *, slowmode_applied: bool = False) -> dict:
    """Presentation only; adapter must preserve the existing recovery marker.
    Never return answers or source metadata from an active card.
    """
    return {'title':'🇰🇿 Қазақстан тарихы', 'accent':ACCENT,
            'task':public_question(config), 'instruction':'Жауабыңды чатқа жаз!',
            'reward':reward_label_kk, 'deadline':f'<t:{int(deadline)}:R>',
            'meta': 'Жауап саны шектеусіз' + (' · Баяу режим: 5 сек.' if slowmode_applied else '')}


def final_text(config: dict, winner_id: int | None, actual_reward_kk: str = '', elapsed: float | None = None) -> dict:
    """Presentation only. actual_reward_kk must come from existing grant settlement."""
    if winner_id is None:
        return {'title':TITLE,'status':'Уақыт аяқталды','answer':config['answer'],'winner':None,'reward':'','accent':0x747F8D}
    return {'title':'🏆 Жеңімпаз анықталды','game':TITLE,'winner':f'<@{int(winner_id)}>','answer':config['answer'], 'reward':actual_reward_kk,'elapsed':f'{max(0,elapsed):.1f}'.replace('.',',')+' сек.' if elapsed is not None else '', 'accent':0xF1C40F}
