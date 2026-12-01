"""plot_guess — тесты extension-модуля (EVENT EXTENSION CONTRACT v1).

Покрытие без PG/Discord: bundled-каталог и валидатор, строгая
нормализация ответа, чистые хуки make_config/public_payload/
validate_action/compute_outcome/reveal, отсутствие утечки ответа,
гонка первого правильного ответа и PG-каталог (pgserver).
Каталог — 30 заданий KZ-аудитории: 18 easy / 9 medium / 3 hard,
5 медиатипов (film/series/anime/cartoon/game).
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
from services.event_types import plot_guess as pg
from services.event_types.spec import ActionContext, InputMode


@pytest.fixture(autouse=True)
def _registered():
    event_types.register(pg.SPEC)
    yield


@pytest.fixture(scope="module")
def catalog() -> dict:
    data = event_content.bundled_catalog("plot_guess")
    assert data is not None
    return data


@pytest.fixture(scope="module")
def entries(catalog) -> list[dict]:
    return [e for e in catalog["entries"] if e.get("enabled")]


def _catalog_data() -> dict:
    data = pg.bundled_catalog()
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
    cfg = pg.make_config(prize, {}, random.Random(0), content=entry)
    assert isinstance(cfg, dict)
    return cfg


def _ctx(cfg, text, *, uid=42, kind="chat", actions=None) -> ActionContext:
    return ActionContext(
        game_id=pg.GAME_ID, event_id="pgx000001", guild_id=1,
        channel_id=200, user_id=uid, kind=kind, action=None,
        text=text, now=time.time(), config=cfg,
        actions=actions or {},
        prize={"type": "coins", "amount": 100}, rng=random.Random(1))


def _cat(entries_: list[dict]) -> dict:
    return {"schema_version": 1, "content_version": "t",
            "locale": "ru", "game": "plot_guess",
            "entries": entries_}


def _good_entry(**kw) -> dict:
    e = {
        "id": "pg_test1",
        "work_id": "work_test1",
        "question": "Одинокий герой отправляется в опасное путешествие?",
        "answer": "Ответ",
        "accepted": ["Ответ"],
        "category": "film",
        "difficulty": "easy",
        "enabled": True,
    }
    e.update(kw)
    return e


# ---------------------------------------------------------------- spec

def test_spec_registered_contract(entries):
    spec = event_types.get_spec("plot_guess")
    assert spec is pg.SPEC
    assert spec.input_mode == InputMode.CHAT_FIRST_CORRECT
    assert spec.duration == pg.DURATION == 35.0
    assert spec.slowmode is True and spec.item_prize is True
    assert spec.catalog is not None and spec.catalog.locale == "ru"
    assert spec.media is None
    assert event_types.is_extension("plot_guess")
    assert "plot_guess" in event_types.catalog_game_ids()
    assert event_content.is_catalog_game("plot_guess")
    assert "plot_guess" in event_content.catalog_games()
    assert event_content.catalog_locale("plot_guess") == "ru"


def test_new_type_disabled_by_default():
    assert event_types.eligible_extensions(None, None) == []
    assert event_types.eligible_extensions(
        None, ["plot_guess"]) == ["plot_guess"]
    assert event_types.eligible_extensions(
        ["plot_guess"], ["plot_guess"]) == []


# ---------------------------------------------------------------- catalog

def test_bundled_catalog_valid_and_complete(catalog, entries):
    assert catalog["game"] == "plot_guess"
    assert catalog["locale"] == "ru"
    assert catalog["content_version"] == pg.bundled_version()
    assert len(entries) == pg.MIN_ENTRIES == 30
    stats = pg._catalog_stats(catalog)
    assert stats["entries"] == len(catalog["entries"])
    for cat in pg.CATEGORIES:
        assert stats["by_category"][cat] >= 3
    for d, q in pg.DIFFICULTY_QUOTA.items():
        assert stats["by_difficulty"][d] == q
    assert len({e["id"] for e in entries}) == len(entries)
    assert len({e["work_id"] for e in entries}) == len(entries)
    assert pg.validate_catalog(catalog) == []
    assert event_content.validate_catalog(catalog, "plot_guess") == []


def test_catalog_validator_pseudo_single_entry():
    good = _good_entry()
    assert pg.validate_catalog(_cat([good])) == []
    prov = _good_entry(id="pg_test2", work_id="work_test2",
                       source_refs=["src1"], source_version="2024.1",
                       origin="official_api",
                       review_status="official_source_reviewed")
    assert pg.validate_catalog(_cat([prov])) == []
    bad_prov = _good_entry(id="pg_test3", work_id="work_test3",
                           origin="unknown_origin")
    assert any("origin" in e for e in
               pg.validate_catalog(_cat([bad_prov])))


def test_catalog_validator_rejects_bad_entries():
    cases = [
        (_good_entry(id="bad id!", work_id="w1"), "invalid id"),
        (_good_entry(id="y", work_id="w2", category="book"),
         "invalid category"),
        (_good_entry(id="z", work_id="w3", difficulty="extreme"),
         "invalid difficulty"),
        (_good_entry(id="w", work_id="w4", enabled="yes"),
         "invalid enabled"),
        (_good_entry(id="v", work_id="w5", answer="", accepted=[""]),
         "invalid answer"),
        (_good_entry(id="u", work_id="w6", accepted=[]),
         "invalid accepted"),
        (_good_entry(id="t", work_id="w7", accepted=["Другой"]),
         "accepted[0] must equal answer"),
        (_good_entry(id="s", work_id="w8",
                     accepted=["Ответ", "ответ"]), "duplicate accepted"),
        (_good_entry(id="r", work_id="w9",
                     question="В этом вопросе спрятан Ответ внутри?"),
         "question contains answer"),
        (_good_entry(id="q", work_id="w10", source_refs=["BAD REF!"]),
         "invalid source_refs"),
        (_good_entry(id="p", work_id="w11", source_version=""),
         "invalid source_version"),
        (_good_entry(id="o", work_id="w12", review_status="unreviewed"),
         "invalid review_status"),
        (_good_entry(id="n", work_id="w13", explanation="x" * 601),
         "invalid explanation"),
        (_good_entry(id="m", work_id="bad work!"), "invalid work_id"),
        (_good_entry(id="l", work_id="w14", year="1999"),
         "invalid year"),
    ]
    for entry, needle in cases:
        errs = pg.validate_catalog(_cat([entry]))
        assert any(needle in e for e in errs), (needle, errs)


def test_catalog_validator_duplicates():
    a = _good_entry(id="dup1", work_id="w_a",
                    question="Первый уникальный вопрос про сюжет?")
    b = _good_entry(id="dup1", work_id="w_b",
                    question="Второй уникальный вопрос про сюжет?")
    errs = pg.validate_catalog(_cat([a, b]))
    assert any("duplicate id" in e for e in errs)
    c = _good_entry(id="dup2", work_id="w_c",
                    question="Одинаковый длинный вопрос про сюжет?")
    d = _good_entry(id="dup3", work_id="w_d",
                    question="  Одинаковый   длинный вопрос про сюжет? ")
    errs2 = pg.validate_catalog(_cat([c, d]))
    assert any("duplicate question" in e for e in errs2)
    # Дубликат canonical answer и work_id.
    e1 = _good_entry(id="dup4", work_id="w_same",
                     question="Третий уникальный вопрос про сюжет?")
    e2 = _good_entry(id="dup5", work_id="w_same2",
                     answer="Ответ", accepted=["Ответ"],
                     question="Четвёртый уникальный вопрос про сюжет?")
    errs3 = pg.validate_catalog(_cat([e1, e2]))
    assert any("duplicate canonical answer" in e for e in errs3)
    e3 = _good_entry(id="dup6", work_id="w_same",
                     question="Пятый уникальный вопрос про сюжет?")
    errs4 = pg.validate_catalog(_cat([e1, e3]))
    assert any("duplicate work_id" in e for e in errs4)


def test_bundled_strict_provenance(catalog):
    bad = json.loads(json.dumps(catalog))
    e = bad["entries"][0]
    e["source_refs"] = ["pg_nonexistent_source"]
    assert any("unknown source_refs" in err for err in
               pg.validate_catalog(bad))
    bad2 = json.loads(json.dumps(catalog))
    bad2["entries"][0].pop("source_version")
    assert any("source_version" in err for err in
               pg.validate_catalog(bad2))


def test_bundled_quota_gate(entries):
    """bundled_catalog fail-closed при нарушении квот/объёма."""
    data = json.loads(json.dumps(_catalog_data()))
    data["entries"] = [e for e in data["entries"]
                       if not (e["category"] == "game"
                               and e["difficulty"] == "easy")]
    assert pg._bundled_ready(data) is False
    data2 = json.loads(json.dumps(_catalog_data()))
    data2["entries"] = data2["entries"][:-1]
    assert pg._bundled_ready(data2) is False


# ---------------------------------------------------------------- config/UI

def test_make_config_freezes_entry(entries):
    e = _entry(entries, difficulty="hard")
    cfg = _config(e)
    assert cfg["question"] == e["question"]
    assert cfg["answer"] == e["answer"]
    assert cfg["accepted"] == e["accepted"]
    assert cfg["content_id"] == e["id"]
    assert cfg["work_id"] == e["work_id"]
    assert cfg["year"] == e["year"]
    assert cfg["content_difficulty"] == "hard"
    assert cfg["content_category"] == e["category"]
    assert cfg["answer_mode"] == "chat"
    old = cfg["accepted"][:]
    e["accepted"].append("changed")
    assert cfg["accepted"] == old


def test_make_config_rejects_missing_or_bad(entries):
    e = _entry(entries)
    assert pg.make_config({}, {}, random.Random(0), content=None) is None
    assert pg.make_config({}, {}, random.Random(0),
                          content={"question": "x"}) is None
    bad = dict(e)
    bad["accepted"] = []
    assert pg.make_config({}, {}, random.Random(0), content=bad) is None
    bad2 = dict(e)
    bad2["accepted"] = ["Не совпадает"]
    assert pg.make_config({}, {}, random.Random(0), content=bad2) is None


def test_public_payload_no_secret_leak(entries):
    e = _entry(entries)
    cfg = _config(e)
    payload = pg.public_payload(cfg, now=time.time(), start_ts=0.0)
    assert payload["puzzle"] == cfg["question"]
    assert pg.CATEGORY_LABELS[e["category"]] in payload["hint"]
    assert payload["rows"] == []
    blob = json.dumps(payload, ensure_ascii=False)
    for secret in (cfg["answer"], "accepted", "source_refs",
                   "source_version", "content_id", "explanation",
                   "work_id"):
        assert secret not in blob
    assert pg.public_payload({}, now=1.0, start_ts=0.0) == {}


# ---------------------------------------------------------------- answers

def test_normalization_strict():
    assert pg.answer_matches("Brawl   Stars ", ["Brawl Stars"])
    assert pg.answer_matches("ГТА 5", ["GTA V", "ГТА 5"])
    assert pg.answer_matches("майнкрафт", ["Майнкрафт"])
    assert pg.answer_matches("among us", ["Among Us"])
    assert not pg.answer_matches("Brawl Star", ["Brawl Stars"])
    assert not pg.answer_matches("ответ: Brawl Stars", ["Brawl Stars"])
    assert not pg.answer_matches("Brawl", ["Brawl Stars"])
    assert not pg.answer_matches("", ["Brawl Stars"])


def test_validate_action_correct_wins_and_race(entries):
    e = _entry(entries)
    cfg = _config(e)
    text = e["accepted"][0]
    for variant in (text, "  " + text.upper() + "  "):
        v = pg.validate_action(_ctx(cfg, variant, uid=42))
        assert v is not None and v.ok
        assert v.finish == "correct_answer"
        assert v.patch["winner"] == 42
        assert "winner_ts" in v.patch
        assert "winner" in v.must_absent
    # Казахский/английский alias принимается точно.
    alias = next((a for a in e["accepted"] if a != e["answer"]), None)
    if alias:
        v = pg.validate_action(_ctx(cfg, alias, uid=43))
        assert v is not None and v.ok
    # Неверный/не-chat/после победителя — молча None.
    assert pg.validate_action(_ctx(cfg, "неправильный ответ")) is None
    assert pg.validate_action(_ctx(cfg, text, kind="guess")) is None
    assert pg.validate_action(
        _ctx(cfg, text, actions={"winner": 7})) is None


def test_compute_outcome_and_reveal(entries):
    e = _entry(entries)
    cfg = _config(e)
    prize = {"type": "coins", "amount": 250}
    none = pg.compute_outcome(cfg, {}, prize, 1.0)
    assert none["winners"] == [] and none["reason"] == "no_winner"
    out = pg.compute_outcome(cfg, {"winner": 5}, prize, 1.0)
    assert out["winners"] == [5]
    assert out["reason"] == "correct_answer"
    assert out["payout"] == 250
    item = pg.compute_outcome(cfg, {"winner": 5},
                              {"type": "item", "item_id": "x"}, 1.0)
    assert item["winners"] == [5] and item["payout"] is None
    bad = pg.compute_outcome(cfg, {"winner": "x"}, prize, 1.0)
    assert bad["winners"] == [] and bad["reason"] == "bad_winner"
    assert pg.reveal(cfg) == cfg["answer"]
    extra = pg.result_extra(cfg, out)
    assert any("Произведение" in x for x in extra)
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


def _session(game, config, prize=None, event_id="pgx000001",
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
    s = _session(pg.GAME_ID, cfg)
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
    s2 = _session(pg.GAME_ID, cfg, event_id="pgx000002", actions={})
    s2.message = SimpleNamespace(edit=AsyncMock(), reply=AsyncMock())
    cog._register_session(s2)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as patcher2:
        await cog._handle_chat_answer(_chat_msg("неверно", 43), s2)
    assert patcher2.await_count == 0
    assert s2.finished is False


# ------------------------------------------------------------------ PG

@pytest.mark.asyncio
async def test_plot_guess_catalog_pg(tmp_path):
    """PG (pgserver): seed_bundled валидирует каталог через
    spec.catalog, pick выдаёт запись, release освобождает; невалидный
    import отклоняется атомарно."""
    pgserver = pytest.importorskip("pgserver")
    asyncpg = pytest.importorskip("asyncpg")
    from storage.event_content_store import CatalogValidationError, EventContentStore

    srv = pgserver.get_server(str(tmp_path / "pgdata_pg"))
    pool = await asyncpg.create_pool(srv.get_uri(), min_size=1,
                                     max_size=2)
    try:
        store = EventContentStore(pool)
        await store.ensure_schema()
        bundled = event_content.bundled_entries("plot_guess")
        assert len(bundled) == 30
        res = await store.seed_bundled(
            "plot_guess", bundled,
            event_content.bundled_version("plot_guess"))
        assert res["inserted"] == len(bundled)
        picked = await store.pick(
            "plot_guess", guild_id="g1", event_id="ev1",
            rng=random.Random(3))
        assert picked is not None
        assert picked["question"] and picked["answer"]
        assert isinstance(picked["accepted"], list) and picked["accepted"]
        await store.release_event("ev1")
        bad = {"id": "pg_bad", "enabled": True, "difficulty": "easy",
               "category": "game", "work_id": "w:bad",
               "question": "Одинокий герой отправляется в путь?",
               "answer": "X", "accepted": ["Y"]}
        with pytest.raises(CatalogValidationError):
            await store.import_catalog("plot_guess", [bad],
                                       source="test", replace=False)
    finally:
        await pool.close()
