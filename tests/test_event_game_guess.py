"""Тесты extension-модуля game_guess (EVENT EXTENSION CONTRACT v1).

Покрытие: регистрация GameSpec, чистота хуков, chat_first_correct
роутинг, секреты не утекают в public_payload, catalog spec
(200+ заданий / 100+ игр), fail-closed поведение и rollout-gate.
"""
from __future__ import annotations

import json
import random
import time
from pathlib import Path

import pytest

from services import event_media, event_types
from services.event_types import game_guess as gg
from services.event_types import ActionContext, ActionVerdict

GAME = "game_guess"
CATALOG = (Path(__file__).resolve().parents[1]
           / "content" / "events" / "game_guess.json")


@pytest.fixture(autouse=True)
def _registry():
    # reset_for_tests чистит реестр, но discover() не
    # переисполняет уже импортированные модули — регистрируем
    # SPEC напрямую (register идемпотентен после reset).
    event_types.reset_for_tests()
    try:
        event_types.register(gg.SPEC)
    except ValueError:
        pass
    yield
    event_types.reset_for_tests()


def _spec():
    spec = event_types.get_spec(GAME)
    assert spec is not None
    return spec


def _catalog():
    return json.loads(CATALOG.read_text(encoding="utf-8"))


def _entry(**kw):
    data = _catalog()
    e = next(x for x in data["entries"] if x.get("enabled") is True)
    e.update(kw)
    return e


def _ctx(spec, config, *, kind="chat", text=None, user_id=7,
         actions=None):
    return ActionContext(
        game_id=GAME, event_id="ev000001", guild_id=1,
        channel_id=2, user_id=user_id, kind=kind,
        action=None, text=text, now=time.time(),
        config=config, actions=actions or {},
        prize={"type": "coins", "amount": 100, "item_id": None,
               "label": "100 монет"},
        rng=random.Random(0))


# ------------------------------------------------------------- spec

def test_spec_registered_and_valid():
    spec = _spec()
    assert spec.game_id == GAME
    assert spec.input_mode == event_types.InputMode.CHAT_FIRST_CORRECT
    assert spec.slowmode is True
    assert spec.duration == gg.DURATION == 30.0
    assert spec.catalog is not None
    assert spec.media is None  # text-only prompts, no bundled media
    assert spec.ui.title == gg.TITLE
    assert GAME in event_types.catalog_game_ids()
    assert GAME not in event_types.media_game_ids()


def test_registry_discover_imports_game_guess():
    event_types.reset_for_tests()
    event_types.discover()
    spec = event_types.get_spec(GAME)
    assert spec is not None and spec.game_id == GAME
    event_types.reset_for_tests()
    event_types.register(gg.SPEC)


# ------------------------------------------------------- make_config

def test_make_config_snapshot_and_media_empty():
    spec = _spec()
    entry = _entry()
    cfg = spec.make_config(
        {"type": "coins", "amount": 50}, {}, random.Random(1),
        content=entry)
    assert cfg is not None
    assert cfg["answer"] == entry["answer"]
    assert cfg["accepted"] == entry["accepted"]
    assert cfg["prompt"] == entry["prompt"]
    assert cfg["content_id"] == entry["id"]
    assert cfg["game_key"] == entry["game_key"]
    assert cfg["media"] == {}
    # снимок: мутация записи не трогает config
    entry["accepted"].append("HACK")
    assert "HACK" not in cfg["accepted"]


def test_make_config_fail_closed_on_bad_entry():
    spec = _spec()
    assert spec.make_config({}, {}, random.Random(1), content=None) is None
    assert spec.make_config({}, {}, random.Random(1), content={}) is None
    assert spec.make_config(
        {}, {}, random.Random(1),
        content={"answer": "X", "accepted": ["X"]}) is None
    assert spec.make_config(
        {}, {}, random.Random(1),
        content={"answer": "X", "accepted": ["X"], "prompt": ""}) is None


# -------------------------------------------------- public_payload

def test_public_payload_no_secrets():
    spec = _spec()
    entry = _entry()
    cfg = spec.make_config({}, {}, random.Random(1), content=entry)
    payload = spec.public_payload(cfg, now=time.time())
    blob = json.dumps(payload, ensure_ascii=False)
    for secret in cfg["accepted"] + [cfg["answer"], cfg["game_key"]]:
        assert secret not in blob
    assert payload["puzzle"] == entry["prompt"]
    assert "answer_keys" not in payload
    wrapped = event_types.spec_public_payload(spec, cfg)
    assert wrapped == payload


# ---------------------------------------------------- validate_action

def test_validate_action_correct_and_wrong():
    spec = _spec()
    entry = _entry()
    cfg = spec.make_config({}, {}, random.Random(1), content=entry)
    good = entry["accepted"][0]
    v = spec.validate_action(_ctx(spec, cfg, text=good))
    assert isinstance(v, ActionVerdict) and v.ok
    assert v.finish == "correct_answer"
    assert v.patch["winner"] == 7
    assert "winner" in v.must_absent  # first-correct гард
    assert v.refresh is False
    # Регистр/пробелы — тоже верно.
    v2 = spec.validate_action(
        _ctx(spec, cfg, text="  " + good.upper() + " "))
    assert v2 is not None and v2.ok
    # Неверный/пустой/не-чат — молча.
    assert spec.validate_action(_ctx(spec, cfg, text="не то")) is None
    assert spec.validate_action(_ctx(spec, cfg, text="")) is None
    assert spec.validate_action(
        _ctx(spec, cfg, kind="button", text=good)) is None
    # Уже есть победитель — игнор.
    assert spec.validate_action(
        _ctx(spec, cfg, text=good,
             actions={"winner": 3})) is None


def test_validate_action_alias_match():
    spec = _spec()
    data = _catalog()
    entry = next(e for e in data["entries"]
                 if len(e.get("accepted") or []) > 2)
    cfg = spec.make_config({}, {}, random.Random(1), content=entry)
    alias = entry["accepted"][-1]
    assert gg.answer_matches(alias, cfg["accepted"])
    v = spec.validate_action(_ctx(spec, cfg, text=alias))
    assert v is not None and v.ok and v.finish == "correct_answer"


def test_validate_action_no_answer_keys_fallback():
    spec = _spec()
    cfg = spec.make_config({}, {}, random.Random(1), content=_entry())
    del cfg["answer_keys"]
    entry_answer = cfg["accepted"][0]
    v = spec.validate_action(_ctx(spec, cfg, text=entry_answer))
    assert v is not None and v.ok


# ---------------------------------------------------- compute_outcome

def test_compute_outcome():
    spec = _spec()
    prize = {"type": "coins", "amount": 120}
    out = spec.compute_outcome({}, {"winner": 7}, prize, time.time())
    assert out["winners"] == [7]
    assert out["reason"] == "correct_answer"
    assert out["payout"] == 120
    out2 = spec.compute_outcome({}, {}, prize, time.time())
    assert out2["winners"] == [] and out2["payout"] is None
    item = spec.compute_outcome(
        {}, {"winner": "9"}, {"type": "item", "amount": 1},
        time.time())
    assert item["payout"] is None and item["winners"] == [9]
    bad = spec.compute_outcome({}, {"winner": "x"}, prize, time.time())
    assert bad["winners"] == []


def test_reveal_and_result_extra():
    spec = _spec()
    cfg = spec.make_config({}, {}, random.Random(1), content=_entry())
    rev = spec.reveal(cfg)
    assert rev and cfg["answer"] in rev
    extra = spec.result_extra(cfg, {})
    assert extra
    assert any(str(r).startswith("Источники:") for r in extra)


# ------------------------------------------------------------- catalog

def test_catalog_spec_bundled_and_validate():
    spec = _spec()
    bundled = spec.catalog.bundled()
    assert bundled is not None
    assert bundled["game"] == GAME
    assert len(bundled["entries"]) >= gg.MIN_TASKS
    assert spec.catalog.validate(bundled) == []
    assert spec.catalog.bundled_version()
    # pseudo-каталог как у event_content_store (без source_note).
    pseudo = {"schema_version": 1, "content_version": "x",
              "locale": "ru", "game": GAME,
              "entries": bundled["entries"][:20]}
    assert spec.catalog.validate(pseudo) == []


def test_catalog_targets_and_uniqueness():
    data = _catalog()
    stats = gg.catalog_stats(data)
    assert stats["tasks"] >= 200
    assert stats["games"] >= 100
    # уникальные game_key и canonical answer
    keys = [e["game_key"] for e in data["entries"]]
    answers = {gg.normalize(e["answer"]) for e in data["entries"]}
    assert len(keys) == len(set(keys))
    assert len(answers) == len(data["entries"])
    # prompt не содержит answer/accepted (validator уже проверяет,
    # здесь — явная регрессия на утечку)
    for e in data["entries"]:
        np = gg.normalize(e["prompt"])
        for a in e["accepted"]:
            assert gg.normalize(a) not in np


def test_catalog_no_media_required():
    data = _catalog()
    for e in data["entries"]:
        assert "media" not in e or not e.get("media")


# ---------------------------------------------------------------- media

def test_config_media_empty_verifies_clean():
    spec = _spec()
    entry = _entry()
    cfg = spec.make_config({}, {}, random.Random(1), content=entry)
    assert event_media.verify_config_assets(GAME, cfg, entry) == []


# ------------------------------------------------------------- rollout

def test_eligible_extensions_gated():
    """Тип не выбирается без per-guild rollout."""
    assert GAME not in event_types.eligible_extensions(
        disabled=[], enabled_types=[])
    assert GAME in event_types.eligible_extensions(
        disabled=[], enabled_types=[GAME])
    assert GAME not in event_types.eligible_extensions(
        disabled=[GAME], enabled_types=[GAME])


def test_attempt_shaped():
    assert gg.attempt_shaped("Minecraft")
    assert gg.attempt_shaped("A" * 200)
    assert not gg.attempt_shaped("")
    assert not gg.attempt_shaped("x" * 201)


# ---------------------------------------------------------------- PG

@pytest.mark.asyncio
async def test_game_guess_catalog_pg_pick_release(tmp_path):
    """PG event_content_store: bundled game_guess импортируется,
    pick резервирует, release освобождает — без повторов."""
    pgserver = pytest.importorskip("pgserver")
    asyncpg = pytest.importorskip("asyncpg")
    from storage.event_content_store import EventContentStore

    srv = pgserver.get_server(str(tmp_path / "pgdata_gg"))
    pool = await asyncpg.create_pool(srv.get_uri(), min_size=1, max_size=2)
    try:
        store = EventContentStore(pool)
        await store.ensure_schema()
        entries = [dict(e) for e in _catalog()["entries"]]
        await store.import_entries(GAME, entries, version="gg-test",
                                    replace=True)
        rng = random.Random(7)
        picked = []
        for i in range(3):
            e = await store.pick(GAME, guild_id="gg_g", event_id=f"gge{i}",
                                 rng=rng)
            assert e is not None and e["id"] not in picked
            picked.append(e["id"])
        for i in range(3):
            await store.release_event(f"gge{i}")
        e = await store.pick(GAME, guild_id="gg_g", event_id="ggeX",
                             rng=rng)
        assert e is not None
        await store.release_event("ggeX")
    finally:
        await pool.close()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-x", "-q"]))
