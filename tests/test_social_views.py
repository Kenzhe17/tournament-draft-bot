"""Тесты Social 3.0-карточек социальных функций."""

import types
from datetime import UTC, date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from services.social.birthday_congrats import build_congrats_view
from services.social.birthdays import (
    _birthday_label,
    build_birthdays_view,
)
from services.social.divorce import build_divorce_view
from services.social.marriages import build_marriages_view
from services.social.proposal import (
    PROPOSAL_TTL_SECONDS,
    build_proposal_view,
)


def _member(uid: int, name: str):
    return types.SimpleNamespace(
        id=uid, mention=f"<@{uid}>", display_name=name,
        guild=types.SimpleNamespace(id=1),
    )


def _components(view) -> list:
    return view.to_components()[0]["components"]


def _all_texts(view) -> str:
    """Текст из TextDisplay и Section TextDisplay."""
    out = []
    for c in _components(view):
        if c["type"] == 10:
            out.append(c.get("content", ""))
        elif c["type"] == 9:  # Section
            for ch in c.get("components", []):
                if ch.get("type") == 10:
                    out.append(ch.get("content", ""))
    return "\n".join(out)


def _buttons(view) -> list:
    return [
        b for c in _components(view) if c["type"] == 1
        for b in c.get("components", [])
    ]


# ---------------------------------------------------------------------------
# Birthdays
# ---------------------------------------------------------------------------


def test_birthdays_empty():
    view = build_birthdays_view([])
    assert "нет сохранённых дней рождения" in _all_texts(view)


def test_birthdays_today_and_upcoming():
    entries = [
        {"user_id": 1, "name": "A", "birthday": "09.11.2001",
         "days": 0, "mention": "<@1>"},
        {"user_id": 2, "name": "B", "birthday": "12.11.2000",
         "days": 3, "mention": "<@2>"},
        {"user_id": 3, "name": "LeftUser", "birthday": "24.12.1999",
         "days": 45, "mention": None},
    ]
    view = build_birthdays_view(entries)
    joined = _all_texts(view)
    assert "**Сегодня**" in joined
    assert "<@1> — 9 ноября · сегодня" in joined
    assert "<@2> — 12 ноября · 3 дн." in joined
    assert "LeftUser — 24 декабря · 45 дн." in joined  # без mention для вышедшего
    assert "**Ближайшие**" in joined
    # год рождения не раскрывается
    assert "2001" not in joined and "2000" not in joined


def test_birthdays_label_no_year():
    assert _birthday_label("09.11.2001", 5) == "9 ноября · 5 дн."
    assert _birthday_label("29.02.2000", 0) == "29 февраля · сегодня"
    assert _birthday_label("29.02.2000", 1) == "29 февраля · завтра"


def test_days_until_birthday_feb29():
    """29.02 в невисокосный год празднуется 28.02, а не пропадает."""
    from views.birthdays_view import days_until_birthday
    # 2027 — невисокосный; 28.02.2027 — понедельник
    assert days_until_birthday("29.02.2000", date(2027, 2, 27)) == 1
    assert days_until_birthday("29.02.2000", date(2027, 2, 28)) == 0
    assert days_until_birthday("29.02.2000", date(2027, 3, 1)) == 365  # до 29.02.2028
    # Високосный год — настоящий 29.02
    assert days_until_birthday("29.02.2000", date(2028, 2, 28)) == 1
    assert days_until_birthday("29.02.2000", date(2028, 2, 29)) == 0
    # Некорректные даты
    assert days_until_birthday("31.02.2000", date(2027, 1, 1)) is None
    assert days_until_birthday("", date(2027, 1, 1)) is None
    assert days_until_birthday("bad", date(2027, 1, 1)) is None


# ---------------------------------------------------------------------------
# Proposal
# ---------------------------------------------------------------------------


def test_proposal_pending_has_buttons():
    view = build_proposal_view(_member(1, "A"), _member(2, "B"), guild_id=1)
    buttons = _buttons(view)
    labels = [b["label"] for b in buttons]
    assert labels == ["Принять", "Отклонить"]
    assert all(not b["disabled"] for b in buttons)
    # компактная карточка: без MediaGallery-баннера
    assert not any(c["type"] == 12 for c in _components(view))
    joined = _all_texts(view)
    assert "Инициатор" in joined and "Получатель" in joined
    assert "<@1>" in joined and "<@2>" in joined


def test_proposal_final_state_disables_buttons():
    view = build_proposal_view(
        _member(1, "A"), _member(2, "B"), state="accepted", guild_id=1)
    buttons = _buttons(view)
    assert all(b["disabled"] for b in buttons)
    assert "Предложение принято" in _all_texts(view)


def test_proposal_ttl():
    assert PROPOSAL_TTL_SECONDS == 300


@pytest.mark.asyncio
async def test_proposal_foreign_user_cannot_accept(monkeypatch):
    """Посторонний не может принять чужое предложение."""
    view = build_proposal_view(_member(1, "A"), _member(2, "B"), guild_id=1)
    accept = next(b for b in view.walk_children()
                  if isinstance(b, discord.ui.Button) and b.label == "Принять")

    interaction = SimpleNamespace(
        user=SimpleNamespace(id=999),
        response=SimpleNamespace(
            send_message=AsyncMock(), edit_message=AsyncMock(),
            is_done=lambda: False,
        ),
        guild_id=1,
    )
    await accept.callback(interaction)
    interaction.response.send_message.assert_awaited_once()
    assert interaction.response.send_message.await_args.kwargs.get("ephemeral") is True
    interaction.response.edit_message.assert_not_awaited()
    assert view.state == "pending"


@pytest.mark.asyncio
async def test_proposal_double_click_single_accept(monkeypatch):
    """Повторное нажатие не создаёт второй брак: state guard + lock
    + атомарный accept по proposal_id (PG-токен)."""
    view = build_proposal_view(
        _member(1, "A"), _member(2, "B"), guild_id=1,
        proposal_id="tok-1")
    accept = next(b for b in view.walk_children()
                  if isinstance(b, discord.ui.Button) and b.label == "Принять")

    calls = {"n": 0}

    async def fake_accept(guild_id, proposal_id, accepter_id):
        calls["n"] += 1
        await __import__("asyncio").sleep(0)
        assert proposal_id == "tok-1"
        assert accepter_id == 2
        return "accepted", 1700000000, True

    async def fake_stats(guild_id, user_id, display_name):
        return None

    monkeypatch.setattr(
        "storage.marriage_store.marriage_store.accept_proposal",
        fake_accept)
    monkeypatch.setattr(
        "services.social.proposal._get_or_create_stats", fake_stats)

    interaction = SimpleNamespace(
        user=SimpleNamespace(id=2),
        response=SimpleNamespace(
            send_message=AsyncMock(), edit_message=AsyncMock(),
            is_done=lambda: False,
        ),
        guild_id=1, channel=None, client=None,
    )
    await accept.callback(interaction)
    await accept.callback(interaction)  # повторный клик
    assert calls["n"] == 1
    assert view.state == "accepted"


# ---------------------------------------------------------------------------
# Divorce
# ---------------------------------------------------------------------------


def test_divorce_confirm_has_buttons():
    view = build_divorce_view(_member(1, "A"), 2)
    labels = [b["label"] for b in _buttons(view)]
    assert labels == ["Подтвердить развод", "Отмена"]
    assert "<@2>" in _all_texts(view)


def test_divorce_final_states_no_buttons():
    for state in ("done", "cancelled", "changed"):
        view = build_divorce_view(_member(1, "A"), 2, state=state)
        assert _buttons(view) == []


@pytest.mark.asyncio
async def test_divorce_confirm_calls_try_divorce(monkeypatch):
    view = build_divorce_view(_member(1, "A"), 2)
    confirm = next(b for b in view.walk_children()
                   if isinstance(b, discord.ui.Button)
                   and b.label == "Подтвердить развод")

    store = SimpleNamespace(try_divorce=AsyncMock(return_value=True))
    monkeypatch.setattr(
        "services.social.divorce.player_stats_store", store)

    interaction = SimpleNamespace(
        user=SimpleNamespace(id=1),
        guild_id=1,
        response=SimpleNamespace(
            send_message=AsyncMock(), edit_message=AsyncMock(),
            is_done=lambda: False,
        ),
    )
    await confirm.callback(interaction)
    store.try_divorce.assert_awaited_once_with(1, 1, 2)
    assert view.state == "done"


@pytest.mark.asyncio
async def test_divorce_stale_state_reports_changed(monkeypatch):
    """Если состояние уже изменилось — честный 'changed', не успех."""
    view = build_divorce_view(_member(1, "A"), 2)
    confirm = next(b for b in view.walk_children()
                   if isinstance(b, discord.ui.Button)
                   and b.label == "Подтвердить развод")

    store = SimpleNamespace(try_divorce=AsyncMock(return_value=False))
    monkeypatch.setattr(
        "services.social.divorce.player_stats_store", store)

    interaction = SimpleNamespace(
        user=SimpleNamespace(id=1),
        guild_id=1,
        response=SimpleNamespace(
            send_message=AsyncMock(), edit_message=AsyncMock(),
            is_done=lambda: False,
        ),
    )
    await confirm.callback(interaction)
    assert view.state == "changed"


@pytest.mark.asyncio
async def test_divorce_foreign_user_cannot_confirm():
    view = build_divorce_view(_member(1, "A"), 2)
    confirm = next(b for b in view.walk_children()
                   if isinstance(b, discord.ui.Button)
                   and b.label == "Подтвердить развод")
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=999),
        response=SimpleNamespace(
            send_message=AsyncMock(), edit_message=AsyncMock(),
            is_done=lambda: False,
        ),
    )
    await confirm.callback(interaction)
    assert view.state == "confirm"


# ---------------------------------------------------------------------------
# Congrats / Marriages
# ---------------------------------------------------------------------------


def test_congrats_view():
    view = build_congrats_view(_member(7, "Именинник"))
    joined = _all_texts(view)
    assert "С днём рождения" in joined
    assert "<@7>" in joined


def test_marriages_empty():
    view = build_marriages_view([], invoker_id=1, guild_id=1)
    assert "нет действующих союзов" in _all_texts(view)


def test_marriages_list_and_pagination():
    from datetime import datetime
    entries = [
        {"user_a": i, "user_b": i + 100,
         "married_at": datetime(2026, 11, 9, tzinfo=UTC)}
        for i in range(10)
    ]
    view = build_marriages_view(entries, invoker_id=1, guild_id=1)
    joined = _all_texts(view)
    assert "Всего действующих браков:** 10" in joined
    assert "стр. 1/2" in joined
    assert "01 · <@0>" in joined and "<@100>" in joined
    assert "<@5>" not in joined
    labels = [b["label"] for b in _buttons(view)]
    assert labels == ["Назад", "Далее"]
    disabled = [b["disabled"] for b in _buttons(view)]
    assert disabled == [True, False]


def _marriages_entries(n: int = 10):
    from datetime import datetime
    return [
        {"user_a": i, "user_b": i + 100,
         "married_at": datetime(2026, 11, 9, tzinfo=UTC)}
        for i in range(n)
    ]


def _find_button(view, label: str):
    for child in view.walk_children():
        if isinstance(child, discord.ui.Button) and child.label == label:
            return child
    raise AssertionError(f"button {label!r} not found")


def _interaction(user_id: int):
    response = SimpleNamespace(
        edit_message=AsyncMock(),
        send_message=AsyncMock(),
        is_done=lambda: False,
    )
    return SimpleNamespace(user=SimpleNamespace(id=user_id), response=response)


@pytest.mark.asyncio
async def test_marriages_next_page():
    view = build_marriages_view(_marriages_entries(), invoker_id=1, guild_id=1)
    next_btn = _find_button(view, "Далее")

    interaction = _interaction(1)
    await next_btn.callback(interaction)

    interaction.response.edit_message.assert_awaited_once()
    kwargs = interaction.response.edit_message.await_args.kwargs
    new_view = kwargs["view"]
    assert isinstance(new_view, discord.ui.LayoutView)
    assert _find_button(new_view, "Назад") is not None
    assert _find_button(new_view, "Далее") is not None
    # баннеров больше нет — вложений не требуется
    assert "attachments" not in kwargs


@pytest.mark.asyncio
async def test_marriages_pages_and_bounds():
    view = build_marriages_view(_marriages_entries(), invoker_id=1, guild_id=1)

    async def go(page: int):
        interaction = _interaction(1)
        await view._go(interaction, page)
        interaction.response.edit_message.assert_awaited_once()
        return interaction.response.edit_message.await_args.kwargs["view"]

    def page_label(v) -> str:
        texts = [
            c.content for c in v.walk_children()
            if isinstance(c, discord.ui.TextDisplay)
        ]
        return next(t for t in texts if "стр." in t)

    v2 = await go(1)
    assert "стр. 2/2" in page_label(v2)
    assert _find_button(v2, "Далее").disabled is True
    assert _find_button(v2, "Назад").disabled is False

    interaction = _interaction(1)
    await _find_button(v2, "Назад").callback(interaction)
    v1 = interaction.response.edit_message.await_args.kwargs["view"]
    assert "стр. 1/2" in page_label(v1)
    assert _find_button(v1, "Назад").disabled is True

    assert "стр. 2/2" in page_label(await go(99))
    assert "стр. 1/2" in page_label(await go(-5))


@pytest.mark.asyncio
async def test_marriages_foreign_user_cannot_page():
    view = build_marriages_view(_marriages_entries(), invoker_id=1, guild_id=1)
    next_btn = _find_button(view, "Далее")

    interaction = _interaction(999)
    await next_btn.callback(interaction)

    interaction.response.send_message.assert_awaited_once()
    assert interaction.response.send_message.await_args.kwargs.get("ephemeral") is True
    interaction.response.edit_message.assert_not_awaited()
