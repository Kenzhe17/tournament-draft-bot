"""Тесты extension-модуля anime_frame (EVENT EXTENSION CONTRACT v1).

Покрытие: регистрация GameSpec, чистота хуков, chat_first_correct
роутинг, секреты не утекают в public_payload, catalog/media
spec, fail-closed поведение pending-записей.
"""
from __future__ import annotations

import json
import random
import time
from pathlib import Path

import pytest

from services import event_media, event_types
from services.event_types import anime_frame as af
from services.event_types import ActionContext, ActionVerdict

GAME = 'anime_frame'
CATALOG = (Path(__file__).resolve().parents[1]
           / 'content' / 'events' / 'anime_frame.json')


@pytest.fixture(autouse=True)
def _registry():
    # reset_for_tests чистит реестр, но discover() не
    # переисполняет уже импортированные модули — регистрируем
    # SPEC напрямую (register идемпотентен после reset).
    from services.event_types import anime_frame as _mod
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
    e = next(x for x in data['entries']
             if x['media_status'] == 'fixture_ready')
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
    assert spec.duration == af.DURATION == 30.0
    assert spec.catalog is not None and spec.media is not None
    assert spec.ui.title == af.TITLE
    assert GAME in event_types.catalog_game_ids()
    assert GAME in event_types.media_game_ids()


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
    # снимок: мутация записи не трогает config
    entry['accepted'].append('HACK')
    assert 'HACK' not in cfg['accepted']


def test_make_config_pending_entry_keeps_ref():
    """pending-запись тоже получает media-ref — он битый,
    и engine исключит тип на verify_config_assets."""
    spec = _spec()
    data = _catalog()
    pend = next(x for x in data['entries']
                if x['media_status'] == 'pending_license')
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
                                     cfg['work_id']]:
        assert secret not in blob
    assert 'puzzle' in payload
    wrapped = event_types.spec_public_payload(spec, cfg)
    assert wrapped == payload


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
    # Регистр/пробелы — тоже верно.
    v2 = spec.validate_action(
        _ctx(spec, cfg, text='  ' + good.upper() + ' '))
    assert v2 is not None and v2.ok
    # Неверный/пустой/не-чат — молча.
    assert spec.validate_action(
        _ctx(spec, cfg, text='не то')) is None
    assert spec.validate_action(_ctx(spec, cfg, text='')) is None
    assert spec.validate_action(
        _ctx(spec, cfg, kind='button', text=good)) is None
    # Уже есть победитель — игнор.
    assert spec.validate_action(
        _ctx(spec, cfg, text=good,
             actions={'winner': 3})) is None


# ---------------------------------------------------- compute_outcome

def test_compute_outcome():
    spec = _spec()
    prize = {'type': 'coins', 'amount': 120}
    out = spec.compute_outcome({}, {'winner': 7}, prize, time.time())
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
    assert spec.reveal(cfg) == f"Ответ: {cfg['answer']}"
    extra = spec.result_extra(cfg, {})
    assert extra and cfg['explanation'].split('.')[0] in extra[-1]


# ------------------------------------------------------------- catalog

def test_catalog_spec_bundled_and_validate():
    spec = _spec()
    bundled = spec.catalog.bundled()
    assert bundled is not None
    assert bundled['game'] == GAME
    assert len(bundled['entries']) == 150
    assert spec.catalog.validate(bundled) == []
    assert spec.catalog.bundled_version()
    # pseudo-каталог как у event_content_store (без media_policy).
    pseudo = {'schema_version': 1, 'content_version': 'x',
              'locale': 'ru', 'game': GAME,
              'entries': bundled['entries'][:10]}
    assert spec.catalog.validate(pseudo) == []


def test_catalog_unique_answers_across_works():
    data = _catalog()
    seen = {}
    for e in data['entries']:
        na = af.normalize(e['answer'])
        assert na not in seen or seen[na] == e['work_id']
        seen[na] = e['work_id']


# ---------------------------------------------------------------- media

def test_media_manifest_and_resolve():
    spec = _spec()
    manifest = event_media.bundled_manifest(GAME)
    assert manifest is not None
    assert manifest['game'] == GAME
    assets = event_media.manifest_assets(manifest)
    assert len(assets) == 32  # fixture PNG
    entry = _entry()
    aid = entry['media']['frame']
    ref = event_media.resolve(GAME, aid)
    assert ref is not None and ref.mime == 'image/png'
    assert event_media.verify_entry_assets(GAME, entry) == []


def test_pending_entries_fail_closed():
    """Все pending_license записи имеют битые media-ссылки —
    engine исключит их при prepare."""
    data = _catalog()
    pending = [e for e in data['entries']
               if e['media_status'] == 'pending_license']
    assert pending
    for e in pending:
        bad = event_media.verify_entry_assets(GAME, e)
        assert bad == [e['media']['frame']]


def test_eligible_extensions_gated():
    """Тип не выбирается без per-guild rollout."""
    assert GAME not in event_types.eligible_extensions(
        disabled=[], enabled_types=[])
    assert GAME in event_types.eligible_extensions(
        disabled=[], enabled_types=[GAME])
    assert GAME not in event_types.eligible_extensions(
        disabled=[GAME], enabled_types=[GAME])


if __name__ == '__main__':
    raise SystemExit(pytest.main([__file__, '-x', '-q']))
