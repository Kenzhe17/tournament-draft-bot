"""Тесты extension-игры ``flag_quiz`` (EVENTS EXPANSION, contract v1).

Покрытие:
- регистрация SPEC (chat_first_correct, 25 c, catalog+media);
- bundled-каталог 195 государств: валидность, полнота имён
  RU/EN/KK, accepted-ключи, media-ссылки;
- media-манифест: права/MIME/sha256, fail-closed resolve для
  всех записей;
- хуки: make_config/public_payload/validate_action/
  compute_outcome/reveal — чистые, без утечки ответа;
- нормализация и look-alike пары (CD/CG, NE/NG, SD/SS, ID/MC,
  ISO-коды отклоняются);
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
import services.event_types.flag_quiz as fq


# ------------------------------------------------------------ fixtures

@pytest.fixture(autouse=True)
def _flag_registered():
    """SPEC регистрируется при импорте модуля; после чужих
    reset_for_tests() возвращаем его идемпотентно."""
    event_types.register(fq.SPEC)
    yield


@pytest.fixture(scope="module")
def catalog() -> dict:
    data = event_content.bundled_catalog("flag_quiz")
    assert data is not None
    return data


@pytest.fixture(scope="module")
def entries(catalog) -> dict[str, dict]:
    return {e["iso2"]: e for e in catalog["entries"]}


def _entry(entries, iso2: str) -> dict:
    return entries[iso2]


def _config(entries, iso2: str, *, prize=None) -> dict:
    prize = prize or {"type": "coins", "amount": 100}
    cfg = fq._make_config(prize, {}, random.Random(7),
                          content=_entry(entries, iso2))
    assert isinstance(cfg, dict)
    return cfg


def _ctx(cfg, text, *, uid=42, actions=None, kind="chat") -> ActionContext:
    return ActionContext(
        game_id="flag_quiz", event_id="ff000001", guild_id=1,
        channel_id=200, user_id=uid, kind=kind, action=None,
        text=text, now=time.time(), config=cfg,
        actions=actions or {},
        prize={"type": "coins", "amount": 100}, rng=random.Random(1))


def _keys(entry: dict) -> set[str]:
    return {fq._norm(a) for a in entry.get("accepted") or []}


# ------------------------------------------------------------- spec

def test_spec_registered_contract():
    spec = event_types.get_spec("flag_quiz")
    assert spec is fq.SPEC
    assert spec.input_mode == InputMode.CHAT_FIRST_CORRECT
    assert spec.duration == 25.0
    assert spec.slowmode is True and spec.item_prize is True
    assert spec.catalog is not None and spec.media is not None
    assert event_types.is_extension("flag_quiz")
    assert event_types.media_game_ids() == ("flag_quiz",)
    assert "flag_quiz" in event_types.catalog_game_ids()
    assert event_content.is_catalog_game("flag_quiz")
    assert "flag_quiz" in event_content.catalog_games()
    assert event_content.catalog_locale("flag_quiz") == "multi"


def test_new_type_disabled_by_default():
    """Rollout: без events.extension_enabled_types тип не
    выбирается (настройки не меняем — проверяем гейт)."""
    assert event_types.eligible_extensions(None, None) == []
    assert event_types.eligible_extensions(
        None, ["flag_quiz"]) == ["flag_quiz"]
    assert event_types.eligible_extensions(
        ["flag_quiz"], ["flag_quiz"]) == []


# ------------------------------------------------------------- catalog

def test_bundled_catalog_valid_and_complete(catalog):
    assert catalog["game"] == "flag_quiz"
    assert catalog["locale"] == "multi"
    assert catalog["content_version"]
    entries = catalog["entries"]
    assert len(entries) >= 150
    seen = set()
    for e in entries:
        assert e["id"] not in seen
        seen.add(e["id"])
        assert e["enabled"] is True
        assert e["difficulty"] in ("easy", "medium", "hard")
        assert e["category"].strip()
        assert isinstance(e["answer"], str) and e["answer"].strip()
        names = e["names"]
        assert all(isinstance(names.get(l), str) and names[l].strip()
                   for l in ("en", "ru", "kk"))
        assert isinstance(e["accepted"], list) and e["accepted"]
        assert e["media"]["flag"] == f"flag_{e['iso2']}"
        assert len(e["iso2"]) == 2
    # Валидатор bundled-каталога — чистый и пустой.
    assert event_content.validate_catalog(catalog, "flag_quiz") == []
    assert fq._validate_catalog(catalog) == []


def test_catalog_validator_rejects_bad(catalog):
    base = json.loads(json.dumps(catalog))
    # Без media.flag — ошибка.
    bad = json.loads(json.dumps(base))
    bad["entries"][0].pop("media")
    assert event_content.validate_catalog(bad, "flag_quiz")
    # ISO-код в accepted — ошибка.
    bad2 = json.loads(json.dumps(base))
    e0 = bad2["entries"][0]
    e0["accepted"] = list(e0["accepted"]) + [e0["iso2"].upper()]
    assert any("ISO" in err for err in
               event_content.validate_catalog(bad2, "flag_quiz"))
    # answer не из accepted — ошибка.
    bad3 = json.loads(json.dumps(base))
    bad3["entries"][0]["answer"] = "Неизвестная страна XYZ"
    assert event_content.validate_catalog(bad3, "flag_quiz")
    # Коллизия accepted между двумя странами — ошибка.
    bad4 = json.loads(json.dumps(base))
    donor = bad4["entries"][0]["accepted"][0]
    bad4["entries"][1]["accepted"] = [donor]
    bad4["entries"][1]["answer"] = donor
    assert any("shared" in err for err in
               event_content.validate_catalog(bad4, "flag_quiz"))


# ------------------------------------------------------------- media

def test_media_manifest_and_all_assets(catalog):
    manifest = event_media.bundled_manifest("flag_quiz")
    assert manifest is not None
    assert event_media.validate_manifest(manifest, "flag_quiz") == []
    assert len(manifest["assets"]) >= 150
    for e in catalog["entries"]:
        assert event_media.verify_entry_assets("flag_quiz", e) == []
    ref = event_media.resolve("flag_quiz", "flag_de")
    assert ref is not None
    assert ref.mime == "image/png"
    assert "/" not in ref.filename and "\\" not in ref.filename
    rights = manifest["assets"]["flag_de"]["rights"]
    assert rights.get("source") and rights.get("license")


# ------------------------------------------------------------- hooks

def test_make_config_and_public_payload_no_secret(entries):
    cfg = _config(entries, "de")
    assert cfg["answer"] == "Германия"
    assert cfg["media"] == {"flag": "flag_de"}
    assert cfg["iso2"] == "de" and cfg["category"] == "Европа"
    assert "germany" in cfg["answer_keys"]
    assert "германия" in cfg["answer_keys"]
    payload = fq._public_payload(cfg, now=time.time(),
                                 start_ts=time.time())
    blob = json.dumps(payload, ensure_ascii=False)
    for secret in ("Германия", "Germany", "answer", "accepted",
                   "answer_keys", "iso2", "flag_de"):
        assert secret not in blob
    assert "страна" in payload["puzzle"]
    assert "Европа" in (payload.get("hint") or "")
    # Битый/неполный content → fail-closed None.
    assert fq._make_config({}, {}, random.Random(1), content=None) is None
    assert fq._make_config({}, {}, random.Random(1),
                           content={"answer": "x"}) is None
    no_media = dict(_entry(entries, "de"))
    no_media.pop("media")
    assert fq._make_config({}, {}, random.Random(1),
                           content=no_media) is None


def test_validate_action_correct_and_race(entries):
    cfg = _config(entries, "de")
    # RU/EN/KZ-формы и регистр/пунктуация.
    for text in ("Германия", "germany", "  Германия! ", "ГЕРМАНИЯ"):
        v = fq._validate_action(_ctx(cfg, text, uid=42))
        assert v is not None and v.ok and v.finish == "correct_answer"
        assert v.patch["winner"] == 42
        assert "winner" in v.must_absent
    # Неверный ответ / ISO / не-chat — молча None.
    assert fq._validate_action(_ctx(cfg, "Франция")) is None
    assert fq._validate_action(_ctx(cfg, "DE")) is None
    assert fq._validate_action(_ctx(cfg, "Deutschland")) is None
    assert fq._validate_action(
        _ctx(cfg, "Германия", kind="guess")) is None
    # После победителя — новые попытки игнорируются.
    assert fq._validate_action(
        _ctx(cfg, "Германия", actions={"winner": 1})) is None


def test_validate_action_iso_codes_rejected(entries):
    us = _config(entries, "us")
    for good in ("США", "United States", "Америка Құрама Штаттары",
                 "АҚШ"):
        assert fq._validate_action(_ctx(us, good)) is not None
    for bad in ("US", "USA", "usa", "United States of America "
                "extra words here"):
        assert fq._validate_action(_ctx(us, bad)) is None


def test_normalization_and_lookalike_pairs(entries):
    # Похожие флаги: пары не должны пересекаться по ответам.
    pairs = [
        ("cd", "cg", {"конго", "congo", "dr congo", "republic of the congo"}),
        ("ne", "ng", {"нигер", "niger", "нигерия", "nigeria"}),
        ("sd", "ss", {"судан", "sudan", "южный судан", "south sudan"}),
        ("id", "mc", {"индонезия", "indonesia", "монако", "monaco"}),
        ("gn", "gw", {"гвинея", "guinea", "гвинея-бисау",
                      "guinea-bissau"}),
    ]
    for a, b, words in pairs:
        ka, kb = _keys(_entry(entries, a)), _keys(_entry(entries, b))
        for w in words:
            n = fq._norm(w)
            assert (n in ka) != (n in kb) or n not in ka | kb, \
                f"{a}/{b} ambiguity on {w!r}"
    # Конкретные ожидания.
    assert "конго" not in _keys(_entry(entries, "cd"))
    assert "конго" not in _keys(_entry(entries, "cg"))
    assert "нигер" in _keys(_entry(entries, "ne"))
    assert "нигер" not in _keys(_entry(entries, "ng"))
    assert "nigeria" in _keys(_entry(entries, "ng"))
    assert "nigeria" not in _keys(_entry(entries, "ne"))
    assert "судан" in _keys(_entry(entries, "sd"))
    assert "судан" not in _keys(_entry(entries, "ss"))
    assert "южный судан" in _keys(_entry(entries, "ss"))
    assert "indonesia" in _keys(_entry(entries, "id"))
    assert "indonesia" not in _keys(_entry(entries, "mc"))
    assert "monaco" in _keys(_entry(entries, "mc"))
    assert "monaco" not in _keys(_entry(entries, "id"))
    # ТРИ языка для сложных стран.
    tr = _keys(_entry(entries, "tr"))
    assert {"турция", "turkey", "türkiye"} <= tr
    ps = _keys(_entry(entries, "ps"))
    assert {"палестина", "palestine"} <= ps
    st = _keys(_entry(entries, "st"))
    assert "sao tome" in st


def test_attempt_shaped():
    assert fq._attempt_shaped("Германия")
    assert fq._attempt_shaped("United States")
    assert fq._attempt_shaped("Сан-Томе и Принсипи")
    assert fq._attempt_shaped("Босния и Герцеговина")
    assert not fq._attempt_shaped("")
    assert not fq._attempt_shaped("12345")
    assert not fq._attempt_shaped("x" * 120)
    assert not fq._attempt_shaped("hello 👋")


def test_compute_outcome_and_reveal(entries):
    cfg = _config(entries, "de")
    out = fq._compute_outcome(cfg, {"winner": 42},
                              {"type": "coins", "amount": 250},
                              time.time())
    assert out["winners"] == [42] and out["payout"] == 250
    assert out["reason"] == "correct_answer"
    item = fq._compute_outcome(cfg, {"winner": 7},
                               {"type": "item", "amount": 0,
                                "item_id": "sword"}, time.time())
    assert item["winners"] == [7] and item["payout"] is None
    none = fq._compute_outcome(cfg, {}, {"type": "coins", "amount": 1},
                               time.time())
    assert none["winners"] == [] and none["reason"] == "timeout"
    assert fq._reveal(cfg) == "Германия"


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


def _session(game, config, prize=None, event_id="ff000001",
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
    cfg = _config(entries, "de")
    cog = _cog()
    s = _session("flag_quiz", cfg)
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
        await cog._handle_chat_answer(_chat_msg("Германия", 42), s)
    assert s.actions.get("winner") == 42
    assert s.finished is True
    assert patcher.await_count == 1
    assert patcher.await_args.kwargs.get("must_absent") == ["winner"] \
        or "winner" in (patcher.await_args.kwargs.get("must_absent")
                        or [])
    assert grant.await_count == 1
    # Неверный ответ — молча, событие живо, patch не вызывался.
    s2 = _session("flag_quiz", cfg, event_id="ff000002",
                  actions={})
    s2.message = SimpleNamespace(edit=AsyncMock(), reply=AsyncMock())
    cog._register_session(s2)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as patcher2:
        await cog._handle_chat_answer(_chat_msg("Франция", 43), s2)
    assert patcher2.await_count == 0
    assert s2.finished is False


# ------------------------------------------------------------- PG

@pytest.mark.asyncio
async def test_flag_quiz_catalog_pg(tmp_path):
    """PG (pgserver): seed_bundled валидирует каталог через
    spec.catalog, pick выдаёт запись с media, release освобождает;
    невалидный import отклоняется атомарно."""
    pgserver = pytest.importorskip("pgserver")
    asyncpg = pytest.importorskip("asyncpg")
    from storage.event_content_store import EventContentStore

    srv = pgserver.get_server(str(tmp_path / "pgdata_flag"))
    pool = await asyncpg.create_pool(srv.get_uri(), min_size=1,
                                     max_size=2)
    try:
        store = EventContentStore(pool)
        await store.ensure_schema()
        entries = event_content.bundled_entries("flag_quiz")
        assert len(entries) >= 150
        res = await store.seed_bundled(
            "flag_quiz", entries, event_content.bundled_version(
                "flag_quiz"))
        assert res["inserted"] == len(entries)
        picked = await store.pick(
            "flag_quiz", guild_id="g1", event_id="ev1",
            rng=random.Random(3))
        assert picked is not None
        assert picked["media"]["flag"].startswith("flag_")
        assert event_media.verify_entry_assets("flag_quiz",
                                               picked) == []
        await store.release_event("ev1")
        # Импорт записи с ISO-кодом в accepted — атомарный отказ.
        bad = {"id": "flag_bad", "enabled": True, "difficulty": "easy",
               "category": "Европа", "answer": "Testland",
               "names": {"en": "Testland", "ru": "Тестланд",
                         "kk": "Тестланд"},
               "accepted": ["Testland", "ZZ"],
               "iso2": "zz", "iso3": "ZZZ",
               "media": {"flag": "flag_zz"}}
        with pytest.raises(Exception):
            await store.import_catalog("flag_quiz", [bad],
                                       source="test", replace=False)
    finally:
        await pool.close()
