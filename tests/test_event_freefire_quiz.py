"""freefire_quiz — тесты extension-модуля (EVENT EXTENSION CONTRACT v1).

Покрытие без PG/Discord: bundled-каталог и валидатор, строгая
нормализация ответа, чистые хуки make_config/public_payload/
validate_action/compute_outcome/reveal, отсутствие утечки ответа,
гонка первого правильного ответа и PG-каталог (pgserver).
"""
from __future__ import annotations

import json
import random
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from services import event_content, event_types
from services.event_types import freefire_quiz as fq
from services.event_types.spec import ActionContext, InputMode


@pytest.fixture(autouse=True)
def _registered():
    event_types.register(fq.SPEC)
    yield


@pytest.fixture(scope="module")
def catalog() -> dict:
    data = event_content.bundled_catalog("freefire_quiz")
    assert data is not None
    return data


@pytest.fixture(scope="module")
def entries(catalog) -> list[dict]:
    return [e for e in catalog["entries"] if e.get("enabled")]


def _catalog_data() -> dict:
    data = fq.bundled_catalog()
    assert data is not None
    return data


def _entries_data() -> list[dict]:
    return [e for e in _catalog_data()["entries"] if e.get("enabled")]


def _entry(entries, *, category=None, difficulty=None) -> dict:
    pool = entries
    if category:
        pool = [e for e in pool if e.get("category") == category]
    if difficulty:
        pool = [e for e in pool if e.get("difficulty") == difficulty]
    assert pool
    return pool[0]


def _config(entry=None, *, prize=None) -> dict:
    prize = prize or {"type": "coins", "amount": 100}
    if entry is None:
        entry = _entry(_entries_data())
    cfg = fq.make_config(prize, {}, random.Random(0), content=entry)
    assert isinstance(cfg, dict)
    return cfg


def _ctx(cfg, text, *, uid=42, kind="chat", actions=None) -> ActionContext:
    return ActionContext(
        game_id=fq.GAME_ID, event_id="ffq000001", guild_id=1,
        channel_id=200, user_id=uid, kind=kind, action=None,
        text=text, now=time.time(), config=cfg,
        actions=actions or {},
        prize={"type": "coins", "amount": 100}, rng=random.Random(1))


def _cat(entries_: list[dict]) -> dict:
    return {"schema_version": 1, "content_version": "t",
            "locale": "ru", "game": "freefire_quiz",
            "entries": entries_}


def _good_entry(**kw) -> dict:
    e = {
        "id": "ffq_test1",
        "question": "Какой термин скрыт в этом вопросе?",
        "answer": "Ответ",
        "accepted": ["Ответ"],
        "category": "items",
        "difficulty": "easy",
        "enabled": True,
    }
    e.update(kw)
    return e


# ---------------------------------------------------------------- spec

def test_spec_registered_contract(entries):
    spec = event_types.get_spec("freefire_quiz")
    assert spec is fq.SPEC
    assert spec.input_mode == InputMode.CHAT_FIRST_CORRECT
    assert spec.duration == fq.DURATION == 35.0
    assert spec.slowmode is True and spec.item_prize is True
    assert spec.catalog is not None and spec.catalog.locale == "ru"
    assert spec.media is None
    assert event_types.is_extension("freefire_quiz")
    assert "freefire_quiz" in event_types.catalog_game_ids()
    assert event_content.is_catalog_game("freefire_quiz")
    assert "freefire_quiz" in event_content.catalog_games()
    assert event_content.catalog_locale("freefire_quiz") == "ru"


def test_new_type_disabled_by_default():
    assert event_types.eligible_extensions(None, None) == []
    assert event_types.eligible_extensions(
        None, ["freefire_quiz"]) == ["freefire_quiz"]
    assert event_types.eligible_extensions(
        ["freefire_quiz"], ["freefire_quiz"]) == []


# ---------------------------------------------------------------- catalog

def test_bundled_catalog_valid_and_complete(catalog, entries):
    assert catalog["game"] == "freefire_quiz"
    assert catalog["locale"] == "ru"
    assert catalog["content_version"] == fq.bundled_version()
    assert len(entries) >= 400
    stats = fq._catalog_stats(catalog)
    assert stats["entries"] == len(catalog["entries"])
    for cat in fq.CATEGORIES:
        assert stats["by_category"][cat] >= fq.MIN_PER_CATEGORY
    assert set(stats["by_difficulty"]) == set(fq.DIFFICULTIES)
    assert len({e["id"] for e in entries}) == len(entries)
    assert fq.validate_catalog(catalog) == []
    assert event_content.validate_catalog(catalog, "freefire_quiz") == []


def test_catalog_validator_pseudo_single_entry():
    good = _good_entry()
    assert fq.validate_catalog(_cat([good])) == []
    # Provenance необязательна для pseudo-каталога без sources,
    # но если поля есть — они валидируются.
    prov = _good_entry(id="ffq_test2", source_refs=["ffq_source1"],
                       source_version="2024.1", origin="official_api",
                       review_status="official_source_reviewed")
    assert fq.validate_catalog(_cat([prov])) == []
    bad_prov = _good_entry(id="ffq_test3", origin="unknown_origin")
    assert any("origin" in e for e in
               fq.validate_catalog(_cat([bad_prov])))


def test_catalog_validator_rejects_bad_entries():
    cases = [
        (_good_entry(id="bad id!"), "invalid id"),
        (_good_entry(id="y", category="weapons"), "invalid category"),
        (_good_entry(id="z", difficulty="extreme"), "invalid difficulty"),
        (_good_entry(id="w", enabled="yes"), "invalid enabled"),
        (_good_entry(id="v", answer="", accepted=[""]), "invalid answer"),
        (_good_entry(id="u", accepted=[]), "invalid accepted"),
        (_good_entry(id="t", accepted=["Другой"]),
         "accepted[0] must equal answer"),
        (_good_entry(id="s", accepted=["Ответ", "ответ"]),
         "duplicate accepted"),
        (_good_entry(id="r", question="Ответ: Ответ ?"),
         "question contains answer"),
        (_good_entry(id="q", source_refs=["BAD REF!"]),
         "invalid source_refs"),
        (_good_entry(id="p", source_version=""),
         "invalid source_version"),
        (_good_entry(id="o", review_status="unreviewed"),
         "invalid review_status"),
        (_good_entry(id="n", explanation="x" * 601),
         "invalid explanation"),
    ]
    for entry, needle in cases:
        errs = fq.validate_catalog(_cat([entry]))
        assert any(needle in e for e in errs), (needle, errs)


def test_catalog_validator_duplicate_id_and_question():
    a = _good_entry(id="dup1", question="Первый уникальный вопрос?")
    b = _good_entry(id="dup1", question="Второй уникальный вопрос?")
    errs = fq.validate_catalog(_cat([a, b]))
    assert any("duplicate id" in e for e in errs)
    c = _good_entry(id="dup2", question="Одинаковый вопрос?")
    d = _good_entry(id="dup3", question="  Одинаковый   вопрос? ")
    errs2 = fq.validate_catalog(_cat([c, d]))
    assert any("duplicate question" in e for e in errs2)


def test_bundled_strict_provenance(catalog):
    bad = json.loads(json.dumps(catalog))
    e = bad["entries"][0]
    e["source_refs"] = ["ffq_nonexistent_source"]
    assert any("unknown source_refs" in err for err in
               fq.validate_catalog(bad))
    bad2 = json.loads(json.dumps(catalog))
    bad2["entries"][0].pop("source_version")
    assert any("source_version" in err for err in
               fq.validate_catalog(bad2))


# ---------------------------------------------------------------- config/UI

def test_make_config_freezes_entry(entries):
    e = _entry(entries, difficulty="hard")
    cfg = _config(e)
    assert cfg["question"] == e["question"]
    assert cfg["answer"] == e["answer"]
    assert cfg["accepted"] == e["accepted"]
    assert cfg["content_id"] == e["id"]
    assert cfg["content_difficulty"] == "hard"
    assert cfg["content_category"] == e["category"]
    assert cfg["answer_mode"] == "chat"
    old = cfg["accepted"][:]
    e["accepted"].append("changed")
    assert cfg["accepted"] == old


def test_make_config_rejects_missing_or_bad(entries):
    e = _entry(entries)
    assert fq.make_config({}, {}, random.Random(0), content=None) is None
    assert fq.make_config({}, {}, random.Random(0),
                          content={"question": "x"}) is None
    bad = dict(e)
    bad["accepted"] = []
    assert fq.make_config({}, {}, random.Random(0), content=bad) is None
    bad2 = dict(e)
    bad2["accepted"] = ["Не совпадает"]
    assert fq.make_config({}, {}, random.Random(0), content=bad2) is None


def test_public_payload_no_secret_leak(entries):
    e = _entry(entries)
    cfg = _config(e)
    payload = fq.public_payload(cfg, now=time.time(), start_ts=0.0)
    assert payload["puzzle"] == cfg["question"]
    assert fq.CATEGORY_LABELS[e["category"]] in payload["hint"]
    assert payload["rows"] == []
    blob = json.dumps(payload, ensure_ascii=False)
    for secret in (cfg["answer"], "accepted", "source_refs",
                   "source_version", "content_id", "explanation"):
        assert secret not in blob
    assert fq.public_payload({}, now=1.0, start_ts=0.0) == {}


# ---------------------------------------------------------------- answers

def test_normalization_strict():
    assert fq.answer_matches("  Sub-Machine   Gun ",
                             ["Sub-Machine Gun"])
    assert fq.answer_matches("sub–machine gun", ["Sub-Machine Gun"])
    assert fq.answer_matches("гранатомет", ["гранатомёт"])
    assert not fq.answer_matches("Sub Machine Gun", ["Sub-Machine Gun"])
    assert not fq.answer_matches("M1887!", ["M1887"])
    assert not fq.answer_matches("ответ: M1887", ["M1887"])
    assert not fq.answer_matches("M188", ["M1887"])
    assert not fq.answer_matches("", ["M1887"])


def test_validate_action_correct_wins_and_race(entries):
    e = _entry(entries)
    cfg = _config(e)
    text = e["accepted"][0]
    for variant in (text, "  " + text.upper() + "  "):
        v = fq.validate_action(_ctx(cfg, variant, uid=42))
        assert v is not None and v.ok
        assert v.finish == "correct_answer"
        assert v.patch["winner"] == 42
        assert "winner_ts" in v.patch
        assert "winner" in v.must_absent
    # Неверный/не-chat/после победителя — молча None.
    assert fq.validate_action(_ctx(cfg, "неправильный ответ")) is None
    assert fq.validate_action(_ctx(cfg, text, kind="guess")) is None
    assert fq.validate_action(
        _ctx(cfg, text, actions={"winner": 7})) is None


def test_compute_outcome_and_reveal(entries):
    e = _entry(entries)
    cfg = _config(e)
    prize = {"type": "coins", "amount": 250}
    none = fq.compute_outcome(cfg, {}, prize, 1.0)
    assert none["winners"] == [] and none["reason"] == "no_winner"
    out = fq.compute_outcome(cfg, {"winner": 5}, prize, 1.0)
    assert out["winners"] == [5]
    assert out["reason"] == "correct_answer"
    assert out["payout"] == 250
    item = fq.compute_outcome(cfg, {"winner": 5},
                              {"type": "item", "item_id": "x"}, 1.0)
    assert item["winners"] == [5] and item["payout"] is None
    bad = fq.compute_outcome(cfg, {"winner": "x"}, prize, 1.0)
    assert bad["winners"] == [] and bad["reason"] == "bad_winner"
    assert fq.reveal(cfg) == cfg["answer"]
    extra = fq.result_extra(cfg, out)
    assert any("Категория" in x for x in extra)
    assert any("Сложность" in x for x in extra)


# ------------------------------------------------- CoinDrop integration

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


def _session(game, config, prize=None, event_id="ffq000001",
             actions=None, end_in=30.0):
    from cogs import coin_drop
    now = time.time()
    cfg = dict(config)
    cfg.setdefault("started_ts", now - 1.0)
    return coin_drop._EventSession.from_row({
        "event_id": event_id, "guild_id": 1, "channel_id": 200,
        "game_type": game,
        "prize": prize or {"type": "coins", "amount": 100,
                           "item_id": None},
        "config": cfg, "actions": actions or {}, "state": "active",
        "deadline_at": datetime.now(UTC)
        + timedelta(seconds=end_in),
        "close_at": None, "message_id": 999})


def _chat_msg(text, uid=42):
    return SimpleNamespace(
        content=text, edited_at=None,
        created_at=datetime.now(UTC),
        author=SimpleNamespace(id=uid),
        guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=200))


@pytest.mark.asyncio
async def test_chat_first_correct_dispatch(entries, monkeypatch):
    """chat-сообщение → validate_action → patch_actions(must_absent)
    → finish → ровно один grant; неверный ответ молча игнорируется."""
    _no_event_db(monkeypatch)
    e = _entry(entries)
    cfg = _config(e)
    cog = _cog()
    s = _session(fq.GAME_ID, cfg)
    s.message = SimpleNamespace(edit=AsyncMock(), reply=AsyncMock())
    s.published_ts = s.start_ts
    cog._register_session(s)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock(return_value=True)) as patcher, \
         patch("cogs.coin_drop.event_store.finish",
               new=AsyncMock(return_value={"state": "f"})), \
         patch("cogs.coin_drop.grant_event_reward",
               new=AsyncMock(return_value="credited")) as grant:
        await cog._handle_chat_answer(
            _chat_msg(e["accepted"][0], 42), s)
    assert s.actions.get("winner") == 42
    assert s.finished is True
    assert patcher.await_count == 1
    must_absent = patcher.await_args.kwargs.get("must_absent") or []
    assert "winner" in must_absent
    assert grant.await_count == 1
    s2 = _session(fq.GAME_ID, cfg, event_id="ffq000002", actions={})
    s2.message = SimpleNamespace(edit=AsyncMock(), reply=AsyncMock())
    cog._register_session(s2)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as patcher2:
        await cog._handle_chat_answer(_chat_msg("неверно", 43), s2)
    assert patcher2.await_count == 0
    assert s2.finished is False


# ------------------------------------------------------------------ PG

@pytest.mark.asyncio
async def test_freefire_quiz_catalog_pg(tmp_path):
    """PG (pgserver): seed_bundled валидирует каталог через
    spec.catalog, pick выдаёт запись, release освобождает; невалидный
    import отклоняется атомарно."""
    pgserver = pytest.importorskip("pgserver")
    asyncpg = pytest.importorskip("asyncpg")
    from storage.event_content_store import CatalogValidationError, EventContentStore

    srv = pgserver.get_server(str(tmp_path / "pgdata_ffq"))
    pool = await asyncpg.create_pool(srv.get_uri(), min_size=1,
                                     max_size=2)
    try:
        store = EventContentStore(pool)
        await store.ensure_schema()
        bundled = event_content.bundled_entries("freefire_quiz")
        assert len(bundled) >= 400
        res = await store.seed_bundled(
            "freefire_quiz", bundled,
            event_content.bundled_version("freefire_quiz"))
        assert res["inserted"] == len(bundled)
        picked = await store.pick(
            "freefire_quiz", guild_id="g1", event_id="ev1",
            rng=random.Random(3))
        assert picked is not None
        assert picked["question"] and picked["answer"]
        assert isinstance(picked["accepted"], list) and picked["accepted"]
        await store.release_event("ev1")
        bad = {"id": "ffq_bad", "enabled": True, "difficulty": "easy",
               "category": "items", "question": "Какой предмет?",
               "answer": "X", "accepted": ["Y"]}
        with pytest.raises(CatalogValidationError):
            await store.import_catalog("freefire_quiz", [bad],
                                       source="test", replace=False)
    finally:
        await pool.close()
