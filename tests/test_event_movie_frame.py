"""movie_frame — contract tests (EVENT EXTENSION CONTRACT v1).

Покрытие: чистые spec-хуки (make_config/public_payload/
validate_action/compute_outcome/reveal/result_extra), строгая
каталожная валидация (год в prompt, accepted[0]=answer,film_key,
media-asset refs), fail-closed media через event_media и
dispatch CoinDropCog для chat_first_correct.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

import services.event_types.movie_frame as mf
from services import event_content, event_media, event_types
from services.event_types import InputMode

# ------------------------------------------------------------ fixtures

@pytest.fixture(autouse=True)
def _register():
    event_types.register(mf.SPEC)
    yield
    event_types.reset_for_tests()


def make_entry(**over):
    e = {
        "id": "mf_" + "a" * 16,
        "film_key": "film_" + "b" * 16,
        "answer": "Тестовый фильм",
        "accepted": ["Тестовый фильм", "Test Film"],
        "prompt": "Кадр из фильма 1951 года. Жанр: Драма. "
                  "Назовите фильм.",
        "original_title": "Test Film",
        "year": 1951,
        "genre": "drama",
        "category": mf.GENRE_LABELS["drama"],
        "difficulty": "medium",
        "enabled": True,
        "explanation": "Тестовый фильм (1951), Драма.",
        "source_label": "Wikimedia Commons",
        "license_label": "Public domain",
        "credit": "Wikimedia Commons contributor",
        "media": {"frame": "frame_abc123"},
    }
    e.update(over)
    return e


def make_catalog(entries=None):
    return {
        "schema_version": 1,
        "content_version": "test",
        "game": mf.GAME_ID,
        "locale": mf.LOCALE,
        "entries": entries if entries is not None else [make_entry()],
    }


def make_config(**over):
    entry = make_entry(**{k: v for k, v in over.items()
                          if k in make_entry()})
    cfg = mf.make_config(
        {"type": "coins", "amount": 100, "item_id": None},
        {}, __import__("random").Random(1), content=entry)
    cfg.update({k: v for k, v in over.items() if k not in make_entry()})
    return cfg


def ctx_for(text, config=None, actions=None, uid=7, kind="chat"):
    return mf.ActionContext(
        game_id=mf.GAME_ID, event_id="ee000001", guild_id=1,
        channel_id=200, user_id=uid, kind=kind, action=None,
        text=text, now=time.time(),
        config=config or make_config(), actions=actions or {},
        prize={"type": "coins", "amount": 100, "item_id": None},
        rng=__import__("random").Random(1))


# ------------------------------------------------------------- answers

@pytest.mark.parametrize("raw,expected", [
    ("  ТЕСТОВЫЙ   ФИЛЬМ!!! ", "тестовый фильм"),
    ("Крёстный-отец", "крестный отец"),
    ("Ocean's Eleven", "oceans eleven"),
    ("Plan 9 from Outer Space", "plan 9 from outer space"),
    ("Attack of the 50 Foot Woman", "attack of the 50 foot woman"),
    ("7th Heaven", "7th heaven"),
])
def test_normalize(raw, expected):
    assert mf.normalize(raw) == expected


def test_answer_matches_exact_aliases_no_fuzzy():
    cfg = make_config()
    assert mf.answer_matches(" тестовый  фильм ", cfg["accepted"])
    assert mf.answer_matches("TEST FILM", cfg["accepted"])
    assert not mf.answer_matches("тестовый", cfg["accepted"])
    assert not mf.answer_matches("другой фильм", cfg["accepted"])
    # Title+year is not an alias: the year is already in the prompt.
    assert not mf.answer_matches("Test Film 1951", cfg["accepted"])
    assert not mf.answer_matches("Test", cfg["accepted"])


def test_latin_cyrillic_not_conflated():
    assert not mf.answer_matches("Тест Филм", ["Test Film"])
    assert not mf.answer_matches("Test Film", ["Тестовый фильм"])


# ------------------------------------------------------------ config/UI

def test_make_config_requires_catalog_entry_and_media():
    with pytest.raises((TypeError, ValueError)):
        mf.make_config({}, {}, __import__("random").Random(1))
    with pytest.raises(ValueError):
        mf.make_config({}, {}, __import__("random").Random(1),
                       content={"id": "x"})
    with pytest.raises(ValueError):
        mf.make_config({}, {}, __import__("random").Random(1),
                       content=make_entry(media={}))
    cfg = make_config()
    assert cfg["media"] == {"frame": "frame_abc123"}
    assert cfg["answer"] == "Тестовый фильм"
    assert cfg["accepted"][0] == "Тестовый фильм"


def test_public_payload_hides_secrets_and_media_ids():
    cfg = make_config()
    pub = mf.public_payload(cfg, now=time.time(), start_ts=time.time())
    blob = json.dumps(pub, ensure_ascii=False)
    for secret in ("Тестовый фильм", "Test Film", "accepted", "answer",
                   "source_label", "license_label", "credit",
                   "original_title", "frame_abc123", "media"):
        assert secret not in blob
    assert pub["puzzle"] == cfg["prompt"]
    assert "кадр" in pub["hint"].lower()


def test_spec_shape_rollout_safe():
    assert mf.SPEC.game_id == "movie_frame"
    assert mf.SPEC.input_mode == InputMode.CHAT_FIRST_CORRECT
    assert mf.SPEC.duration == 30.0
    assert mf.SPEC.slowmode is True
    assert mf.SPEC.catalog is mf.CATALOG
    assert mf.SPEC.media is not None
    assert mf.SPEC.media.manifest == \
        "content/events/media/movie_frame/manifest.json"
    assert mf.SPEC.item_prize is True


# --------------------------------------------------------- validate_action

def test_validate_action_first_correct_wins():
    cfg = make_config()
    v = mf.validate_action(ctx_for("test film", config=cfg, uid=42))
    assert v is not None and v.ok
    assert v.patch["winner"] == 42
    assert v.finish == "correct_answer"
    assert "winner" in v.must_absent


def test_validate_action_wrong_and_non_chat_ignored():
    cfg = make_config()
    assert mf.validate_action(ctx_for("не то", config=cfg)) is None
    assert mf.validate_action(
        ctx_for("test film", config=cfg, kind="button")) is None
    assert mf.validate_action(
        ctx_for("test film", config=cfg, kind="guess")) is None


def test_validate_action_second_correct_loses():
    cfg = make_config()
    v = mf.validate_action(ctx_for(
        "test film", config=cfg, uid=1,
        actions={"winner": 9, "winner_ts": 1.0}))
    assert v is None


# ---------------------------------------------------------- compute/reveal

def test_compute_outcome_winner_timeout_item():
    cfg = make_config()
    out = mf.compute_outcome(
        cfg, {"winner": 5, "winner_ts": 1.0},
        {"type": "coins", "amount": 250, "item_id": None}, 10.0)
    assert out["winners"] == [5]
    assert out["reason"] == "correct_answer"
    assert out["payout"] == 250
    out_item = mf.compute_outcome(
        cfg, {"winner": 5}, {"type": "item", "amount": 0,
                             "item_id": "x"}, 10.0)
    assert out_item["payout"] is None
    out_none = mf.compute_outcome(cfg, {}, {"type": "coins",
                                            "amount": 100}, 10.0)
    assert out_none["winners"] == [] and out_none["reason"] == "no_winner"


def test_reveal_and_result_extra_after_finish_only():
    cfg = make_config()
    rev = mf.reveal(cfg)
    assert rev == "Тестовый фильм (1951) — Test Film"
    assert mf.reveal({"answer": "Only", "year": 2001,
                      "original_title": "Only"}) == "Only (2001)"
    assert mf.reveal({}) is None
    extra = mf.result_extra(cfg, {})
    assert extra == [
        "Источник кадра: Wikimedia Commons",
        "Лицензия: Public domain",
        "Кредит: Wikimedia Commons contributor"]
    assert mf.result_extra({}, {}) == []


# ------------------------------------------------------------ catalog

def test_validate_catalog_minimal_valid():
    assert mf.validate_catalog(make_catalog()) == []


@pytest.mark.parametrize("mutate", [
    lambda e: e.update({"id": "bad"}),
    lambda e: e.update({"enabled": "yes"}),
    lambda e: e.update({"difficulty": "extreme"}),
    lambda e: e.update({"genre": "western",
                        "category": mf.GENRE_LABELS["drama"]}),
    lambda e: e.update({"year": "1951"}),
    lambda e: e.update({"year": 1800}),
    lambda e: e.update({"prompt": "Кадр из фильма 1951 года. "
                                 "Назовите Тестовый фильм."}),
    lambda e: e.update({"prompt": "Кадр из фильма 1950 года. "
                                 "Жанр: Драма. Назовите фильм."}),
    lambda e: e.update({"accepted": ["Other", "Test Film"]}),
    lambda e: e.update({"accepted": ["Test Film", "Test Film"]}),
    lambda e: e.update({"media": {}}),
    lambda e: e.update({"media": {"frame": "BAD ID"}}),
    lambda e: e.update({"explanation": "unsafe <@everyone>"}),
    lambda e: e.update({"source_label": ""}),
])
def test_validate_catalog_rejects_bad_entries(mutate):
    e = make_entry()
    mutate(e)
    errors = mf.validate_catalog(make_catalog([e]))
    assert errors


def test_validate_catalog_film_key_and_media_duplicates():
    e1 = make_entry()
    e2 = make_entry(id="mf_" + "c" * 16, film_key=e1["film_key"],
                    answer="Другой ответ")
    errors = mf.validate_catalog(make_catalog([e1, e2]))
    assert any("film_key metadata mismatch" in x for x in errors)

    a = make_entry(id="mf_" + "d" * 16,
                   film_key="film_" + "1" * 16,
                   media={"frame": "frame_same"})
    b = make_entry(id="mf_" + "e" * 16,
                   film_key="film_" + "2" * 16,
                   media={"frame": "frame_same"})
    errors = mf.validate_catalog(make_catalog([a, b]))
    assert any("duplicate media asset" in x for x in errors)


def test_event_content_dispatch_uses_spec_catalog():
    assert event_content.is_catalog_game(mf.GAME_ID)
    assert mf.GAME_ID in event_content.catalog_games()
    assert event_content.catalog_locale(mf.GAME_ID) == "ru"
    assert event_content.validate_catalog(make_catalog(), mf.GAME_ID) == []
    bad = make_catalog([make_entry(id="bad")])
    assert event_content.validate_catalog(bad, mf.GAME_ID)


def test_bundled_catalog_contract_and_media_ready():
    data = mf.bundled_catalog()
    assert data is not None, "content/events/movie_frame.json missing/invalid"
    assert mf.validate_catalog(data) == []
    stats = mf.catalog_stats(data)
    assert stats["tasks"] >= mf.MIN_TASKS
    assert stats["films"] >= mf.MIN_FILMS
    # Every referenced frame asset must resolve fail-closed.
    bad = []
    for e in data["entries"]:
        bad.extend(event_media.verify_entry_assets(mf.GAME_ID, e))
    assert bad == []
    manifest = event_media.bundled_manifest(mf.GAME_ID)
    assert manifest is not None
    assert manifest["game"] == mf.GAME_ID


# --------------------------------------------------------- cog dispatch

def _no_event_db(monkeypatch):
    from cogs import coin_drop
    monkeypatch.setattr(coin_drop.event_store, "get",
                        AsyncMock(return_value=None))

    def _fake_settle(eid, res):
        payload = res({}) if callable(res) else res
        outcome = (payload.get("outcome")
                   if isinstance(payload, dict)
                   and "outcome" in payload else payload)
        return {"event_id": eid, "state": "settling",
                "result": {"outcome": outcome}}
    monkeypatch.setattr(coin_drop.event_store, "settle",
                        AsyncMock(side_effect=_fake_settle))
    monkeypatch.setattr(coin_drop.event_store, "mark_card_edit",
                        AsyncMock())
    monkeypatch.setattr(coin_drop.event_store, "mark_started",
                        AsyncMock())
    monkeypatch.setattr(coin_drop.event_store,
                        "ensure_channel_state", AsyncMock())


def _cog():
    from cogs import coin_drop
    cog = coin_drop.CoinDropCog(bot=SimpleNamespace(
        loop=None, get_guild=lambda g: None))
    cog._content_store_obj = SimpleNamespace(
        release_event=AsyncMock(), pick=AsyncMock(return_value=None),
        ensure_schema=AsyncMock(), seed_bundled=AsyncMock())
    return cog


def _session(config, actions=None):
    from cogs import coin_drop
    now = time.time()
    cfg = dict(config)
    cfg.setdefault("started_ts", now - 1.0)
    cfg.setdefault("answer_mode", "chat")
    return coin_drop._EventSession.from_row({
        "event_id": "ee000001", "guild_id": 1, "channel_id": 200,
        "game_type": mf.GAME_ID,
        "prize": {"type": "coins", "amount": 100, "item_id": None},
        "config": cfg, "actions": actions or {}, "state": "active",
        "deadline_at": datetime.now(UTC)
        + timedelta(seconds=30),
        "close_at": None, "message_id": 999})


def _msg_obj(uid, text):
    return SimpleNamespace(
        author=SimpleNamespace(id=uid), content=text,
        edited_at=None,
        created_at=datetime.now(UTC))


@pytest.mark.asyncio
async def test_chat_first_correct_dispatch(monkeypatch):
    _no_event_db(monkeypatch)
    cog = _cog()
    s = _session(make_config())
    s.message = SimpleNamespace(
        id=999, edit=AsyncMock(), reply=AsyncMock(),
        guild=SimpleNamespace(id=1),
        channel=SimpleNamespace(id=200))
    s.published_ts = time.time() - 1
    cog._register_session(s)

    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock(return_value=True)) as pa, \
         patch("cogs.coin_drop.event_store.finish",
               new=AsyncMock(return_value={"state": "f"})), \
         patch("cogs.coin_drop.grant_event_reward",
               new=AsyncMock(return_value="credited")) as grant, \
         patch.object(cog, "_restore_event_slowmode",
                      new=AsyncMock()), \
         patch.object(cog, "_announce_chat_result",
                      new=AsyncMock()):
        await cog._handle_chat_answer(_msg_obj(1, "не то"), s)
        assert pa.await_count == 0
        await cog._handle_chat_answer(_msg_obj(2, "Test Film"), s)
    assert pa.await_count == 1
    patch_arg = pa.await_args.args[1]
    assert patch_arg["winner"] == 2
    assert s.actions.get("winner") == 2
    assert grant.await_count == 1
    assert s.finished is True


@pytest.mark.asyncio
async def test_chat_answer_after_winner_is_rejected(monkeypatch):
    _no_event_db(monkeypatch)
    cog = _cog()
    s = _session(make_config(),
                 actions={"winner": 3, "winner_ts": time.time()})
    s.message = SimpleNamespace(
        id=999, edit=AsyncMock(), reply=AsyncMock(),
        guild=SimpleNamespace(id=1),
        channel=SimpleNamespace(id=200))
    s.published_ts = time.time() - 1
    cog._register_session(s)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock(return_value=True)) as pa:
        await cog._handle_chat_answer(_msg_obj(4, "Test Film"), s)
    pa.assert_not_awaited()
