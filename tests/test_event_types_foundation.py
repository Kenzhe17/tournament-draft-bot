"""Foundation-тесты EXTENSION CONTRACT спонтанных событий
(EVENTS EXPANSION, contract v1).

Покрытие:
- GameSpec/registry: валидация, reserved id, дубликаты,
  eligible_extensions (новые типы выключены по умолчанию);
- все 5 input_mode: chat_first_correct / private_guess /
  button_choice / timed_phases / serial_moves — роутинг
  engine (_is_chat_session, _modal_game, _action_allowed,
  _chat_attempt_shaped, _compute_outcome);
- autocomplete /forcedrop: 35+ id > лимита 25 Discord;
- чистота хуков: падение spec → безопасные fallback, не
  роняет engine;
- actions-контракт: must_absent-гард для "winner";
- media pipeline: манифест/права/MIME/size/sha256,
  fail-closed resolve, opaque-имена;
- content dispatch: is_catalog_game / validate_catalog /
  catalog_games для extension-спеков;
- карточка V2: public_payload → TextDisplay/ActionRow,
  reveal/result_extra только в финале;
- end-to-end dispatch через CoinDropCog с моками PG.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import random
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from services import event_content, event_media, event_types
from services.event_types import (
    ActionContext, ActionVerdict, CatalogSpec, GameSpec,
    InputMode, MediaSpec, UiSpec,
)


# ------------------------------------------------------------ fixtures

@pytest.fixture(autouse=True)
def _clean_registry():
    event_types.reset_for_tests()
    yield
    event_types.reset_for_tests()


def _hooks(**over):
    """Минимальный набор обязательных хуков GameSpec."""
    def make_config(prize, settings, rng, *, content=None):
        return {"secret": "s3cr3t", "started_ts": 0.0,
                "content": content}

    def public_payload(config, *, now=None, start_ts=None):
        return {
            "puzzle": "Загадка?",
            "counter": "**3** участника",
            "rows": [[{"label": "Выбор A", "action": "pick:a",
                       "style": "primary"},
                      {"label": "Выбор B", "action": "pick:b",
                       "style": "secondary"}]],
        }

    def validate_action(ctx):
        return ActionVerdict(
            ok=True, ack="Принято",
            patch={f"mv:{ctx.user_id}": ctx.action or "?"})

    def compute_outcome(config, actions, prize, now):
        return {"winners": [], "reason": "timeout",
                "payout": None, "detail": "никого"}

    def reveal(config):
        return "ответ-42"

    d = dict(make_config=make_config, public_payload=public_payload,
             validate_action=validate_action,
             compute_outcome=compute_outcome, reveal=reveal)
    d.update(over)
    return d


_HOOK_KEYS = {"make_config", "public_payload", "validate_action",
              "compute_outcome", "reveal"}


def _spec(game_id="zz_test_game", **kw):
    hooks = _hooks(**{k: kw[k] for k in _HOOK_KEYS if k in kw})
    base = dict(
        game_id=game_id, title="Тест-игра", category="test",
        duration=30.0, input_mode=InputMode.BUTTON_CHOICE,
        actions=("pick:",), ui=UiSpec(icon="🧪", title="Тест"))
    base.update({k: v for k, v in kw.items() if k not in _HOOK_KEYS})
    return GameSpec(**base, **hooks)


# ------------------------------------------------------- spec contract

def test_spec_requires_hooks_and_valid_id():
    with pytest.raises(ValueError):
        GameSpec(game_id="zz_no_hooks", title="x", category="c",
                 duration=1.0, input_mode=InputMode.BUTTON_CHOICE)
    with pytest.raises(ValueError):
        _spec("Bad_ID")
    with pytest.raises(ValueError):
        _spec("speed")  # reserved legacy id


def test_chat_mode_requires_slowmode():
    with pytest.raises(ValueError):
        _spec("zz_chat_no_sm",
              input_mode=InputMode.CHAT_FIRST_CORRECT,
              slowmode=False)


def test_registry_register_conflicts():
    spec = _spec("zz_reg")
    event_types.register(spec)
    assert event_types.get_spec("zz_reg") is spec
    assert event_types.is_extension("zz_reg")
    assert "zz_reg" in event_types.extension_ids()
    with pytest.raises(ValueError):
        event_types.register(_spec("zz_reg"))  # конфликт id
    with pytest.raises(ValueError):
        event_types.register(_spec("word"))    # legacy reserved


def test_action_verdict_winner_guard():
    """patch с ключом winner ВСЕГДА получает must_absent-гард —
    first-correct не может быть перезаписан гонкой."""
    v = ActionVerdict(ok=True, patch={"winner": 5})
    assert "winner" in v.must_absent
    v2 = ActionVerdict(ok=True, patch={"x": 1},
                       must_absent=("x",))
    assert "winner" not in v2.must_absent


# --------------------------------------------------- eligibility gate

def test_extension_disabled_by_default():
    """Новый тип НЕ выбирается, пока явно не включён в
    events.extension_enabled_types — rollout per-guild."""
    event_types.register(_spec("zz_off_by_default"))
    assert event_types.eligible_extensions(None, None) == []
    assert event_types.eligible_extensions([], []) == []
    # enabled, но в disabled_types — выключен
    assert event_types.eligible_extensions(
        ["zz_off_by_default"], ["zz_off_by_default"]) == []
    # явный rollout — доступен
    assert event_types.eligible_extensions(
        None, ["zz_off_by_default"]) == ["zz_off_by_default"]
    # неизвестный id в enabled_types не создаёт игру
    assert event_types.eligible_extensions(None, ["zz_nope"]) == []


@pytest.mark.asyncio
async def test_all_supported_ids_and_autocomplete():
    from services import event_games
    from cogs.coin_drop import _event_game_type_autocomplete
    # 12 legacy + 0 ext.
    ids = event_types.all_supported_ids()
    assert len(ids) == len(event_games.GAME_ORDER) == 12
    # Регистрируем 15 extension → минимум 27 id > лимита Discord 25.
    # discover() может добавить реальные game-модули ветки — считаем
    # относительно, не привязываясь к точному числу extension-игр.
    for i in range(15):
        event_types.register(_spec(f"zz_ext_{i:02d}"))
    event_types.discover()
    ids = event_types.all_supported_ids()
    assert len(ids) >= 27
    assert set(event_games.GAME_ORDER) | {
        f"zz_ext_{i:02d}" for i in range(15)} <= set(ids)
    inter = SimpleNamespace()
    choices = await _event_game_type_autocomplete(inter, "")
    assert len(choices) <= 25
    values = {c.value for c in choices}
    assert values <= set(ids)
    # Фильтрация подстрокой.
    choices2 = await _event_game_type_autocomplete(
        inter, "zz_ext_01")
    assert {c.value for c in choices2} == {"zz_ext_01"}
    # Префиксные совпадения идут первыми.
    choices3 = await _event_game_type_autocomplete(inter, "zz")
    vals = [c.value for c in choices3]
    assert all(v.startswith("zz") for v in vals)
    assert len(vals) == 15


# --------------------------------------------------------- spec wrappers

def test_spec_wrappers_resilient():
    """Падение spec-хуков не роняет engine: безопасные
    fallback'и на каждом уровне."""
    def boom(*a, **k):
        raise RuntimeError("spec crashed")

    spec = _spec("zz_crash",
                 public_payload=boom, compute_outcome=boom,
                 reveal=boom,
                 public_deadline=boom, close_deadline=boom,
                 phase_boundaries=boom, result_extra=boom)
    event_types.register(spec)
    assert event_types.spec_public_payload(spec, {}) == {}
    out = event_types.spec_compute_outcome(
        spec, {}, {}, {"type": "coins", "amount": 1}, 0.0)
    assert out["winners"] == [] and out["reason"] == "spec_error"
    assert event_types.spec_public_deadline(spec, {}) is None
    assert event_types.spec_close_deadline(spec, {}) is None
    assert event_types.spec_phase_boundaries(spec, {}) == []
    assert event_types.spec_result_extra(spec, {}, {}) == []
    assert event_types.spec_reveal(spec, {}) is None


def test_spec_deadlines_and_phases():
    spec = _spec(
        "zz_timed",
        input_mode=InputMode.TIMED_PHASES,
        public_deadline=lambda cfg: 20.0,
        close_deadline=lambda cfg: 15.0,
        phase_boundaries=lambda cfg: [5.0, 10.0, 20.0])
    assert event_types.spec_public_deadline(spec, {}) == 20.0
    assert event_types.spec_close_deadline(spec, {}) == 15.0
    assert event_types.spec_phase_boundaries(spec, {}) == \
        [5.0, 10.0, 20.0]


# ------------------------------------------------- input_mode routing

def _register_all_modes():
    specs = []
    for mode, gid in (
            (InputMode.CHAT_FIRST_CORRECT, "zz_m_chat"),
            (InputMode.PRIVATE_GUESS, "zz_m_guess"),
            (InputMode.BUTTON_CHOICE, "zz_m_button"),
            (InputMode.TIMED_PHASES, "zz_m_phases"),
            (InputMode.SERIAL_MOVES, "zz_m_serial")):
        s = _spec(gid, input_mode=mode)
        event_types.register(s)
        specs.append(s)
    return specs


def test_input_modes_chat_routing():
    _register_all_modes()
    from cogs import coin_drop
    now = time.time()

    def sess(game):
        return coin_drop._EventSession.from_row({
            "event_id": "e1", "guild_id": 1, "channel_id": 2,
            "game_type": game,
            "prize": {"type": "coins", "amount": 1},
            "config": {"started_ts": now, "answer_mode": "chat"},
            "actions": {}, "state": "active",
            "deadline_at": datetime.now(timezone.utc)
            + timedelta(seconds=30),
            "close_at": None, "message_id": 1})

    # chat_first_correct → чат-сессия независимо от legacy-набора.
    assert coin_drop._is_chat_session(sess("zz_m_chat")) is True
    # button/timed/serial/private_guess → не чат.
    for g in ("zz_m_guess", "zz_m_button", "zz_m_phases",
              "zz_m_serial"):
        assert coin_drop._is_chat_session(sess(g)) is False
    # private_guess → модалка; остальные — нет.
    assert coin_drop.CoinDropCog._modal_game("zz_m_guess") == \
        "zz_m_guess"
    for g in ("zz_m_chat", "zz_m_button", "zz_m_phases",
              "zz_m_serial"):
        assert coin_drop.CoinDropCog._modal_game(g) is None
    # "answer" разрешён только private_guess.
    assert coin_drop._action_allowed("zz_m_guess", "answer") is True
    assert coin_drop._action_allowed("zz_m_button", "answer") is False
    # button action из spec.actions ("pick:") разрешён.
    assert coin_drop._action_allowed("zz_m_button", "pick:red") is True
    assert coin_drop._action_allowed("zz_m_button", "hack") is False
    # attempt_shaped: default ≤200 chars.
    assert coin_drop._chat_attempt_shaped("zz_m_chat", "x" * 50)
    assert not coin_drop._chat_attempt_shaped("zz_m_chat", "x" * 500)


def test_compute_outcome_routing():
    from cogs import coin_drop
    spec = _spec("zz_out")
    event_types.register(spec)
    prize = {"type": "coins", "amount": 100, "item_id": None}
    # legacy → встроенный engine.
    out = coin_drop._compute_outcome(
        "speed", {}, {"winner": 7}, prize, time.time())
    assert out["winners"] == [7]
    # extension → spec.compute_outcome.
    out2 = coin_drop._compute_outcome(
        "zz_out", {}, {}, prize, time.time())
    assert out2["winners"] == []
    assert out2["reason"] == "timeout"


# ------------------------------------------------- action dispatch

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
    # PG-каталог в unit-тестах — stub (release/pick не ходят
    # в базу; finish-путь вызывает release_event).
    cog._content_store_obj = SimpleNamespace(
        release_event=AsyncMock(), pick=AsyncMock(
            return_value=None),
        ensure_schema=AsyncMock(), seed_bundled=AsyncMock())
    return cog


def _session(game, event_id="ee000001", prize=None, config=None,
             actions=None, end_in=30.0):
    from cogs import coin_drop
    now = time.time()
    return coin_drop._EventSession.from_row({
        "event_id": event_id, "guild_id": 1, "channel_id": 200,
        "game_type": game,
        "prize": prize or {"type": "coins", "amount": 100,
                           "item_id": None},
        "config": config if config is not None else
        {"started_ts": now - 1.0},
        "actions": actions or {}, "state": "active",
        "deadline_at": datetime.now(timezone.utc)
        + timedelta(seconds=end_in),
        "close_at": None, "message_id": 999})


def _interaction(uid=1, cid="se2:ee000001:pick:a"):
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
        data={"custom_id": cid},
        response=_Resp(), followup=_Followup())


def _msg():
    return SimpleNamespace(id=999, edit=AsyncMock(), reply=AsyncMock(),
                           guild=SimpleNamespace(id=1),
                           channel=SimpleNamespace(id=200))


@pytest.mark.asyncio
async def test_button_choice_dispatch_and_finish(monkeypatch):
    """button_choice: действие → spec.validate_action →
    patch_actions (PG-гард) → finish → ровно один grant."""
    _no_event_db(monkeypatch)

    def validate(ctx):
        return ActionVerdict(
            ok=True, patch={"winner": ctx.user_id,
                            "winner_ts": ctx.now},
            finish="correct_answer", ack="Верно!")

    def outcome(config, actions, prize, now):
        w = actions.get("winner")
        return {"winners": [int(w)] if w else [],
                "reason": "correct_answer" if w else "timeout",
                "payout": 100 if w else None, "detail": ""}
    spec = _spec("zz_btn", actions=("pick:",),
                 validate_action=validate,
                 compute_outcome=outcome)
    event_types.register(spec)
    cog = _cog()
    s = _session("zz_btn")
    s.message = _msg()
    s.published_ts = time.time() - 1
    cog._register_session(s)
    i = _interaction(7)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock(return_value=True)), \
         patch("cogs.coin_drop.event_store.finish",
               new=AsyncMock(return_value={"state": "f"})), \
         patch("cogs.coin_drop.grant_event_reward",
               new=AsyncMock(return_value="credited")) as grant:
        await cog.handle_button(i, "pick:a")
    assert s.actions.get("winner") == 7
    assert s.finished is True
    assert grant.await_count == 1  # exactly-once
    assert grant.await_args.args[3]["amount"] == 100


@pytest.mark.asyncio
async def test_button_choice_deny_and_unknown_action(monkeypatch):
    _no_event_db(monkeypatch)
    spec = _spec("zz_deny", actions=("go:",))

    def validate(ctx):
        return ActionVerdict(ok=False, deny="Нельзя!")
    spec = _spec("zz_deny", actions=("go:",),
                 validate_action=validate)
    event_types.register(spec)
    cog = _cog()
    s = _session("zz_deny", event_id="dd000001")
    s.message = _msg()
    cog._register_session(s)
    # неизвестный action — отказ до validate_action.
    i_bad = _interaction(1, cid="se2:dd000001:evil")
    await cog.handle_button(i_bad, "evil")
    assert "Неизвестное действие" in i_bad.response.messages[-1]
    # известный, но verdict.ok=False — deny-текст игроку.
    i = _interaction(2, cid="se2:dd000001:go:x")
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()):
        await cog.handle_button(i, "go:x")
    assert i.followup.sent[-1][0] == "Нельзя!"
    assert s.finished is False


@pytest.mark.asyncio
async def test_private_guess_modal_dispatch(monkeypatch):
    """private_guess: модалка → validate_action(kind='guess')
    → patch + finish; заголовок модалки из spec.ui."""
    _no_event_db(monkeypatch)

    def validate(ctx):
        assert ctx.kind == "guess" and ctx.action == "answer"
        if (ctx.text or "").strip().lower() == "секрет":
            return ActionVerdict(
                ok=True, patch={"winner": ctx.user_id},
                finish="correct_answer", ack="Угадал!")
        return ActionVerdict(ok=False, deny="Мимо")

    def outcome(config, actions, prize, now):
        w = actions.get("winner")
        return {"winners": [int(w)] if w else [],
                "reason": "correct_answer" if w else "timeout",
                "payout": 100 if w else None, "detail": ""}
    spec = _spec("zz_guess",
                 input_mode=InputMode.PRIVATE_GUESS,
                 validate_action=validate,
                 compute_outcome=outcome,
                 ui=UiSpec(icon="🔢", title="Угадай",
                           modal_title="Введи ответ"))
    event_types.register(spec)
    cog = _cog()
    s = _session("zz_guess", event_id="a5000001")
    s.message = _msg()
    s.published_ts = time.time() - 1
    cog._register_session(s)
    i = _interaction(3)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock(return_value=True)), \
         patch("cogs.coin_drop.event_store.finish",
               new=AsyncMock(return_value={"state": "f"})), \
         patch("cogs.coin_drop.grant_event_reward",
               new=AsyncMock(return_value="credited")) as grant:
        await cog.handle_modal_answer(i, "a5000001", "zz_guess",
                                      "СЕКРЕТ")
    assert s.actions.get("winner") == 3
    assert grant.await_count == 1
    # Неверный ответ — deny, событие живо.
    s2 = _session("zz_guess", event_id="a5000002",
                  actions={})
    s2.message = _msg()
    cog._register_session(s2)
    i2 = _interaction(4)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()):
        await cog.handle_modal_answer(i2, "a5000002", "zz_guess",
                                      "не то")
    assert i2.followup.sent[-1][0] == "Мимо"
    assert s2.finished is False


@pytest.mark.asyncio
async def test_chat_first_correct_dispatch(monkeypatch):
    """chat_first_correct: сообщение → validate_action
    (kind='chat') → winner+finish; неверное — молча."""
    _no_event_db(monkeypatch)

    def validate(ctx):
        assert ctx.kind == "chat"
        if (ctx.text or "").strip().lower() == "ответ":
            return ActionVerdict(
                ok=True,
                patch={"winner": ctx.user_id,
                       "winner_ts": ctx.now},
                finish="correct_answer", ack="Верно!")
        return None  # не попытка — молча

    def outcome(config, actions, prize, now):
        w = actions.get("winner")
        return {"winners": [int(w)] if w else [],
                "reason": "correct_answer" if w else "timeout",
                "payout": 100 if w else None, "detail": ""}
    spec = _spec("zz_chatgame",
                 input_mode=InputMode.CHAT_FIRST_CORRECT,
                 validate_action=validate,
                 compute_outcome=outcome)
    event_types.register(spec)
    cog = _cog()
    s = _session("zz_chatgame", event_id="c4000001")
    s.message = _msg()
    s.published_ts = time.time() - 1
    cog._register_session(s)

    def _msg_obj(uid, text):
        return SimpleNamespace(
            author=SimpleNamespace(id=uid), content=text,
            edited_at=None,
            created_at=datetime.now(timezone.utc))

    # Неверное — ничего не записано.
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock()) as pa:
        await cog._handle_chat_answer(_msg_obj(1, "привет"), s)
    pa.assert_not_awaited()
    assert s.finished is False
    # Верное — winner + finish + grant.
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
        await cog._handle_chat_answer(_msg_obj(2, "Ответ"), s)
    assert s.actions.get("winner") == 2
    assert grant.await_count == 1
    assert s.finished is True


@pytest.mark.asyncio
async def test_serial_moves_reducer_in_compute_outcome(monkeypatch):
    """serial_moves: ходы копятся в плоских actions-ключах,
    итог вычисляет compute_outcome (reducer), не engine."""
    _no_event_db(monkeypatch)

    def validate(ctx):
        # Ход записывается, finish — когда actions набрали 3.
        n = sum(1 for k in ctx.actions if k.startswith("mv:"))
        patch = {f"mv:{ctx.user_id}:{n}": ctx.action}
        finish = "done" if n + 1 >= 3 else None
        return ActionVerdict(ok=True, patch=patch,
                             finish=finish, ack="ход")

    def outcome(config, actions, prize, now):
        moves = [v for k, v in actions.items()
                 if k.startswith("mv:")]
        return {"winners": [1] if len(moves) >= 3 else [],
                "reason": "done" if moves else "timeout",
                "payout": 100 if moves else None,
                "detail": f"moves={len(moves)}"}
    spec = _spec("zz_chain",
                 input_mode=InputMode.SERIAL_MOVES,
                 actions=("word:",),
                 validate_action=validate,
                 compute_outcome=outcome)
    event_types.register(spec)
    cog = _cog()
    s = _session("zz_chain", event_id="5e000001")
    s.message = _msg()
    cog._register_session(s)
    with patch("cogs.coin_drop.event_store.patch_actions",
               new=AsyncMock(return_value=True)) as pa:
        for uid in (1, 2, 3):
            i = _interaction(uid, cid="se2:5e000001:word:x")
            await cog.handle_button(i, "word:x")
    assert pa.await_count == 3
    assert len([k for k in s.actions if k.startswith("mv:")]) == 3
    assert s.finished is True  # третий ход завершил событие


# ------------------------------------------------------------- media

def _png_bytes() -> bytes:
    # Минимальный валидный PNG (1x1).
    return bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000"
        "001f15c4890000000d49444154789c626001000000ffff0300000600"
        "050957bfabd40000000049454e44ae426082")


def _manifest_for(game_id, blob):
    sha = hashlib.sha256(blob).hexdigest()
    return {"schema_version": 1, "game": game_id, "assets": {
        "pic1": {"file": f"{sha[:16]}.png", "mime": "image/png",
                 "bytes": len(blob), "sha256": sha,
                 "rights": {"source": "test", "license": "CC0"}}}}


def test_media_manifest_validation():
    good = _manifest_for("zz_media", _png_bytes())
    assert event_media.validate_manifest(good, "zz_media") == []
    # game mismatch
    assert event_media.validate_manifest(good, "other")
    # нет assets
    assert event_media.validate_manifest(
        {"schema_version": 1, "game": "zz_media",
         "assets": {}}, "zz_media")
    # плохой mime
    bad = json.loads(json.dumps(good))
    bad["assets"]["pic1"]["mime"] = "text/html"
    assert any("mime" in e for e in
               event_media.validate_manifest(bad, "zz_media"))
    # нет rights
    bad2 = json.loads(json.dumps(good))
    del bad2["assets"]["pic1"]["rights"]
    assert any("rights" in e for e in
               event_media.validate_manifest(bad2, "zz_media"))
    # path traversal в имени файла
    bad3 = json.loads(json.dumps(good))
    bad3["assets"]["pic1"]["file"] = "../evil.png"
    assert any("file" in e for e in
               event_media.validate_manifest(bad3, "zz_media"))


def test_media_resolve_fail_closed_and_checksum(monkeypatch):
    """resolve: нет манифеста → None; битый sha → None;
    валидный → AssetRef с opaque-именем."""
    # Неизвестная игра — fail-closed.
    assert event_media.resolve("zz_no_such_game", "x") is None

    blob = _png_bytes()
    manifest = _manifest_for("zz_media2", blob)
    monkeypatch.setattr(event_media, "bundled_manifest",
                        lambda gid: manifest if gid == "zz_media2"
                        else None)

    def fake_import(game_id, rel):
        assert rel == manifest["assets"]["pic1"]["file"]
        return io.BytesIO(blob)
    monkeypatch.setattr(event_media, "_import_media_file",
                        fake_import)
    monkeypatch.setattr(event_media, "_resolve_fs_path",
                        lambda g, f: __import__("pathlib").Path(f))
    ref = event_media.resolve("zz_media2", "pic1")
    assert ref is not None
    assert ref.filename.endswith(".png")
    assert "/" not in ref.filename and "\\" not in ref.filename
    assert ref.mime == "image/png"
    # Битый контент → checksum mismatch → None.
    monkeypatch.setattr(
        event_media, "_import_media_file",
        lambda g, r: io.BytesIO(b"corrupted"))
    # bundled_manifest закэширован? — мы замокали саму функцию,
    # кэш не участвует.
    assert event_media.resolve("zz_media2", "pic1") is None


def test_media_verify_config_and_entry_assets(monkeypatch):
    blob = _png_bytes()
    manifest = _manifest_for("zz_media3", blob)
    monkeypatch.setattr(event_media, "bundled_manifest",
                        lambda gid: manifest)
    monkeypatch.setattr(
        event_media, "_import_media_file",
        lambda g, r: io.BytesIO(blob))
    monkeypatch.setattr(event_media, "_resolve_fs_path",
                        lambda g, f: __import__("pathlib").Path(f))
    # Валидные ссылки.
    assert event_media.verify_config_assets(
        "zz_media3", {"media": {"hero": "pic1"}}) == []
    # Отсутствующий asset_id.
    assert event_media.verify_config_assets(
        "zz_media3", {"media": {"hero": "nope"}}) == ["nope"]
    # Ссылка из записи каталога.
    assert event_media.verify_config_assets(
        "zz_media3", {}, {"media": {"img": "pic1"}}) == []
    assert event_media.verify_entry_assets(
        "zz_media3", {"assets": ["pic1"]}) == []
    assert event_media.verify_entry_assets(
        "zz_media3", {"assets": ["ghost"]}) == ["ghost"]
    # Нет манифеста вообще → все ссылки биты.
    monkeypatch.setattr(event_media, "bundled_manifest",
                        lambda gid: None)
    assert event_media.verify_entry_assets(
        "zz_media3", {"assets": ["pic1"]}) == ["pic1"]


@pytest.mark.asyncio
async def test_session_files_and_edit_attachments(monkeypatch,
                                                  tmp_path):
    """_session_files: config["media"] → discord.File с
    opaque-именем; _edit_attachments сохраняет существующие
    вложения без повторной загрузки."""
    from cogs import coin_drop
    blob = _png_bytes()
    fpath = tmp_path / "asset.png"
    fpath.write_bytes(blob)
    manifest = _manifest_for("zz_media4", blob)
    monkeypatch.setattr(event_media, "bundled_manifest",
                        lambda gid: manifest)
    monkeypatch.setattr(
        event_media, "_import_media_file",
        lambda g, r: io.BytesIO(blob))
    monkeypatch.setattr(event_media, "_resolve_fs_path",
                        lambda g, f: fpath)
    spec = _spec("zz_media4", media=MediaSpec())
    event_types.register(spec)
    s = _session("zz_media4", config={
        "started_ts": time.time(),
        "media": {"hero": "pic1"}})
    files = coin_drop.CoinDropCog._session_files(s)
    assert len(files) == 1
    assert files[0].filename == manifest["assets"]["pic1"]["file"]
    # Сообщение с существующими вложениями — сохраняем их.
    existing = [SimpleNamespace()]
    msg = SimpleNamespace(attachments=existing)
    att = coin_drop.CoinDropCog._edit_attachments(s, msg)
    assert att == existing
    # Без вложений и без media в config → [] (legacy-поведение).
    s2 = _session("zz_media4", config={"started_ts": time.time()})
    assert coin_drop.CoinDropCog._session_files(s2) == []
    msg2 = SimpleNamespace(attachments=[])
    assert coin_drop.CoinDropCog._edit_attachments(s2, msg2) == []


# ------------------------------------------------------- card UI V2

def test_card_ui_extension_payload_and_final():
    """active_view: заголовок/puzzle/counter/rows из
    spec.public_payload; final_view: reveal + result_extra
    только после завершения."""
    from services import event_card_ui

    def extra(config, outcome):
        return ["Доп. строка итога"]
    spec = _spec("zz_ui", ui=UiSpec(icon="🧪", title="UiTest",
                                    accent=0x112233),
                 result_extra=extra)
    event_types.register(spec)
    s = _session("zz_ui", event_id="0d000001")
    view = event_card_ui.active_view(s)
    texts = list(event_card_ui.iter_texts(view))
    joined = "\n".join(texts)
    assert "UiTest" in joined
    assert "Загадка?" in joined
    buttons = list(event_card_ui.iter_buttons(view))
    cids = {b.custom_id for b in buttons}
    assert "se2:0d000001:pick:a" in cids
    assert "se2:0d000001:pick:b" in cids

    outcome = {"winners": [5], "reason": "correct_answer",
               "payout": 100, "detail": "ok"}
    s.finished = True
    fview = event_card_ui.final_view(s, outcome, "credited")
    ftexts = "\n".join(event_card_ui.iter_texts(fview))
    assert "ответ-42" in ftexts       # reveal
    assert "Доп. строка итога" in ftexts  # result_extra


def test_card_ui_hidden_deadline_and_chat_hint():
    from services import event_card_ui
    spec = _spec("zz_ui2",
                 input_mode=InputMode.TIMED_PHASES,
                 ui=UiSpec(icon="⏳", title="HiddenDl",
                           hidden_deadline=True))
    event_types.register(spec)
    s = _session("zz_ui2", event_id="0d000002")
    texts = "\n".join(event_card_ui.iter_texts(
        event_card_ui.active_view(s)))
    assert "HiddenDl" in texts
    assert "<t:" not in texts  # скрытый дедлайн не показываем


# ------------------------------------------------------ content dispatch

def _catalog_spec(game_id="zz_cat"):
    def validate(data):
        errs = []
        if not isinstance(data, dict):
            return ["not a dict"]
        ents = data.get("entries")
        if not isinstance(ents, list) or not ents:
            return ["entries required"]
        seen = set()
        for i, e in enumerate(ents):
            if not isinstance(e, dict) or not e.get("id"):
                errs.append(f"entries[{i}]: id required")
                continue
            if e["id"] in seen:
                errs.append(f"entries[{i}]: dup id {e['id']}")
            seen.add(e["id"])
            if not str(e.get("prompt") or "").strip():
                errs.append(f"entries[{i}]: prompt required")
            if e.get("answer") is None:
                errs.append(f"entries[{i}]: answer required")
        return errs

    def bundled():
        return {"schema_version": 1, "content_version": "cb1",
                "locale": "ru", "game": game_id,
                "entries": [{"id": "e1", "prompt": "2+2?",
                             "answer": "4", "category": "math",
                             "difficulty": "easy",
                             "enabled": True}]}

    cat = CatalogSpec(
        validate=validate, bundled=bundled,
        bundled_version=lambda: "cb1",
        entry_fields=("prompt", "answer"),
        required_fields=("prompt", "answer"))
    return cat


def test_catalog_dispatch_extension():
    cat = _catalog_spec()
    spec = _spec("zz_cat", catalog=cat)
    event_types.register(spec)
    # is_catalog_game / catalog_games
    assert event_content.is_catalog_game("zz_cat") is True
    assert "zz_cat" in event_content.catalog_games()
    assert event_content.is_catalog_game("speed") is False
    # validate_catalog → spec.validate
    good = {"schema_version": 1, "content_version": "x",
            "locale": "ru", "game": "zz_cat",
            "entries": [{"id": "a", "prompt": "p",
                         "answer": 1}]}
    assert event_content.validate_catalog(good, "zz_cat") == []
    bad = {"entries": [{"id": "a"}]}
    errs = event_content.validate_catalog(bad, "zz_cat")
    assert errs
    # bundled_catalog → cat.bundled + валидация
    bundled = event_content.bundled_catalog("zz_cat")
    assert bundled is not None
    assert bundled["entries"][0]["answer"] == "4"
    assert event_content.bundled_version("zz_cat") == "cb1"
    # locale из CatalogSpec
    assert event_content.catalog_locale("zz_cat") == "ru"


def test_catalog_dispatch_crash_safe():
    cat = CatalogSpec(
        validate=lambda d: (_ for _ in ()).throw(RuntimeError()),
        bundled=lambda: (_ for _ in ()).throw(RuntimeError()))
    spec = _spec("zz_catbad", catalog=cat)
    event_types.register(spec)
    # Падение валидатора → ошибка, не исключение.
    errs = event_content.validate_catalog({"entries": []},
                                           "zz_catbad")
    assert errs == ["catalog validator crashed"]
    # Падение bundled → None (каталог недоступен).
    assert event_content.bundled_catalog("zz_catbad") is None


# ------------------------------------------------- pick_game weights

def test_pick_game_zero_weight_excludes():
    """type_weights[game]=0 исключает тип из выбора
    (rollout-гейт поверх enabled_types)."""
    from services import event_games
    rng = random.Random(0)
    games = ["speed", "zz_w0"]
    picked = set()
    for _ in range(200):
        g = event_games.pick_game(games, {"zz_w0": 0.0}, rng)
        picked.add(g)
    assert picked == {"speed"}
