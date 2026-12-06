"""Тесты extension-игры association_quiz (EVENT EXTENSION CONTRACT v1).

Покрытие:
- регистрация GameSpec в registry.discover(), bundled-каталог
  (300 записей, spec.catalog.validate() == []);
- хуки make_config / public_payload / validate_action /
  compute_outcome / reveal: позитив/негатив, нормализация,
  отсутствие утечки ответа в публичной части;
- chat_first_correct dispatch через CoinDropCog с моками PG
  (по образцу tests/test_event_types_foundation.py);
- PG: import bundled-каталога, pick+reserve+release, гонка
  must_absent first-correct, settle exactly-once — на реальном
  PostgreSQL через pgserver (skip, если недоступен).
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from services import event_types
from services.event_types import ActionContext, ActionVerdict
from services.event_types.spec import InputMode


# ------------------------------------------------------------ fixtures

@pytest.fixture(autouse=True)
def _clean_registry():
    event_types.reset_for_tests()
    yield
    event_types.reset_for_tests()


@pytest.fixture(scope="module")
def spec():
    import services.event_types.association_quiz as m
    return m.SPEC


@pytest.fixture(scope="module")
def catalog(spec):
    return spec.catalog.bundled()


def _entry(catalog, idx=0):
    return catalog["entries"][idx]


def _config(spec, entry=None):
    prize = {"type": "coins", "amount": 100, "item_id": None}
    return spec.make_config(prize, {}, random.Random(1),
                            content=entry or _entry(spec.catalog
                                                    .bundled()))


def _ctx(spec, config, text, uid=7, actions=None):
    return ActionContext(
        game_id=spec.game_id, event_id="e1", guild_id=1,
        channel_id=200, user_id=uid, kind="chat", action=None,
        text=text, now=time.time(), config=config,
        actions=actions or {}, prize={"type": "coins",
                                      "amount": 100},
        rng=random.Random(1))


# ------------------------------------------------------------- registry

def test_discover_registers_spec(spec):
    event_types.discover()
    got = event_types.get_spec("association_quiz")
    assert got is spec
    assert got.input_mode == InputMode.CHAT_FIRST_CORRECT
    assert got.duration == 30.0
    assert got.slowmode is True
    assert got.catalog is not None


def test_catalog_bundled_and_valid(spec, catalog):
    assert catalog is not None
    assert catalog["game"] == "association_quiz"
    assert catalog["locale"] == "ru"
    assert len(catalog["entries"]) == 300
    assert spec.catalog.validate(catalog) == []
    per_cat = {}
    per_diff = {}
    for e in catalog["entries"]:
        per_cat[e["category"]] = per_cat.get(e["category"], 0) + 1
        per_diff[e["difficulty"]] = \
            per_diff.get(e["difficulty"], 0) + 1
    assert len(per_cat) == 5 and all(v == 60 for v in per_cat.values())
    assert set(per_diff) == {"easy", "medium", "hard"}
    assert all(v == 100 for v in per_diff.values())


def test_catalog_rejects_tampered(spec, catalog):
    bad = json.loads(json.dumps(catalog))
    bad["entries"][0]["hints"] = ["один", "два"]
    assert spec.catalog.validate(bad)
    bad = json.loads(json.dumps(catalog))
    # подсказка, дословно содержащая ответ — утечка
    bad["entries"][0]["hints"][0] = \
        bad["entries"][0]["answer"] + " намёк"
    errs = spec.catalog.validate(bad)
    assert any("leaks answer root" in e for e in errs)
    bad = json.loads(json.dumps(catalog))
    bad["entries"][1]["answer"] = bad["entries"][0]["answer"]
    assert any("duplicate answer" in e
               for e in spec.catalog.validate(bad))
    bad = json.loads(json.dumps(catalog))
    bad["entries"][0]["accepted"][0] = "другое"
    assert any("accepted[0]" in e for e in spec.catalog.validate(bad))


# ------------------------------------------------------------- make_config

def test_make_config_freezes_entry(spec, catalog):
    import copy
    entry = copy.deepcopy(_entry(catalog, 3))
    cfg = _config(spec, entry)
    assert cfg["answer_mode"] == "chat"
    assert cfg["kind"] == "association_quiz"
    assert cfg["content_id"] == entry["id"]
    assert cfg["hints"] == entry["hints"]
    assert cfg["answer"] == entry["answer"]
    assert cfg["accepted"] == entry["accepted"]
    assert cfg["content_category"] == entry["category"]
    # снимок: мутация записи не меняет config
    entry["hints"].append("hack")
    assert len(cfg["hints"]) == 3


def test_make_config_fail_closed(spec):
    prize = {"type": "coins", "amount": 1, "item_id": None}
    with pytest.raises(Exception):
        spec.make_config(prize, {}, random.Random(1), content=None)
    with pytest.raises(Exception):
        spec.make_config(prize, {}, random.Random(1),
                         content={"answer": "x"})
    with pytest.raises(Exception):
        spec.make_config(prize, {}, random.Random(1),
                         content={"answer": "x",
                                  "hints": ["a", "b"],
                                  "accepted": ["x"]})


# ---------------------------------------------------------- public_payload

def test_public_payload_no_secrets(spec, catalog):
    entry = _entry(catalog, 0)
    cfg = _config(spec, entry)
    payload = spec.public_payload(cfg, now=time.time())
    assert set(payload) <= {"puzzle", "hint", "status", "counter",
                            "rule", "rows", "hide_rule",
                            "hide_deadline"}
    for secret in (entry["answer"], *entry["accepted"],
                   entry.get("explanation") or "",
                   entry["id"], "source_refs", "accepted"):
        if secret:
            assert secret not in json.dumps(payload,
                                            ensure_ascii=False)
    # три подсказки видны
    for h in entry["hints"]:
        assert h in payload["puzzle"]
    assert payload["rows"] == []
    assert payload["hide_rule"] is False


def test_public_payload_robust(spec):
    out = spec.public_payload({}, now=0, start_ts=0)
    assert isinstance(out, dict)


# ----------------------------------------------------------- validate_action

def test_validate_action_correct(spec, catalog):
    entry = _entry(catalog, 0)
    cfg = _config(spec, entry)
    v = spec.validate_action(_ctx(spec, cfg, entry["answer"]))
    assert isinstance(v, ActionVerdict)
    assert v.ok is True
    assert v.finish == "correct_answer"
    assert v.patch["winner"] == 7
    assert "winner" in v.must_absent
    assert v.refresh is False


def test_validate_action_alias_and_case(spec, catalog):
    entry = _entry(catalog, 0)
    cfg = _config(spec, entry)
    alias = entry["accepted"][-1]
    if alias != entry["answer"]:
        assert spec.validate_action(
            _ctx(spec, cfg, "  " + alias.upper() + " ")).ok
    # нормализация: лишние пробелы/регистр
    ans = entry["answer"]
    assert spec.validate_action(
        _ctx(spec, cfg, "  " + ans.upper() + "  ")).ok


def test_validate_action_rejects_wrong_and_nonchat(spec, catalog):
    entry = _entry(catalog, 0)
    cfg = _config(spec, entry)
    # неверный ответ — ok=False, deny не используется в чате
    v = spec.validate_action(_ctx(spec, cfg, "абракадабра"))
    assert v.ok is False and not v.patch
    # пустой/пробельный
    assert spec.validate_action(_ctx(spec, cfg, "   ")).ok is False
    # частичное совпадение не засчитывается
    if len(entry["answer"]) > 3:
        assert spec.validate_action(
            _ctx(spec, cfg, entry["answer"][:-1])).ok is False
    # не-chat kind игнорируется
    ctx = _ctx(spec, cfg, entry["answer"])
    ctx = ActionContext(**{**ctx.__dict__, "kind": "button"})
    assert spec.validate_action(ctx).ok is False
    # уже есть победитель — новые ответы не принимаются
    ctx2 = _ctx(spec, cfg, entry["answer"],
                actions={"winner": 1})
    assert spec.validate_action(ctx2).ok is False


def test_validate_action_second_user_loses_race(spec, catalog):
    """Два разных пользователя: verdict не решает гонку —
    её разруливает PG must_absent; здесь проверяем, что оба
    получают корректный patch-кандидат."""
    entry = _entry(catalog, 0)
    cfg = _config(spec, entry)
    v1 = spec.validate_action(_ctx(spec, cfg, entry["answer"],
                                   uid=11))
    v2 = spec.validate_action(_ctx(spec, cfg, entry["answer"],
                                   uid=22))
    assert v1.ok and v2.ok
    assert v1.patch["winner"] == 11 and v2.patch["winner"] == 22
    assert "winner" in v1.must_absent and "winner" in v2.must_absent


# ---------------------------------------------------------- compute_outcome

def test_compute_outcome(spec, catalog):
    entry = _entry(catalog, 0)
    cfg = _config(spec, entry)
    prize = {"type": "coins", "amount": 250, "item_id": None}
    out = spec.compute_outcome(cfg, {"winner": 5}, prize, time.time())
    assert out["winners"] == [5]
    assert out["reason"] == "correct_answer"
    assert out["payout"] == 250
    assert out["detail"] == entry["answer"]
    # без победителя
    out2 = spec.compute_outcome(cfg, {}, prize, time.time())
    assert out2["winners"] == [] and out2["reason"] == "no_winner"
    # item-приз → payout None
    out3 = spec.compute_outcome(
        cfg, {"winner": 5},
        {"type": "item", "amount": 0, "item_id": "x"}, time.time())
    assert out3["payout"] is None


def test_compute_outcome_malformed(spec, catalog):
    cfg = _config(spec, _entry(catalog, 0))
    prize = {"type": "coins", "amount": 10, "item_id": None}
    assert spec.compute_outcome(cfg, {"winner": "abc"},
                                prize, 0)["winners"] == []
    assert spec.compute_outcome(None, {}, prize, 0)["winners"] == []


# ---------------------------------------------------------------- reveal

def test_reveal_only_after_finish(spec, catalog):
    entry = _entry(catalog, 0)
    cfg = _config(spec, entry)
    assert spec.reveal(cfg) == entry["answer"]
    assert spec.reveal({}) is None
    extra = spec.result_extra(cfg, {"winners": [1]})
    assert extra and entry["category"] in extra[0]


# ------------------------------------------------- engine dispatch (моки)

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


def _session(game, event_id="ee0a001", config=None, actions=None,
             end_in=30.0):
    from cogs import coin_drop
    now = time.time()
    return coin_drop._EventSession.from_row({
        "event_id": event_id, "guild_id": 1, "channel_id": 200,
        "game_type": game,
        "prize": {"type": "coins", "amount": 100,
                  "item_id": None},
        "config": config if config is not None else
        {"started_ts": now - 1.0},
        "actions": actions or {}, "state": "active",
        "deadline_at": datetime.now(timezone.utc)
        + timedelta(seconds=end_in),
        "close_at": None, "message_id": 999})


def _msg():
    return SimpleNamespace(id=999, edit=AsyncMock(), reply=AsyncMock(),
                           guild=SimpleNamespace(id=1),
                           channel=SimpleNamespace(id=200))


@pytest.mark.asyncio
async def test_chat_dispatch_correct_wins(monkeypatch, spec,
                                           catalog):
    """chat_first_correct через реальный SPEC: верный ответ →
    winner+finish+ровно один grant; неверный — молча."""
    _no_event_db(monkeypatch)
    event_types.register(spec)
    cog = _cog()
    entry = _entry(catalog, 1)
    cfg = _config(spec, entry)
    s = _session("association_quiz", config=cfg)
    s.message = _msg()
    s.published_ts = time.time() - 1
    cog._register_session(s)

    def _msg_obj(uid, text):
        return SimpleNamespace(
            author=SimpleNamespace(id=uid), content=text,
            edited_at=None,
            created_at=datetime.now(timezone.utc))

    # неверный ответ — ничего не записано
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as pa:
        await cog._handle_chat_answer(_msg_obj(1, "не то"), s)
    pa.assert_not_awaited()
    assert s.finished is False

    # верный — winner + finish + grant
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock(return_value=True)), \
         patch("cogs.coin_drop.event_store.finish",
               new=AsyncMock(return_value={"state": "f"})), \
         patch("cogs.coin_drop.grant_event_reward",
               new=AsyncMock(return_value="credited")) as grant, \
         patch.object(cog, "_restore_event_slowmode",
                      new=AsyncMock()), \
         patch.object(cog, "_announce_chat_result",
                      new=AsyncMock()):
        await cog._handle_chat_answer(
            _msg_obj(2, "  " + entry["answer"].upper() + "  "), s)
    assert s.actions.get("winner") == 2
    assert grant.await_count == 1
    assert s.finished is True


@pytest.mark.asyncio
async def test_chat_dispatch_late_answer_ignored(monkeypatch, spec,
                                                  catalog):
    """После фиксации winner последующие сообщения не создают
    patch — защита от повторных ответов."""
    _no_event_db(monkeypatch)
    event_types.register(spec)
    cog = _cog()
    entry = _entry(catalog, 2)
    cfg = _config(spec, entry)
    s = _session("association_quiz", event_id="ee0a002",
                 config=cfg, actions={"winner": 9})
    s.message = _msg()
    s.published_ts = time.time() - 1
    cog._register_session(s)
    m = SimpleNamespace(
        author=SimpleNamespace(id=3), content=entry["answer"],
        edited_at=None,
        created_at=datetime.now(timezone.utc))
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as pa:
        await cog._handle_chat_answer(m, s)
    pa.assert_not_awaited()
    assert s.finished is False


# ------------------------------------------------------------------ PG

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")
pytest_asyncio = pytest.importorskip("pytest_asyncio")

CONTENT_TABLES = (
    "event_content_entries", "event_content_catalog",
    "event_content_cycle_state", "event_content_draws",
    "event_content_reservations",
)
EVENT_TABLES = (
    "spontaneous_events", "event_channel_state",
)


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_assoc")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def pool(pg_uri):
    p = await asyncpg.create_pool(pg_uri, min_size=1, max_size=4)
    yield p
    await p.close()


@pytest_asyncio.fixture
async def content_store(pool):
    from storage.event_content_store import EventContentStore
    s = EventContentStore(pool)
    await s.ensure_schema()
    async with pool.acquire() as conn:
        for t in CONTENT_TABLES:
            await conn.execute(f"DELETE FROM {t}")
    return s


@pytest_asyncio.fixture
async def event_db(pool, monkeypatch):
    import storage.db as dbmod
    from storage import event_store as es
    async with pool.acquire() as conn:
        await conn.execute(es.DDL)
        await conn.execute(es.INDEX_DDL)
        await conn.execute(es.CHANNEL_DDL)
        for t in EVENT_TABLES:
            try:
                await conn.execute(f"DELETE FROM {t}")
            except Exception:
                pass
    prev = dbmod._pool
    dbmod._pool = pool
    monkeypatch.setattr(es.event_store, "_ddl_done", False)
    try:
        yield es.event_store
    finally:
        dbmod._pool = prev


@pytest.mark.asyncio
async def test_bundled_import_pick_release(content_store, spec):
    """Bundled-каталог association_quiz импортируется и
    валидируется, pick резервирует без повторов, release
    освобождает — на реальном PostgreSQL."""
    event_types.register(spec)
    game = "association_quiz"
    catalog = spec.catalog.bundled()
    await content_store.import_catalog(
        game, catalog["entries"], replace=True,
        source="bundled", version=catalog["content_version"])
    stats = await content_store.catalog_stats(game)
    assert stats["total"] == 300
    rng = random.Random(7)
    seen = set()
    for i in range(5):
        e = await content_store.pick(
            game, guild_id="g1", event_id=f"ev{i}", rng=rng)
        assert e is not None
        assert e["id"] not in seen
        seen.add(e["id"])
        # запись содержит приватные поля для config
        assert "answer" in e and "hints" in e
    for i in range(5):
        await content_store.release_event(f"ev{i}")
    # после release выдача продолжается
    e = await content_store.pick(game, guild_id="g2",
                                 event_id="evX", rng=rng)
    assert e is not None
    await content_store.release_event("evX")


@pytest.mark.asyncio
async def test_pick_disabled_category(content_store, spec):
    event_types.register(spec)
    game = "association_quiz"
    catalog = spec.catalog.bundled()
    await content_store.import_catalog(
        game, catalog["entries"], replace=True,
        source="bundled", version=catalog["content_version"])
    rng = random.Random(3)
    got = await content_store.pick(
        game, guild_id="g1", event_id="evc", rng=rng,
        disabled_categories={"Спорт", "Культура"})
    assert got is not None
    assert got["category"] not in {"Спорт", "Культура"}
    await content_store.release_event("evc")


@pytest.mark.asyncio
async def test_first_correct_race_and_settle(event_db, spec,
                                              catalog):
    """PG-уровень: must_absent-гонка даёт ровно одного
    победителя; settle вычисляет outcome из снимка actions;
    повторный settle → None (ровно один исход)."""
    store = event_db
    game = "association_quiz"
    await store.create(
        "aq000001", 11, 400, game,
        {"type": "coins", "amount": 100, "item_id": None},
        {"started_ts": 1.0, "content_id": "x"},
        datetime.now(timezone.utc) + timedelta(seconds=60))
    results = await asyncio.gather(
        store.patch_actions("aq000001", {"winner": 21},
                            must_absent=["winner"]),
        store.patch_actions("aq000001", {"winner": 22},
                            must_absent=["winner"]),
        store.patch_actions("aq000001", {"winner": 23},
                            must_absent=["winner"]))
    assert sum(1 for r in results if r) == 1
    row = await store.get("aq000001")
    acts = row["actions"]
    if isinstance(acts, str):
        acts = json.loads(acts)
    winner = acts["winner"]

    cfg = _config(spec, _entry(catalog, 0))
    prize = {"type": "coins", "amount": 100, "item_id": None}

    def _builder(r):
        acts = r.get("actions") or {}
        if isinstance(acts, str):
            acts = json.loads(acts)
        return spec.compute_outcome(cfg, acts, prize, time.time())

    first = await store.settle("aq000001", _builder)
    assert first is not None and first["state"] == "settling"
    outcome = first["result"]["outcome"]
    assert outcome["winners"] == [winner]
    assert outcome["reason"] == "correct_answer"
    assert outcome["payout"] == 100
    second = await store.settle("aq000001", lambda r: {})
    assert second is None
    f1 = await store.finish("aq000001", "finished",
                            {"reason": "correct_answer",
                             "winners": outcome["winners"]})
    assert f1 is not None
    f2 = await store.finish("aq000001", "finished", {})
    assert f2 is None
