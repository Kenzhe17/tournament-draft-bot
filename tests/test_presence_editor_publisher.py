"""editor_publisher: activity builder, scope-check, token refresh.

Без БД и Discord: build_custom_activity — чистая функция; token-логика
мокается через db.execute / discord_api.refresh / crypto.
"""

from __future__ import annotations

import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

os.environ.setdefault(
    "TOKEN_ENCRYPTION_KEY",
    "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost/unused")
os.environ.setdefault("DISCORD_CLIENT_ID", "999999999999999999")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from presence.app import crypto, db, discord_api  # noqa: E402
from presence.app import editor_publisher as ep  # noqa: E402

pytestmark = pytest.mark.asyncio

DID = "111111111111111111"
ANCHOR = 1_700_000_000.0
INVITE = "https://discord.gg/riz3"


def cfg(**over):
    base = {
        "activityType": "playing",
        "platform": "desktop",
        "timer": {"mode": "off", "elapsedSeconds": 0, "durationSeconds": 0, "endAt": ""},
        "name": "Test Game",
        "details": "In lobby",
        "state": "Ranked",
        "partyCurrent": None,
        "partyMax": None,
        "statusDisplay": "name",
        "largeImage": {"url": "", "upload": None},
        "largeText": "",
        "smallImage": {"url": "", "upload": None},
        "smallText": "",
        "buttons": [{"label": "Join"}, {"label": ""}],
    }
    base.update(over)
    return base


# ------------------------------------------------------------- builder


def test_build_minimal():
    a = ep.build_custom_activity(cfg(), DID, INVITE, ANCHOR)
    assert a["name"] == "Test Game"
    assert a["type"] == 0
    assert a["platform"] == "desktop"
    # application_id — только серверный, никогда клиентский.
    assert a["application_id"] == ep.SETTINGS.discord_client_id
    assert a["application_id"] != "client-controlled"
    assert a["details"] == "In lobby"
    assert a["state"] == "Ranked"
    # Кнопка: только label от клиента, URL — серверный invite.
    assert a["buttons"] == [{"label": "Join", "url": INVITE}]
    # Лишних полей нет.
    for banned in ("status_display_type", "metadata", "timestamps", "party", "assets"):
        assert banned not in a


def test_build_requires_name():
    with pytest.raises(ep.PublishError) as exc:
        ep.build_custom_activity(cfg(name="  "), DID, INVITE, ANCHOR)
    assert exc.value.status_code == 422


def test_build_name_truncated():
    a = ep.build_custom_activity(cfg(name="x" * 300), DID, INVITE, ANCHOR)
    assert len(a["name"]) == 128


def test_build_type_and_platform_whitelist():
    a = ep.build_custom_activity(
        cfg(activityType="listening", platform="ps5"), DID, INVITE, ANCHOR
    )
    assert a["type"] == 2 and a["platform"] == "ps5"
    # Неизвестные значения → безопасные дефолты, а не отказ.
    a2 = ep.build_custom_activity(
        cfg(activityType="bogus", platform="segavm"), DID, INVITE, ANCHOR
    )
    assert a2["type"] == 0 and "platform" not in a2


def test_build_assets_https_only():
    c = cfg(
        largeImage={"url": "https://cdn.example.com/big.png", "upload": None},
        largeText="Big icon",
        smallImage={"url": "http://insecure.example.com/x.png", "upload": None},
        smallText="bad",
    )
    a = ep.build_custom_activity(c, DID, INVITE, ANCHOR)
    assert a["assets"] == {"large_image": "https://cdn.example.com/big.png", "large_text": "Big icon"}


def test_build_assets_reject_private_hosts():
    for url in (
        "https://localhost/x.png",
        "https://127.0.0.1/x.png",
        "https://10.0.0.5/x.png",
        "https://192.168.1.1/x.png",
        "http://example.com/x.png",
        "javascript:alert(1)",
        "data:image/png;base64,AA",
    ):
        c = cfg(largeImage={"url": url, "upload": None}, largeText="t")
        a = ep.build_custom_activity(c, DID, INVITE, ANCHOR)
        assert "assets" not in a, url


def test_build_party_object():
    a = ep.build_custom_activity(cfg(partyCurrent=2, partyMax=5), DID, INVITE, ANCHOR)
    assert a["party"] == {"id": DID, "size": {"current": 2, "max": 5}}
    # Невалидные значения пропускаются.
    a2 = ep.build_custom_activity(cfg(partyCurrent=7, partyMax=5), DID, INVITE, ANCHOR)
    assert "party" not in a2


def test_build_buttons_two_and_invite_required():
    c = cfg(buttons=[{"label": "One"}, {"label": "Two"}])
    a = ep.build_custom_activity(c, DID, INVITE, ANCHOR)
    assert [b["label"] for b in a["buttons"]] == ["One", "Two"]
    assert all(b["url"] == INVITE for b in a["buttons"])
    # Без invite URL кнопок нет вообще.
    a2 = ep.build_custom_activity(c, DID, None, ANCHOR)
    assert "buttons" not in a2


def test_build_timestamps_modes():
    # count_up: start = anchor, строкой ms.
    c = cfg(timer={"mode": "count_up", "elapsedSeconds": 0, "durationSeconds": 0, "endAt": ""})
    a = ep.build_custom_activity(c, DID, INVITE, ANCHOR)
    assert a["timestamps"] == {"start": str(int(ANCHOR * 1000))}

    # custom_elapsed: start сдвинут назад.
    c = cfg(timer={"mode": "custom_elapsed", "elapsedSeconds": 60, "durationSeconds": 0, "endAt": ""})
    a = ep.build_custom_activity(c, DID, INVITE, ANCHOR)
    assert a["timestamps"]["start"] == str(int((ANCHOR - 60) * 1000))

    # countdown: зацикленное окно — длительность 300s, «сейчас»
    # внутри текущего круга (после end цикл начинается заново).
    c = cfg(timer={"mode": "countdown", "elapsedSeconds": 0, "durationSeconds": 300, "endAt": ""})
    a = ep.build_custom_activity(c, DID, INVITE, ANCHOR)
    ts = a["timestamps"]
    start_ms, end_ms = int(ts["start"]), int(ts["end"])
    assert end_ms - start_ms == 300_000
    now_ms = int(time.time() * 1000)
    assert start_ms <= now_ms < end_ms


def test_build_progress_bar_only_listening_watching():
    c = cfg(
        activityType="playing",
        timer={"mode": "progress_bar", "elapsedSeconds": 10, "durationSeconds": 100, "endAt": ""},
    )
    a = ep.build_custom_activity(c, DID, INVITE, ANCHOR)
    assert "timestamps" not in a
    c["activityType"] = "listening"
    a = ep.build_custom_activity(c, DID, INVITE, ANCHOR)
    # progress_bar зациклен: окно текущего круга длится 100s и
    # покрывает «сейчас»; elapsedSeconds=10 сдвигает фазу первого
    # круга, но при ANCHOR в прошлом видна уже текущая итерация.
    ts = a["timestamps"]
    start_ms, end_ms = int(ts["start"]), int(ts["end"])
    assert end_ms - start_ms == 100_000
    now_ms = int(time.time() * 1000)
    assert start_ms <= now_ms < end_ms


def test_build_date_countdown():
    end = datetime.fromtimestamp(ANCHOR + 3600, UTC).isoformat()
    c = cfg(timer={"mode": "date_countdown", "elapsedSeconds": 0, "durationSeconds": 0, "endAt": end})
    a = ep.build_custom_activity(c, DID, INVITE, ANCHOR)
    assert a["timestamps"]["end"] == str(int((ANCHOR + 3600) * 1000))


# ------------------------------------------------------- timezone (5.8.1)
#
# endAt: offset-aware ISO — абсолютный момент; legacy naive трактуется
# как UTC (на prod Railway=UTC — прежнее поведение). local_time:
# полночь в IANA-timezone пользователя (settings.timezone), не сервера.


def _freeze_now(monkeypatch, dt: datetime) -> None:
    """Подменить ep.datetime.now — local_time становится детерминированным."""

    class FrozenDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return dt if tz is None else dt.astimezone(tz)

    monkeypatch.setattr(ep, "datetime", FrozenDT)


def _timer(mode: str, end_at: str = "") -> dict:
    return {"mode": mode, "elapsedSeconds": 0, "durationSeconds": 0, "endAt": end_at}


def test_build_date_countdown_offset_aware():
    # ISO с offset — абсолютный момент, не зависит от tz сервера.
    c = cfg(timer=_timer("date_countdown", "2030-06-15T12:00:00+05:00"))
    a = ep.build_custom_activity(c, DID, INVITE, ANCHOR)
    expected = datetime(2030, 6, 15, 7, 0, 0, tzinfo=UTC).timestamp()
    assert a["timestamps"]["start"] == str(int(ANCHOR * 1000))
    assert a["timestamps"]["end"] == str(int(expected * 1000))


def test_build_date_countdown_zulu():
    c = cfg(timer=_timer("date_countdown", "2030-06-15T12:00:00Z"))
    a = ep.build_custom_activity(c, DID, INVITE, ANCHOR)
    expected = datetime(2030, 6, 15, 12, 0, 0, tzinfo=UTC).timestamp()
    assert a["timestamps"]["end"] == str(int(expected * 1000))


def test_build_date_countdown_legacy_naive_is_utc():
    # Legacy naive "YYYY-MM-DDTHH:mm" → UTC, а не локальное время сервера.
    c = cfg(timer=_timer("date_countdown", "2030-06-15T12:00"))
    a = ep.build_custom_activity(c, DID, INVITE, ANCHOR)
    expected = datetime(2030, 6, 15, 12, 0, 0, tzinfo=UTC).timestamp()
    assert a["timestamps"]["end"] == str(int(expected * 1000))


def test_build_local_time_user_timezone_utc_plus5(monkeypatch):
    """Asia/Almaty (UTC+5): 13:45 UTC = 18:45 локально → полночь
    2026-06-15 00:00+05 = 2026-06-14 19:00 UTC."""
    _freeze_now(monkeypatch, datetime(2026, 6, 15, 13, 45, tzinfo=UTC))
    c = cfg(timer=_timer("local_time"))
    a = ep.build_custom_activity(
        c, DID, INVITE, ANCHOR, user_timezone="Asia/Almaty"
    )
    expected = datetime(2026, 6, 14, 19, 0, tzinfo=UTC).timestamp()
    assert a["timestamps"]["start"] == str(int(expected * 1000))


def test_build_local_time_user_timezone_utc_plus3_and_utc(monkeypatch):
    _freeze_now(monkeypatch, datetime(2026, 6, 15, 13, 45, tzinfo=UTC))
    c = cfg(timer=_timer("local_time"))
    a3 = ep.build_custom_activity(
        c, DID, INVITE, ANCHOR, user_timezone="Europe/Moscow"
    )
    # 00:00 MSK == 2026-06-14 21:00 UTC.
    assert a3["timestamps"]["start"] == str(
        int(datetime(2026, 6, 14, 21, 0, tzinfo=UTC).timestamp() * 1000)
    )
    au = ep.build_custom_activity(c, DID, INVITE, ANCHOR, user_timezone="UTC")
    assert au["timestamps"]["start"] == str(
        int(datetime(2026, 6, 15, 0, 0, tzinfo=UTC).timestamp() * 1000)
    )
    # Разные timezone → разный start: полночь действительно пользовательская.
    assert a3["timestamps"]["start"] != au["timestamps"]["start"]


def test_build_local_time_negative_offset(monkeypatch):
    """America/New_York (EDT, UTC-4): 13:45 UTC = 09:45 локально →
    полночь 2026-06-15 00:00-04 = 2026-06-15 04:00 UTC."""
    _freeze_now(monkeypatch, datetime(2026, 6, 15, 13, 45, tzinfo=UTC))
    c = cfg(timer=_timer("local_time"))
    a = ep.build_custom_activity(
        c, DID, INVITE, ANCHOR, user_timezone="America/New_York"
    )
    expected = datetime(2026, 6, 15, 4, 0, tzinfo=UTC).timestamp()
    assert a["timestamps"]["start"] == str(int(expected * 1000))


def test_build_local_time_dst_boundary(monkeypatch):
    """2026-03-08 — spring forward в NY: полночь ещё EST (UTC-5)
    = 2026-03-08 05:00 UTC, а не сдвинутая DST-полночь."""
    _freeze_now(monkeypatch, datetime(2026, 3, 8, 12, 0, tzinfo=UTC))
    c = cfg(timer=_timer("local_time"))
    a = ep.build_custom_activity(
        c, DID, INVITE, ANCHOR, user_timezone="America/New_York"
    )
    expected = datetime(2026, 3, 8, 5, 0, tzinfo=UTC).timestamp()
    assert a["timestamps"]["start"] == str(int(expected * 1000))


def test_build_local_time_invalid_or_missing_tz_falls_back_utc(monkeypatch):
    _freeze_now(monkeypatch, datetime(2026, 6, 15, 13, 45, tzinfo=UTC))
    c = cfg(timer=_timer("local_time"))
    expected = str(int(datetime(2026, 6, 15, 0, 0, tzinfo=UTC).timestamp() * 1000))
    for tz in ("Not/AZone", "", "  ", None, 123):
        a = ep.build_custom_activity(c, DID, INVITE, ANCHOR, user_timezone=tz)
        assert a["timestamps"]["start"] == expected, tz


def test_build_unknown_fields_ignored():
    c = cfg(evil_field="x" * 10000, nested={"a": {"b": {"c": 1}}})
    a = ep.build_custom_activity(c, DID, INVITE, ANCHOR)
    assert "evil_field" not in a and "nested" not in a


# ----------------------------------------------------------------- scope


def test_has_publish_scope():
    assert ep.has_publish_scope("identify guilds sdk.social_layer_presence")
    assert ep.has_publish_scope("sdk.social_layer_presence identify")
    assert not ep.has_publish_scope("identify guilds")
    assert not ep.has_publish_scope("")
    assert not ep.has_publish_scope(None)
    # sdk.social_layer_presence_extra не должен матчиться.
    assert not ep.has_publish_scope("sdk.social_layer_presence2")


# ------------------------------------------------------------- token mgmt


def _auth(**over):
    base = {
        "discord_id": DID,
        "access_token": crypto.encrypt("old-access"),
        "refresh_token": crypto.encrypt("old-refresh"),
        "token_expires_at": datetime.fromtimestamp(time.time() + 3600, UTC),
        "scope": "identify guilds sdk.social_layer_presence",
    }
    base.update(over)
    return base


async def test_ensure_token_fresh(monkeypatch):
    called = []

    async def no_refresh(rt):
        called.append(rt)
        raise AssertionError("refresh must not run")

    monkeypatch.setattr(discord_api, "refresh", no_refresh)
    assert await ep.ensure_editor_token(_auth()) == "old-access"
    assert called == []


async def test_ensure_token_refresh(monkeypatch):
    updates = []

    async def fake_execute(query, *args):
        updates.append((query, args))
        return "OK"

    async def fake_refresh(rt):
        assert rt == "old-refresh"
        return discord_api.TokenSet(
            access_token="new-access",
            refresh_token="new-refresh",
            expires_in=3600,
            scope="identify guilds sdk.social_layer_presence",
        )

    monkeypatch.setattr(db, "execute", fake_execute)
    monkeypatch.setattr(discord_api, "refresh", fake_refresh)
    auth = _auth(token_expires_at=datetime.fromtimestamp(time.time() + 10, UTC))
    assert await ep.ensure_editor_token(auth) == "new-access"
    assert updates, "editor_auth must be updated with new tokens"
    # В БД ушли зашифрованные значения — не plaintext.
    assert "new-access" not in str(updates)
    assert "new-refresh" not in str(updates)


async def test_ensure_token_refresh_failure(monkeypatch):
    async def fake_execute(query, *args):
        return "OK"

    async def fake_refresh(rt):
        raise discord_api.DiscordAuthError("invalid_grant", "revoked")

    monkeypatch.setattr(db, "execute", fake_execute)
    monkeypatch.setattr(discord_api, "refresh", fake_refresh)
    auth = _auth(token_expires_at=datetime.fromtimestamp(time.time() - 10, UTC))
    assert await ep.ensure_editor_token(auth) is None


async def test_ensure_token_corrupted_access_falls_back_to_refresh(monkeypatch):
    async def fake_execute(query, *args):
        return "OK"

    async def fake_refresh(rt):
        return discord_api.TokenSet(
            access_token="fresh", refresh_token=None, expires_in=3600, scope="x"
        )

    monkeypatch.setattr(db, "execute", fake_execute)
    monkeypatch.setattr(discord_api, "refresh", fake_refresh)
    auth = _auth(access_token="not-a-fernet-token")
    # access ещё валиден по времени, но битый → refresh.
    assert await ep.ensure_editor_token(auth) == "fresh"


async def test_state_payload_empty():
    s = ep.state_payload(None)
    assert s["state"] == "idle" and s["version"] == 0
    assert s["published_version"] is None and s["session_at"] is None


def test_state_payload_row():
    row = {
        "state": "active",
        "version": 3,
        "published_version": 3,
        "last_error": None,
        "session_at": datetime(2024, 1, 1, tzinfo=UTC),
        "updated_at": datetime(2024, 1, 2, tzinfo=UTC),
        "boost_status": "active",
    }
    s = ep.state_payload(row)
    assert s["state"] == "active" and s["version"] == 3
    assert s["session_at"].startswith("2024-01-01")
    assert s["boost_status"] == "active"
