"""Тесты extension-игры ``outline_quiz`` (contract v1).

Покрытие:
- регистрация SPEC (chat_first_correct, 30 c, catalog+media);
- bundled-каталог 187 стран Natural Earth: валидность, accepted,
  media-ссылки, отсутствие коллизий ответов;
- media-манифест: права/MIME/sha256, fail-closed resolve;
- хуки: make_config/public_payload/validate_action/
  compute_outcome/reveal — чистые, без утечки ответа;
- нормализация и look-alike пары (Конго/Гвинея/Корея/Судан);
- интеграция с CoinDropCog chat-путём (моки PG);
- PG-тест каталога (pgserver): seed_bundled → pick → release.
"""
from __future__ import annotations

import json
import random
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from services import event_content, event_media, event_types
from services.event_types import ActionContext, InputMode
import services.event_types.outline_quiz as oq


@pytest.fixture(autouse=True)
def _outline_registered():
    event_types.register(oq.SPEC)
    yield


@pytest.fixture(scope="module")
def catalog() -> dict:
    data = event_content.bundled_catalog("outline_quiz")
    assert data is not None
    return data


@pytest.fixture(scope="module")
def entries(catalog) -> list[dict]:
    return catalog["entries"]


def _by_answer(entries, answer: str) -> dict:
    for e in entries:
        if e["answer"] == answer:
            return e
    raise AssertionError(f"entry not found: {answer}")


def _config(entries, answer: str, *, prize=None) -> dict:
    prize = prize or {"type": "coins", "amount": 100}
    cfg = oq.make_config(prize, {}, random.Random(7),
                         content=_by_answer(entries, answer))
    assert isinstance(cfg, dict)
    return cfg


def _ctx(cfg, text, *, uid=42, actions=None, kind="chat") -> ActionContext:
    return ActionContext(
        game_id="outline_quiz", event_id="oq000001", guild_id=1,
        channel_id=200, user_id=uid, kind=kind, action=None,
        text=text, now=time.time(), config=cfg,
        actions=actions or {},
        prize={"type": "coins", "amount": 100}, rng=random.Random(1))


def _keys(entry: dict) -> set[str]:
    return {oq.normalize(a) for a in entry.get("accepted") or []}


# ------------------------------------------------------------- spec

def test_spec_registered_contract():
    spec = event_types.get_spec("outline_quiz")
    assert spec is oq.SPEC
    assert spec.input_mode == InputMode.CHAT_FIRST_CORRECT
    assert spec.duration == 30.0
    assert spec.slowmode is True and spec.item_prize is True
    assert spec.catalog is not None and spec.media is not None
    assert event_types.is_extension("outline_quiz")
    assert "outline_quiz" in event_types.catalog_game_ids()
    assert "outline_quiz" in event_types.media_game_ids()
    assert event_content.is_catalog_game("outline_quiz")
    assert "outline_quiz" in event_content.catalog_games()
    assert event_content.catalog_locale("outline_quiz") == "ru"


def test_discover_finds_outline_quiz():
    event_types.reset_for_tests()
    try:
        event_types.discover()
        spec = event_types.get_spec("outline_quiz")
        assert spec is not None and spec.game_id == "outline_quiz"
    finally:
        event_types.register(oq.SPEC)


def test_new_type_disabled_by_default():
    assert event_types.eligible_extensions(None, None) == []
    assert event_types.eligible_extensions(
        None, ["outline_quiz"]) == ["outline_quiz"]
    assert event_types.eligible_extensions(
        ["outline_quiz"], ["outline_quiz"]) == []


# ------------------------------------------------------------- catalog

def test_bundled_catalog_valid_and_complete(catalog):
    assert catalog["game"] == "outline_quiz"
    assert catalog["locale"] == "ru"
    assert catalog["content_version"]
    entries = catalog["entries"]
    assert len(entries) >= 130
    assert len(entries) == 187
    seen = set()
    for e in entries:
        assert e["id"] not in seen
        seen.add(e["id"])
        assert e["enabled"] is True
        assert e["difficulty"] in ("easy", "medium", "hard")
        assert e["category"].strip()
        assert isinstance(e["answer"], str) and e["answer"].strip()
        assert isinstance(e["accepted"], list) and e["accepted"]
        assert isinstance(e["media"], dict) \
            and e["media"].get("outline")
    assert event_content.validate_catalog(catalog, "outline_quiz") == []
    assert oq.validate_catalog(catalog) == []


def test_catalog_validator_rejects_bad(catalog):
    base = json.loads(json.dumps(catalog))
    bad = json.loads(json.dumps(base))
    bad["entries"][0].pop("media")
    assert oq.validate_catalog(bad)
    bad2 = json.loads(json.dumps(base))
    bad2["entries"][0]["answer"] = "Неизвестная страна XYZ"
    assert oq.validate_catalog(bad2)
    bad3 = json.loads(json.dumps(base))
    donor = bad3["entries"][0]["accepted"][0]
    bad3["entries"][1]["accepted"] = [donor]
    bad3["entries"][1]["answer"] = donor
    bad3["entries"][1]["media"] = {"outline": "outline_dup"}
    assert oq.validate_catalog(bad3)
    bad4 = json.loads(json.dumps(base))
    bad4["entries"][1]["media"] = dict(bad4["entries"][0]["media"])
    assert any("duplicate media" in err
               for err in oq.validate_catalog(bad4))


# ------------------------------------------------------------- media

def test_media_manifest_and_all_assets(catalog):
    manifest = event_media.bundled_manifest("outline_quiz")
    assert manifest is not None
    assert event_media.validate_manifest(manifest, "outline_quiz") == []
    assert len(manifest["assets"]) == len(catalog["entries"])
    for e in catalog["entries"]:
        assert event_media.verify_entry_assets("outline_quiz", e) == []
    first = catalog["entries"][0]["media"]["outline"]
    ref = event_media.resolve("outline_quiz", first)
    assert ref is not None
    assert ref.mime == "image/png"
    assert "/" not in ref.filename and "\\" not in ref.filename
    rights = manifest["assets"][first]["rights"]
    assert rights.get("source") and rights.get("license")
    # PNG без текстовых чанков и с альфой.
    from PIL import Image
    with Image.open(ref.path) as im:
        assert im.size == (512, 512)
        assert im.mode == "RGBA"
        assert im.getchannel("A").getbbox() is not None


# ------------------------------------------------------------- hooks

def test_make_config_and_public_payload_no_secret(entries):
    cfg = _config(entries, "Германия")
    assert cfg["answer"] == "Германия"
    assert cfg["media"] == {"outline": cfg["media"]["outline"]}
    assert cfg["content_category"] == "Европа"
    assert "германия" in cfg["answer_keys"]
    assert "germany" in cfg["answer_keys"]
    payload = oq.public_payload(cfg, now=time.time(),
                                start_ts=time.time())
    blob = json.dumps(payload, ensure_ascii=False)
    for secret in ("Германия", "Germany", "answer", "accepted",
                   "answer_keys", "content_id", "outline_"):
        assert secret not in blob
    assert "контур" in payload["puzzle"]
    assert "Европа" in (payload.get("hint") or "")
    # Битый/неполный content → fail-closed None.
    assert oq.make_config({}, {}, random.Random(1), content=None) is None
    assert oq.make_config({}, {}, random.Random(1),
                          content={"answer": "x"}) is None
    no_media = dict(_by_answer(entries, "Германия"))
    no_media.pop("media")
    assert oq.make_config({}, {}, random.Random(1),
                          content=no_media) is None


def test_validate_action_correct_and_race(entries):
    cfg = _config(entries, "Германия")
    for text in ("Германия", "germany", "  Германия! ", "ГЕРМАНИЯ"):
        v = oq.validate_action(_ctx(cfg, text, uid=42))
        assert v is not None and v.ok and v.finish == "correct_answer"
        assert v.patch["winner"] == 42
        assert "winner" in v.must_absent
    assert oq.validate_action(_ctx(cfg, "Франция")) is None
    assert oq.validate_action(_ctx(cfg, "DE")) is None
    assert oq.validate_action(
        _ctx(cfg, "Германия", kind="guess")) is None
    assert oq.validate_action(
        _ctx(cfg, "Германия", actions={"winner": 1})) is None


def test_validate_action_aliases_and_normalization(entries):
    us = _config(entries, "США")
    for good in ("США", "United States", "Соединённые Штаты",
                 "Соединенные Штаты Америки", "US"):
        assert oq.validate_action(_ctx(us, good)) is not None
    for bad in ("America", "С", "СШ", "United States of America "
                "extra words here"):
        assert oq.validate_action(_ctx(us, bad)) is None
    civ = _config(entries, "Кот-д’Ивуар")
    for good in ("Кот-д’Ивуар", "Кот д Ивуар", "Côte d'Ivoire",
                 "Cote d Ivoire", "Ивуар"):
        assert oq.validate_action(_ctx(civ, good)) is not None


def test_normalization_and_lookalike_pairs(entries):
    pairs = [
        ("Республика Конго", "Демократическая Республика Конго",
         {"конго", "congo", "республика конго", "демократическая "
          "республика конго"}),
        ("Гвинея", "Экваториальная Гвинея",
         {"гвинея", "guinea", "экваториальная гвинея"}),
        ("Гвинея", "Гвинея-Бисау",
         {"гвинея", "guinea", "гвинея-бисау", "guinea-bissau"}),
        ("Судан", "Южный Судан",
         {"судан", "sudan", "южный судан", "south sudan"}),
        ("Южная Корея", "Северная Корея",
         {"южная корея", "северная корея", "south korea",
          "north korea"}),
    ]
    for a, b, words in pairs:
        ka, kb = _keys(_by_answer(entries, a)), \
            _keys(_by_answer(entries, b))
        for w in words:
            n = oq.normalize(w)
            assert (n in ka) != (n in kb) or n not in ka | kb, \
                f"{a}/{b} ambiguity on {w!r}"
    assert "конго" not in _keys(_by_answer(entries,
                                           "Республика Конго"))
    assert "конго" not in _keys(_by_answer(entries,
                                           "Демократическая "
                                           "Республика Конго"))
    assert "sudan" in _keys(_by_answer(entries, "Судан"))
    assert "sudan" not in _keys(_by_answer(entries, "Южный Судан"))
    assert "south sudan" in _keys(_by_answer(entries, "Южный Судан"))


def test_attempt_shaped():
    assert oq.attempt_shaped("Германия")
    assert oq.attempt_shaped("United States")
    assert oq.attempt_shaped("Сан-Томе и Принсипи")
    assert oq.attempt_shaped("Папуа — Новая Гвинея")
    assert oq.attempt_shaped("Босния и Герцеговина")
    assert not oq.attempt_shaped("")
    assert not oq.attempt_shaped("12345")
    assert not oq.attempt_shaped("x" * 120)
    assert not oq.attempt_shaped("hello 👋")


def test_compute_outcome_and_reveal(entries):
    cfg = _config(entries, "Германия")
    out = oq.compute_outcome(cfg, {"winner": 42},
                             {"type": "coins", "amount": 250},
                             time.time())
    assert out["winners"] == [42] and out["payout"] == 250
    assert out["reason"] == "correct_answer"
    item = oq.compute_outcome(cfg, {"winner": 7},
                              {"type": "item", "amount": 0,
                               "item_id": "sword"}, time.time())
    assert item["winners"] == [7] and item["payout"] is None
    none = oq.compute_outcome(cfg, {}, {"type": "coins", "amount": 1},
                              time.time())
    assert none["winners"] == [] and none["reason"] == "timeout"
    assert oq.reveal(cfg) == "Германия"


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


def _session(game, config, prize=None, event_id="oq000001",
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
    _no_event_db(monkeypatch)
    cfg = _config(entries, "Германия")
    cog = _cog()
    s = _session("outline_quiz", cfg)
    s.message = SimpleNamespace(edit=AsyncMock(), reply=AsyncMock())
    s.published_ts = s.start_ts
    cog._register_session(s)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock(return_value=True)) as patcher, \
         patch("cogs.coin_drop.event_store.finish",
               new=AsyncMock(return_value={"state": "f"})), \
         patch("cogs.coin_drop.grant_event_reward",
               new=AsyncMock(return_value="credited")) as grant:
        await cog._handle_chat_answer(_chat_msg("Германия", 42), s)
    assert s.actions.get("winner") == 42
    assert s.finished is True
    assert patcher.await_count == 1
    assert "winner" in (patcher.await_args.kwargs.get("must_absent")
                        or [])
    assert grant.await_count == 1
    s2 = _session("outline_quiz", cfg, event_id="oq000002",
                  actions={})
    s2.message = SimpleNamespace(edit=AsyncMock(), reply=AsyncMock())
    cog._register_session(s2)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as patcher2:
        await cog._handle_chat_answer(_chat_msg("Франция", 43), s2)
    assert patcher2.await_count == 0
    assert s2.finished is False


@pytest.mark.asyncio
async def test_session_files_media_attachment(entries, monkeypatch):
    """config["media"] → _session_files отдаёт discord.File с
    opaque-именем манифеста (как у flag_quiz/movie_frame)."""
    from cogs import coin_drop
    cfg = _config(entries, "Германия")
    s = _session("outline_quiz", cfg)
    files = coin_drop.CoinDropCog._session_files(s)
    assert len(files) == 1
    assert files[0].filename.endswith(".png")
    assert "/" not in files[0].filename and "\\" not in files[0].filename


# ------------------------------------------------------------- PG

@pytest.mark.asyncio
async def test_outline_quiz_catalog_pg(tmp_path):
    pgserver = pytest.importorskip("pgserver")
    asyncpg = pytest.importorskip("asyncpg")
    from storage.event_content_store import EventContentStore

    srv = pgserver.get_server(str(tmp_path / "pgdata_outline"))
    pool = await asyncpg.create_pool(srv.get_uri(), min_size=1,
                                     max_size=2)
    try:
        store = EventContentStore(pool)
        await store.ensure_schema()
        entries = event_content.bundled_entries("outline_quiz")
        assert len(entries) == 187
        res = await store.seed_bundled(
            "outline_quiz", entries, event_content.bundled_version(
                "outline_quiz"))
        assert res["inserted"] == len(entries)
        picked = await store.pick(
            "outline_quiz", guild_id="g1", event_id="ev1",
            rng=random.Random(3))
        assert picked is not None
        assert picked["media"]["outline"].startswith("outline_")
        assert event_media.verify_entry_assets("outline_quiz",
                                               picked) == []
        await store.release_event("ev1")
        bad = {"id": "oq_bad", "enabled": True, "difficulty": "easy",
               "category": "Европа", "answer": "Testland",
               "accepted": ["Testland"]}
        with pytest.raises(Exception):
            await store.import_catalog("outline_quiz", [bad],
                                       source="test", replace=False)
        # Манифест fail-closed: несуществующий asset не резолвится.
        ghost = dict(bad, media={"outline": "outline_missing"})
        assert event_media.verify_entry_assets("outline_quiz",
                                               ghost) != []
        assert event_media.resolve("outline_quiz",
                                   "outline_missing") is None
    finally:
        await pool.close()
