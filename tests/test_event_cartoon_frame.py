"""Тесты extension-модуля cartoon_frame (EVENT EXTENSION CONTRACT v1).

Покрытие: регистрация GameSpec, чистота хуков, chat_first_correct
роутинг, секреты не утекают в public_payload, catalog/media spec,
fail-closed поведение pending-записей, нормализация ответов.
"""
from __future__ import annotations

import json
import random
import time
from pathlib import Path

import pytest

from services import event_media, event_types
from services.event_types import cartoon_frame as cf
from services.event_types import ActionContext, ActionVerdict

GAME = 'cartoon_frame'
CATALOG = (Path(__file__).resolve().parents[1]
           / 'content' / 'events' / 'cartoon_frame.json')


@pytest.fixture(autouse=True)
def _registry():
    from services.event_types import cartoon_frame as _mod
    event_types.reset_for_tests()
    try:
        event_types.register(_mod.SPEC)
    except ValueError:
        pass
    yield
    event_types.reset_for_tests()


def _spec():
    spec = event_types.get_spec(GAME)
    assert spec is not None
    return spec


def _catalog():
    return json.loads(CATALOG.read_text(encoding='utf-8'))


def _entry(**kw):
    data = _catalog()
    e = data['entries'][0]
    e = dict(e)
    e.update(kw)
    return e


def _ctx(spec, config, *, kind='chat', text=None, user_id=7,
         actions=None):
    return ActionContext(
        game_id=GAME, event_id='ev000001', guild_id=1,
        channel_id=2, user_id=user_id, kind=kind,
        action=None, text=text, now=time.time(),
        config=config, actions=actions or {},
        prize={'type': 'coins', 'amount': 100, 'item_id': None,
               'label': '100 монет'},
        rng=random.Random(0))


# ------------------------------------------------------------- spec

def test_spec_registered_and_valid():
    spec = _spec()
    assert spec.game_id == GAME
    assert spec.input_mode == event_types.InputMode.CHAT_FIRST_CORRECT
    assert spec.slowmode is True
    assert spec.duration == cf.DURATION == 30.0
    assert spec.catalog is not None and spec.media is not None
    assert spec.ui.title == cf.TITLE
    assert GAME in event_types.catalog_game_ids()
    assert GAME in event_types.media_game_ids()
    assert GAME in event_types.eligible_extensions(
        disabled=[], enabled_types=[GAME])
    assert GAME not in event_types.eligible_extensions(
        disabled=[], enabled_types=[])
    assert GAME not in event_types.eligible_extensions(
        disabled=[GAME], enabled_types=[GAME])


# ------------------------------------------------------- make_config

def test_make_config_snapshot_and_media():
    spec = _spec()
    entry = _entry()
    cfg = spec.make_config(
        {'type': 'coins', 'amount': 50}, {}, random.Random(1),
        content=entry)
    assert cfg['answer'] == entry['answer']
    assert cfg['accepted'] == entry['accepted']
    assert cfg['content_id'] == entry['id']
    assert cfg['media'] == entry['media']
    assert cfg['work_id'] == entry['work_id']
    assert cfg['format'] == entry['format']
    entry['accepted'].append('HACK')
    assert 'HACK' not in cfg['accepted']


def test_make_config_pending_entry_keeps_ref():
    """pending-запись тоже получает media-ref — он битый,
    и engine исключит тип на verify_config_assets."""
    spec = _spec()
    pend = _entry(
        media_status='pending_license', asset=None,
        media={'frame': 'cf_pending_test_0'})
    cfg = spec.make_config({}, {}, random.Random(1), content=pend)
    assert cfg['media'] == pend['media']
    bad = event_media.verify_config_assets(GAME, cfg, pend)
    assert bad  # fail-closed


# -------------------------------------------------- public_payload

def test_public_payload_no_secrets():
    spec = _spec()
    cfg = spec.make_config({}, {}, random.Random(1),
                           content=_entry())
    payload = spec.public_payload(cfg, now=time.time())
    blob = json.dumps(payload, ensure_ascii=False)
    for secret in cfg['accepted'] + [cfg['answer'],
                                     cfg['work_id'],
                                     cfg['shot']]:
        assert cf.normalize(secret) not in cf.normalize(blob) \
            or not secret
    assert 'puzzle' in payload
    assert payload['puzzle'] == cfg['scene']
    wrapped = event_types.spec_public_payload(spec, cfg)
    assert wrapped == payload


def test_public_payload_kind_visible_not_answer():
    spec = _spec()
    for fmt, word in (('movie', 'фильм'), ('tv', 'мультсериал')):
        cfg = spec.make_config({}, {}, random.Random(1),
                               content=_entry(format=fmt))
        p = spec.public_payload(cfg)
        assert word in (p.get('hint') or '')
        assert str(cfg['year']) in (p.get('hint') or '')
        assert cf.normalize(cfg['answer']) not in \
            cf.normalize(json.dumps(p, ensure_ascii=False))


# ---------------------------------------------------- validate_action

def test_validate_action_correct_and_wrong():
    spec = _spec()
    entry = _entry()
    cfg = spec.make_config({}, {}, random.Random(1),
                           content=entry)
    good = entry['accepted'][0]
    v = spec.validate_action(_ctx(spec, cfg, text=good))
    assert isinstance(v, ActionVerdict) and v.ok
    assert v.finish == 'correct_answer'
    assert v.patch['winner'] == 7
    assert 'winner' in v.must_absent  # first-correct гард
    v2 = spec.validate_action(
        _ctx(spec, cfg, text='  ' + good.upper() + ' '))
    assert v2 is not None and v2.ok
    assert spec.validate_action(
        _ctx(spec, cfg, text='не то')) is None
    assert spec.validate_action(_ctx(spec, cfg, text='')) is None
    assert spec.validate_action(
        _ctx(spec, cfg, kind='button', text=good)) is None
    assert spec.validate_action(
        _ctx(spec, cfg, text=good,
             actions={'winner': 3})) is None


def test_normalization_edges():
    assert cf.normalize('  Ёлки—Иголки  ') == 'елки иголки'
    assert cf.normalize('WALL·E') == 'wall e'
    assert cf.normalize('Мой маленький пони: Дружба — это '
                        'волшебство') == \
        'мой маленький пони дружба это волшебство'
    assert cf.answer_matches('КОРОЛЬ ЛЁВ', ['Король Лев'])
    # точное сравнение — подстроки/fuzzy не принимаются
    assert not cf.answer_matches('Король', ['Король Лев'])
    assert not cf.answer_matches('Король Лев 1994',
                                 ['Король Лев'])
    # латиница ≠ кириллица без явного алиаса
    assert not cf.answer_matches('Shrek', ['Шрек'])
    assert cf.answer_matches('shrek', ['Шрек', 'Shrek'])
    # все принятые алиасы каталога матчатся
    for e in _catalog()['entries'][:20]:
        for a in e['accepted']:
            assert cf.answer_matches(a, e['accepted']), \
                (e['id'], a)


# ---------------------------------------------------- compute_outcome

def test_compute_outcome():
    spec = _spec()
    prize = {'type': 'coins', 'amount': 120}
    out = spec.compute_outcome({}, {'winner': 7}, prize,
                               time.time())
    assert out['winners'] == [7]
    assert out['reason'] == 'correct_answer'
    assert out['payout'] == 120
    out2 = spec.compute_outcome({}, {}, prize, time.time())
    assert out2['winners'] == [] and out2['payout'] is None
    item = spec.compute_outcome(
        {}, {'winner': '9'}, {'type': 'item', 'amount': 1},
        time.time())
    assert item['payout'] is None and item['winners'] == [9]
    bad = spec.compute_outcome({}, {'winner': 'x'}, prize,
                               time.time())
    assert bad['winners'] == []


def test_reveal_and_result_extra():
    spec = _spec()
    cfg = spec.make_config({}, {}, random.Random(1),
                           content=_entry())
    rev = spec.reveal(cfg)
    assert cfg['answer'] in rev and str(cfg['year']) in rev
    extra = spec.result_extra(cfg, {})
    assert extra and cfg['explanation'] in extra[0]


# ------------------------------------------------------------- catalog

def test_catalog_spec_bundled_and_validate():
    spec = _spec()
    bundled = spec.catalog.bundled()
    assert bundled is not None
    assert bundled['game'] == GAME
    assert len(bundled['entries']) == 120
    assert spec.catalog.validate(bundled) == []
    assert spec.catalog.bundled_version()
    pseudo = {'schema_version': 1, 'content_version': 'x',
              'locale': 'ru', 'game': GAME,
              'entries': bundled['entries'][:10]}
    assert spec.catalog.validate(pseudo) == []


def test_catalog_volume_and_diversity():
    data = _catalog()
    stats = cf.catalog_stats(data)
    assert stats['tasks'] == 120
    assert stats['works'] == 60
    assert stats['by_format'] == {'movie': 86, 'tv': 34}
    assert set(stats['by_technique']) == \
        {'2d', '3d', 'stop_motion', 'other'}
    assert stats['by_media_status'] == {'fixture_ready': 120}
    # 2 кадра на произведение
    from collections import Counter
    c = Counter(e['work_id'] for e in data['entries'])
    assert all(v == 2 for v in c.values())


def test_catalog_unique_answers_across_works():
    data = _catalog()
    seen = {}
    for e in data['entries']:
        na = cf.normalize(e['answer'])
        assert na not in seen or seen[na] == e['work_id']
        seen[na] = e['work_id']


def test_catalog_invalid_mutations():
    data = _catalog()
    base = data['entries'][0]
    cases = []
    e = dict(base); e['answer'] = None; cases.append(e)
    e = dict(base); e['accepted'] = []; cases.append(e)
    e = dict(base); e['accepted'] = ['x']; cases.append(e)
    e = dict(base); e['scene'] = 'Кадр из мультфильма 1994 ' \
        + base['answer']; cases.append(e)  # утечка ответа
    e = dict(base); e['format'] = 'ova'; cases.append(e)
    e = dict(base); e['technique'] = 'cgi'; cases.append(e)
    e = dict(base); e['non_anime'] = False; cases.append(e)
    e = dict(base); e['category'] = 'Неправильная'; cases.append(e)
    e = dict(base); e['media_status'] = 'bogus'; cases.append(e)
    e = dict(base); e['media_status'] = 'licensed_frame'
    e['media'] = {'frame': 'cf_art_other_9'}  # ready, но ref битый
    cases.append(e)
    e = dict(base); e['enabled'] = 'yes'; cases.append(e)
    e = dict(base); e['source_refs'] = []; cases.append(e)
    for i, ent in enumerate(cases):
        d = {'schema_version': 1, 'content_version': 'x',
             'locale': 'ru', 'game': GAME, 'entries': [ent]}
        assert cf.validate_catalog(d), f'case {i} should fail'


# ---------------------------------------------------------------- media

def test_media_manifest_and_resolve():
    spec = _spec()
    manifest = event_media.bundled_manifest(GAME)
    assert manifest is not None
    assert manifest['game'] == GAME
    assets = event_media.manifest_assets(manifest)
    assert len(assets) == 120
    entry = _entry()
    aid = entry['media']['frame']
    ref = event_media.resolve(GAME, aid)
    assert ref is not None and ref.mime == 'image/png'
    assert event_media.verify_entry_assets(GAME, entry) == []
    # checksum целостность: resolve перепроверяет sha256
    assert event_media.verify_config_assets(
        GAME, spec.make_config({}, {}, random.Random(1),
                               content=entry), entry) == []


def test_fixture_rights_honest():
    manifest = event_media.bundled_manifest(GAME)
    assets = event_media.manifest_assets(manifest)
    for aid, meta in assets.items():
        rights = meta['rights']
        assert 'fixture' in rights['license'].lower() or \
            'placeholder' in rights['license'].lower()
        assert 'NOT the actual' in rights['license']


def test_pending_entries_fail_closed():
    """Синтетическая pending_license запись имеет битую
    media-ссылку — engine исключит её при prepare."""
    pend = _entry(media_status='pending_license', asset=None,
                  media={'frame': 'cf_pending_x_0'})
    assert event_media.verify_entry_assets(GAME, pend) == \
        ['cf_pending_x_0']


if __name__ == '__main__':
    raise SystemExit(pytest.main([__file__, '-x', '-q']))
