"""Wave III §3.2/§3.4 joint regressions — publication integrity.

Покрывает дефекты, найденные при аудите Wave III:
- bounded scan != доказанное отсутствие (scan-limit → ambiguous);
- multiple matches → ambiguous (нет adoption по единственному
  совпадению при неоднозначности);
- guild verification в reconciliation;
- json_store repair: created_at/updated_at + durable re-read
  после persist-сбоя (обе моды: single + sharded).
"""

import json
import time
from types import SimpleNamespace

import pytest

from services import message_repair as mrep


class _FakeAuthor:
    def __init__(self, uid):
        self.id = uid


class _FakeGuild:
    def __init__(self, gid):
        self.id = gid


class _FakeComponents:
    """Минимальный component для text dump."""

    def __init__(self, label):
        self.label = label
        self.children = []
        self.accessory = None
        self.options = None
        self.items = None
        self.content = None
        self.title = None
        self.description = None
        self.value = None
        self.placeholder = None
        self.custom_id = None
        self.disabled = False


def _msg(mid, author_id, guild_id, label):
    comp = _FakeComponents(label)
    return SimpleNamespace(
        id=mid,
        author=_FakeAuthor(author_id),
        guild=_FakeGuild(guild_id),
        content="",
        components=[comp],
        embeds=[],
    )


class _FakeChannel:
    """История канала с управляемым усечением скана."""

    def __init__(self, messages, total_available=None):
        self._messages = list(messages)
        self._total = (
            total_available
            if total_available is not None else len(messages)
        )

    def history(self, *, limit, after):
        channel = self

        class _Iter:
            def __aiter__(self):
                return self

            async def __anext__(self):
                if not channel._messages:
                    raise StopAsyncIteration
                return channel._messages.pop(0)

        # Имитируем серверную фильтрацию: возвращаем не более limit,
        # но сигнализируем о более глубокой истории через _total.
        return _Iter()


def _payload_sig_for(label):
    return mrep.dump_hash(mrep.payload_text_dump(_FakeComponents(label)))


@pytest.mark.asyncio
async def test_scan_limit_hit_is_ambiguous_not_absent():
    """Выборка упёрлась в лимит → ambiguous, НЕ absent.

    Раньше bounded scan=25 мог вернуть absent при >25 сообщениях
    после after_id — blind retry создавал бы дубликат.
    """
    # 30 сообщений после after_id, ни одно не совпадает по hash —
    # но история глубже лимита: скан заведомо неполный.
    msgs = [
        _msg(100 + i, 999, 1, f"noise-{i}") for i in range(30)
    ]
    ch = _FakeChannel(msgs)

    # limit=5: итерируем только 5 — scanned>=limit → ambiguous.
    status, _ = await mrep.find_replacement_message(
        ch,
        after_id=50,
        expected_hash="deadbeef",
        bot_user=_FakeAuthor(42),
        guild_id=1,
        scan_limit=5,
    )
    assert status == "ambiguous"


@pytest.mark.asyncio
async def test_complete_scan_no_match_is_absent():
    msgs = [_msg(101, 999, 1, "noise"), _msg(102, 42, 1, "other")]
    ch = _FakeChannel(msgs)
    status, _ = await mrep.find_replacement_message(
        ch,
        after_id=50,
        expected_hash="deadbeef",
        bot_user=_FakeAuthor(42),
        guild_id=1,
        scan_limit=25,
    )
    assert status == "absent"


@pytest.mark.asyncio
async def test_single_match_found():
    label = "карточка турнира"
    sig = _payload_sig_for(label)
    msgs = [_msg(101, 999, 1, "noise"), _msg(102, 42, 1, label)]
    ch = _FakeChannel(msgs)
    status, found = await mrep.find_replacement_message(
        ch,
        after_id=50,
        expected_hash=sig,
        bot_user=_FakeAuthor(42),
        guild_id=1,
        scan_limit=25,
    )
    assert status == "found"
    assert found.id == 102


@pytest.mark.asyncio
async def test_multiple_matches_are_ambiguous():
    """Два сообщения с одинаковым payload → ambiguous, не adoption."""
    label = "карточка турнира"
    sig = _payload_sig_for(label)
    msgs = [_msg(101, 42, 1, label), _msg(102, 42, 1, label)]
    ch = _FakeChannel(msgs)
    status, _ = await mrep.find_replacement_message(
        ch,
        after_id=50,
        expected_hash=sig,
        bot_user=_FakeAuthor(42),
        guild_id=1,
        scan_limit=25,
    )
    assert status == "ambiguous"


@pytest.mark.asyncio
async def test_foreign_guild_message_rejected():
    label = "карточка турнира"
    sig = _payload_sig_for(label)
    # Тот же контент, но в другом guild — не считается.
    msgs = [_msg(101, 42, 2, label)]
    ch = _FakeChannel(msgs)
    status, _ = await mrep.find_replacement_message(
        ch,
        after_id=50,
        expected_hash=sig,
        bot_user=_FakeAuthor(42),
        guild_id=1,
        scan_limit=25,
    )
    assert status == "absent"


@pytest.mark.asyncio
async def test_foreign_author_rejected():
    label = "карточка турнира"
    sig = _payload_sig_for(label)
    msgs = [_msg(101, 777, 1, label)]
    ch = _FakeChannel(msgs)
    status, _ = await mrep.find_replacement_message(
        ch,
        after_id=50,
        expected_hash=sig,
        bot_user=_FakeAuthor(42),
        guild_id=1,
        scan_limit=25,
    )
    assert status == "absent"


# ------------------------------------------------------------------
# json_store: repair timestamps + durable re-read (§3.1/§3.5)
# ------------------------------------------------------------------

def _make_store(tmp_path, monkeypatch, mode="single"):
    from storage import json_store as js_mod
    from models.tournament import Tournament

    monkeypatch.setattr(js_mod, "DATA_DIR", tmp_path)
    monkeypatch.setattr(js_mod, "DATA_FILE", tmp_path / "tournaments.json")
    store = js_mod.JsonStore()
    t = Tournament(guild_id=1, channel_id=2, message_id=100)
    if mode == "sharded":
        store._mode = "sharded"
        store._tournaments[(1, 2)] = t
        store._write_shard(t)
    else:
        store._tournaments[(1, 2)] = t
        store.save()
    return store, t


def test_repair_intent_timestamps(tmp_path, monkeypatch):
    """created_at иммутабелен; updated_at — время последнего перехода."""
    store, _ = _make_store(tmp_path, monkeypatch)
    tok = store.begin_card_repair(
        1, 2, expected_message_id=100, payload_sig="sig")
    rep = store.get_card_repair(1, 2)
    assert rep["state"] == "claimed"
    assert rep["token"] == tok
    assert rep["created_at"] == rep["claimed_at"]
    assert rep["updated_at"] == rep["claimed_at"]

    # release → новый claim: created_at НЕ сбрасывается в 0,
    # а берётся из предыдущего intent'а (best effort).
    store.release_card_repair(1, 2, tok)
    tok2 = store.begin_card_repair(
        1, 2, expected_message_id=100, payload_sig="sig2")
    rep2 = store.get_card_repair(1, 2)
    assert rep2["token"] == tok2
    assert rep2["created_at"] > 0


def test_commit_persist_failure_resyncs_durable(
        tmp_path, monkeypatch):
    """Если atomic write фактически прошёл, а исключение потеряно —
    commit возвращает True по durable re-read, не rollback."""
    store, t = _make_store(tmp_path, monkeypatch)
    tok = store.begin_card_repair(
        1, 2, expected_message_id=100, payload_sig="sig")

    real_persist = store._persist_repair_target
    calls = {"n": 0}

    def flaky_persist(tournament):
        calls["n"] += 1
        # Первый вызов (begin) — успешно. Второй (commit) —
        # запись ПРОХОДИТ, но выбрасываем исключение после неё
        # (lost response).
        real_persist(tournament)
        if calls["n"] == 2:
            raise OSError("lost response after successful write")

    monkeypatch.setattr(store, "_persist_repair_target", flaky_persist)
    ok = store.commit_card_repair(1, 2, tok, 555)
    assert ok is True
    # Memory синхронизирована с durable.
    fresh = store.get(1, 2)
    assert int(fresh.message_id) == 555
    assert store.get_card_repair(1, 2) is None


def test_release_persist_failure_resyncs_durable(
        tmp_path, monkeypatch):
    store, _ = _make_store(tmp_path, monkeypatch)
    tok = store.begin_card_repair(
        1, 2, expected_message_id=100, payload_sig="sig")

    real_persist = store._persist_repair_target
    calls = {"n": 0}

    def flaky_persist(tournament):
        calls["n"] += 1
        real_persist(tournament)
        if calls["n"] == 2:
            raise OSError("lost response")

    monkeypatch.setattr(store, "_persist_repair_target", flaky_persist)
    ok = store.release_card_repair(1, 2, tok)
    assert ok is True
    assert store.get_card_repair(1, 2) is None


# ------------------------------------------------------------------
# SESSION 20A P0.1: durable claim MUST precede send
# ------------------------------------------------------------------

def _make_store2(tmp_path, monkeypatch, mode="single"):
    return _make_store(tmp_path, monkeypatch, mode=mode)


@pytest.mark.parametrize("mode", ["single", "sharded"])
def test_begin_claim_committed_after_lost_response(
        tmp_path, monkeypatch, mode):
    """Replace прошёл, ответ потерян, durable reread подтверждает
    claim → token возвращается (send авторизован)."""
    store, _ = _make_store2(tmp_path, monkeypatch, mode)
    real = store._persist_repair_target
    calls = {"n": 0}

    def flaky(t):
        calls["n"] += 1
        real(t)
        raise OSError("lost response after successful write")

    monkeypatch.setattr(store, "_persist_repair_target", flaky)
    tok = store.begin_card_repair(
        1, 2, expected_message_id=100, payload_sig="sig")
    assert tok is not None
    rep = store.get_card_repair(1, 2)
    assert rep["token"] == tok and rep["state"] == "claimed"


def test_begin_claim_write_fails_before_replace(
        tmp_path, monkeypatch):
    """Запись упала ДО replace → durable доказанно без claim →
    память откачена, исключение проброшено, send не авторизован."""
    store, _ = _make_store(tmp_path, monkeypatch)

    def dead(t):
        raise OSError("disk full before replace")

    monkeypatch.setattr(store, "_persist_repair_target", dead)
    with pytest.raises(OSError):
        store.begin_card_repair(
            1, 2, expected_message_id=100, payload_sig="sig")
    assert store.get_card_repair(1, 2) is None


@pytest.mark.parametrize("mode", ["single", "sharded"])
def test_begin_claim_unknown_blocks_send_but_preserves_state(
        tmp_path, monkeypatch, mode):
    """Durable reread недоступен → token НЕ возвращается (ноль
    Discord sends), in-memory uncertain claim сохранён для
    reconciliation и блокирует дубли."""
    store, _ = _make_store(tmp_path, monkeypatch, mode)

    def dead(t):
        raise OSError("write failed")

    monkeypatch.setattr(store, "_persist_repair_target", dead)
    real_load = store.load
    monkeypatch.setattr(
        store, "load",
        lambda *a, **k: (_ for _ in ()).throw(OSError("reread down")))
    tok = store.begin_card_repair(
        1, 2, expected_message_id=100, payload_sig="sig")
    assert tok is None  # send НЕ авторизован
    # Uncertain in-memory claim сохранён — reconcile может
    # работать по нему, дублирующий claim заблокирован.
    rep = store.get_card_repair(1, 2)
    assert rep is not None and rep.get("token")
    assert store.begin_card_repair(
        1, 2, expected_message_id=100, payload_sig="sig2") is None


def test_begin_claim_restart_after_ambiguous_persistence(
        tmp_path, monkeypatch):
    """Restart после ambiguous persistence: durable —
    единственный источник истины. Claim, не доехавший до диска,
    не воскрешается; доехавший — виден как claimed."""
    import storage.json_store as js_mod
    from models.tournament import Tournament

    monkeypatch.setattr(js_mod, "DATA_DIR", tmp_path)
    monkeypatch.setattr(js_mod, "DATA_FILE",
                        tmp_path / "tournaments.json")
    store = js_mod.JsonStore()
    store._tournaments[(1, 2)] = Tournament(
        guild_id=1, channel_id=2, message_id=100)
    store.save()

    # Ambiguous: запись прошла, ответ потерян И reread упал —
    # durable содержит claim.
    real_persist = store._persist_repair_target
    real_load = store.load

    def flaky(t):
        real_persist(t)
        raise OSError("lost response")

    def no_load(*a, **k):
        raise OSError("reread down")

    monkeypatch.setattr(store, "_persist_repair_target", flaky)
    monkeypatch.setattr(store, "load", no_load)
    assert store.begin_card_repair(
        1, 2, expected_message_id=100, payload_sig="sig") is None
    monkeypatch.setattr(store, "load", real_load)

    # «Restart»: новый экземпляр читает durable.
    store2 = js_mod.JsonStore()
    rep = store2.get_card_repair(1, 2)
    assert rep is not None and rep.get("state") == "claimed"


# ------------------------------------------------------------------
# SESSION 20C P3 — unknown JSON durability
# ------------------------------------------------------------------

def test_commit_unknown_restores_uncertain_intent(
        tmp_path, monkeypatch):
    """Commit persist ambiguous (write failed + reread down):
    False, НО память не становится «чисто committed» —
    восстанавливается sent_unknown intent с receipt pointer.
    Новые send'ы не авторизуются (begin заблокирован)."""
    store, t = _make_store(tmp_path, monkeypatch)
    tok = store.begin_card_repair(
        1, 2, expected_message_id=100, payload_sig="sig")

    def dead_persist(tournament):
        raise OSError("write failed")

    def no_load(*a, **k):
        raise OSError("reread down")

    monkeypatch.setattr(store, "_persist_repair_target", dead_persist)
    monkeypatch.setattr(store, "load", no_load)
    ok = store.commit_card_repair(1, 2, tok, 555)
    assert ok is False
    rep = store.get_card_repair(1, 2)
    assert rep is not None
    assert rep["state"] == "sent_unknown"
    assert rep["token"] == tok
    assert rep["known_message_id"] == 555
    # In-memory binding обновлён (мог быть durable), но intent
    # жив — send не авторизован до reconcile.
    assert store.begin_card_repair(
        1, 2, expected_message_id=100, payload_sig="s2") is None


def test_release_unknown_restores_uncertain_intent(
        tmp_path, monkeypatch):
    """Release persist ambiguous: False, память НЕ показывает
    «released» — sent_unknown intent сохраняется, resend
    заблокирован до reconcile-доказательства."""
    store, t = _make_store(tmp_path, monkeypatch)
    tok = store.begin_card_repair(
        1, 2, expected_message_id=100, payload_sig="sig")

    def dead_persist(tournament):
        raise OSError("write failed")

    def no_load(*a, **k):
        raise OSError("reread down")

    monkeypatch.setattr(store, "_persist_repair_target", dead_persist)
    monkeypatch.setattr(store, "load", no_load)
    ok = store.release_card_repair(1, 2, tok)
    assert ok is False
    rep = store.get_card_repair(1, 2)
    assert rep is not None
    assert rep["state"] == "sent_unknown"
    assert rep["token"] == tok
    # Новый claim заблокирован uncertain intent'ом.
    assert store.begin_card_repair(
        1, 2, expected_message_id=100, payload_sig="s2") is None


def test_stale_save_after_unknown_keeps_uncertain_state(
        tmp_path, monkeypatch):
    """Ordinary save() после unknown commit пишет uncertain
    state, а не «committed без intent»: durable re-read после
    «restart» видит sent_unknown, reconcile-able."""
    import storage.json_store as js_mod
    from models.tournament import Tournament

    monkeypatch.setattr(js_mod, "DATA_DIR", tmp_path)
    monkeypatch.setattr(js_mod, "DATA_FILE",
                        tmp_path / "tournaments.json")
    store = js_mod.JsonStore()
    store._tournaments[(1, 2)] = Tournament(
        guild_id=1, channel_id=2, message_id=100)
    store.save()
    tok = store.begin_card_repair(
        1, 2, expected_message_id=100, payload_sig="sig")

    def dead_persist(tournament):
        raise OSError("write failed")

    def no_load(*a, **k):
        raise OSError("reread down")

    monkeypatch.setattr(store, "_persist_repair_target", dead_persist)
    monkeypatch.setattr(store, "load", no_load)
    assert store.commit_card_repair(1, 2, tok, 555) is False

    # Обычный save (не repair-path) — должен сохранить uncertain
    # state, не «очистить» его.
    monkeypatch.setattr(store, "load", store.load.__wrapped__
                        if hasattr(store.load, "__wrapped__")
                        else (lambda *a, **k: None))
    store.save()

    store2 = js_mod.JsonStore()
    rep = store2.get_card_repair(1, 2)
    assert rep is not None and rep["state"] == "sent_unknown"
    assert rep["known_message_id"] == 555


def test_commit_unknown_memory_binding_not_authority(
        tmp_path, monkeypatch):
    """FINAL-20 B: ambiguous commit — memory НЕ хранит
    new_message_id как binding. _tstore.get() возвращает
    старый message_id → _reconcile_cas_outcome не может
    ответить committed по unconfirmed значению."""
    store, t = _make_store(tmp_path, monkeypatch)
    tok = store.begin_card_repair(
        1, 2, expected_message_id=100, payload_sig="sig")

    def dead_persist(tournament):
        raise OSError("write failed")

    def no_load(*a, **k):
        raise OSError("reread down")

    monkeypatch.setattr(store, "_persist_repair_target", dead_persist)
    monkeypatch.setattr(store, "load", no_load)
    assert store.commit_card_repair(1, 2, tok, 555) is False

    fresh = store.get(1, 2)
    # In-memory binding откачен — 555 живёт только в receipt
    # pointer intent'а, не как authoritative message_id.
    assert int(fresh.message_id) == 100
    rep = store.get_card_repair(1, 2)
    assert rep["state"] == "sent_unknown"
    assert rep["known_message_id"] == 555
    # «Reconciliation» на уровне store: bound(100) !=
    # candidate(555) — committed по памяти невозможен.
    bound = int(getattr(fresh, "message_id", 0) or 0)
    assert bound != 555
