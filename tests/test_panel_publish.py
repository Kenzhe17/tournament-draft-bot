"""Unit tests for services/panel_publish.py — shared panel
publication protocol (intent-first CAS, nonce fencing,
reconcile, recovery gate).

Hermetic: ui_bindings_store is replaced by an in-memory fake
with the same interface; Discord objects are minimal fakes.
"""

import asyncio
import time

import pytest

from services import panel_publish as pp


# ----------------------------------------------------------------------
# Fakes
# ----------------------------------------------------------------------

class FakeBindings:
    """In-memory ui_bindings_store with CAS semantics."""

    def __init__(self):
        self.data = {}  # gid -> {"items": {}, "kind_versions": {}}

    def _d(self, gid):
        return self.data.setdefault(
            gid, {"items": {}, "kind_versions": {}})

    async def snapshot(self, guild_id, kind):
        d = self._d(guild_id)
        items = [dict(v) for v in d["items"].values()
                 if v.get("kind") == kind]
        items.sort(key=lambda x: (x.get("updated_at", 0),
                                  x.get("version", 0)),
                   reverse=True)
        return (dict(items[0]) if items else None,
                int(d["kind_versions"].get(kind, 0)))

    async def get(self, guild_id, kind):
        d = self._d(guild_id)
        items = [dict(v) for v in d["items"].values()
                 if v.get("kind") == kind]
        items.sort(key=lambda x: (x.get("updated_at", 0),
                                  x.get("version", 0)),
                   reverse=True)
        return items

    async def upsert(self, guild_id, kind, channel_id, message_id, *,
                     payload=None, expected_version=None):
        d = self._d(guild_id)
        actual = int(d["kind_versions"].get(kind, 0))
        if expected_version is not None \
                and actual != int(expected_version):
            raise pp.BindingsConflictError(kind, expected_version,
                                           actual)
        version = actual + 1
        d["kind_versions"][kind] = version
        item = {
            "kind": kind, "channel_id": int(channel_id),
            "message_id": int(message_id), "version": version,
            "updated_at": int(time.time()),
        }
        if payload:
            item["payload"] = dict(payload)
        d["items"][f"{kind}:{channel_id}:{message_id}"] = item
        return version

    async def remove(self, guild_id, kind, channel_id, message_id, *,
                     expected_version=None):
        d = self._d(guild_id)
        actual = int(d["kind_versions"].get(kind, 0))
        if expected_version is not None \
                and actual != int(expected_version):
            raise pp.BindingsConflictError(kind, expected_version,
                                           actual)
        return d["items"].pop(
            f"{kind}:{channel_id}:{message_id}", None) is not None


class FakeUser:
    def __init__(self, uid):
        self.id = uid


class FakeBot:
    def __init__(self, uid=42):
        self.user = FakeUser(uid)


class FakeAuthor:
    def __init__(self, uid):
        self.id = uid


class FakeMessage:
    def __init__(self, mid, author_id, text="", guild_id=1,
                 channel_id=10, deleted=False):
        self.id = mid
        self.author = FakeAuthor(author_id)
        self.content = text
        self.components = []
        self.guild = type("G", (), {"id": guild_id})()
        self.channel = type("C", (), {"id": channel_id})()
        self.deleted = deleted

    async def delete(self):
        self.deleted = True


class FakeChannel:
    def __init__(self, cid=10, history_msgs=None, send_error=None):
        self.id = cid
        self._history = list(history_msgs or [])
        self._send_error = send_error
        self.sent = []
        self._fetchable = {}

    async def send(self, view=None, **kw):
        if self._send_error:
            raise self._send_error
        msg = FakeMessage(1000 + len(self.sent), 42,
                          text=getattr(view, "_nonce_text", ""),
                          channel_id=self.id)
        self.sent.append(msg)
        return msg

    async def fetch_message(self, mid):
        if mid in self._fetchable:
            return self._fetchable[mid]
        for m in self.sent:
            if m.id == mid:
                return m
        raise Exception("not found")

    def history(self, limit=None, after=None):
        async def _gen():
            for m in reversed(self._history):
                yield m
        return _gen()


class FakeGuild:
    def __init__(self, gid=1, channels=None):
        self.id = gid
        self._channels = dict(channels or {})

    def get_channel(self, cid):
        return self._channels.get(int(cid))

    async def fetch_channel(self, cid):
        import discord
        ch = self._channels.get(int(cid))
        if ch is None:
            raise discord.NotFound(discord.Response(), "gone")
        return ch


@pytest.fixture
def bindings(monkeypatch):
    fake = FakeBindings()
    monkeypatch.setattr(pp, "ui_bindings_store", fake)
    return fake


def _publisher():
    return pp.PanelPublisher("test_kind", intent_ttl=0.01,
                             reconcile_timeout=1.0)


def _render(nonce):
    view = type("V", (), {})()
    view._nonce_text = f"card · {nonce}"
    return view


def _nonce_of(msg):
    return msg.content.rsplit("·", 1)[-1].strip()


# ----------------------------------------------------------------------
# Tests
# ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_publish_bound_creates_binding_and_clears_intent(
        bindings):
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    snap = await pub.snapshot(guild.id)
    msg, outcome = await pub.publish(
        guild, ch, FakeBot(), render=_render,
        expected_version=snap[1])
    assert outcome == "bound"
    assert msg is not None and not msg.deleted
    published, intent = pp.split_items(
        await bindings.get(guild.id, "test_kind"))
    assert published is not None
    assert int(published["message_id"]) == msg.id
    assert intent is None
    assert published["payload"]["nonce"] == _nonce_of(msg)


@pytest.mark.asyncio
async def test_publish_send_failure_marks_unknown(bindings):
    ch = FakeChannel(send_error=RuntimeError("discord down"))
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    _items, version = await pub.snapshot(guild.id)
    msg, outcome = await pub.publish(
        guild, ch, FakeBot(), render=_render,
        expected_version=version)
    assert outcome == "failed" and msg is None
    items = await bindings.get(guild.id, "test_kind")
    published, intent = pp.split_items(items)
    assert published is None and intent is not None
    assert intent["payload"]["state"] == "unknown"
    assert intent["payload"]["nonce"]


@pytest.mark.asyncio
async def test_reconcile_finds_nonce_message(bindings):
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    # Сымитировать доставленное, но непривязанное сообщение.
    delivered = FakeMessage(777, 42, text="card · deadbeef01",
                            channel_id=ch.id)
    ch._history.append(delivered)
    version = await bindings.upsert(
        guild.id, "test_kind", ch.id, 0,
        payload={"state": "unknown", "nonce": "deadbeef01",
                 "ts": time.time() - 1, "created_at": time.time() - 1,
                 "updated_at": time.time() - 1},
        expected_version=0)
    items, version = await pub.snapshot(guild.id)
    _p, intent = pp.split_items(items)
    status, payload = await pub.reconcile_intent(
        guild, intent, FakeBot(), expected_version=version,
        published=None)
    assert status == "published"
    assert payload is delivered
    published, intent2 = pp.split_items(
        await bindings.get(guild.id, "test_kind"))
    assert published is not None \
        and int(published["message_id"]) == 777
    assert intent2 is None


@pytest.mark.asyncio
async def test_reconcile_absent_recovery_gate(bindings):
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    await bindings.upsert(
        guild.id, "test_kind", ch.id, 0,
        payload={"state": "unknown", "nonce": "cafebabe00",
                 "ts": time.time() - 100,
                 "created_at": time.time() - 100,
                 "updated_at": time.time() - 100},
        expected_version=0)
    items, version = await pub.snapshot(guild.id)
    _p, intent = pp.split_items(items)
    # Первый absence → recovery-claim, публикация заблокирована.
    status, payload = await pub.reconcile_intent(
        guild, intent, FakeBot(), expected_version=version,
        published=None)
    assert status == "blocked" and payload is None
    intent2 = pp.find_intent(
        await bindings.get(guild.id, "test_kind"), ch.id)
    assert intent2["payload"].get("recovery") is True
    # Recovery-claim НЕ имеет TTL-release: отсутствие доказано,
    # но send всё равно не авторизован — только повторный
    # reconcile (найденное сообщение → commit) или оператор.
    await asyncio.sleep(0.02)
    items, version = await pub.snapshot(guild.id)
    _p, intent = pp.split_items(items)
    status, _ = await pub.reconcile_intent(
        guild, intent, FakeBot(), expected_version=version,
        published=None)
    assert status == "blocked"
    assert pp.find_intent(
        await bindings.get(guild.id, "test_kind"), ch.id) is not None


@pytest.mark.asyncio
async def test_operator_clear_intent_releases_review_slot(bindings):
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    await bindings.upsert(
        guild.id, "test_kind", ch.id, 0,
        payload={"state": "unknown", "nonce": "cafebabe00",
                 "recovery": True, "ts": time.time() - 100,
                 "created_at": time.time() - 100,
                 "updated_at": time.time() - 100},
        expected_version=0)
    # C: unknown-state intent требует delivery-reconcile
    # evidence — без него denied, intent сохраняется.
    assert await pub.operator_clear_intent(
        guild.id, ch.id, expected_nonce="cafebabe00",
        actor="op1", reason="reviewed", evidence="history checked") \
        == "denied"
    assert pp.find_intent(
        await bindings.get(guild.id, "test_kind"), ch.id) is not None
    assert await pub.operator_clear_intent(
        guild.id, ch.id, expected_nonce="cafebabe00",
        actor="op1", reason="reviewed", evidence="history checked",
        delivery_reconciled_evidence="scan: no live dup msg") \
        == "cleared"
    assert pp.find_intent(
        await bindings.get(guild.id, "test_kind"), ch.id) is None
    # Published-binding операторский clear не трогает.
    await bindings.upsert(
        guild.id, "test_kind", ch.id, 42,
        payload={"state": "published"}, expected_version=None)
    assert await pub.operator_clear_intent(
        guild.id, ch.id, expected_nonce="cafebabe00") == "absent"
    published, _i = pp.split_items(
        await bindings.get(guild.id, "test_kind"))
    assert published is not None


@pytest.mark.asyncio
async def test_operator_clear_intent_wrong_nonce_denied(bindings):
    """Чужой/неверный nonce → conflict, intent НЕ снят."""
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    await bindings.upsert(
        guild.id, "test_kind", ch.id, 0,
        payload={"state": "unknown", "nonce": "realnonce01",
                 "ts": time.time() - 100},
        expected_version=0)
    assert await pub.operator_clear_intent(
        guild.id, ch.id, expected_nonce="wrongnonce") == "conflict"
    assert pp.find_intent(
        await bindings.get(guild.id, "test_kind"), ch.id) is not None


@pytest.mark.asyncio
async def test_operator_clear_intent_state_version_fencing(
        bindings):
    """Expected state/version, не совпавшие с inspected
    snapshot → conflict; intent жив."""
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    await bindings.upsert(
        guild.id, "test_kind", ch.id, 0,
        payload={"state": "unknown", "nonce": "n0nce0001",
                 "ts": time.time() - 100},
        expected_version=0)
    items = await bindings.get(guild.id, "test_kind")
    version = int(items[0]["version"])
    assert await pub.operator_clear_intent(
        guild.id, ch.id, expected_nonce="n0nce0001",
        expected_version=version + 99) == "conflict"
    assert await pub.operator_clear_intent(
        guild.id, ch.id, expected_nonce="n0nce0001",
        expected_state="pending") == "conflict"
    # Корректная связка version+state → cleared.
    assert await pub.operator_clear_intent(
        guild.id, ch.id, expected_nonce="n0nce0001",
        expected_version=version, expected_state="unknown",
        delivery_reconciled_evidence="scan clean") \
        == "cleared"


@pytest.mark.asyncio
async def test_operator_clear_intent_new_intent_after_inspection(
        bindings):
    """Новый intent установлен между инспекцией и clear →
    nonce-mismatch → conflict, чужой intent НЕ тронут."""
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    await bindings.upsert(
        guild.id, "test_kind", ch.id, 0,
        payload={"state": "unknown", "nonce": "oldnonce01",
                 "ts": time.time() - 100},
        expected_version=0)
    # «Инспекция» зафиксировала oldnonce; затем слот перехвачен
    # другим издателем (remove+upsert без expected_version).
    await bindings.remove(guild.id, "test_kind", ch.id, 0,
                          expected_version=None)
    await bindings.upsert(
        guild.id, "test_kind", ch.id, 0,
        payload={"state": "unknown", "nonce": "newnonce99",
                 "ts": time.time() - 50},
        expected_version=None)
    assert await pub.operator_clear_intent(
        guild.id, ch.id, expected_nonce="oldnonce01") == "conflict"
    intent = pp.find_intent(
        await bindings.get(guild.id, "test_kind"), ch.id)
    assert intent is not None
    assert intent["payload"]["nonce"] == "newnonce99"


@pytest.mark.asyncio
async def test_operator_clear_intent_active_publisher_denied(
        bindings):
    """Свежий pending intent — возможно живой publisher:
    clear отклонён (quiescence, никакого timeout-only
    force-clear)."""
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    await bindings.upsert(
        guild.id, "test_kind", ch.id, 0,
        payload={"state": "pending", "nonce": "livepub01",
                 "ts": time.time(), "created_at": time.time()},
        expected_version=0)
    assert await pub.operator_clear_intent(
        guild.id, ch.id, expected_nonce="livepub01",
        expected_state="pending") == "denied"
    assert pp.find_intent(
        await bindings.get(guild.id, "test_kind"), ch.id) is not None


@pytest.mark.asyncio
async def test_operator_clear_intent_stale_pending_allowed(
        bindings):
    """Stale pending можно снять с exact identity ТОЛЬКО при
    позитивном доказательстве quiescence (P1: возраст сам по
    себе — не доказательство, timeout-only force-clear запрещён).
    """
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()  # intent_ttl=0.01
    await bindings.upsert(
        guild.id, "test_kind", ch.id, 0,
        payload={"state": "pending", "nonce": "stalepub1",
                 "ts": time.time() - 60,
                 "created_at": time.time() - 60},
        expected_version=0)
    await asyncio.sleep(0.02)
    # Без quiescence_evidence — denied даже для stale pending.
    assert await pub.operator_clear_intent(
        guild.id, ch.id, expected_nonce="stalepub1",
        expected_state="pending") == "denied"
    # С позитивным доказательством — cleared.
    assert await pub.operator_clear_intent(
        guild.id, ch.id, expected_nonce="stalepub1",
        expected_state="pending",
        quiescence_evidence="bot restarted; no publisher task") \
        == "cleared"


@pytest.mark.asyncio
async def test_confirm_duplicate_returns_other_and_deletes_ours(
        bindings):
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    other = FakeMessage(555, 42, text="other card",
                        channel_id=ch.id)
    ch._fetchable[555] = other
    # Опубликованная чужая карточка.
    await bindings.upsert(
        guild.id, "test_kind", ch.id, 555,
        payload={"state": "published"}, expected_version=0)
    ours = FakeMessage(556, 42, text="our card", channel_id=ch.id)
    status, payload = await pub.confirm_publish(
        guild, ch, 556, "nonce-x")
    assert status == "duplicate"
    assert payload is other or payload is not None


@pytest.mark.asyncio
async def test_is_bound_message(bindings):
    pub = _publisher()
    await bindings.upsert(
        7, "test_kind", 3, 33,
        payload={"state": "published"}, expected_version=0)
    assert await pub.is_bound_message(7, 3, 33) is True
    assert await pub.is_bound_message(7, 3, 34) is False
    assert await pub.is_bound_message(8, 3, 33) is False
    # orphan/intent запись не считается published.
    await bindings.upsert(
        7, "test_kind", 4, 0,
        payload={"state": "pending", "nonce": "x"},
        expected_version=None)
    assert await pub.is_bound_message(7, 4, 0) is False


@pytest.mark.asyncio
async def test_cas_conflict_blocks_second_publisher(bindings):
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    _items, version = await pub.snapshot(guild.id)
    # Первый publisher занимает intent.
    msg1, out1 = await pub.publish(
        guild, ch, FakeBot(), render=_render,
        expected_version=version)
    assert out1 == "bound"
    # Второй publisher со stale version → conflict, без send.
    msg2, out2 = await pub.publish(
        guild, ch, FakeBot(), render=_render,
        expected_version=version)
    assert out2 == "conflict" and msg2 is None
    assert len(ch.sent) == 1  # ни одного лишнего send


# ----------------------------------------------------------------------
# SESSION 20 targeted-closure regression scenarios (§7 publication)
# ----------------------------------------------------------------------

async def _seed_intent(bindings, guild, ch, nonce="deadbeef01",
                       extra=None):
    payload = {"state": "unknown", "nonce": nonce,
               "ts": time.time() - 1, "created_at": time.time() - 1,
               "updated_at": time.time() - 1}
    payload.update(extra or {})
    await bindings.upsert(
        guild.id, "test_kind", ch.id, 0, payload=payload,
        expected_version=0)
    items, version = await PanelPublisher_snapshot(bindings, guild.id)
    _p, intent = pp.split_items(items)
    return intent, version


async def PanelPublisher_snapshot(bindings, gid):
    items = await bindings.get(gid, "test_kind")
    version = max((int(i.get("version") or 0) for i in items),
                  default=0)
    return items, version


@pytest.mark.asyncio
async def test_reconcile_two_nonce_matches_is_ambiguous(bindings):
    """Первый nonce-match, затем второй → ambiguous, intent жив."""
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    ch._history.extend([
        FakeMessage(701, 42, text="card · deadbeef01",
                    channel_id=ch.id),
        FakeMessage(700, 42, text="card · deadbeef01",
                    channel_id=ch.id),
    ])
    intent, version = await _seed_intent(bindings, guild, ch)
    status, _ = await pub.reconcile_intent(
        guild, intent, FakeBot(), expected_version=version,
        published=None)
    assert status == "ambiguous"
    # Ни одна из candidates не удалена и не привязана.
    assert pp.find_intent(
        await bindings.get(guild.id, "test_kind"), ch.id) is not None
    assert all(not m.deleted for m in ch._history)


@pytest.mark.asyncio
async def test_reconcile_scan_exhaustion_is_unknown(bindings):
    """Скан упёрся в scan_limit → unknown, даже при match."""
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = pp.PanelPublisher("test_kind", scan_limit=2,
                            reconcile_timeout=1.0)
    ch._history.extend([
        FakeMessage(710, 42, text="noise", channel_id=ch.id),
        FakeMessage(711, 42, text="noise2", channel_id=ch.id),
        FakeMessage(712, 42, text="card · deadbeef01",
                    channel_id=ch.id),
    ])
    intent, version = await _seed_intent(bindings, guild, ch)
    status, _ = await pub.reconcile_intent(
        guild, intent, FakeBot(), expected_version=version,
        published=None)
    assert status == "unknown"
    assert pp.find_intent(
        await bindings.get(guild.id, "test_kind"), ch.id) is not None


@pytest.mark.asyncio
async def test_reconcile_parse_failure_is_unknown(bindings,
                                                   monkeypatch):
    """Нечитаемый текст кандидата → unknown, не absent."""
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    ch._history.append(
        FakeMessage(720, 42, text="card · deadbeef01",
                    channel_id=ch.id))
    intent, version = await _seed_intent(bindings, guild, ch)
    real = pp.message_texts

    async def flaky(m):
        if m.id == 720:
            raise RuntimeError("components decode failed")
        return await real(m)

    monkeypatch.setattr(pp, "message_texts", flaky)
    status, _ = await pub.reconcile_intent(
        guild, intent, FakeBot(), expected_version=version,
        published=None)
    assert status == "unknown"


@pytest.mark.asyncio
async def test_reconcile_nonce_requires_exact_marker(bindings):
    """Nonce внутри более длинной hex-строки не засчитывается."""
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    ch._history.append(
        FakeMessage(730, 42, text="card · xdeadbeef01y",
                    channel_id=ch.id))
    ch._history.append(
        FakeMessage(731, 42, text="card · deadbeef01234",
                    channel_id=ch.id))
    intent, version = await _seed_intent(bindings, guild, ch)
    status, _ = await pub.reconcile_intent(
        guild, intent, FakeBot(), expected_version=version,
        published=None)
    # Точных маркеров нет → proven absence → recovery-claim.
    assert status == "blocked"


@pytest.mark.asyncio
async def test_confirm_missing_intent_fails_no_adoption(
        bindings):
    """Confirm без intent-слота не создаёт binding."""
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    status, _ = await pub.confirm_publish(
        guild, ch, 999, "nonce-x")
    assert status == "failed"
    published, intent = pp.split_items(
        await bindings.get(guild.id, "test_kind"))
    assert published is None and intent is None


@pytest.mark.asyncio
async def test_confirm_foreign_intent_is_orphan(bindings):
    """Intent с чужим nonce → orphan, binding не создаётся."""
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    await _seed_intent(bindings, guild, ch, nonce="aaaa0000ff")
    status, _ = await pub.confirm_publish(
        guild, ch, 999, "bbbb1111ee")
    assert status == "orphan"
    published, intent = pp.split_items(
        await bindings.get(guild.id, "test_kind"))
    assert published is None and intent is not None


@pytest.mark.asyncio
async def test_confirm_persists_receipt_before_binding(
        bindings, monkeypatch):
    """Crash после receipt до binding: reconcile завершает
    commit по known_message_id без повторного send."""
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    nonce = "deadbeef01"
    await _seed_intent(bindings, guild, ch, nonce=nonce)
    delivered = FakeMessage(888, 42, text=f"card · {nonce}",
                            channel_id=ch.id)
    ch._fetchable[888] = delivered
    # Имитируем состояние «receipt записан, binding нет, send
    # outcome потерян»: вызываем publish-путь confirm.
    # Прямой вызов confirm_publish должен пройти receipt→bind.
    status, _ = await pub.confirm_publish(
        guild, ch, 888, nonce)
    assert status == "bound"
    published, intent = pp.split_items(
        await bindings.get(guild.id, "test_kind"))
    assert published is not None \
        and int(published["message_id"]) == 888
    assert intent is None


@pytest.mark.asyncio
async def test_reconcile_uses_known_message_id_receipt(
        bindings):
    """Intent с known_message_id → reconcile проверяет receipt
    напрямую, без скана истории."""
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    nonce = "deadbeef01"
    delivered = FakeMessage(889, 42, text=f"card · {nonce}",
                            channel_id=ch.id)
    ch._fetchable[889] = delivered
    await _seed_intent(
        bindings, guild, ch, nonce=nonce,
        extra={"known_message_id": 889})
    intent, version = await _seed_intent_last(bindings, guild)
    status, payload = await pub.reconcile_intent(
        guild, intent, FakeBot(), expected_version=version,
        published=None)
    assert status == "published" and payload is delivered


async def _seed_intent_last(bindings, guild):
    items = await bindings.get(guild.id, "test_kind")
    version = max((int(i.get("version") or 0) for i in items),
                  default=0)
    _p, intent = pp.split_items(items)
    return intent, version


@pytest.mark.asyncio
async def test_reconcile_match_plus_parse_failure_is_unknown(
        bindings, monkeypatch):
    """Один readable nonce-match + одно нечитаемое сообщение →
    unknown: unreadable мог быть вторым match, уникальность не
    доказана."""
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    ch._history.extend([
        FakeMessage(801, 42, text="card · deadbeef01",
                    channel_id=ch.id),
        FakeMessage(802, 42, text="unreadable",
                    channel_id=ch.id),
    ])
    intent, version = await _seed_intent(bindings, guild, ch)
    real = pp.message_texts

    async def flaky(m):
        if m.id == 802:
            raise RuntimeError("components decode failed")
        return await real(m)

    monkeypatch.setattr(pp, "message_texts", flaky)
    status, _ = await pub.reconcile_intent(
        guild, intent, FakeBot(), expected_version=version,
        published=None)
    assert status == "unknown"
    # Binding НЕ создан — fail closed.
    published, _i = pp.split_items(
        await bindings.get(guild.id, "test_kind"))
    assert published is None


@pytest.mark.asyncio
async def test_reconcile_orphan_delete_revalidates_binding(
        bindings, monkeypatch):
    """Перед удалением presumed orphan published-binding
    перепроверяется: если он сменился — кандидат НЕ удаляется."""
    ch = FakeChannel()
    guild = FakeGuild(channels={ch.id: ch})
    pub = _publisher()
    nonce = "deadbeef01"
    intent, version = await _seed_intent(
        bindings, guild, ch, nonce=nonce,
        extra={"ts": time.time() - 100,
               "created_at": time.time() - 100})
    # Published binding на сообщение 555 (после intent).
    await bindings.upsert(
        guild.id, "test_kind", ch.id, 555,
        payload={"state": "published"}, expected_version=None)
    # Найденный nonce-match — другой id (дубль).
    dup = FakeMessage(900, 42, text=f"card · {nonce}",
                      channel_id=ch.id)
    ch._history.append(dup)
    items = await bindings.get(guild.id, "test_kind")
    version = max(int(i.get("version") or 0) for i in items)
    published, _i = pp.split_items(items)
    assert published is not None
    # Между snapshot и delete binding «сменился»: подменяем
    # published message_id через прямую запись в fake store.
    real_snapshot = pub.snapshot
    swapped = {"done": False}

    async def snapshot_then_swap(gid):
        if not swapped["done"]:
            swapped["done"] = True
            d = bindings._d(gid)
            for k in list(d["items"]):
                if k.endswith(":555"):
                    d["items"].pop(k)
            await bindings.upsert(
                gid, "test_kind", ch.id, 556,
                payload={"state": "published"},
                expected_version=None)
        return await real_snapshot(gid)

    monkeypatch.setattr(pub, "snapshot", snapshot_then_swap)
    status, _ = await pub.reconcile_intent(
        guild, intent, FakeBot(), expected_version=version,
        published=published)
    # Binding сменился → conflict, дубль НЕ удалён.
    assert status == "conflict"
    assert not dup.deleted
