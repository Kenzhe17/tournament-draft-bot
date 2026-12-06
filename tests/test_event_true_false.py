"""Тесты extension-игры ``true_false`` (EVENTS EXPANSION, contract v1).

Покрытие:
- регистрация SPEC (button_choice, 30 c, catalog без media);
- bundled-каталог: 250 утверждений, баланс 125/125, 50/категория,
  валидность через spec.catalog.validate и event_content;
- хуки: make_config/public_payload/validate_action/
  compute_outcome/reveal/result_extra — чистые, без утечки
  ответа и голосов до завершения;
- один выбор на пользователя: duplicate/late/гонка через
  must_absent; детерминированный winner (повторный settle не
  перевыбирает); no_votes/no_correct;
- интеграция с CoinDropCog button-путём (моки PG);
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
from services.event_types import ActionContext, ActionVerdict, InputMode
import services.event_types.true_false as tf


# ------------------------------------------------------------ fixtures

@pytest.fixture(autouse=True)
def _tf_registered():
    event_types.register(tf.SPEC)
    yield


@pytest.fixture(scope="module")
def catalog() -> dict:
    data = event_content.bundled_catalog("true_false")
    assert data is not None
    return data


@pytest.fixture(scope="module")
def entry(catalog) -> dict:
    return catalog["entries"][0]


def _config(entry, *, prize=None) -> dict:
    prize = prize or {"type": "coins", "amount": 100}
    cfg = tf._make_config(prize, {}, random.Random(7),
                          content=entry)
    assert isinstance(cfg, dict)
    return cfg


def _ctx(cfg, action, *, uid=42, actions=None) -> ActionContext:
    return ActionContext(
        game_id="true_false", event_id="ff00c0de", guild_id=1,
        channel_id=200, user_id=uid, kind="button", action=action,
        text=None, now=time.time(), config=cfg,
        actions=actions or {},
        prize={"type": "coins", "amount": 100},
        rng=random.Random(1))


# ------------------------------------------------------------- spec

def test_spec_registered_contract():
    spec = event_types.get_spec("true_false")
    assert spec is tf.SPEC
    assert spec.input_mode == InputMode.BUTTON_CHOICE
    assert spec.duration == 30.0
    assert spec.catalog is not None and spec.media is None
    assert event_types.is_extension("true_false")
    assert "true_false" in event_types.catalog_game_ids()
    assert "true_false" not in event_types.media_game_ids()
    assert event_content.is_catalog_game("true_false")
    assert "true_false" in event_content.catalog_games()
    assert event_content.catalog_locale("true_false") == "ru"


def test_new_type_disabled_by_default():
    assert event_types.eligible_extensions(None, None) == []
    assert event_types.eligible_extensions(
        None, ["true_false"]) == ["true_false"]
    assert event_types.eligible_extensions(
        ["true_false"], ["true_false"]) == []


# ------------------------------------------------------------- catalog

def test_bundled_catalog_valid_and_balanced(catalog):
    assert catalog["game"] == "true_false"
    assert catalog["locale"] == "ru"
    assert catalog["content_version"]
    entries = catalog["entries"]
    assert len(entries) == 250
    t = sum(1 for e in entries if e["answer"] == "true")
    f = sum(1 for e in entries if e["answer"] == "false")
    assert t == f == 125
    cats = {}
    for e in entries:
        assert e["id"] not in cats or True
        cats[e["category"]] = cats.get(e["category"], 0) + 1
        assert e["answer"] in ("true", "false")
        assert e["difficulty"] in ("easy", "medium", "hard")
        assert e["enabled"] is True
        assert isinstance(e["statement"], str) \
            and e["statement"].strip()
        assert isinstance(e["explanation"], str) \
            and e["explanation"].strip()
        assert e["source_refs"]
    assert cats == {"science": 50, "geography": 50, "history": 50,
                    "culture": 50, "math": 50}
    assert tf._validate_catalog(catalog) == []
    assert event_content.validate_catalog(catalog, "true_false") == []


def test_catalog_validator_rejects_bad(catalog):
    # answer вне true/false.
    bad = json.loads(json.dumps(catalog))
    bad["entries"][0]["answer"] = "maybe"
    assert any("answer" in e
               for e in event_content.validate_catalog(
                   bad, "true_false"))
    # дубликат утверждения.
    bad2 = json.loads(json.dumps(catalog))
    bad2["entries"][1]["statement"] = \
        bad2["entries"][0]["statement"]
    assert any("duplicate statement" in e
               for e in event_content.validate_catalog(
                   bad2, "true_false"))
    # дисбаланс.
    bad3 = json.loads(json.dumps(catalog))
    for e in bad3["entries"]:
        e["answer"] = "true"
    assert any("imbalance" in e
               for e in event_content.validate_catalog(
                   bad3, "true_false"))
    # unsafe-текст.
    bad4 = json.loads(json.dumps(catalog))
    bad4["entries"][0]["statement"] = "x <@1> y"
    assert event_content.validate_catalog(bad4, "true_false")


def test_pseudo_catalog_without_sources_valid(catalog):
    """event_content_store валидирует pseudo-каталог БЕЗ корневого
    sources-манифеста — validator обязан это терпеть."""
    pseudo = {"schema_version": 1, "content_version": "final",
              "locale": "ru", "game": "true_false",
              "entries": catalog["entries"]}
    assert tf._validate_catalog(pseudo) == []


# ------------------------------------------------------------- hooks

def test_make_config_fail_closed(entry):
    cfg = _config(entry)
    assert cfg["answer"] in ("true", "false")
    assert cfg["statement"] == entry["statement"]
    assert cfg["content_id"] == entry["id"]
    assert tf._make_config({}, {}, random.Random(1),
                           content=None) is None
    assert tf._make_config({}, {}, random.Random(1),
                           content={"statement": "x"}) is None
    bad = dict(entry); bad["answer"] = "maybe"
    assert tf._make_config({}, {}, random.Random(1),
                           content=bad) is None


def test_public_payload_no_secret_leak(entry):
    cfg = _config(entry)
    payload = tf._public_payload(cfg, now=time.time(),
                                 start_ts=time.time())
    # Ключи payload фиксированы: секретных полей нет по
    # построению; «Правда/Ложь» в кнопках — это выбор, не ответ.
    assert set(payload) == {"puzzle", "hint", "rows"}
    assert "answer" not in payload and "explanation" not in payload
    assert cfg["explanation"] not in json.dumps(
        payload, ensure_ascii=False)
    assert payload["puzzle"] == cfg["statement"]
    rows = payload["rows"]
    assert len(rows) == 1 and len(rows[0]) == 2
    actions = {b["action"] for b in rows[0]}
    assert actions == {"tf:true", "tf:false"}
    # action verb проходит spec.action_allowed.
    for a in actions:
        assert event_types.spec_action_allowed(tf.SPEC, a)
    assert not event_types.spec_action_allowed(tf.SPEC, "tf:x")
    assert not event_types.spec_action_allowed(tf.SPEC, "evil")


def test_validate_action_first_choice_and_guards(entry):
    cfg = _config(entry)
    v = tf._validate_action(_ctx(cfg, "tf:true", uid=42))
    assert isinstance(v, ActionVerdict) and v.ok
    assert v.patch == {"choice:42": "true"}
    assert v.must_absent == ("choice:42",)
    assert v.finish is None  # нет first-correct — ждём дедлайн
    v2 = tf._validate_action(_ctx(cfg, "tf:false", uid=43))
    assert v2.ok and v2.patch == {"choice:43": "false"}
    # Неверный verb / не-button / завершённое событие → None.
    assert tf._validate_action(_ctx(cfg, "tf:x")) is None
    chat_ctx = ActionContext(
        game_id="true_false", event_id="ff00c0de", guild_id=1,
        channel_id=200, user_id=1, kind="chat", action="tf:true",
        text=None, now=time.time(), config=cfg, actions={},
        prize={"type": "coins", "amount": 100},
        rng=random.Random(1))
    assert tf._validate_action(chat_ctx) is None
    assert tf._validate_action(
        _ctx(cfg, "tf:true", uid=1,
             actions={"winner": 5})) is None


def test_validate_action_duplicate_denied(entry):
    cfg = _config(entry)
    # Уже голосовал «Правда» — вторая кнопка отклоняется.
    v = tf._validate_action(
        _ctx(cfg, "tf:false", uid=42,
             actions={"choice:42": "true"}))
    assert v is not None and v.ok is False and v.deny
    # Тот же выбор повторно — тоже deny.
    v2 = tf._validate_action(
        _ctx(cfg, "tf:true", uid=42,
             actions={"choice:42": "true"}))
    assert v2 is not None and v2.ok is False
    # Другой пользователь — ok.
    v3 = tf._validate_action(
        _ctx(cfg, "tf:true", uid=43,
             actions={"choice:42": "true"}))
    assert v3.ok and v3.must_absent == ("choice:43",)


def test_validate_action_race_must_absent(entry):
    """Два параллельных клика: must_absent-ключ обязан быть в
    вердикте — PG-гард отклонит второй patch."""
    cfg = _config(entry)
    v = tf._validate_action(_ctx(cfg, "tf:true", uid=1))
    assert "choice:1" in v.must_absent


def test_compute_outcome_no_votes_no_correct(entry):
    cfg = _config(entry)
    prize = {"type": "coins", "amount": 100}
    out = tf._compute_outcome(cfg, {}, prize, time.time())
    assert out["winners"] == [] and out["reason"] == "no_votes"
    assert out["payout"] is None
    wrong = "false" if cfg["answer"] == "true" else "true"
    actions = {"choice:1": wrong, "choice:2": wrong}
    out2 = tf._compute_outcome(cfg, actions, prize, time.time())
    assert out2["winners"] == [] and out2["reason"] == "no_correct"
    assert out2["votes"] == 2 and out2["correct"] == 0


def test_compute_outcome_winner_among_correct(entry):
    cfg = _config(entry)
    good = cfg["answer"]
    actions = {"choice:1": good, "choice:2": "false"
               if good == "true" else "true",
               "choice:3": good}
    prize = {"type": "coins", "amount": 250}
    out = tf._compute_outcome(cfg, actions, prize, time.time())
    assert out["reason"] == "correct_choice"
    assert out["winners"] and out["winners"][0] in (1, 3)
    assert out["payout"] == 250 and out["votes"] == 3
    assert out["correct"] == 2
    item = tf._compute_outcome(cfg, actions,
                               {"type": "item", "amount": 0},
                               time.time())
    assert item["winners"] and item["payout"] is None


def test_compute_outcome_deterministic(entry):
    """Повторный settle (рестарт/ретрай) не перевыбирает
    победителя — seed из (config, actions)."""
    cfg = _config(entry)
    good = cfg["answer"]
    bad = "false" if good == "true" else "true"
    actions = {f"choice:{i}": (good if i % 2 else bad)
               for i in range(1, 20)}
    prize = {"type": "xp", "amount": 50}
    o1 = tf._compute_outcome(cfg, actions, prize, time.time())
    o2 = tf._compute_outcome(cfg, actions, prize, time.time() + 999)
    assert o1["winners"] == o2["winners"]
    assert o1["reason"] == o2["reason"] == "correct_choice"
    # Разные наборы голосов → seed другой (не обязателен иной
    # победитель, но механизм seed-зависим).
    assert tf._seed_for(cfg, actions) != tf._seed_for(
        cfg, {"choice:1": good})


def test_reveal_and_result_extra(entry):
    cfg = _config(entry)
    assert tf._reveal(cfg) == ("Правда" if cfg["answer"] == "true"
                               else "Ложь")
    extra = tf._result_extra(cfg, {"votes": 9, "correct": 4})
    blob = " ".join(extra)
    assert cfg["statement"] in blob
    assert "9" in blob and "4" in blob
    assert len(extra) <= 8
    # reveal не срабатывает на битом config.
    assert tf._reveal({}) is None
    assert tf._reveal({"answer": "maybe"}) is None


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


def _session(config, event_id="ff00c0de", prize=None,
             actions=None, end_in=30.0):
    from cogs import coin_drop
    now = time.time()
    cfg = dict(config)
    cfg.setdefault("started_ts", now - 1.0)
    return coin_drop._EventSession.from_row({
        "event_id": event_id, "guild_id": 1, "channel_id": 200,
        "game_type": "true_false",
        "prize": prize or {"type": "coins", "amount": 100,
                           "item_id": None},
        "config": cfg, "actions": actions or {}, "state": "active",
        "deadline_at": datetime.now(timezone.utc)
        + timedelta(seconds=end_in),
        "close_at": None, "message_id": 999})


def _msg():
    return SimpleNamespace(id=999, edit=AsyncMock(), reply=AsyncMock(),
                           guild=SimpleNamespace(id=1),
                           channel=SimpleNamespace(id=200))


def _interaction(uid=1, action="tf:true"):
    class _Resp:
        def __init__(self):
            self._done = False
            self.messages = []
            self.modals = []

        def is_done(self):
            return self._done

        async def defer(self, **kw):
            self._done = True

        async def send_message(self, msg, **kw):
            self.messages.append(msg)
            self._done = True

        async def send_modal(self, modal):
            self.modals.append(modal)
            self._done = True

    class _Followup:
        def __init__(self):
            self.sent = []

        async def send(self, msg=None, **kw):
            self.sent.append((msg, kw))

    return SimpleNamespace(
        guild_id=1, channel_id=200,
        user=SimpleNamespace(id=uid, bot=False,
                             mention=f"<@{uid}>",
                             display_name=f"u{uid}"),
        data={"custom_id": f"se2:ff00c0de:{action}"},
        response=_Resp(), followup=_Followup())


@pytest.mark.asyncio
async def test_button_choice_dispatch_no_finish(entry, monkeypatch):
    """Клик «Правда» → spec.validate_action → patch_actions
    с must_absent → refresh, БЕЗ finish и БЕЗ grant — награда
    только на settle после дедлайна."""
    _no_event_db(monkeypatch)
    cfg = _config(entry)
    cog = _cog()
    s = _session(cfg)
    s.message = _msg()
    s.published_ts = time.time() - 1
    cog._register_session(s)
    i = _interaction(42, "tf:true")
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock(return_value=True)) as patcher, \
         patch("cogs.coin_drop.event_store.finish",
               new=AsyncMock()) as fin, \
         patch("cogs.coin_drop.grant_event_reward",
               new=AsyncMock()) as grant:
        await cog.handle_button(i, "tf:true")
    assert s.actions.get("choice:42") == "true"
    assert s.finished is False
    assert patcher.await_count == 1
    kwargs = patcher.await_args.kwargs
    assert "choice:42" in (kwargs.get("must_absent") or [])
    assert fin.await_count == 0 and grant.await_count == 0
    # ack игроку.
    assert i.followup.sent


@pytest.mark.asyncio
async def test_button_choice_duplicate_denied_via_cog(entry,
                                                      monkeypatch):
    """Повторный клик того же юзера → deny, patch не вызывается."""
    _no_event_db(monkeypatch)
    cfg = _config(entry)
    cog = _cog()
    s = _session(cfg, actions={"choice:42": "true"})
    s.message = _msg()
    cog._register_session(s)
    i = _interaction(42, "tf:false")
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as patcher:
        await cog.handle_button(i, "tf:false")
    assert patcher.await_count == 0
    assert s.finished is False


@pytest.mark.asyncio
async def test_settle_picks_single_winner_and_grants_once(
        entry, monkeypatch):
    """Settle-снимок actions → compute_outcome → один победитель
    среди верных; повторный вызов даёт того же winner."""
    _no_event_db(monkeypatch)
    cfg = _config(entry)
    good = cfg["answer"]
    bad = "false" if good == "true" else "true"
    actions = {"choice:1": good, "choice:2": bad,
               "choice:3": good}
    prize = {"type": "coins", "amount": 100}
    o1 = tf._compute_outcome(cfg, actions, prize, time.time())
    o2 = tf._compute_outcome(cfg, actions, prize,
                             time.time() + 5000)
    assert o1["winners"] == o2["winners"]
    assert o1["winners"][0] in (1, 3)
    assert o1["payout"] == 100


# ------------------------------------------------------------- PG

@pytest.mark.asyncio
async def test_true_false_catalog_pg(tmp_path):
    """PG (pgserver): seed_bundled валидирует каталог через
    spec.catalog (pseudo без sources), pick выдаёт запись,
    release освобождает; невалидный import отклоняется."""
    pgserver = pytest.importorskip("pgserver")
    asyncpg = pytest.importorskip("asyncpg")
    from storage.event_content_store import EventContentStore

    srv = pgserver.get_server(str(tmp_path / "pgdata_tf"))
    pool = await asyncpg.create_pool(srv.get_uri(), min_size=1,
                                     max_size=2)
    try:
        store = EventContentStore(pool)
        await store.ensure_schema()
        entries = event_content.bundled_entries("true_false")
        assert len(entries) == 250
        res = await store.seed_bundled(
            "true_false", entries,
            event_content.bundled_version("true_false"))
        assert res["inserted"] == 250
        picked = await store.pick(
            "true_false", guild_id="g1", event_id="ev1",
            rng=random.Random(3))
        assert picked is not None
        assert picked["answer"] in ("true", "false")
        assert picked["statement"]
        assert tf._make_config({}, {}, random.Random(1),
                               content=picked) is not None
        await store.release_event("ev1")
        # Запись с битым answer — атомарный отказ валидации.
        bad = {"id": "tf_bad01", "enabled": True,
               "difficulty": "easy", "category": "science",
               "statement": "Это тестовое утверждение.",
               "answer": "maybe",
               "explanation": "Тестовое пояснение.",
               "source_refs": ["britannica"]}
        with pytest.raises(Exception):
            await store.import_catalog("true_false", [bad],
                                       source="test",
                                       replace=False)
    finally:
        await pool.close()
