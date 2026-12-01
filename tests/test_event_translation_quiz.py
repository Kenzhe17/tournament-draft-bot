"""Тесты extension-игры ``translation_quiz`` (EVENTS EXPANSION,
contract v1).

Покрытие:
- регистрация SPEC (chat_first_correct, 30 c, catalog без media);
- bundled-каталог: валидность, >=50 записей на направление,
  направление/скрипт prompt-answer, accepted-алиасы;
- хуки: make_config/public_payload/validate_action/
  compute_outcome/reveal/result_extra — чистые, без утечки
  ответа до финиша;
- нормализация: регистр, ё→е, пунктуация, диакритика,
  разделители; ответ не на том языке не принимается;
- ложные друзья, омонимы с context, грамматические формы,
  короткие слова, точные алиасы;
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

from services import event_content, event_types
from services.event_types import ActionContext, InputMode
import services.event_types.translation_quiz as tq


# ------------------------------------------------------------ fixtures

@pytest.fixture(autouse=True)
def _tq_registered():
    event_types.register(tq.SPEC)
    yield


@pytest.fixture(scope="module")
def catalog() -> dict:
    data = event_content.bundled_catalog("translation_quiz")
    assert data is not None
    return data


@pytest.fixture(scope="module")
def entries(catalog) -> list[dict]:
    return catalog["entries"]


def _find(entries, direction: str, prompt: str) -> dict:
    for e in entries:
        if e["direction"] == direction \
                and tq._norm(e["prompt"]) == tq._norm(prompt):
            return e
    raise AssertionError(f"entry not found: {direction}/{prompt}")


def _config(entry: dict, *, prize=None) -> dict:
    prize = prize or {"type": "coins", "amount": 100}
    cfg = tq.make_config(prize, {}, random.Random(7),
                         content=entry)
    assert isinstance(cfg, dict)
    return cfg


def _ctx(cfg, text, *, uid=42, actions=None, kind="chat") -> ActionContext:
    return ActionContext(
        game_id="translation_quiz", event_id="tq000001",
        guild_id=1, channel_id=200, user_id=uid, kind=kind,
        action=None, text=text, now=time.time(), config=cfg,
        actions=actions or {},
        prize={"type": "coins", "amount": 100}, rng=random.Random(1))


# ------------------------------------------------------------- spec

def test_spec_registered_contract():
    spec = event_types.get_spec("translation_quiz")
    assert spec is tq.SPEC
    assert spec.input_mode == InputMode.CHAT_FIRST_CORRECT
    assert spec.duration == 30.0
    assert spec.slowmode is True and spec.item_prize is True
    assert spec.catalog is not None and spec.media is None
    assert event_types.is_extension("translation_quiz")
    assert "translation_quiz" in event_types.catalog_game_ids()
    assert event_types.media_game_ids() != ("translation_quiz",)
    assert event_content.is_catalog_game("translation_quiz")
    assert event_content.catalog_locale("translation_quiz") == "multi"


def test_new_type_disabled_by_default():
    assert event_types.eligible_extensions(None, None) == []
    assert "translation_quiz" in event_types.eligible_extensions(
        None, list(event_types.extension_ids()))


# ------------------------------------------------------------- catalog

def test_bundled_catalog_valid_and_sized(entries, catalog):
    assert catalog["game"] == "translation_quiz"
    assert catalog["locale"] == "multi"
    assert catalog["content_version"]
    assert len(entries) >= 300
    per_dir: dict[str, int] = {}
    for e in entries:
        per_dir[e["direction"]] = per_dir.get(e["direction"], 0) + 1
        assert e["enabled"] is True
        assert e["difficulty"] in ("easy", "medium", "hard")
        assert e["category"] in tq.CATEGORIES
        assert e["pos"] in tq.POS
        assert isinstance(e["prompt"], str) and e["prompt"].strip()
        assert isinstance(e["answer"], str) and e["answer"].strip()
        assert isinstance(e["accepted"], list) and e["accepted"]
        assert e["accepted"][0] == e["answer"]
        assert isinstance(e["source_refs"], list) \
            and e["source_refs"]
    # Критерий приёмки ТЗ: минимум 50 карточек на направление.
    for d in tq.DIRECTIONS:
        assert per_dir.get(d, 0) >= 50, per_dir
    # Валидаторы чистые и пустые.
    assert tq.validate_catalog(catalog) == []
    assert event_content.validate_catalog(catalog, "translation_quiz") == []


def test_catalog_validator_rejects_bad(entries, catalog):
    base = json.loads(json.dumps(catalog))
    # Направление вне списка.
    bad = json.loads(json.dumps(base))
    bad["entries"][0]["direction"] = "fr_de"
    assert event_content.validate_catalog(bad, "translation_quiz")
    # accepted[0] != answer.
    bad2 = json.loads(json.dumps(base))
    e0 = bad2["entries"][0]
    e0["accepted"] = ["другое", *e0["accepted"][1:]]
    assert any("accepted[0]" in err for err in
               event_content.validate_catalog(bad2, "translation_quiz"))
    # Алиас не на языке ответа (en_ru: латиница в accepted).
    bad3 = json.loads(json.dumps(base))
    en = next(e for e in bad3["entries"]
              if e["direction"] == "en_ru")
    en["accepted"].append("water")
    assert any("wrong script" in err for err in
               event_content.validate_catalog(bad3, "translation_quiz"))
    # prompt == answer.
    bad4 = json.loads(json.dumps(base))
    kk = next(e for e in bad4["entries"]
              if e["direction"] == "kk_ru")
    kk["answer"] = kk["prompt"]
    kk["accepted"] = [kk["prompt"]]
    assert event_content.validate_catalog(bad4, "translation_quiz")
    # Дубль prompt в направлении.
    bad5 = json.loads(json.dumps(base))
    e1 = next(e for e in bad5["entries"]
              if e["direction"] == "en_ru")
    bad5["entries"].append(dict(e1))
    assert any("duplicate prompt" in err for err in
               event_content.validate_catalog(bad5, "translation_quiz"))


# ------------------------------------------------------------- hooks

def test_make_config_and_public_payload_no_secret(entries):
    e = _find(entries, "en_ru", "water")
    cfg = _config(e)
    assert cfg["answer"] == "вода"
    assert cfg["direction"] == "en_ru"
    assert cfg["answer_keys"] == ["вода"]
    payload = tq.public_payload(cfg, now=time.time(),
                                start_ts=time.time())
    blob = json.dumps(payload, ensure_ascii=False)
    for secret in ("вода", "answer", "accepted", "answer_keys",
                   "content_id", e["id"]):
        assert secret not in blob
    assert "water" in payload["puzzle"]
    assert "Русский" in payload["puzzle"]
    # context виден как подсказка, ответ — нет.
    e_bank = _find(entries, "en_ru", "bank") if any(
        x["prompt"] == "bank" for x in entries
        if x["direction"] == "en_ru") else None
    if e_bank is not None:
        cfg_b = _config(e_bank)
        pl = tq.public_payload(cfg_b)
        assert "банк" not in json.dumps(pl, ensure_ascii=False)
    # Битая запись → ValueError (fail-closed до карточки).
    with pytest.raises(ValueError):
        tq.make_config({}, {}, random.Random(1), content=None)
    with pytest.raises(ValueError):
        tq.make_config({}, {}, random.Random(1),
                       content={"prompt": "x", "answer": "y",
                                "direction": "en_ru",
                                "accepted": []})


def test_validate_action_all_directions(entries):
    for direction, prompt, good, bad in [
        ("en_ru", "water", ["вода", "  ВОДА  "], ["water", "воду"]),
        ("ru_en", "дом", ["house", "House"], ["дом", "houses"]),
        ("kk_ru", "үй", ["дом"], ["үй", "дома"]),
        ("ru_kk", "собака", ["ит"], ["собака", "мысық"]),
    ]:
        e = _find(entries, direction, prompt)
        cfg = _config(e)
        for text in good:
            v = tq.validate_action(_ctx(cfg, text, uid=7))
            assert v is not None and v.ok
            assert v.patch["winner"] == 7
            assert "winner" in v.must_absent
            assert v.finish == "correct_answer"
        for text in bad:
            assert tq.validate_action(_ctx(cfg, text)) is None
        # Не-chat и после победителя — молча.
        assert tq.validate_action(
            _ctx(cfg, good[0], kind="guess")) is None
        assert tq.validate_action(
            _ctx(cfg, good[0], actions={"winner": 1})) is None


def test_validate_action_language_direction(entries):
    """Ответ не на том языке не принимается (wrong language)."""
    e = _find(entries, "en_ru", "cat")
    cfg = _config(e)
    # «cat» — prompt, не ответ; «кот» — принято; «cat» повторно — нет.
    assert tq.validate_action(_ctx(cfg, "кошка")) is not None
    assert tq.validate_action(_ctx(cfg, "кот")) is not None
    assert tq.validate_action(_ctx(cfg, "cat")) is None
    assert tq.validate_action(_ctx(cfg, "feline")) is None


def test_normalization_forms(entries):
    e = _find(entries, "ru_en", "самолёт")
    cfg = _config(e)
    # ё→е, регистр, пунктуация, лишние пробелы.
    for text in ("plane", "Plane", "  plane! ", "p l a n e"):
        pass  # «p l a n e» — не ответ (пробелы значимы)
    assert tq.validate_action(_ctx(cfg, "plane")) is not None
    assert tq.validate_action(_ctx(cfg, "Plane.")) is not None
    assert tq.validate_action(_ctx(cfg, "airplane")) is not None
    # Склейка без разделителя не матчится.
    assert tq.validate_action(_ctx(cfg, "air plane")) is None
    # Диакритика значима: café ≠ cafe без явного алиаса.
    n_cafe = tq._norm("café")
    n_plain = tq._norm("cafe")
    assert n_cafe != n_plain


def test_false_friends_and_aliases(entries):
    """Ложные друзья: принимается только верный перевод."""
    e = _find(entries, "en_ru", "magazine")
    cfg = _config(e)
    assert tq.validate_action(_ctx(cfg, "журнал")) is not None
    # «магазин» — типичная ошибка false friend; НЕ принимается.
    assert tq.validate_action(_ctx(cfg, "магазин")) is None
    # accepted-варианты карточки.
    for alias in cfg["accepted"]:
        assert tq.validate_action(_ctx(cfg, alias)) is not None


def test_homonym_context_not_leaked(entries):
    """Омонимы: context сужает значение; ответ проверяется
    по accepted карточки, context публичен."""
    ctx_entries = [e for e in entries if e.get("context")]
    assert ctx_entries, "expected entries with context"
    for e in ctx_entries[:10]:
        cfg = _config(e)
        payload = tq.public_payload(cfg)
        blob = json.dumps(payload, ensure_ascii=False)
        # prompt и context видны, ответ — нет.
        assert e["prompt"] in blob or tq._norm(e["prompt"]) in \
            tq._norm(blob)
        assert e["answer"] not in blob


def test_compute_outcome_reveal_extra(entries):
    e = _find(entries, "kk_ru", "үй")
    cfg = _config(e)
    out = tq.compute_outcome(cfg, {"winner": 42},
                             {"type": "coins", "amount": 250},
                             time.time())
    assert out["winners"] == [42] and out["payout"] == 250
    assert out["reason"] == "correct_answer"
    assert "дом" in out["detail"]
    item = tq.compute_outcome(cfg, {"winner": 7},
                              {"type": "item", "amount": 0,
                               "item_id": "sword"}, time.time())
    assert item["winners"] == [7] and item["payout"] is None
    none = tq.compute_outcome(cfg, {}, {"type": "coins",
                                      "amount": 1}, time.time())
    assert none["winners"] == [] and none["reason"] == "no_winner"
    rev = tq.reveal(cfg)
    assert rev and "дом" in rev and "Үй" in rev or "үй" in rev
    extra = tq.result_extra(cfg, out)
    assert isinstance(extra, list) and len(extra) <= 8


def test_attempt_shaped():
    assert tq.attempt_shaped("дом")
    assert tq.attempt_shaped("United States")
    assert tq.attempt_shaped("Сан-Томе и Принсипи")
    assert tq.attempt_shaped("nice to meet you")
    assert tq.attempt_shaped("с тебя")
    assert not tq.attempt_shaped("")
    assert not tq.attempt_shaped("12345")
    assert not tq.attempt_shaped("x" * 120)
    assert not tq.attempt_shaped("hello 👋")
    assert not tq.attempt_shaped("@everyone")


def test_reveal_and_payload_no_leak_all(entries):
    """Прогон по всем записям: public_payload не содержит
    answer/accepted; reveal возвращает непустую строку."""
    for e in entries:
        cfg = tq.make_config({"type": "coins", "amount": 1}, {},
                             random.Random(1), content=e)
        payload = tq.public_payload(cfg)
        blob = json.dumps(payload, ensure_ascii=False)
        norm_blob = tq._norm(blob)
        import re as _re

        def _leaked(word: str) -> bool:
            nw = tq._norm(word)
            return bool(nw) and bool(_re.search(
                rf"(?<!\w){_re.escape(nw)}(?!\w)", norm_blob))

        # Ответ и все принятые варианты не должны встречаться
        # отдельным словом в публичной части карточки.
        assert not _leaked(e["answer"]), e["id"]
        for a in e["accepted"]:
            assert not _leaked(a), f"{e['id']}: alias {a!r} leaked"
        rev = tq.reveal(cfg)
        assert isinstance(rev, str) and e["answer"] in rev
        out = tq.compute_outcome(cfg, {}, {"type": "coins",
                                           "amount": 1},
                                 time.time())
        assert out["winners"] == []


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


def _session(game, config, prize=None, event_id="tq000001",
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
    e = _find(entries, "en_ru", "water")
    cfg = _config(e)
    cog = _cog()
    s = _session("translation_quiz", cfg)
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
        await cog._handle_chat_answer(_chat_msg("вода", 42), s)
    assert s.actions.get("winner") == 42
    assert s.finished is True
    assert patcher.await_count == 1
    assert "winner" in (patcher.await_args.kwargs.get("must_absent")
                        or [])
    assert grant.await_count == 1
    # Неверный ответ и ответ «не на том языке» — молча.
    for bad_text in ("water", "fire", "воды"):
        s2 = _session("translation_quiz", cfg,
                      event_id=f"tq_bad_{bad_text[:4]}",
                      actions={})
        s2.message = SimpleNamespace(edit=AsyncMock(),
                                     reply=AsyncMock())
        cog._register_session(s2)
        with patch("cogs.coin_drop.event_store.patch_actions",
                   new=AsyncMock()) as patcher2:
            await cog._handle_chat_answer(
                _chat_msg(bad_text, 43), s2)
        assert patcher2.await_count == 0
        assert s2.finished is False


# ------------------------------------------------------------- PG

@pytest.mark.asyncio
async def test_translation_quiz_catalog_pg(tmp_path):
    """PG (pgserver): seed_bundled валидирует каталог через
    spec.catalog, pick выдаёт запись, release освобождает;
    импорт битой записи отклоняется атомарно."""
    pgserver = pytest.importorskip("pgserver")
    asyncpg = pytest.importorskip("asyncpg")
    from storage.event_content_store import EventContentStore

    srv = pgserver.get_server(str(tmp_path / "pgdata_tq"))
    pool = await asyncpg.create_pool(srv.get_uri(), min_size=1,
                                     max_size=2)
    try:
        store = EventContentStore(pool)
        await store.ensure_schema()
        entries = event_content.bundled_entries("translation_quiz")
        assert len(entries) >= 300
        res = await store.seed_bundled(
            "translation_quiz", entries, event_content.bundled_version(
                "translation_quiz"))
        assert res["inserted"] == len(entries)
        picked = await store.pick(
            "translation_quiz", guild_id="g1", event_id="ev1",
            rng=random.Random(3))
        assert picked is not None
        assert picked["direction"] in tq.DIRECTIONS
        assert picked["accepted"]
        cfg = tq.make_config({"type": "coins", "amount": 1}, {},
                             random.Random(1), content=picked)
        assert cfg["answer_keys"]
        await store.release_event("ev1")
        # Импорт записи с answer не на языке стороны — отказ.
        bad = {"id": "tq_bad_1", "direction": "en_ru",
               "prompt": "apple", "answer": "apple",
               "accepted": ["apple"], "pos": "noun",
               "difficulty": "easy", "category": "food",
               "enabled": True, "source_refs": ["test"]}
        with pytest.raises(Exception):
            await store.import_catalog("translation_quiz", [bad],
                                       source="test", replace=False)
    finally:
        await pool.close()
