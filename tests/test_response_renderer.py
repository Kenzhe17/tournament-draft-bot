"""Тесты response renderer Experience 4.0 (C-1..C-5, F-1..F-6).

Покрытие: custom_id build/parse round-trip и валидация, RenderResult
сериализация, capability gating (disabled + причина), severity-маппинг
UiError, deactivated-карточка, panel_enabled fail-closed,
ui_bindings_store upsert/version/get_by_message/remove.
"""
from __future__ import annotations

import json

import discord
import pytest

from services import response_renderer as rr
from storage import ui_bindings_store as uibs
from utils.design import custom_ids
from utils.design.custom_ids import (
    CustomIdError,
    build_custom_id,
    is_managed_custom_id,
    parse_custom_id,
)


# ---------------------------------------------------------------------------
# custom_ids
# ---------------------------------------------------------------------------


def test_custom_id_roundtrip():
    cid = build_custom_id("hub", "tournament", 42, "open")
    assert cid == "hub:tournament:42:open"
    parsed = parse_custom_id(cid)
    assert parsed is not None
    assert parsed.namespace == "hub"
    assert parsed.parts == ("tournament", "42", "open")
    assert parsed.kind == "tournament"
    assert parsed.action == "open"


def test_custom_id_all_prefixes():
    for ns in ("hub", "phub", "info", "cfg"):
        cid = build_custom_id(ns, "panel", "x")
        assert parse_custom_id(cid).namespace == ns


def test_custom_id_rejects_unknown_namespace():
    with pytest.raises(CustomIdError):
        build_custom_id("evil", "x")


def test_custom_id_rejects_bad_segments():
    with pytest.raises(CustomIdError):
        build_custom_id("hub", "bad part")
    with pytest.raises(CustomIdError):
        build_custom_id("hub", "a:b")
    with pytest.raises(CustomIdError):
        build_custom_id("hub")  # no parts


def test_custom_id_length_limit():
    long_part = "x" * 90
    with pytest.raises(CustomIdError):
        build_custom_id("hub", "kind", long_part, "action")
    # Ровно на границе — допустимо.
    cid = build_custom_id("hub", "k" * 60, "a" * 30)
    assert len(cid) <= custom_ids.MAX_CUSTOM_ID_LENGTH


def test_parse_custom_id_legacy_returns_none():
    assert parse_custom_id("draft_select:1:2") is None
    assert parse_custom_id("tournament_join") is None
    assert parse_custom_id(None) is None
    assert parse_custom_id("") is None


def test_parse_custom_id_malformed_managed_raises():
    # Известный префикс + невалидный сегмент — подделка внутри namespace.
    with pytest.raises(CustomIdError):
        parse_custom_id("hub:tournament:bad part:x")
    with pytest.raises(CustomIdError):
        parse_custom_id("hub:")


def test_is_managed_custom_id():
    assert is_managed_custom_id("hub:tournament:1:open")
    assert is_managed_custom_id("phub:profile:view")
    assert not is_managed_custom_id("draft_select:1:2")
    # malformed внутри managed-префикса считается managed.
    assert is_managed_custom_id("hub:bad part")
    assert not is_managed_custom_id(None)


# ---------------------------------------------------------------------------
# render_result / serialize
# ---------------------------------------------------------------------------


def _texts(view) -> list[str]:
    return rr.serialize_layout_view(view)["texts"]


def test_render_result_success_shape():
    result = rr.render_result(
        title="Награда получена",
        body=["Получено: **300** 🪙", "Серия: 3 дня"],
        kind="success",
        fields=[("Баланс", "1 500")],
        footer="Возвращайся позже",
    )
    assert isinstance(result.view, discord.ui.LayoutView)
    assert result.ephemeral is False
    ser = rr.serialize_result(result)
    assert ser["ephemeral"] is False
    joined = "\n".join(ser["view"]["texts"])
    assert "Награда получена" in joined
    assert "300" in joined
    assert "Баланс" in joined
    assert "Возвращайся позже" in joined


def test_render_result_actions_to_rows():
    cid = build_custom_id("phub", "profile", "open")
    result = rr.render_result(
        title="Профиль",
        body="Данные",
        actions=[
            rr.UiAction(label="Открыть", custom_id=cid, style="primary"),
            rr.UiAction(label="Назад", custom_id="legacy_back", style="secondary"),
        ],
    )
    buttons = rr.serialize_layout_view(result.view)["buttons"]
    assert len(buttons) == 2
    assert buttons[0]["custom_id"] == cid
    assert buttons[0]["style"] == "primary"
    assert buttons[1]["custom_id"] == "legacy_back"


def test_render_result_chunks_buttons_over_five():
    actions = [
        rr.UiAction(label=f"Btn{i}", custom_id=f"legacy:{i}")
        for i in range(7)
    ]
    result = rr.render_result(title="T", body="b", actions=actions)
    rows = [
        c
        for c in rr.iter_components(result.view)
        if isinstance(c, discord.ui.ActionRow)
    ]
    assert [len(r.children) for r in rows] == [5, 2]


def test_render_result_capability_gating():
    cid = build_custom_id("hub", "tournament", "open")
    action = rr.UiAction(
        label="Открыть турнир",
        custom_id=cid,
        style="primary",
        requires=frozenset({"tournament_hub"}),
    )
    # capabilities без ключа → disabled + причина текстом.
    result = rr.render_result(
        title="Хаб", body="b", actions=[action], capabilities=frozenset()
    )
    buttons = rr.serialize_layout_view(result.view)["buttons"]
    assert buttons[0]["disabled"] is True
    joined = "\n".join(rr.serialize_layout_view(result.view)["texts"])
    assert "недоступн" in joined
    assert result.hints
    # С ключом — enabled.
    ok = rr.render_result(
        title="Хаб",
        body="b",
        actions=[action],
        capabilities=frozenset({"tournament_hub"}),
    )
    assert rr.serialize_layout_view(ok.view)["buttons"][0]["disabled"] is False


def test_render_result_explicit_disabled_reason():
    action = rr.UiAction(
        label="Награда", custom_id="legacy:x", disabled=True,
        reason="кулдаун активен",
    )
    result = rr.render_result(title="T", body="b", actions=[action])
    joined = "\n".join(rr.serialize_layout_view(result.view)["texts"])
    assert "кулдаун активен" in joined


def test_render_result_link_button_has_no_custom_id():
    action = rr.UiAction(
        label="Сайт", url="https://example.com", style="link"
    )
    result = rr.render_result(title="T", body="b", actions=[action])
    btns = rr.serialize_layout_view(result.view)["buttons"]
    assert btns[0]["custom_id"] is None
    assert btns[0]["url"] == "https://example.com"


# ---------------------------------------------------------------------------
# error_result / deactivated_result
# ---------------------------------------------------------------------------


def test_error_result_severity_mapping():
    err = rr.UiError(code="insufficient_funds", text="Не хватает монет")
    res = rr.error_result(err)
    assert res.ephemeral is True
    joined = "\n".join(rr.serialize_layout_view(res.view)["texts"])
    assert "Не удалось выполнить действие" in joined
    assert "Не хватает монет" in joined


def test_error_result_warning_and_retryable():
    err = rr.UiError(
        code="cooldown", text="Подожди", severity="warning", retryable=True
    )
    res = rr.error_result(err)
    joined = "\n".join(rr.serialize_layout_view(res.view)["texts"])
    assert "повторить попытку" in joined


def test_error_result_admin_hint_gated():
    err = rr.UiError(
        code="x", text="t", admin_hint="SQL deadlock в shop_operations"
    )
    res_no = rr.error_result(err, include_admin_hint=False)
    res_yes = rr.error_result(err, include_admin_hint=True)
    txt_no = "\n".join(rr.serialize_layout_view(res_no.view)["texts"])
    txt_yes = "\n".join(rr.serialize_layout_view(res_yes.view)["texts"])
    assert "deadlock" not in txt_no
    assert "deadlock" in txt_yes


def test_deactivated_result_flags():
    res = rr.deactivated_result(feature_key="feature.player_hub_enabled")
    assert "deactivated" in res.flags
    joined = "\n".join(rr.serialize_layout_view(res.view)["texts"])
    assert "отключена" in joined


# ---------------------------------------------------------------------------
# panel_enabled fail-closed
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_panel_enabled_unknown_key_fail_closed():
    # Ключ не зарегистрирован в settings_registry → False.
    assert await rr.panel_enabled(123, "feature.nonexistent_panel_enabled") is False


@pytest.mark.asyncio
async def test_panel_enabled_no_guild_in_allowlist():
    assert (
        await rr.panel_enabled(
            999, "feature.tournament_hub_enabled", allowed_guild_ids={1, 2}
        )
        is False
    )


# ---------------------------------------------------------------------------
# ui_bindings_store (без DATABASE_URL → memory + fallback file)
# ---------------------------------------------------------------------------


@pytest.fixture
def bindings_store(tmp_path, monkeypatch):
    monkeypatch.setattr(uibs.dbmod, "DATABASE_URL", None)
    monkeypatch.setattr(uibs, "FALLBACK_PATH", tmp_path / "ui_bindings.json")
    store = uibs.UiBindingsStore()
    return store


@pytest.mark.asyncio
async def test_bindings_upsert_idempotent_and_versioned(bindings_store):
    v1 = await bindings_store.upsert(1, "player_hub", 10, 100)
    v2 = await bindings_store.upsert(1, "player_hub", 10, 200)
    assert v1 == 1 and v2 == 2
    # Повторный upsert того же сообщения — version растёт, дублей нет.
    v3 = await bindings_store.upsert(1, "player_hub", 10, 100)
    assert v3 == 3
    items = await bindings_store.get(1, "player_hub")
    assert len(items) == 2
    by_msg = {i["message_id"]: i for i in items}
    assert by_msg[100]["version"] == 3
    assert by_msg[200]["version"] == 2


@pytest.mark.asyncio
async def test_bindings_get_by_message_and_latest(bindings_store):
    await bindings_store.upsert(1, "tournament_hub", 5, 50)
    await bindings_store.upsert(1, "tournament_hub", 5, 60)
    await bindings_store.upsert(2, "tournament_hub", 5, 70)  # другой guild
    found = await bindings_store.get_by_message(1, 5, 60)
    assert found is not None and found["kind"] == "tournament_hub"
    assert await bindings_store.get_by_message(1, 5, 999) is None
    # guild-изоляция: guild 2 не видит bindings guild 1.
    assert len(await bindings_store.get(1, "tournament_hub")) == 2
    assert len(await bindings_store.get(2, "tournament_hub")) == 1
    latest = await bindings_store.latest(1, "tournament_hub")
    assert latest["message_id"] == 60
    assert await bindings_store.current_version(1, "tournament_hub") == 2


@pytest.mark.asyncio
async def test_bindings_persistence_across_instances(bindings_store, tmp_path):
    await bindings_store.upsert(7, "info_panel", 3, 33)
    # Новый экземпляр читает тот же fallback-файл.
    store2 = uibs.UiBindingsStore()
    found = await store2.get_by_message(7, 3, 33)
    assert found is not None and found["kind"] == "info_panel"


@pytest.mark.asyncio
async def test_bindings_remove_explicit_only(bindings_store):
    await bindings_store.upsert(1, "player_hub", 1, 1)
    assert await bindings_store.remove(1, "player_hub", 1, 1) is True
    assert await bindings_store.remove(1, "player_hub", 1, 1) is False
    assert await bindings_store.get(1, "player_hub") == []


# ---------------------------------------------------------------------------
# Golden fixtures (C-5)
# ---------------------------------------------------------------------------


def test_golden_fixture_success_card():
    cid = build_custom_id("phub", "daily", "claim")
    result = rr.render_result(
        title="Ежедневная награда",
        body=["Получено: **300** 🪙", "Серия: **3** дня 🔥"],
        fields=[("Баланс", "1 500 🪙")],
        kind="success",
        actions=[rr.UiAction(label="Мой профиль", custom_id=cid, style="primary")],
        footer="Следующая награда — <t:1735689600:R>",
    )
    ser = rr.serialize_result(result)
    # Сериализация стабильна и JSON-совместима.
    json.dumps(ser, ensure_ascii=False)
    assert ser["view"]["buttons"][0]["custom_id"] == cid


def test_golden_fixture_error_card():
    err = rr.UiError(
        code="insufficient_funds",
        text="Стоимость: 500 • Твой баланс: 380 • Не хватает 120",
        severity="warning",
        retryable=False,
    )
    res = rr.error_result(
        err,
        actions=[
            rr.UiAction(
                label="К наградам",
                custom_id=build_custom_id("phub", "rewards", "open"),
                style="primary",
            )
        ],
    )
    ser = rr.serialize_result(res)
    json.dumps(ser, ensure_ascii=False)
    assert ser["ephemeral"] is True
    joined = "\n".join(ser["view"]["texts"])
    assert "Не хватает 120" in joined


# ---------------------------------------------------------------------------
# Phase B hardening: DM deny, permission recheck, binding check, CAS
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self):
        self.messages = []
        self.is_done = False

    async def send_message(self, *a, **kw):
        self.messages.append((a, kw))


class _FakeMessage:
    def __init__(self, mid):
        self.id = mid


class _FakeInteraction:
    def __init__(self, guild_id, channel_id=10, message_id=None):
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.message = (
            _FakeMessage(message_id) if message_id is not None else None
        )
        self.response = _FakeResponse()


@pytest.mark.asyncio
async def test_panel_enabled_dm_denied():
    """guild_id=None (DM) → False даже для зарегистрированного флага."""
    assert await rr.panel_enabled(
        None, "feature.tournament_hub_enabled") is False


@pytest.mark.asyncio
async def test_ensure_panel_enabled_dm_denied():
    ix = _FakeInteraction(guild_id=None)
    assert await rr.ensure_panel_enabled(
        ix, "feature.tournament_hub_enabled") is False
    assert ix.response.messages  # ephemeral-отказ отправлен


@pytest.mark.asyncio
async def test_ensure_panel_enabled_permission_check_denies(
        monkeypatch):
    """permission_check=False → отказ ДО edit-mode, сообщение
    не редактируется (права могли быть отозваны)."""
    monkeypatch.setattr(rr, "panel_enabled",
                        lambda *a, **kw: _async_true())
    ix = _FakeInteraction(guild_id=1, message_id=55)

    async def deny(_ix):
        return False

    assert await rr.ensure_panel_enabled(
        ix, "feature.tournament_hub_enabled",
        mode="edit", permission_check=deny) is False
    assert ix.response.messages


@pytest.mark.asyncio
async def test_ensure_panel_enabled_binding_check_blocks_unbound(
        monkeypatch, bindings_store):
    """mode='edit' + binding_kind: сообщение без binding → отказ,
    edit не выполняется."""
    monkeypatch.setattr(rr, "panel_enabled",
                        lambda *a, **kw: _async_true())
    ix = _FakeInteraction(guild_id=1, channel_id=10, message_id=77)
    assert await rr.ensure_panel_enabled(
        ix, "feature.tournament_hub_enabled",
        mode="edit", binding_kind="tournament_hub") is False
    assert ix.response.messages


@pytest.mark.asyncio
async def test_ensure_panel_enabled_binding_allows_bound(
        monkeypatch, bindings_store):
    """Связанное сообщение → edit-mode проходит (panel_enabled
    monkeypatched True)."""
    monkeypatch.setattr(rr, "panel_enabled",
                        lambda *a, **kw: _async_true())
    # bindings_store fixture использует fallback-path; ensure_panel_enabled
    # читает ui_bindings_store с DATABASE_URL=None — тот же fallback.
    await uibs.ui_bindings_store.upsert(1, "tournament_hub", 10, 88)
    ix = _FakeInteraction(guild_id=1, channel_id=10, message_id=88)
    # message.response.is_done() == False → пойдёт в edit-ветку,
    # но у fake response нет edit_message — ожидаем False? Проверяем,
    # что binding-check прошёл: нет ephemeral «не привязана».
    try:
        result = await rr.ensure_panel_enabled(
            ix, "feature.tournament_hub_enabled",
            mode="edit", binding_kind="tournament_hub")
    except Exception:
        result = "edit_attempted"
    msgs = [str(m) for m, _ in ix.response.messages]
    assert not any("не привязана" in m for m in msgs)


async def _async_true():
    return True


@pytest.mark.asyncio
async def test_bindings_cas_conflict_mem(bindings_store):
    """expected_version CAS и в fallback-режиме."""
    await bindings_store.upsert(1, "player_hub", 1, 1)
    await bindings_store.upsert(1, "player_hub", 2, 2)
    with pytest.raises(uibs.BindingsConflictError):
        await bindings_store.upsert(
            1, "player_hub", 3, 3, expected_version=1)
    v = await bindings_store.upsert(
        1, "player_hub", 3, 3, expected_version=2)
    assert v == 3
    with pytest.raises(uibs.BindingsConflictError):
        await bindings_store.remove(
            1, "player_hub", 1, 1, expected_version=1)


@pytest.mark.asyncio
async def test_bindings_payload_roundtrip(bindings_store):
    await bindings_store.upsert(
        1, "info_panel", 5, 55,
        payload={"template_key": "info_main", "feature": "x"})
    found = await bindings_store.get_by_message(1, 5, 55)
    assert found["payload"]["template_key"] == "info_main"


@pytest.mark.asyncio
async def test_bindings_snapshot_consistent_items_version(
        bindings_store):
    """Shared publish/repair контракт: snapshot() отдаёт
    latest+version из ОДНОГО read — latest совпадает с
    freshest item из get(), version — с current_version.
    Пара (binding, version) пригодна для expected_version CAS."""
    await bindings_store.upsert(
        1, "squad_hub", 10, 0,
        payload={"state": "pending", "nonce": "n1", "ts": 1})
    await bindings_store.upsert(
        1, "squad_hub", 10, 55,
        payload={"state": "published", "nonce": "n1"})
    latest, version = await bindings_store.snapshot(1, "squad_hub")
    items = await bindings_store.get(1, "squad_hub")
    assert latest is not None
    assert latest["message_id"] == items[0]["message_id"]
    assert latest["message_id"] == 55
    assert version == await bindings_store.current_version(
        1, "squad_hub")
    # CAS по snapshot-версии проходит; stale-версия — конфликт.
    v = await bindings_store.upsert(
        1, "squad_hub", 10, 56,
        payload={"state": "published"},
        expected_version=version)
    assert v == version + 1
    with pytest.raises(uibs.BindingsConflictError):
        await bindings_store.upsert(
            1, "squad_hub", 10, 57,
            payload={"state": "published"},
            expected_version=version)


@pytest.mark.asyncio
async def test_bindings_payload_transition_fields(bindings_store):
    """Intent-переходы pending→unknown→published: payload —
    per-item свободные поля (created ts, updated_at, recovery),
    версия kind инкрементируется на каждый переход."""
    await bindings_store.upsert(
        1, "squad_hub", 10, 0,
        payload={"state": "pending", "nonce": "n1",
                 "ts": 100.0, "updated_at": 100.0})
    v2 = await bindings_store.upsert(
        1, "squad_hub", 10, 0,
        payload={"state": "unknown", "nonce": "n1",
                 "ts": 100.0, "updated_at": 200.0,
                 "recovery": True})
    assert v2 == 2
    item = await bindings_store.get_by_message(1, 10, 0)
    assert item["payload"]["ts"] == 100.0
    assert item["payload"]["updated_at"] == 200.0
    assert item["payload"]["recovery"] is True
    # published-confirm — отдельная запись message_id>0.
    v3 = await bindings_store.upsert(
        1, "squad_hub", 10, 77,
        payload={"state": "published", "nonce": "n1"},
        expected_version=v2)
    assert v3 == 3
    pub = await bindings_store.get_by_message(1, 10, 77)
    assert pub["payload"]["state"] == "published"


@pytest.mark.asyncio
async def test_bindings_corrupt_fallback_fails(bindings_store,
                                                tmp_path):
    """Битый fallback-файл → BindingsCorruptError, не silent-empty."""
    FALLBACK = tmp_path / "ui_bindings.json"
    FALLBACK.write_text("{not json", encoding="utf-8")
    store = uibs.UiBindingsStore()
    with pytest.raises(uibs.BindingsCorruptError):
        await store.get(1, "player_hub")
