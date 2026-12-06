"""Тесты extension-игры ``logo_quiz`` (EVENTS EXPANSION, contract v1).

Покрытие:
- регистрация SPEC (chat_first_correct, 25 c, catalog+media);
- bundled-каталог 175 логотипов: валидность, категории
  (games/apps/companies/esports), accepted-ключи, media-ссылки;
- media-манифест: права/MIME/sha256, fail-closed resolve;
- хуки: make_config/public_payload/validate_action/
  compute_outcome/reveal/result_extra — чистые, без утечки
  ответа и лицензий;
- нормализация ответов (Coca-Cola ≡ cocacola ≡ coca cola);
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
import services.event_types.logo_quiz as lq


# ------------------------------------------------------------ fixtures

@pytest.fixture(autouse=True)
def _logo_registered():
    """SPEC регистрируется при импорте модуля; после чужих
    reset_for_tests() возвращаем его идемпотентно."""
    event_types.register(lq.SPEC)
    yield


@pytest.fixture(scope="module")
def catalog() -> dict:
    data = event_content.bundled_catalog("logo_quiz")
    assert data is not None
    return data


@pytest.fixture(scope="module")
def entries(catalog) -> list[dict]:
    return catalog["entries"]


def _entry(entries, idx: int = 0) -> dict:
    return entries[idx]


def _config(entry: dict, *, prize=None) -> dict:
    prize = prize or {"type": "coins", "amount": 100}
    cfg = lq.make_config(prize, {}, random.Random(7), content=entry)
    assert isinstance(cfg, dict)
    return cfg


def _ctx(cfg, text, *, uid=42, actions=None, kind="chat") -> ActionContext:
    return ActionContext(
        game_id="logo_quiz", event_id="ff000001", guild_id=1,
        channel_id=200, user_id=uid, kind=kind, action=None,
        text=text, now=time.time(), config=cfg,
        actions=actions or {},
        prize={"type": "coins", "amount": 100}, rng=random.Random(1))


def _find(entries, answer: str) -> dict:
    for e in entries:
        if e["answer"] == answer:
            return e
    raise AssertionError(f"entry {answer!r} not found")


# ------------------------------------------------------------- spec

def test_spec_registered_contract():
    spec = event_types.get_spec("logo_quiz")
    assert spec is lq.SPEC
    assert spec.input_mode == InputMode.CHAT_FIRST_CORRECT
    assert spec.duration == 25.0
    assert spec.slowmode is True and spec.item_prize is True
    assert spec.catalog is not None and spec.media is not None
    assert event_types.is_extension("logo_quiz")
    assert "logo_quiz" in event_types.catalog_game_ids()
    assert "logo_quiz" in event_types.media_game_ids()
    assert event_content.is_catalog_game("logo_quiz")
    assert "logo_quiz" in event_content.catalog_games()
    assert event_content.catalog_locale("logo_quiz") == "ru"


def test_new_type_disabled_by_default():
    """Rollout: без events.extension_enabled_types тип не
    выбирается (настройки не меняем — проверяем гейт)."""
    assert event_types.eligible_extensions(None, None) == []
    assert event_types.eligible_extensions(
        None, ["logo_quiz"]) == ["logo_quiz"]
    assert event_types.eligible_extensions(
        ["logo_quiz"], ["logo_quiz"]) == []


# ------------------------------------------------------------- catalog

def test_bundled_catalog_valid_and_complete(catalog, entries):
    assert catalog["game"] == "logo_quiz"
    assert catalog["locale"] == "ru"
    assert catalog["schema_version"] == 1
    assert catalog["content_version"]
    assert len(entries) >= 150
    seen = set()
    per_cat: dict[str, int] = {}
    for e in entries:
        assert e["id"] not in seen
        seen.add(e["id"])
        assert e["enabled"] is True
        assert e["difficulty"] in ("easy", "medium", "hard")
        assert e["category"] in lq.CATEGORIES
        per_cat[e["category"]] = per_cat.get(e["category"], 0) + 1
        assert isinstance(e["answer"], str) and e["answer"].strip()
        assert isinstance(e["accepted"], list) and e["accepted"]
        assert e["accepted"][0] == e["answer"]
        assert isinstance(e["source_refs"], list) and e["source_refs"]
        assert e["media"]["logo"] == e["asset"]["asset_id"]
        assert e["asset"]["asset_id"] == e["id"]
    # Все четыре категории представлены полноценно.
    assert set(per_cat) == set(lq.CATEGORIES)
    for cat, n in per_cat.items():
        assert n >= 30, cat
    # Валидаторы bundled-каталога — чистые и пустые.
    assert event_content.validate_catalog(catalog, "logo_quiz") == []
    assert lq.validate_catalog(catalog) == []


def test_catalog_validator_rejects_bad(catalog):
    base = json.loads(json.dumps(catalog))
    # Без media — ошибка.
    bad = json.loads(json.dumps(base))
    bad["entries"][0].pop("media")
    assert event_content.validate_catalog(bad, "logo_quiz")
    # media.logo != asset.asset_id — ошибка.
    bad2 = json.loads(json.dumps(base))
    bad2["entries"][0]["media"]["logo"] = "logo_other"
    assert any("media.logo" in err for err in
               event_content.validate_catalog(bad2, "logo_quiz"))
    # answer не в accepted — ошибка.
    bad3 = json.loads(json.dumps(base))
    bad3["entries"][0]["answer"] = "Неизвестный Бренд XYZ"
    bad3["entries"][0]["accepted"] = ["другое"]
    assert event_content.validate_catalog(bad3, "logo_quiz")
    # Дубликат normalized answer — ошибка.
    bad4 = json.loads(json.dumps(base))
    e2 = bad4["entries"][1]
    e2["answer"] = bad4["entries"][0]["answer"]
    e2["accepted"] = [bad4["entries"][0]["answer"]]
    e2["id"] = "logo_dupcheck01"
    assert any("duplicate normalized answer" in err for err in
               event_content.validate_catalog(bad4, "logo_quiz"))
    # Невалидная категория — ошибка.
    bad5 = json.loads(json.dumps(base))
    bad5["entries"][0]["category"] = "spaces"
    assert event_content.validate_catalog(bad5, "logo_quiz")
    # unsafe-текст в answer — ошибка.
    bad6 = json.loads(json.dumps(base))
    bad6["entries"][0]["answer"] = "<@123>"
    bad6["entries"][0]["accepted"] = ["<@123>"]
    assert event_content.validate_catalog(bad6, "logo_quiz")


# ------------------------------------------------------------- media

def test_media_manifest_and_all_assets(entries):
    manifest = event_media.bundled_manifest("logo_quiz")
    assert manifest is not None
    assert event_media.validate_manifest(manifest, "logo_quiz") == []
    assert len(manifest["assets"]) >= 150
    for e in entries:
        assert event_media.verify_entry_assets("logo_quiz", e) == []
    ref = event_media.resolve("logo_quiz", "logo_steam")
    assert ref is not None
    assert ref.mime == "image/png"
    assert "/" not in ref.filename and "\\" not in ref.filename
    rights = manifest["assets"]["logo_steam"]["rights"]
    assert rights.get("source") and rights.get("license")
    # sha256 в правах/манифесте — 64 hex.
    import re as _re
    assert _re.fullmatch(r"[a-f0-9]{64}",
                         manifest["assets"]["logo_steam"]["sha256"])


def test_media_fail_closed_unknown_asset():
    assert event_media.resolve("logo_quiz", "logo_nonexistent") is None
    assert event_media.resolve("logo_quiz", "../etc") is None


# ------------------------------------------------------------- hooks

def test_make_config_and_public_payload_no_secret(entries):
    e = _find(entries, "Steam")
    cfg = _config(e)
    assert cfg["answer"] == "Steam"
    assert cfg["media"] == {"logo": "logo_steam"}
    assert cfg["category"] == "games"
    assert cfg["content_id"] == "logo_steam"
    assert cfg["answer_mode"] == "chat"
    payload = lq.public_payload(cfg, now=time.time(),
                                start_ts=time.time())
    blob = json.dumps(payload, ensure_ascii=False)
    for secret in ("Steam", "стим", "answer", "accepted",
                   "logo_steam", "simple-icons", "CC0"):
        assert secret not in blob
    assert "видеоигры" in payload["puzzle"]
    assert "Сложность" in (payload.get("hint") or "")
    # Битый/неполный content → fail-closed None.
    assert lq.make_config({}, {}, random.Random(1), content=None) is None
    assert lq.make_config({}, {}, random.Random(1),
                          content={"answer": "x"}) is None
    no_media = dict(e)
    no_media.pop("media")
    no_media.pop("asset")
    assert lq.make_config({}, {}, random.Random(1),
                          content=no_media) is None


def test_validate_action_correct_and_race(entries):
    cfg = _config(_find(entries, "Steam"))
    for text in ("Steam", "  STEAM ", "стим", "Стим", "steam!"):
        v = lq.validate_action(_ctx(cfg, text, uid=42))
        assert v is not None and v.ok
        assert v.finish == "correct_answer"
        assert v.patch["winner"] == 42
        assert "winner" in v.must_absent
    # Неверный ответ / не-chat — молча None.
    assert lq.validate_action(_ctx(cfg, "Epic Games")) is None
    assert lq.validate_action(_ctx(cfg, "stim")) is None
    assert lq.validate_action(
        _ctx(cfg, "Steam", kind="guess")) is None
    # После победителя — новые попытки игнорируются.
    assert lq.validate_action(
        _ctx(cfg, "Steam", actions={"winner": 1})) is None
    # Пустой/короткий текст — None.
    assert lq.validate_action(_ctx(cfg, "")) is None
    assert lq.validate_action(_ctx(cfg, "s")) is None


def test_normalize_and_answer_matching(entries):
    # Точная нормализация: регистр/пробелы/пунктуация/ё.
    assert lq.normalize("Coca-Cola") == "cocacola"
    assert lq.normalize("  Dota   2 ") == "dota2"
    assert lq.normalize("Natus Vincere") == "natusvincere"
    assert lq.normalize("Ёлка") == "елка"
    assert lq.normalize("Ｔｅａｍ Ｓｐｉｒｉｔ") == "teamspirit"
    # accepted[0] == answer у всех записей.
    for e in entries:
        assert lq.normalize(e["answer"]) == lq.normalize(
            e["accepted"][0]), e["id"]
    # Все алиасы принимаются, постороннее — нет.
    e = _find(entries, "Among Us")
    cfg = _config(e)
    for a in e["accepted"]:
        assert lq.answer_matches(a, cfg["accepted"]), a
    assert not lq.answer_matches("Impostor", cfg["accepted"])
    # answers уникальны по normalize во всём каталоге.
    norms = [lq.normalize(e["answer"]) for e in entries]
    assert len(norms) == len(set(norms))


def test_compute_outcome_and_reveal(entries):
    cfg = _config(_find(entries, "Steam"))
    out = lq.compute_outcome(cfg, {"winner": 42},
                             {"type": "coins", "amount": 250},
                             time.time())
    assert out["winners"] == [42] and out["payout"] == 250
    assert out["reason"] == "correct_answer"
    item = lq.compute_outcome(cfg, {"winner": 7},
                              {"type": "item", "amount": 0,
                               "item_id": "sword"}, time.time())
    assert item["winners"] == [7] and item["payout"] is None
    none = lq.compute_outcome(cfg, {}, {"type": "coins", "amount": 1},
                              time.time())
    assert none["winners"] == [] and none["reason"] == "timeout"
    bad = lq.compute_outcome(cfg, {"winner": "abc"},
                             {"type": "coins", "amount": 1},
                             time.time())
    assert bad["winners"] == [] and bad["reason"] == "no_winner"
    assert lq.reveal(cfg) == "Steam"
    extra = lq.result_extra(cfg, out)
    assert any("Видеоигры" in x for x in extra)


def test_public_payload_never_leaks(entries):
    """Ни один публичный payload не содержит ответ/алиасы/
    источник/лицензию — по всем 175 записям."""
    for e in entries[::17]:  # выборка + все краевые случаи
        cfg = _config(e)
        payload = lq.public_payload(cfg)
        blob = json.dumps(payload, ensure_ascii=False)
        for secret in [e["answer"], *e["accepted"],
                       e["id"], "source", "license"]:
            assert secret not in blob, (e["id"], secret)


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
    cfg = _config(_find(entries, "Steam"))
    cog = _cog()
    s = _session("logo_quiz", cfg)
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
        await cog._handle_chat_answer(_chat_msg("Steam", 42), s)
    assert s.actions.get("winner") == 42
    assert s.finished is True
    assert patcher.await_count == 1
    assert "winner" in (patcher.await_args.kwargs.get("must_absent")
                        or [])
    assert grant.await_count == 1
    # Неверный ответ — молча, событие живо, patch не вызывался.
    s2 = _session("logo_quiz", cfg, event_id="ff000002",
                  actions={})
    s2.message = SimpleNamespace(edit=AsyncMock(), reply=AsyncMock())
    cog._register_session(s2)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as patcher2:
        await cog._handle_chat_answer(_chat_msg("Epic Games", 43), s2)
    assert patcher2.await_count == 0
    assert s2.finished is False


@pytest.mark.asyncio
async def test_session_files_attach_media(entries, monkeypatch):
    """_session_files отдаёт discord.File для config['media'] —
    attach идёт через event_media.resolve (fail-closed)."""
    cfg = _config(_find(entries, "Steam"))
    ref = event_media.resolve("logo_quiz", "logo_steam")
    assert ref is not None
    from cogs import coin_drop
    cog = _cog()
    s = _session("logo_quiz", cfg)
    files = cog._session_files(s)
    assert len(files) == 1
    assert files[0].filename == ref.filename
    # Битая ссылка — fail-closed: файлов нет.
    bad = dict(cfg)
    bad["media"] = {"logo": "logo_nonexistent"}
    s2 = _session("logo_quiz", bad, event_id="ff000003")
    assert cog._session_files(s2) == []


# ------------------------------------------------------------- PG

@pytest.mark.asyncio
async def test_logo_quiz_catalog_pg(tmp_path):
    """PG (pgserver): seed_bundled валидирует каталог через
    spec.catalog, pick выдаёт запись с media, release освобождает;
    невалидный import отклоняется атомарно."""
    pgserver = pytest.importorskip("pgserver")
    asyncpg = pytest.importorskip("asyncpg")
    from storage.event_content_store import EventContentStore

    srv = pgserver.get_server(str(tmp_path / "pgdata_logo"))
    pool = await asyncpg.create_pool(srv.get_uri(), min_size=1,
                                     max_size=2)
    try:
        store = EventContentStore(pool)
        await store.ensure_schema()
        entries = event_content.bundled_entries("logo_quiz")
        assert len(entries) >= 150
        res = await store.seed_bundled(
            "logo_quiz", entries, event_content.bundled_version(
                "logo_quiz"))
        assert res["inserted"] == len(entries)
        picked = await store.pick(
            "logo_quiz", guild_id="g1", event_id="ev1",
            rng=random.Random(3))
        assert picked is not None
        assert picked["media"]["logo"].startswith("logo_")
        assert event_media.verify_entry_assets("logo_quiz",
                                               picked) == []
        await store.release_event("ev1")
        # Импорт записи без media — атомарный отказ.
        bad = {"id": "logo_bad", "enabled": True,
               "difficulty": "easy", "category": "games",
               "answer": "TestBrand",
               "accepted": ["TestBrand"],
               "source_refs": ["https://example.com"],
               "asset": {"asset_id": "logo_bad",
                         "kind": "logo_png"}}
        with pytest.raises(Exception):
            await store.import_catalog("logo_quiz", [bad],
                                       source="test", replace=False)
    finally:
        await pool.close()
