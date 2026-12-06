"""Тесты extension-игры ``geo_guess`` (EVENT EXTENSION CONTRACT v1).

Покрытие: регистрация/discovery GameSpec, bundled-каталог 150 мест
(30 enabled+licensed, 120 pending fail-closed), media-манифест
Wikimedia Commons (sha256/rights/MIME), чистые хуки
make_config/public_payload/validate_action/compute_outcome/reveal,
нормализация RU/EN/KK, отсутствие утечек ответа, chat_first_correct
через CoinDrop-контур и PG pick/release.
"""
from __future__ import annotations

import json
import random
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from services import event_content, event_media, event_types
from services.event_types import ActionContext, ActionVerdict, InputMode
import services.event_types.geo_guess as gg

GAME = "geo_guess"
CATALOG = (Path(__file__).resolve().parents[1]
           / "content" / "events" / "geo_guess.json")


@pytest.fixture(autouse=True)
def _registry():
    event_types.reset_for_tests()
    try:
        event_types.register(gg.SPEC)
    except ValueError:
        pass
    yield
    event_types.reset_for_tests()


def _spec():
    spec = event_types.get_spec(GAME)
    assert spec is gg.SPEC
    return spec


def _catalog() -> dict:
    return json.loads(CATALOG.read_text(encoding="utf-8"))


def _enabled(data: dict | None = None) -> list[dict]:
    return [e for e in (data or _catalog())["entries"]
            if e.get("enabled") is True]


def _entry(answer: str, mode: str | None = None) -> dict:
    for e in _enabled():
        if e.get("answer") == answer and \
                (mode is None or e.get("mode") == mode):
            return e
    raise AssertionError(f"enabled entry not found: {mode}:{answer}")


def _pending() -> dict:
    return next(e for e in _catalog()["entries"]
                if e.get("media_status") == "pending_license")


def _ctx(cfg: dict, text: str | None, *, uid: int = 42,
         actions: dict | None = None, kind: str = "chat") -> ActionContext:
    return ActionContext(
        game_id=GAME, event_id="gg000001", guild_id=1, channel_id=200,
        user_id=uid, kind=kind, action=None, text=text, now=time.time(),
        config=cfg, actions=actions or {},
        prize={"type": "coins", "amount": 100, "item_id": None},
        rng=random.Random(1))


# ----------------------------------------------------------------- spec

def test_spec_registered_contract():
    spec = _spec()
    assert spec.game_id == GAME
    assert spec.title == gg.TITLE
    assert spec.input_mode == InputMode.CHAT_FIRST_CORRECT
    assert spec.duration == gg.DURATION == 40.0
    assert spec.slowmode is True and spec.item_prize is True
    assert spec.catalog is not None and spec.media is not None
    assert spec.catalog.locale == "multi"
    assert spec.media.manifest == \
        "content/events/media/geo_guess/manifest.json"
    assert event_types.is_extension(GAME)
    assert event_types.catalog_game_ids() == (GAME,)
    assert event_types.media_game_ids() == (GAME,)
    assert GAME in event_content.catalog_games()
    assert event_content.is_catalog_game(GAME)
    assert event_content.catalog_locale(GAME) == "multi"
    # Rollout: без per-guild enabled_types тип не выбирается.
    assert event_types.eligible_extensions(None, None) == []
    assert event_types.eligible_extensions(None, [GAME]) == [GAME]
    assert event_types.eligible_extensions([GAME], [GAME]) == []


def test_discover_registers_geo_guess():
    event_types.reset_for_tests()
    event_types.discover()
    assert event_types.get_spec(GAME) is gg.SPEC
    assert GAME in event_types.extension_ids()
    assert GAME in event_types.catalog_game_ids()
    assert GAME in event_types.media_game_ids()


# --------------------------------------------------------------- catalog

def test_bundled_catalog_valid_and_stats():
    spec = _spec()
    bundled = spec.catalog.bundled()
    assert bundled is not None
    assert bundled["game"] == GAME
    assert bundled["schema_version"] == 1
    assert bundled["locale"] == "multi"
    assert bundled["content_version"]
    entries = bundled["entries"]
    assert len(entries) == 150
    assert spec.catalog.validate(bundled) == []
    assert event_content.validate_catalog(bundled, GAME) == []
    assert spec.catalog.bundled_version() == bundled["content_version"]

    stats = gg.catalog_stats(bundled)
    assert stats["tasks"] == 150
    assert stats["enabled"] == stats["licensed"] == 30
    assert stats["by_mode"] == {"country": 69, "city": 81}
    assert set(stats["by_region"]) == set(gg.REGIONS)
    assert all(stats["by_region"][r] > 0 for r in gg.REGIONS)
    assert all(stats["by_difficulty"][d] > 0 for d in gg.DIFFICULTIES)
    assert sum(e["country_code"] == "KZ" for e in entries) >= 5
    assert len({e["country_code"] for e in entries}) >= 50

    for e in entries:
        if e["enabled"] is True:
            assert e["media_status"] == "licensed"
            assert e["media"]["photo"].startswith("geo_ph_")
        else:
            assert e["enabled"] is False
            assert e["media_status"] == "pending_license"
            assert e["media"]["photo"].startswith("geo_pending_")

    pseudo = {"schema_version": 1, "content_version": "x",
              "locale": "multi", "game": GAME,
              "entries": entries[:10]}
    assert spec.catalog.validate(pseudo) == []


def test_catalog_validator_rejects_bad():
    spec = _spec()
    base = _catalog()

    bad_media = json.loads(json.dumps(base))
    next(e for e in bad_media["entries"]
         if e["enabled"])["media"] = {}
    assert spec.catalog.validate(bad_media)

    bad_enable = json.loads(json.dumps(base))
    pend = next(e for e in bad_enable["entries"]
                if e["media_status"] == "pending_license")
    pend["enabled"] = True
    assert any("pending" in err for err in
               spec.catalog.validate(bad_enable))

    bad_status = json.loads(json.dumps(base))
    lic = next(e for e in bad_status["entries"] if e["enabled"])
    lic["media"] = {"photo": "geo_pending_" + lic["id"][4:]}
    assert spec.catalog.validate(bad_status)

    bad_dup = json.loads(json.dumps(base))
    countries = [e for e in bad_dup["entries"] if e["mode"] == "country"]
    donor = countries[0]["accepted"][0]
    countries[1]["answer"] = donor
    countries[1]["accepted"] = [donor]
    assert any("duplicate" in err for err in
               spec.catalog.validate(bad_dup))


# ----------------------------------------------------------------- media

def test_media_manifest_and_assets():
    manifest = event_media.bundled_manifest(GAME)
    assert manifest is not None
    assert manifest["game"] == GAME
    assert event_media.validate_manifest(manifest, GAME) == []
    assets = event_media.manifest_assets(manifest)
    assert len(assets) == 30

    for e in _enabled():
        assert event_media.verify_entry_assets(GAME, e) == []
        ref = event_media.resolve(GAME, e["media"]["photo"])
        assert ref is not None
        assert ref.mime == "image/jpeg"
        assert "/" not in ref.filename and "\\" not in ref.filename
        assert ref.rights.get("source") and ref.rights.get("license")

    for e in _catalog()["entries"]:
        if e["media_status"] == "pending_license":
            assert event_media.verify_entry_assets(GAME, e) == \
                [e["media"]["photo"]]


# ----------------------------------------------------------------- hooks

def test_make_config_and_public_payload_no_secret():
    spec = _spec()
    entry = _entry("Астана", mode="city")
    cfg = spec.make_config({"type": "coins", "amount": 120}, {},
                           random.Random(7), content=entry)
    assert isinstance(cfg, dict)
    assert cfg["answer"] == "Астана"
    assert cfg["accepted"] == entry["accepted"]
    assert cfg["mode"] == "city" and cfg["answer_level"] == "city"
    assert cfg["content_id"] == entry["id"]
    assert cfg["media"] == entry["media"]
    assert "astana" in cfg["answer_keys"]
    assert "нур султан" in cfg["answer_keys"]
    assert event_media.verify_config_assets(GAME, cfg, entry) == []

    payload = spec.public_payload(cfg, now=time.time())
    blob = json.dumps(payload, ensure_ascii=False)
    secrets = [entry["answer"], entry["country_code"],
               entry["media"]["photo"], "answer_keys", "accepted"]
    secrets += list(entry["accepted"])
    for secret in secrets:
        assert secret not in blob
    assert "город" in payload["puzzle"]

    country = _entry("Франция", mode="country")
    ccfg = spec.make_config({}, {}, random.Random(1), content=country)
    cpayload = spec.public_payload(ccfg, now=time.time())
    assert "страну" in cpayload["puzzle"]
    assert country["answer"] not in json.dumps(
        cpayload, ensure_ascii=False)

    # Fail-closed: нет content / pending / битая media → None.
    assert spec.make_config({}, {}, random.Random(1), content=None) is None
    assert spec.make_config({}, {}, random.Random(1),
                            content=_pending()) is None
    bad = dict(_entry("Париж", mode="city"))
    bad["media"] = {"photo": "geo_pending_" + bad["id"][4:]}
    bad["media_status"] = "licensed"
    assert spec.make_config({}, {}, random.Random(1),
                            content=bad) is None


def test_validate_action_correct_wrong_and_race():
    spec = _spec()
    cfg = spec.make_config({}, {}, random.Random(1),
                           content=_entry("Астана", mode="city"))
    for text in ("Астана", "astana", "  ASTANA! ", "Нур-Султан",
                 "Nur-Sultan", "Нұр-Сұлтан", "астана"):
        v = spec.validate_action(_ctx(cfg, text, uid=42))
        assert isinstance(v, ActionVerdict) and v.ok
        assert v.finish == "correct_answer"
        assert v.patch["winner"] == 42
        assert "winner" in v.must_absent
    for text in ("Алматы", "Астана extra words", "", "12345",
                 "hello 👋"):
        assert spec.validate_action(_ctx(cfg, text)) is None
    assert spec.validate_action(
        _ctx(cfg, "Астана", kind="button")) is None
    assert spec.validate_action(
        _ctx(cfg, "Астана", actions={"winner": 1})) is None


def test_attempt_shaped_and_normalization():
    assert gg.attempt_shaped("Астана")
    assert gg.attempt_shaped("Нур-Султан")
    assert gg.attempt_shaped("United States")
    assert not gg.attempt_shaped("")
    assert not gg.attempt_shaped("12345")
    assert not gg.attempt_shaped("x" * 100)
    assert not gg.attempt_shaped("hello 👋")
    assert gg.normalize("  НУР-СУЛТАН  ") == "нур султан"
    assert gg.normalize("Nur-Sultan") == "nur sultan"
    assert gg.normalize("Нұр-Сұлтан") == "нұр сұлтан"
    assert gg.answer_matches("ASTANA!", ["Астана", "Astana"])
    assert not gg.answer_matches("Алматы", ["Астана", "Astana"])


def test_compute_outcome_reveal_result_extra():
    spec = _spec()
    entry = _entry("Москва", mode="city")
    cfg = spec.make_config({}, {}, random.Random(1), content=entry)
    prize = {"type": "coins", "amount": 250}
    out = spec.compute_outcome(cfg, {"winner": 42}, prize, time.time())
    assert out["winners"] == [42]
    assert out["reason"] == "correct_answer"
    assert out["payout"] == 250
    item = spec.compute_outcome(cfg, {"winner": "7"},
                                {"type": "item", "amount": 0},
                                time.time())
    assert item["winners"] == [7] and item["payout"] is None
    none = spec.compute_outcome(cfg, {}, prize, time.time())
    assert none["winners"] == [] and none["reason"] == "timeout"
    bad = spec.compute_outcome(cfg, {"winner": "x"}, prize,
                               time.time())
    assert bad["winners"] == [] and bad["reason"] == "no_winner"
    assert spec.reveal(cfg) == "Москва (город)"
    extra = spec.result_extra(cfg, out)
    assert "Режим: город" in extra
    assert "Регион: СНГ" in extra


# ------------------------------------------------- CoinDrop chat path

def _no_event_db(monkeypatch):
    from cogs import coin_drop
    monkeypatch.setattr(coin_drop.event_store, "get",
                        AsyncMock(return_value=None))

    def _fake_settle(eid, res):
        payload = res({}) if callable(res) else res
        outcome = (payload.get("outcome")
                   if isinstance(payload, dict) and "outcome" in payload
                   else payload)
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


def _session(game: str, config: dict, prize=None, event_id="gg000001",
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


def _chat_msg(text: str, uid: int = 42):
    return SimpleNamespace(
        content=text, edited_at=None,
        created_at=datetime.now(timezone.utc),
        author=SimpleNamespace(id=uid),
        guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=200))


@pytest.mark.asyncio
async def test_chat_first_correct_dispatch(monkeypatch):
    _no_event_db(monkeypatch)
    spec = _spec()
    cfg = spec.make_config({"type": "coins", "amount": 100}, {},
                           random.Random(3),
                           content=_entry("Астана", mode="city"))
    cog = _cog()
    s = _session(GAME, cfg)
    s.message = SimpleNamespace(edit=AsyncMock(), reply=AsyncMock())
    s.published_ts = s.start_ts
    cog._register_session(s)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock(return_value=True)) as patcher, \
         patch("cogs.coin_drop.event_store.finish",
               new=AsyncMock(return_value={"state": "f"})), \
         patch("cogs.coin_drop.grant_event_reward",
               new=AsyncMock(return_value="credited")) as grant:
        await cog._handle_chat_answer(_chat_msg("astana", 42), s)
    assert s.actions.get("winner") == 42
    assert s.finished is True
    assert patcher.await_count == 1
    assert "winner" in (patcher.await_args.kwargs.get("must_absent") or [])
    assert grant.await_count == 1

    s2 = _session(GAME, cfg, event_id="gg000002", actions={})
    s2.message = SimpleNamespace(edit=AsyncMock(), reply=AsyncMock())
    cog._register_session(s2)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as patcher2:
        await cog._handle_chat_answer(_chat_msg("Алматы", 43), s2)
    assert patcher2.await_count == 0
    assert s2.finished is False


# ------------------------------------------------------------------- PG

@pytest.mark.asyncio
async def test_geo_guess_catalog_pg(tmp_path):
    pgserver = pytest.importorskip("pgserver")
    asyncpg = pytest.importorskip("asyncpg")
    from storage.event_content_store import EventContentStore

    srv = pgserver.get_server(str(tmp_path / "pgdata_geo"))
    pool = await asyncpg.create_pool(srv.get_uri(), min_size=1,
                                     max_size=2)
    try:
        store = EventContentStore(pool)
        await store.ensure_schema()
        entries = event_content.bundled_entries(GAME)
        assert len(entries) == 150
        res = await store.seed_bundled(
            GAME, entries, event_content.bundled_version(GAME))
        assert res["inserted"] == len(entries)
        picked = await store.pick(
            GAME, guild_id="g1", event_id="ev1",
            rng=random.Random(3))
        assert picked is not None
        assert picked["enabled"] is True
        assert picked["media_status"] == "licensed"
        assert event_media.verify_entry_assets(GAME, picked) == []
        cfg = gg.make_config(
            {"type": "coins", "amount": 100}, {}, random.Random(1),
            content=picked)
        assert isinstance(cfg, dict)
        assert event_media.verify_config_assets(GAME, cfg, picked) == []
        await store.release_event("ev1")

        bad = {"id": "geo_bad", "enabled": True, "difficulty": "easy",
               "category": "Европа", "mode": "country",
               "answer": "Тестланд", "accepted": ["Тестланд"],
               "country_code": "ZZ", "region": "europe",
               "question": "Угадайте страну по фотографии места.",
               "media_status": "pending_license",
               "media": {"photo": "geo_pending_bad"},
               "source_refs": ["test"]}
        with pytest.raises(Exception):
            await store.import_catalog(GAME, [bad],
                                       source="test", replace=False)
    finally:
        await pool.close()
