"""Тесты extension-игры ``odd_one_out`` («Лишний элемент»,
EVENTS EXPANSION, contract v1).

Покрытие:
- регистрация SPEC (chat_first_correct, 25 c, catalog без media);
- bundled-каталог 238 заданий: валидность, распределение,
  accepted-ключи, ответ∈items, alias↔item коллизии;
- хуки: make_config/public_payload/validate_action/
  compute_outcome/reveal/result_extra/seed_fingerprint —
  чистые, без утечки ответа;
- нормализация: ё/е, регистр, пунктуация, emoji raw,
  позиционные номера только при numbered;
- интеграция с CoinDropCog chat-путём (моки PG);
- PG-тест каталога (pgserver): seed_bundled → pick → release.
"""

from __future__ import annotations

import json
import random
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from services import event_content, event_types
from services.event_types import ActionContext, InputMode
import services.event_types.odd_one_out as ooo


# ------------------------------------------------------------ fixtures

@pytest.fixture(autouse=True)
def _ooo_registered():
    event_types.register(ooo.SPEC)
    yield


@pytest.fixture(scope="module")
def catalog() -> dict:
    data = event_content.bundled_catalog("odd_one_out")
    assert data is not None
    return data


@pytest.fixture(scope="module")
def entries(catalog) -> dict[str, dict]:
    return {e["id"]: e for e in catalog["entries"]}


def _entry(entries, eid: str) -> dict:
    return entries[eid]


def _config(entries, eid: str, *, prize=None, seed=7) -> dict:
    prize = prize or {"type": "coins", "amount": 100}
    cfg = ooo.make_config(prize, {}, random.Random(seed),
                          content=_entry(entries, eid))
    assert isinstance(cfg, dict)
    return cfg


def _ctx(cfg, text, *, uid=42, actions=None, kind="chat",
         prize=None) -> ActionContext:
    return ActionContext(
        game_id="odd_one_out", event_id="aa000001", guild_id=1,
        channel_id=200, user_id=uid, kind=kind, action=None,
        text=text, now=time.time(), config=cfg,
        actions=actions or {},
        prize=prize or {"type": "coins", "amount": 100},
        rng=random.Random(1))


# ------------------------------------------------------------- spec

def test_spec_registered_contract():
    spec = event_types.get_spec("odd_one_out")
    assert spec is ooo.SPEC
    assert spec.input_mode == InputMode.CHAT_FIRST_CORRECT
    assert spec.duration == 25.0
    assert spec.slowmode is True and spec.item_prize is True
    assert spec.catalog is not None and spec.media is None
    assert event_types.is_extension("odd_one_out")
    assert "odd_one_out" in event_types.catalog_game_ids()
    assert "odd_one_out" not in event_types.media_game_ids()
    assert event_content.is_catalog_game("odd_one_out")
    assert "odd_one_out" in event_content.catalog_games()
    assert event_content.catalog_locale("odd_one_out") == "ru"


def test_new_type_disabled_by_default():
    """Rollout: без events.extension_enabled_types тип не
    выбирается (настройки не меняем — проверяем гейт)."""
    assert event_types.eligible_extensions(None, None) == []
    assert event_types.eligible_extensions(
        None, ["odd_one_out"]) == ["odd_one_out"]
    assert event_types.eligible_extensions(
        ["odd_one_out"], ["odd_one_out"]) == []


# ------------------------------------------------------------- catalog

def test_bundled_catalog_valid_and_distribution(catalog):
    assert catalog["game"] == "odd_one_out"
    assert catalog["locale"] == "ru"
    assert catalog["content_version"]
    entries = catalog["entries"]
    assert len(entries) >= 200
    seen = set()
    cats = Counter()
    diffs = Counter()
    numbered = 0
    for e in entries:
        assert e["id"] not in seen
        seen.add(e["id"])
        assert e["enabled"] is True
        assert e["difficulty"] in ("easy", "medium", "hard")
        assert e["category"] in ooo.CATEGORIES
        cats[e["category"]] += 1
        diffs[e["difficulty"]] += 1
        assert isinstance(e["criterion"], str) \
            and 3 <= len(e["criterion"].strip()) <= 160
        items = e["items"]
        assert 4 <= len(items) <= 5
        assert e["answer"] in items
        assert isinstance(e["accepted"], list) and e["accepted"]
        assert ooo._norm(e["accepted"][0]) == \
            ooo._norm(e["answer"]) or \
            ooo._norm_raw(e["accepted"][0]) == \
            ooo._norm_raw(e["answer"])
        assert isinstance(e["explanation"], str) \
            and len(e["explanation"].strip()) >= 10
        assert e.get("source") and e.get("license")
        assert e.get("source_refs")
        if e.get("numbered", True):
            numbered += 1
    # Все шесть категорий представлены, emoji-наборы есть.
    assert set(cats) == set(ooo.CATEGORIES)
    assert all(cats[c] >= 15 for c in ooo.CATEGORIES)
    assert all(diffs[d] >= 50 for d in ooo.DIFFICULTIES)
    assert numbered >= 200
    # Валидаторы bundled-каталога — чистые и пустые.
    assert event_content.validate_catalog(catalog, "odd_one_out") == []
    assert ooo.validate_catalog(catalog) == []


def test_catalog_validator_rejects_bad(catalog):
    base = json.loads(json.dumps(catalog))
    # Без criterion — ошибка.
    bad = json.loads(json.dumps(base))
    bad["entries"][0].pop("criterion")
    assert event_content.validate_catalog(bad, "odd_one_out")
    # answer не из items — ошибка.
    bad2 = json.loads(json.dumps(base))
    e0 = bad2["entries"][0]
    e0["answer"] = "Несуществующий объект XYZ"
    assert event_content.validate_catalog(bad2, "odd_one_out")
    # accepted[0] != answer — ошибка.
    bad3 = json.loads(json.dumps(base))
    e3 = bad3["entries"][0]
    e3["accepted"] = ["другое", e3["answer"]]
    assert event_content.validate_catalog(bad3, "odd_one_out")
    # Алиас, совпадающий с другим объектом — ошибка.
    bad4 = json.loads(json.dumps(base))
    e4 = bad4["entries"][0]
    other = [i for i in e4["items"] if i != e4["answer"]][0]
    e4["accepted"] = [e4["answer"], other]
    assert event_content.validate_catalog(bad4, "odd_one_out")
    # Дубликат id — ошибка.
    bad5 = json.loads(json.dumps(base))
    bad5["entries"][1]["id"] = bad5["entries"][0]["id"]
    assert event_content.validate_catalog(bad5, "odd_one_out")
    # game/locale/schema — ошибки.
    bad6 = json.loads(json.dumps(base))
    bad6["game"] = "other"
    assert event_content.validate_catalog(bad6, "odd_one_out")


def test_catalog_alias_item_collisions_globally(entries):
    """Ни один accepted-алиас не совпадает с чужим объектом
    внутри своей записи (валидатор уже проверил — sanity)."""
    for e in entries.values():
        answer = e["answer"]
        keys = set()
        for a in e["accepted"]:
            keys.add(("S:" + ooo._norm_raw(a))
                     if ooo._is_symbol(a)
                     else ("T:" + ooo._norm(a)))
        for it in e["items"]:
            if it == answer:
                continue
            assert ooo._item_key(it) not in keys


# ------------------------------------------------------------- hooks

def test_make_config_and_public_payload_no_secret(entries):
    eid = next(iter(entries))
    e = _entry(entries, eid)
    cfg = _config(entries, eid)
    assert cfg["answer"] == e["answer"]
    assert sorted(cfg["items"]) == sorted(e["items"])
    assert 0 <= cfg["answer_position"] < len(cfg["items"])
    assert cfg["items"][cfg["answer_position"]] == e["answer"]
    assert cfg["criterion"] == e["criterion"]
    payload = ooo.public_payload(cfg, now=time.time(),
                                 start_ts=time.time())
    blob = json.dumps(payload, ensure_ascii=False)
    # Сам объект-ответ публичен (это один из items) — секреты
    # это позиция/ключи/объяснение/алиасы.
    for secret in ("answer_keys", "answer_raw_keys",
                   "answer_position", "explanation", "accepted"):
        assert secret not in blob
    # accepted-алиасы не должны протекать (кроме совпадающих
    # с публичными items).
    public_items = {ooo._norm(i) for i in e["items"]}
    for a in e["accepted"]:
        na = ooo._norm(a)
        if na and na not in public_items:
            assert na not in blob
        ra = ooo._norm_raw(a)
        if ra and ra not in {ooo._norm_raw(i)
                             for i in e["items"]}:
            assert ra not in blob
    assert e["criterion"] in payload["puzzle"]
    for it in e["items"]:
        assert it in payload["puzzle"]
    assert payload["rows"] == []
    assert payload["hide_rule"] is False
    # Битый/неполный content → fail-closed ValueError.
    with pytest.raises(ValueError):
        ooo.make_config({}, {}, random.Random(1), content=None)
    with pytest.raises(ValueError):
        ooo.make_config({}, {}, random.Random(1),
                        content={"items": ["a"], "answer": "a"})
    bad = dict(e)
    bad["answer"] = "нет такого"
    with pytest.raises(ValueError):
        ooo.make_config({}, {}, random.Random(1), content=bad)


def test_shuffle_deterministic_and_positions(entries):
    """Перемешивание детерминировано по rng; номер→объект
    зафиксирован в config."""
    eid = next(iter(entries))
    e = _entry(entries, eid)
    c1 = ooo.make_config({}, {}, random.Random(5),
                         content=e)
    c2 = ooo.make_config({}, {}, random.Random(5),
                         content=e)
    assert c1["items"] == c2["items"]
    c3 = ooo.make_config({}, {}, random.Random(6),
                         content=e)
    assert c1["items"][c1["answer_position"]] == \
        c3["items"][c3["answer_position"]] == e["answer"]


def test_validate_action_name_alias_and_case(entries):
    eid = next(eid for eid, e in entries.items()
               if not ooo._is_symbol(e["answer"])
               and not ooo._plain_number(e["answer"]))
    e = _entry(entries, eid)
    cfg = _config(entries, eid)
    texts = [e["answer"], e["accepted"][0]]
    # регистр/пробелы/пунктуация/ё→е
    texts += [e["answer"].upper(), f"  {e['answer']}!  "]
    norm_alt = ooo._norm(e["answer"]).replace(" ", "-")
    if norm_alt != ooo._norm(e["answer"]):
        texts.append(norm_alt)
    for text in texts:
        v = ooo.validate_action(_ctx(cfg, text, uid=42))
        assert v is not None and v.ok
        assert v.finish == "correct_answer"
        assert v.patch["winner"] == 42
        assert "winner" in v.must_absent
    # Неверный ответ / не-chat / после победителя — None.
    wrong = [it for it in e["items"] if it != e["answer"]][0]
    assert ooo.validate_action(_ctx(cfg, wrong)) is None
    assert ooo.validate_action(
        _ctx(cfg, e["answer"], kind="guess")) is None
    assert ooo.validate_action(
        _ctx(cfg, e["answer"], actions={"winner": 1})) is None
    assert ooo.validate_action(_ctx(cfg, "")) is None


def test_validate_action_position_numbers(entries):
    """Номер принимается только при numbered и только если
    указывает на правильный объект в показанном порядке."""
    eid = next(eid for eid, e in entries.items()
               if e.get("numbered", True)
               and not ooo._is_symbol(e["answer"])
               and len(e["items"]) >= 4)
    e = _entry(entries, eid)
    cfg = _config(entries, eid)
    pos = cfg["answer_position"] + 1
    v = ooo.validate_action(_ctx(cfg, str(pos), uid=7))
    assert v is not None and v.ok and v.patch["winner"] == 7
    # Чужая позиция — отказ.
    other_pos = (pos % len(cfg["items"])) + 1
    if other_pos != pos:
        assert ooo.validate_action(
            _ctx(cfg, str(other_pos))) is None
    # numbered=False → номер не принимается.
    cfg2 = dict(cfg, numbered=False)
    assert ooo.validate_action(_ctx(cfg2, str(pos))) is None
    # Позиция вне диапазона — отказ.
    assert ooo.validate_action(
        _ctx(cfg, str(len(cfg["items"]) + 5))) is None
    assert ooo.validate_action(_ctx(cfg, "0")) is None


def test_validate_action_emoji_raw(entries):
    """Emoji-ответы матчатся по raw-форме (без пробелов/VS16)."""
    eid = next(eid for eid, e in entries.items()
               if ooo._is_symbol(e["answer"]))
    e = _entry(entries, eid)
    cfg = _config(entries, eid)
    assert cfg["answer_raw_keys"]
    # raw-форма ответа и с пробелами/VS16-вариациями
    for text in (e["answer"], f" {e['answer']} ",
                 e["answer"].replace("️", "")):
        v = ooo.validate_action(_ctx(cfg, text, uid=9))
        assert v is not None and v.ok, text
    wrong = [it for it in e["items"] if it != e["answer"]][0]
    assert ooo.validate_action(_ctx(cfg, wrong)) is None


def test_numbered_entries_have_no_plain_digit_items(entries):
    """У numbered-записей ни объект, ни алиас не является
    «чистым» числом-позицией (иначе двусмысленность)."""
    for eid, e in entries.items():
        if not e.get("numbered", True):
            continue
        pos = {str(i + 1) for i in range(len(e["items"]))}
        for it in e["items"]:
            if ooo._plain_number(it):
                assert ooo._norm(it) not in pos, \
                    f"{eid}: item {it!r} = position"
        for a in e["accepted"]:
            if ooo._plain_number(a):
                assert ooo._norm(a) not in pos, \
                    f"{eid}: alias {a!r} = position"


def test_compute_outcome_and_reveal(entries):
    eid = next(iter(entries))
    e = _entry(entries, eid)
    cfg = _config(entries, eid)
    out = ooo.compute_outcome(cfg, {"winner": 42},
                              {"type": "coins", "amount": 250},
                              time.time())
    assert out["winners"] == [42] and out["payout"] == 250
    assert out["reason"] == "correct_answer"
    assert e["answer"] in out["detail"]
    item = ooo.compute_outcome(cfg, {"winner": 7},
                               {"type": "item", "amount": 0,
                                "item_id": "sword"}, time.time())
    assert item["winners"] == [7] and item["payout"] is None
    none = ooo.compute_outcome(cfg, {},
                               {"type": "coins", "amount": 1},
                               time.time())
    assert none["winners"] == [] and none["reason"] == "no_winner"
    assert ooo.reveal(cfg) == e["answer"]
    extra = ooo.result_extra(cfg, out)
    assert any(e["criterion"] in x for x in extra)
    assert any(e["explanation"] in x for x in extra)
    assert all(len(x) <= 400 for x in extra)


def test_seed_fingerprint_stable(entries):
    e = _entry(entries, next(iter(entries)))
    fp = ooo.seed_fingerprint(e)
    assert fp == ooo.seed_fingerprint(dict(e))
    assert fp != ooo.seed_fingerprint({**e, "answer": "x"})
    assert len(fp) == 64


def test_attempt_shaped():
    assert ooo.attempt_shaped("Город")
    assert ooo.attempt_shaped("3")
    assert ooo.attempt_shaped("🏆")
    assert ooo.attempt_shaped("Сан-Томе и Принсипи")
    assert not ooo.attempt_shaped("")
    assert not ooo.attempt_shaped("   ")
    assert not ooo.attempt_shaped("x" * 130)
    assert not ooo.attempt_shaped("строка\nперенос")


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


def _session(game, config, prize=None, event_id="aa000001",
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
        "deadline_at": datetime.now(timezone.utc)
        + timedelta(seconds=end_in),
        "close_at": None, "message_id": 999})


def _chat_msg(text, uid=42):
    return SimpleNamespace(
        content=text, edited_at=None,
        created_at=datetime.now(timezone.utc),
        author=SimpleNamespace(id=uid),
        guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=200))


@pytest.mark.asyncio
async def test_chat_first_correct_dispatch(entries, monkeypatch):
    """chat-сообщение → spec.validate_action → patch_actions
    (must_absent) → finish → ровно один grant."""
    _no_event_db(monkeypatch)
    eid = next(iter(entries))
    e = _entry(entries, eid)
    cfg = _config(entries, eid)
    cog = _cog()
    s = _session("odd_one_out", cfg)
    s.message = SimpleNamespace(edit=AsyncMock(),
                                reply=AsyncMock())
    s.published_ts = s.start_ts
    cog._register_session(s)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock(return_value=True)) as patcher, \
         patch("cogs.coin_drop.event_store.finish",
               new=AsyncMock(return_value={"state": "f"})), \
         patch("cogs.coin_drop.grant_event_reward",
               new=AsyncMock(return_value="credited")) as grant:
        await cog._handle_chat_answer(_chat_msg(e["answer"], 42), s)
    assert s.actions.get("winner") == 42
    assert s.finished is True
    assert patcher.await_count == 1
    assert patcher.await_args.kwargs.get("must_absent") == ["winner"] \
        or "winner" in (patcher.await_args.kwargs.get("must_absent")
                        or [])
    assert grant.await_count == 1
    # Неверный ответ — молча, событие живо, patch не вызывался.
    s2 = _session("odd_one_out", cfg, event_id="aa000002",
                  actions={})
    s2.message = SimpleNamespace(edit=AsyncMock(), reply=AsyncMock())
    cog._register_session(s2)
    wrong = [it for it in e["items"] if it != e["answer"]][0]
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as patcher2:
        await cog._handle_chat_answer(_chat_msg(wrong, 43), s2)
    assert patcher2.await_count == 0
    assert s2.finished is False


@pytest.mark.asyncio
async def test_chat_position_answer_dispatch(entries, monkeypatch):
    """Ответ номером позиции тоже завершает событие."""
    _no_event_db(monkeypatch)
    eid = next(eid for eid, e in entries.items()
               if e.get("numbered", True)
               and not ooo._is_symbol(e["answer"]))
    e = _entry(entries, eid)
    cfg = _config(entries, eid)
    pos = str(cfg["answer_position"] + 1)
    cog = _cog()
    s = _session("odd_one_out", cfg)
    s.message = SimpleNamespace(edit=AsyncMock(), reply=AsyncMock())
    s.published_ts = s.start_ts
    cog._register_session(s)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock(return_value=True)), \
         patch("cogs.coin_drop.event_store.finish",
               new=AsyncMock(return_value={"state": "f"})), \
         patch("cogs.coin_drop.grant_event_reward",
               new=AsyncMock(return_value="credited")) as grant:
        await cog._handle_chat_answer(_chat_msg(pos, 55), s)
    assert s.actions.get("winner") == 55
    assert s.finished is True
    assert grant.await_count == 1


@pytest.mark.asyncio
async def test_chat_attempt_shaped_filters(entries, monkeypatch):
    """Слишком длинное/переносное сообщение не доходит до
    validate_action (attempt_shaped гейт)."""
    _no_event_db(monkeypatch)
    eid = next(iter(entries))
    cfg = _config(entries, eid)
    cog = _cog()
    s = _session("odd_one_out", cfg)
    s.message = SimpleNamespace(edit=AsyncMock(), reply=AsyncMock())
    s.published_ts = s.start_ts
    cog._register_session(s)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as patcher:
        await cog._handle_chat_answer(
            _chat_msg("x" * 500 + "\n" + "y" * 10, 44), s)
        await cog._handle_chat_answer(_chat_msg("   ", 44), s)
    assert patcher.await_count == 0
    assert s.finished is False


# ------------------------------------------------------------- PG

@pytest.mark.asyncio
async def test_odd_one_out_catalog_pg(tmp_path):
    """PG (pgserver): seed_bundled валидирует каталог через
    spec.catalog, pick выдаёт запись, release освобождает;
    невалидный import отклоняется атомарно."""
    pgserver = pytest.importorskip("pgserver")
    asyncpg = pytest.importorskip("asyncpg")
    from storage.event_content_store import EventContentStore

    srv = pgserver.get_server(str(tmp_path / "pgdata_ooo"))
    pool = await asyncpg.create_pool(srv.get_uri(), min_size=1,
                                     max_size=2)
    try:
        store = EventContentStore(pool)
        await store.ensure_schema()
        entries = event_content.bundled_entries("odd_one_out")
        assert len(entries) >= 200
        res = await store.seed_bundled(
            "odd_one_out", entries, event_content.bundled_version(
                "odd_one_out"))
        assert res["inserted"] == len(entries)
        picked = await store.pick(
            "odd_one_out", guild_id="g1", event_id="ev1",
            rng=random.Random(3))
        assert picked is not None
        assert picked["criterion"] and picked["items"]
        assert picked["answer"] in picked["items"]
        # picked-запись пригодна для make_config.
        cfg = ooo.make_config({"type": "coins", "amount": 1}, {},
                              random.Random(1), content=picked)
        assert cfg["answer"] == picked["answer"]
        await store.release_event("ev1")
        # Импорт записи с answer вне items — атомарный отказ.
        bad = {"id": "ooo_bad", "enabled": True,
               "difficulty": "easy", "category": "logic",
               "criterion": "Найди лишний",
               "items": ["А", "Б", "В", "Г"],
               "answer": "Д", "accepted": ["Д"],
               "explanation": "Объяснение для теста.",
               "source": "test", "license": "test",
               "source_refs": ["test"]}
        with pytest.raises(Exception):
            await store.import_catalog("odd_one_out", [bad],
                                       source="test", replace=False)
    finally:
        await pool.close()
