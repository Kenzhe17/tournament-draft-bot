"""Тесты extension-игры ``emoji_quiz`` (EVENT EXTENSION CONTRACT v1).

Покрытие:
- регистрация SPEC (chat_first_correct, 30 c, catalog без media);
- bundled-каталог 30 оригинальных ребусов (KZ-reset): валидность,
  покрытие 18/9/3 и категорий, work_id, редакционные поля;
- валидатор: дубликаты answer/puzzle, коллизии accepted-алиасов
  между записями, emoji-перестановки, частичные каталоги
  (Control Center patch/import — без глобальных минимумов);
- хуки: make_config/public_payload/validate_action/
  compute_outcome/reveal/result_extra — чистые, без утечки
  ответа до финала;
- нормализация ответов (NFKC, ё→е, пунктуация) и строгое
  совпадение без substring;
- attempt_shaped: названия с цифрами/пунктуацией — попытки,
  эмодзи/числа/пустота — обычный чат;
- интеграция с CoinDropCog chat-путём (моки PG);
- PG-тест каталога (pgserver): seed_bundled → pick → release,
  невалидный import отклоняется атомарно.
"""

from __future__ import annotations

import json
import random
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

import services.event_types.emoji_quiz as eq
from services import event_content, event_types
from services.event_types import ActionContext, InputMode

# ------------------------------------------------------------ fixtures

@pytest.fixture(autouse=True)
def _eq_registered():
    """SPEC регистрируется при импорте модуля; после чужих
    reset_for_tests() возвращаем его идемпотентно."""
    event_types.register(eq.SPEC)
    yield


@pytest.fixture(scope="module")
def catalog() -> dict:
    data = event_content.bundled_catalog("emoji_quiz")
    assert data is not None
    return data


@pytest.fixture(scope="module")
def entries(catalog) -> dict[str, dict]:
    return {e["id"]: e for e in catalog["entries"]}


def _entry(entries, answer: str) -> dict:
    for e in entries.values():
        if e["answer"] == answer:
            return e
    raise KeyError(answer)


def _config(entries, answer: str, *, prize=None) -> dict:
    prize = prize or {"type": "coins", "amount": 100}
    cfg = eq.make_config(prize, {}, random.Random(7),
                         content=_entry(entries, answer))
    assert isinstance(cfg, dict)
    return cfg


def _ctx(cfg, text, *, uid=42, actions=None, kind="chat") -> ActionContext:
    return ActionContext(
        game_id="emoji_quiz", event_id="ee000001", guild_id=1,
        channel_id=200, user_id=uid, kind=kind, action=None,
        text=text, now=time.time(), config=cfg,
        actions=actions or {},
        prize={"type": "coins", "amount": 100}, rng=random.Random(1))


# ------------------------------------------------------------- spec

def test_spec_registered_contract():
    spec = event_types.get_spec("emoji_quiz")
    assert spec is eq.SPEC
    assert spec.input_mode == InputMode.CHAT_FIRST_CORRECT
    assert spec.duration == 30.0
    assert spec.slowmode is True and spec.item_prize is True
    assert spec.catalog is not None and spec.media is None
    assert spec.ui.chat_hint
    assert event_types.is_extension("emoji_quiz")
    assert "emoji_quiz" in event_types.catalog_game_ids()
    assert "emoji_quiz" not in event_types.media_game_ids()
    assert event_content.is_catalog_game("emoji_quiz")
    assert "emoji_quiz" in event_content.catalog_games()
    assert event_content.catalog_locale("emoji_quiz") == "ru"


def test_new_type_disabled_by_default():
    """Rollout: без events.extension_enabled_types тип не
    выбирается (настройки не меняем — проверяем гейт)."""
    assert event_types.eligible_extensions(None, None) == []
    assert event_types.eligible_extensions(
        None, ["emoji_quiz"]) == ["emoji_quiz"]
    assert event_types.eligible_extensions(
        ["emoji_quiz"], ["emoji_quiz"]) == []


# ------------------------------------------------------------- catalog

def test_bundled_catalog_valid_and_complete(catalog):
    assert catalog["game"] == "emoji_quiz"
    assert catalog["locale"] == "ru"
    assert catalog["schema_version"] == 1
    assert catalog["content_version"] == "2.0.0"
    entries = catalog["entries"]
    assert len(entries) == 30
    # Контрактный валидатор — чистый; coverage — отдельный
    # editorial-гейт bundled-файла.
    assert eq.validate_catalog(catalog) == []
    assert eq._coverage_errors(catalog) == []
    assert event_content.validate_catalog(catalog, "emoji_quiz") == []

    cats = {e["category"] for e in entries}
    diffs = {e["difficulty"] for e in entries}
    assert cats == set(eq.CATEGORIES)
    assert diffs == set(eq.DIFFICULTIES)
    from collections import Counter
    assert Counter(e["difficulty"] for e in entries) == \
        {"easy": 18, "medium": 9, "hard": 3}
    assert Counter(e["category"] for e in entries) == \
        {"Кино": 8, "Аниме": 8, "Мультфильмы": 7, "Игры": 7}
    for e in entries:
        assert e["enabled"] is True
        assert e["answer"].strip()
        assert eq.normalize(e["accepted"][0]) == eq.normalize(
            e["answer"])
        assert e["explanation"].strip()
        assert e["origin"] == "original_rebus"
        assert e["review_status"] == "editorial_reviewed"
        assert e["source_refs"]
        # canonical work_id: уникален, префикс = категории.
        assert eq._WORK_ID_RE.match(e["work_id"])
        assert e["work_id"].startswith(
            eq.WORK_PREFIX[e["category"]] + ":")
        units = eq._emoji_units(e["puzzle"])
        assert units is not None and 3 <= units <= 7
    assert len({e["work_id"] for e in entries}) == 30


def test_catalog_validator_rejects_bad(catalog):
    base = json.loads(json.dumps(catalog))
    # Пазл без emoji — ошибка.
    bad = json.loads(json.dumps(base))
    bad["entries"][0]["puzzle"] = "просто текст"
    assert event_content.validate_catalog(bad, "emoji_quiz")
    # Дубликат нормализованного answer — ошибка.
    bad2 = json.loads(json.dumps(base))
    dup = dict(bad2["entries"][1])
    dup["id"] = "emoji_dup_test"
    dup["answer"] = bad2["entries"][0]["answer"]
    dup["accepted"] = [dup["answer"]]
    bad2["entries"].append(dup)
    assert any("duplicate answer" in err for err in
               event_content.validate_catalog(bad2, "emoji_quiz"))
    # Коллизия accepted-алиаса между разными записями — ошибка.
    bad3 = json.loads(json.dumps(base))
    donor = bad3["entries"][0]["accepted"][0]
    victim = bad3["entries"][1]
    victim["accepted"] = [victim["answer"], donor]
    assert any("shared with" in err for err in
               event_content.validate_catalog(bad3, "emoji_quiz"))
    # Подозрительная перестановка тех же emoji — ошибка.
    bad4 = json.loads(json.dumps(base))
    src = bad4["entries"][0]["puzzle"]
    chars = [c for c in src if not c.isspace()]
    if len(chars) >= 3:
        bad4["entries"][1]["puzzle"] = "".join(
            reversed(chars))
        assert any("permutation" in err or "duplicate" in err
                   for err in event_content.validate_catalog(
                       bad4, "emoji_quiz"))
    # answer не из accepted — ошибка.
    bad5 = json.loads(json.dumps(base))
    bad5["entries"][0]["accepted"] = ["Какой-то другой ответ"]
    assert event_content.validate_catalog(bad5, "emoji_quiz")


def test_work_id_validation(catalog):
    """work_id обязателен, уникален, префикс = категории."""
    base = json.loads(json.dumps(catalog))
    # Без work_id — ошибка.
    bad = json.loads(json.dumps(base))
    del bad["entries"][0]["work_id"]
    assert any("work_id" in err for err in
               event_content.validate_catalog(bad, "emoji_quiz"))
    # Невалидный формат — ошибка.
    bad2 = json.loads(json.dumps(base))
    bad2["entries"][0]["work_id"] = "Not A Work Id"
    assert event_content.validate_catalog(bad2, "emoji_quiz")
    # Префикс не соответствует категории — ошибка.
    bad3 = json.loads(json.dumps(base))
    e = bad3["entries"][0]
    e["work_id"] = "anime:" + e["work_id"].split(":", 1)[1]
    assert any("prefix" in err for err in
               event_content.validate_catalog(bad3, "emoji_quiz"))
    # Дубликат work_id между записями — ошибка.
    bad4 = json.loads(json.dumps(base))
    bad4["entries"][1]["work_id"] = bad4["entries"][0]["work_id"]
    assert any("duplicate work_id" in err for err in
               event_content.validate_catalog(bad4, "emoji_quiz"))


def test_validator_allows_partial_catalog(catalog):
    """Control Center patch/import валидирует ЧАСТИЧНЫЕ наборы:
    одна запись не должна падать на глобальных минимумах
    покрытия bundled-каталога."""
    one = {"schema_version": 1, "content_version": "panel",
           "locale": "ru", "game": "emoji_quiz",
           "entries": [catalog["entries"][0]]}
    assert eq.validate_catalog(one) == []
    assert event_content.validate_catalog(one, "emoji_quiz") == []
    # …но bundled-файл без coverage-гейта не проходит.
    stripped = json.loads(json.dumps(catalog))
    stripped["entries"] = stripped["entries"][:3]
    assert eq.validate_catalog(stripped) == []
    assert eq._coverage_errors(stripped) != []


# ------------------------------------------------------------- hooks

def test_make_config_and_public_payload_no_secret(entries):
    cfg = _config(entries, "Трансформеры")
    assert cfg["answer"] == "Трансформеры"
    assert cfg["puzzle"] == "🤖🚗⚡"
    assert cfg["content_category"] == "Кино"
    assert cfg["work_id"] == "film:transformers"
    assert cfg["answer_mode"] == "chat"
    assert "transformers" in cfg["answer_keys"]
    assert "трансформеры" in cfg["answer_keys"]
    payload = eq.public_payload(cfg, now=time.time(),
                                start_ts=time.time())
    blob = json.dumps(payload, ensure_ascii=False)
    for secret in ("Трансформеры", "Transformers", "answer",
                   "accepted", "answer_keys", "content_id",
                   "work_id", "explanation"):
        assert secret not in blob
    assert payload["puzzle"] == "🤖🚗⚡"
    assert "Кино" in (payload.get("hint") or "")
    # Битый/неполный content → fail-closed None.
    assert eq.make_config({}, {}, random.Random(1),
                          content=None) is None
    assert eq.make_config({}, {}, random.Random(1),
                          content={"puzzle": "🤖🚗⚡"}) is None
    no_answer = dict(_entry(entries, "Трансформеры"))
    no_answer.pop("answer")
    assert eq.make_config({}, {}, random.Random(1),
                          content=no_answer) is None


def test_validate_action_correct_and_race(entries):
    cfg = _config(entries, "Трансформеры")
    # RU/EN/регистр/пунктуация — через нормализацию и алиасы.
    for text in ("Трансформеры", "transformers",
                 "  ТРАНСФОРМЕРЫ! ", "Transformers."):
        v = eq.validate_action(_ctx(cfg, text, uid=42))
        assert v is not None and v.ok
        assert v.finish == "correct_answer"
        assert v.patch["winner"] == 42
        assert "winner" in v.must_absent
    # Строгость: неполный/ассоциативный ответ не засчитывается.
    for bad in ("Трансформер", "робот", "Трансформеры 2", "", ""):
        assert eq.validate_action(_ctx(cfg, bad)) is None
    # Не-chat kind — молча.
    assert eq.validate_action(
        _ctx(cfg, "Трансформеры", kind="guess")) is None
    # После победителя — новые попытки игнорируются.
    assert eq.validate_action(
        _ctx(cfg, "Трансформеры", actions={"winner": 1})) is None


def test_validate_action_aliases_and_normalization(entries):
    cfg = _config(entries, "Free Fire")
    for good in ("фри файр", "FREEFIRE", "Free Fire!",
                 "Фри-Файр"):
        assert eq.validate_action(_ctx(cfg, good)) is not None
    assert eq.validate_action(_ctx(cfg, "Fire")) is None
    # Пунктуация/цифры не влияют на нормализацию.
    cfg2 = _config(entries, "Дандадан")
    for good in ("Dan Da Dan", "ДАНДАДАН", "dandadan"):
        assert eq.validate_action(_ctx(cfg2, good)) is not None
    assert eq.validate_action(_ctx(cfg2, "Dan")) is None
    # 101 далматинец — цифровой ответ через keycap-пазл.
    cfg3 = _config(entries, "101 далматинец")
    for good in ("101 далматинец", "101 Dalmatians",
                 "сто один далматинец"):
        assert eq.validate_action(_ctx(cfg3, good)) is not None


def test_normalization_and_attempt_shaped():
    assert eq.normalize("  Ёлка!! ") == "елка"
    assert eq.normalize("Spider-Man") == "spider man"
    assert eq.normalize("Re:Zero") == "rezero"
    assert eq.normalize("ВАЛЛ-И") == "валл и"
    assert eq.normalize(None) == ""
    assert eq.answer_matches("Титаник", ["Титаник", "Titanic"])
    assert not eq.answer_matches("Титан", ["Титаник"])
    # attempt_shaped: названия — попытки, эмодзи/числа — нет.
    for shaped in ("Титаник", "Re:Zero", "Steins;Gate",
                   "Ranma 1/2", "NBA 2K", "Dota 2",
                   ("KonoSuba: God's Blessing on This Wonderful "
                    "World!"), "Ааах!! Реальные монстры"):
        assert eq.attempt_shaped(shaped), shaped
    for plain in ("", "   ", "12345", "🚢🧊💔", "hello 👋",
                  "x" * 130):
        assert not eq.attempt_shaped(plain), plain


def test_compute_outcome_reveal_result_extra(entries):
    cfg = _config(entries, "Трансформеры")
    out = eq.compute_outcome(cfg, {"winner": 42},
                             {"type": "coins", "amount": 250},
                             time.time())
    assert out["winners"] == [42] and out["payout"] == 250
    assert out["reason"] == "correct_answer"
    item = eq.compute_outcome(cfg, {"winner": 7},
                              {"type": "item", "amount": 0,
                               "item_id": "sword"}, time.time())
    assert item["winners"] == [7] and item["payout"] is None
    none = eq.compute_outcome(cfg, {}, {"type": "coins",
                                        "amount": 1}, time.time())
    assert none["winners"] == [] and none["reason"] == "timeout"
    # reveal — только ответ, без секретов сверх необходимого;
    # result_extra — категория/сложность + объяснение ребуса.
    assert eq.reveal(cfg) == "Трансформеры"
    extra = eq.result_extra(cfg, out)
    assert any("Кино" in line for line in extra)
    assert any("лёгкая" in line for line in extra)
    assert any("машины" in line for line in extra)
    # seed_fingerprint детерминирован.
    e = _entry(entries, "Трансформеры")
    assert eq.seed_fingerprint(e) == eq.seed_fingerprint(dict(e))


def test_emoji_units_edge_cases():
    assert eq._emoji_units("🏖️👨‍👩‍👧‍👦🏆") == 3
    assert eq._emoji_units("👨‍👩‍👧‍👦") == 1
    assert eq._emoji_units("1️⃣2️⃣3️⃣") == 3
    assert eq._emoji_units("🇷🇺🇰🇿") == 2
    assert eq._emoji_units("текст 🚢") is None
    assert eq._emoji_units("") is None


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


def _session(game, config, prize=None, event_id="ee000001",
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
    """chat-сообщение → spec.validate_action → patch_actions
    (must_absent) → finish → ровно один grant."""
    _no_event_db(monkeypatch)
    cfg = _config(entries, "Трансформеры")
    cog = _cog()
    s = _session("emoji_quiz", cfg)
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
        await cog._handle_chat_answer(
            _chat_msg("Трансформеры", 42), s)
    assert s.actions.get("winner") == 42
    assert s.finished is True
    assert patcher.await_count == 1
    assert "winner" in (patcher.await_args.kwargs.get("must_absent")
                        or [])
    assert grant.await_count == 1
    # Неверный ответ — молча, событие живо, patch не вызывался.
    s2 = _session("emoji_quiz", cfg, event_id="ee000002",
                  actions={})
    s2.message = SimpleNamespace(edit=AsyncMock(), reply=AsyncMock())
    cog._register_session(s2)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as patcher2:
        await cog._handle_chat_answer(
            _chat_msg("Трансформеры 2", 43), s2)
    assert patcher2.await_count == 0
    assert s2.finished is False


@pytest.mark.asyncio
async def test_chat_attempt_shaped_gate():
    """attempt_shaped: название — попытка (не греет гейт),
    эмодзи-спам — обычное сообщение."""
    from cogs import coin_drop
    assert coin_drop._chat_attempt_shaped("emoji_quiz", "Трансформеры")
    assert coin_drop._chat_attempt_shaped("emoji_quiz", "Dandadan")
    assert not coin_drop._chat_attempt_shaped("emoji_quiz", "🤖🚗⚡")
    assert not coin_drop._chat_attempt_shaped("emoji_quiz", "12345")


# ------------------------------------------------------------- PG

@pytest.mark.asyncio
async def test_emoji_quiz_catalog_pg(tmp_path):
    """PG (pgserver): seed_bundled валидирует каталог через
    spec.catalog, pick выдаёт запись, release освобождает;
    невалидный import отклоняется атомарно."""
    pgserver = pytest.importorskip("pgserver")
    asyncpg = pytest.importorskip("asyncpg")
    from storage.event_content_store import CatalogValidationError, EventContentStore

    srv = pgserver.get_server(str(tmp_path / "pgdata_eq"))
    pool = await asyncpg.create_pool(srv.get_uri(), min_size=1,
                                     max_size=2)
    try:
        store = EventContentStore(pool)
        await store.ensure_schema()
        entries = event_content.bundled_entries("emoji_quiz")
        assert len(entries) == 30
        res = await store.seed_bundled(
            "emoji_quiz", entries, event_content.bundled_version(
                "emoji_quiz"))
        assert res["inserted"] == len(entries)
        picked = await store.pick(
            "emoji_quiz", guild_id="g1", event_id="ev1",
            rng=random.Random(3))
        assert picked is not None
        assert eq._emoji_units(picked["puzzle"]) is not None
        assert picked["answer"].strip()
        assert picked["category"] in eq.CATEGORIES
        await store.release_event("ev1")
        # Импорт записи без emoji в puzzle — атомарный отказ.
        bad = {"id": "emoji_bad1", "enabled": True,
               "difficulty": "easy", "category": "Кино",
               "work_id": "film:testland",
               "puzzle": "просто текст без эмодзи",
               "answer": "Тестленд", "accepted": ["Тестленд"],
               "explanation": "x", "source_refs": ["x"],
               "origin": "original_rebus",
               "review_status": "editorial_reviewed"}
        with pytest.raises(CatalogValidationError):
            await store.import_catalog("emoji_quiz", [bad],
                                       source="test", replace=False)
    finally:
        await pool.close()
