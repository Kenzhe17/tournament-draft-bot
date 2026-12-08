"""Регрессии CV2-профиля игрока 3.0 (/player profile).

- Нативный LayoutView без PNG/Embed; ник — единственный заголовок.
- Аватар через Section + Thumbnail; ELO — главный показатель.
- XP-полоса из 10 сегментов; два разделителя; одна кнопка
  «Подробная статистика» (persistent profstats:<gid>:<uid>).
- Персональный блок — только заполненные поля.
- Никаких ping-упоминаний; экранирование ника/описания.
"""

from __future__ import annotations

import re
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.player_stats import PlayerStats
from services import profile_card
from storage.match_history_store import match_history_store
from storage.player_stats_store import player_stats_store
from storage.shop_store import inventory_store
from storage.user_balance_store import user_balance_store
from views import profile_view
from views.profile_view import (
    ProfileStatsButton,
    _xp_bar,
    build_profile_layout,
    build_profile_stats_layout,
)

# ---------------------------------------------------------------- helpers


def _guild(spouse_member=None):
    members = {}
    if spouse_member is not None:
        members[spouse_member.id] = spouse_member
    return types.SimpleNamespace(
        id=1,
        get_member=lambda uid: members.get(uid),
        fetch_member=AsyncMock(return_value=None),
    )


def _user(user_id=42, name="Player", avatar_url="https://cdn.discordapp.com/avatars/42/a.png"):
    avatar = types.SimpleNamespace(url=avatar_url) if avatar_url else None
    return types.SimpleNamespace(
        id=user_id,
        display_name=name,
        display_avatar=avatar,
        mention=f"<@{user_id}>",
    )


def _stub_stores(monkeypatch, stats, *, balance=0, items=(), history=()):
    monkeypatch.setattr(
        player_stats_store, "get", AsyncMock(return_value=stats)
    )
    monkeypatch.setattr(
        player_stats_store, "update", AsyncMock()
    )
    monkeypatch.setattr(
        match_history_store,
        "get_user_history",
        AsyncMock(return_value=list(history)),
    )
    monkeypatch.setattr(
        user_balance_store, "get_balance", AsyncMock(return_value=balance)
    )
    monkeypatch.setattr(
        inventory_store,
        "get_player_inventory",
        lambda guild_id, user_id: list(items),
    )
    import ultimatum.elo as ue

    monkeypatch.setattr(
        ue.ult_elo_store, "get_rating", AsyncMock(return_value=None)
    )


def _all_texts(components) -> list[str]:
    """Все TextDisplay.content из to_components() рекурсивно."""
    out = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == 10 and "content" in node:
                out.append(node["content"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(components)
    return out


def _find_sections(components):
    found = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == 9:
                found.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(components)
    return found


def _find_buttons(components):
    found = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == 2:
                found.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(components)
    return found


def _find_separators(components):
    found = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == 14:
                found.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(components)
    return found


def _joined(view) -> str:
    return "\n".join(_all_texts(view.to_components()))


# ---------------------------------------------------------------- tests


@pytest.mark.asyncio
async def test_zero_match_profile_compact(monkeypatch):
    """Новый игрок: нули, нет заглушек, нет пустых персональных полей."""
    stats = PlayerStats(guild_id=1, user_id=42, name="Player", elo=1000)
    _stub_stores(monkeypatch, stats)

    view = await build_profile_layout(_guild(), _user())
    texts = _all_texts(view.to_components())
    joined = "\n".join(texts)

    # ник — заголовок DesignView (> ### Player), без «ПРОФИЛЬ —»
    assert texts[0].startswith("> ### Player")
    assert "ПРОФИЛЬ" not in joined
    assert "Не указано" not in joined
    assert "🎂" not in joined and "💍" not in joined
    assert "Ещё не играл" not in joined
    # ELO — главный показатель
    assert "**1 000 ELO**" in joined
    # матчей нет — строки статистики с нулями
    assert "0 матчей" in joined
    assert "0 побед" in joined or "0 победа" in joined
    assert "0 поражений" in joined


@pytest.mark.asyncio
async def test_full_stats_50_matches_new_format(monkeypatch):
    stats = PlayerStats(
        guild_id=1, user_id=42, name="Player", elo=1234,
        wins=30, finals=5, games=50,
        current_streak=3, best_win_streak=7, best_loss_streak=4,
        total_kills=300, total_deaths=200, best_match_kills=15,
        last_elo_change=-15, xp=120, level=4,
        reputation=5, birthday="01.01.1990", description="Люблю турики",
    )
    _stub_stores(monkeypatch, stats, balance=777, items=["sword"])

    view = await build_profile_layout(_guild(), _user())
    joined = _joined(view)

    # ранг+уровень одной строкой, ELO с дельтой
    assert "Уровень 4" in joined
    assert "**1 234 ELO** `−15`" in joined
    # XP-полоса: 120/250 → 5 сегментов
    assert "▰▰▰▰▰▱▱▱▱▱" in joined
    assert "120 / 250 XP" in joined
    # SR · K/D · WR одной строкой
    assert " SR · " in joined and " K/D · " in joined and "% WR" in joined
    # матчей/побед/поражений + AVG/Max
    assert "50 матчей" in joined
    assert "30 побед" in joined
    assert "20 поражений" in joined
    assert "6 AVG Kills · 15 Max Kills" in joined
    # текстовых линий-разделителей нет — только нативные Separator
    assert "─" not in joined
    # 3 Separator: линия под заголовком + 2 между блоками тела
    seps = _find_separators(view.to_components())
    assert len(seps) == 3
    assert all(s.get("divider") is True for s in seps)
    # экономика одной строкой
    assert "777" in joined and "5 REP" in joined
    # персональные данные
    assert "Люблю турики" in joined
    assert "🎂 01.01.1990" in joined


@pytest.mark.asyncio
async def test_avatar_right_and_special_chars(monkeypatch):
    stats = PlayerStats(guild_id=1, user_id=42, name="x", elo=1000)
    _stub_stores(monkeypatch, stats)

    user = _user(name="Kenzhe*_Test<@42>", avatar_url="https://cdn/x.png")
    view = await build_profile_layout(_guild(), user)
    comps = view.to_components()

    sections = _find_sections(comps)
    assert len(sections) == 1
    accessory = sections[0]["accessory"]
    assert accessory["type"] == 11             # Thumbnail
    assert accessory["media"]["url"] == "https://cdn/x.png"

    joined = _joined(view)
    assert "Kenzhe\\*\\_Test" in joined
    assert "\\<@42\\>" in joined
    assert not re.search(r"(?<!\\)<@", joined)


@pytest.mark.asyncio
async def test_avatar_fallback_and_long_nickname(monkeypatch):
    stats = PlayerStats(guild_id=1, user_id=42, name="x", elo=1000)
    _stub_stores(monkeypatch, stats)

    # Без аватара — без Section/Thumbnail, профиль не падает
    view = await build_profile_layout(_guild(), _user(avatar_url=None))
    comps = view.to_components()
    assert _find_sections(comps) == []
    assert "Player" in _joined(view)

    # Длинный ник — DesignView title обрезан до 80, текст не ломается
    long_name = "ОченьДлинныйНикнеймИгрокаКоторыйНеВлезаетВОбычноеПоле" * 2
    view2 = await build_profile_layout(_guild(), _user(name=long_name))
    assert "ELO" in _joined(view2)
    btns = _find_buttons(view2.to_components())
    assert btns and btns[0]["label"] == "Подробная статистика"


@pytest.mark.asyncio
async def test_no_empty_personal_fields(monkeypatch):
    """Пустые description/birthday/partner не выводятся вообще."""
    stats = PlayerStats(guild_id=1, user_id=42, name="P", elo=1000)
    _stub_stores(monkeypatch, stats)
    joined = _joined(await build_profile_layout(_guild(), _user()))
    for bad in ("Описание", "День рождения", "Супруг", "Не указано"):
        assert bad not in joined


@pytest.mark.asyncio
async def test_no_pings_anywhere(monkeypatch):
    stats = PlayerStats(
        guild_id=1, user_id=42, name="P", elo=1000, spouse_id=7,
        description="текст с <@1> и <#2>",
    )
    spouse = types.SimpleNamespace(id=7, display_name="Spouse<@9>")
    _stub_stores(monkeypatch, stats)

    guild = _guild(spouse_member=spouse)
    view = await build_profile_layout(guild, _user(name="P<@42>"))
    joined = _joined(view)

    assert not re.search(r"(?<!\\)<@", joined)
    assert not re.search(r"(?<!\\)<#", joined)
    assert "Spouse\\<@9\\>" in joined
    assert "💍 Spouse" in joined


@pytest.mark.asyncio
async def test_stats_button_custom_id_targets_profile_user(monkeypatch):
    """Кнопка кодирует guild_id и user_id ИСХОДНОГО профиля,
    а не нажавшего."""
    stats = PlayerStats(guild_id=1, user_id=99, name="Other", elo=1500,
                        wins=10, games=10)
    _stub_stores(monkeypatch, stats)

    view = await build_profile_layout(_guild(), _user(user_id=99, name="OtherPlayer"))
    buttons = _find_buttons(view.to_components())
    assert len(buttons) == 1
    assert buttons[0]["custom_id"] == "profstats:1:99"
    assert buttons[0]["label"] == "Подробная статистика"


@pytest.mark.asyncio
async def test_profile_stats_button_regex_and_persistence():
    """DynamicItem-шаблон ловит profstats:<gid>:<uid> и собирает
    ephemeral-ответ для игрока из сообщения."""
    rx = ProfileStatsButton.__discord_ui_compiled_template__
    assert rx is not None
    m = rx.fullmatch("profstats:1196165488565289012:1282609823367823392")
    assert m and m.group("gid") == "1196165488565289012"
    assert m.group("uid") == "1282609823367823392"
    assert rx.fullmatch("profstats:abc:1") is None


@pytest.mark.asyncio
async def test_detailed_stats_layout(monkeypatch):
    stats = PlayerStats(
        guild_id=1, user_id=42, name="Player", elo=1500,
        wins=30, finals=5, games=50,
        current_streak=-2, best_win_streak=7, best_loss_streak=4,
        total_kills=300, total_deaths=200, best_match_kills=15,
        xp=80, level=3,
    )
    _stub_stores(monkeypatch, stats)

    view = await build_profile_stats_layout(_guild(), _user())
    joined = _joined(view)

    assert "Матчи: 50 · Победы: 30 · Поражения: 20" in joined
    assert "Win Rate: 60%" in joined
    assert "▰▰▰▰▰▰▱▱▱▱" in joined          # WR-бар 60%
    assert "Убийства: 300 · Смерти: 200 · K/D: 1.5" in joined
    assert "AVG Kills: 6 · Max Kills: 15" in joined
    assert "Финалы: 5" in joined
    assert "Текущая серия: 2 поражения" in joined
    assert "Лучшая серия побед: 7 · Лучшая серия поражений: 4" in joined
    # нет кнопок в подробной карточке
    assert _find_buttons(view.to_components()) == []


@pytest.mark.asyncio
async def test_handle_profile_stats_shows_target_not_clicker(monkeypatch):
    """Клик по кнопке открывает статистику игрока ИЗ СООБЩЕНИЯ
    (user_id=99), даже если нажал другой пользователь."""
    stats = PlayerStats(guild_id=1, user_id=99, name="Target", elo=1600,
                        wins=10, games=10)
    _stub_stores(monkeypatch, stats)

    guild = _guild()
    target = _user(user_id=99, name="Target")
    guild.get_member = lambda uid: target if uid == 99 else None

    inter = types.SimpleNamespace(
        guild=guild,
        client=types.SimpleNamespace(get_guild=lambda gid: guild),
        response=types.SimpleNamespace(
            is_done=lambda: False,
            defer=AsyncMock(),
            send_message=AsyncMock(),
        ),
        followup=types.SimpleNamespace(send=AsyncMock()),
    )
    await profile_view.handle_profile_stats(inter, 1, 99)

    inter.response.defer.assert_awaited_once()
    assert inter.followup.send.await_count == 1
    kwargs = inter.followup.send.await_args.kwargs
    assert kwargs.get("ephemeral") is True
    # view — LayoutView подробной статистики цели
    sent_view = kwargs["view"]
    assert "Target" in _joined(sent_view) or "1600" in _joined(sent_view)


@pytest.mark.asyncio
async def test_handle_profile_stats_defers_before_network(monkeypatch):
    """ACK (defer ephemeral) выполняется ДО fetch_member/fetch_user —
    Discord даёт 3с на первый ответ, сетевые запросы медленные."""
    import asyncio as _aio

    stats = PlayerStats(guild_id=1, user_id=99, name="Target", elo=1600,
                        wins=10, games=10)
    _stub_stores(monkeypatch, stats)

    calls: list[str] = []

    guild = _guild()
    target = _user(user_id=99, name="Target")
    target.guild = guild  # Member-подобный объект

    async def slow_fetch(uid):
        calls.append("fetch_member")
        await _aio.sleep(0.05)   # имитация задержки Discord API
        return target

    guild.get_member = lambda uid: None
    guild.fetch_member = slow_fetch

    inter = types.SimpleNamespace(
        guild=guild,
        client=types.SimpleNamespace(get_guild=lambda gid: guild),
        response=types.SimpleNamespace(
            is_done=lambda: False,
            defer=AsyncMock(side_effect=lambda **kw: calls.append("defer")),
            send_message=AsyncMock(),
        ),
        followup=types.SimpleNamespace(
            send=AsyncMock(side_effect=lambda **kw: calls.append("followup"))),
    )
    await profile_view.handle_profile_stats(inter, 1, 99)

    assert calls[0] == "defer"               # ACK — первым
    assert calls.index("defer") < calls.index("fetch_member")
    assert calls[-1] == "followup"
    inter.followup.send.assert_awaited_once()
    assert inter.followup.send.await_args.kwargs.get("ephemeral") is True


@pytest.mark.asyncio
async def test_handle_profile_stats_global_user_no_stats_write(monkeypatch):
    """Игрок покинул сервер → fallback на глобальный Discord User.
    Просмотр чужой статистики НЕ должен перезаписывать
    PlayerStats.name глобальным display_name."""
    stats = PlayerStats(guild_id=1, user_id=99, name="GuildNick",
                        elo=1600, wins=10, games=10)
    _stub_stores(monkeypatch, stats)
    update_mock = player_stats_store.update

    guild = _guild()
    guild.fetch_member = AsyncMock(return_value=None)
    global_user = _user(user_id=99, name="GlobalName")
    # у глобального User нет .guild — имитация discord.User
    assert not hasattr(global_user, "guild")

    inter = types.SimpleNamespace(
        guild=guild,
        client=types.SimpleNamespace(
            get_guild=lambda gid: guild,
            fetch_user=AsyncMock(return_value=global_user),
        ),
        response=types.SimpleNamespace(
            is_done=lambda: False, defer=AsyncMock(), send_message=AsyncMock(),
        ),
        followup=types.SimpleNamespace(send=AsyncMock()),
    )
    await profile_view.handle_profile_stats(inter, 1, 99)

    inter.followup.send.assert_awaited_once()
    # stats.name не был синхронизирован с глобальным именем
    update_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_handle_profile_stats_unknown_user(monkeypatch):
    guild = _guild()
    inter = types.SimpleNamespace(
        guild=guild,
        client=types.SimpleNamespace(
            get_guild=lambda gid: guild,
            fetch_user=AsyncMock(side_effect=Exception("no user")),
        ),
        response=types.SimpleNamespace(
            is_done=lambda: False, send_message=AsyncMock(), defer=AsyncMock(),
        ),
        followup=types.SimpleNamespace(send=AsyncMock()),
    )
    guild.fetch_member = AsyncMock(return_value=None)
    await profile_view.handle_profile_stats(inter, 1, 555)
    inter.response.send_message.assert_awaited_once()
    assert "не найден" in inter.response.send_message.await_args.args[0].lower()


def test_xp_bar_zero_threshold_no_division():
    """xp_to_next_level=0 — без деления на ноль, полная полоса."""
    assert _xp_bar(0, 0) == "▰" * 10
    assert _xp_bar(100, 0) == "▰" * 10
    assert _xp_bar(0, 250) == "▱" * 10
    assert _xp_bar(250, 250) == "▰" * 10
    assert _xp_bar(125, 250) == "▰▰▰▰▰▱▱▱▱▱"
    assert _xp_bar(9999, 250) == "▰" * 10      # переполнение → 100%


@pytest.mark.asyncio
async def test_other_user_profile_compact(monkeypatch):
    """Профиль другого участника: его ник — заголовок, его данные."""
    stats = PlayerStats(
        guild_id=1, user_id=99, name="Other", elo=1500,
        wins=10, games=10, total_kills=50, total_deaths=40,
    )
    _stub_stores(monkeypatch, stats)

    other = _user(user_id=99, name="OtherPlayer")
    view = await build_profile_layout(_guild(), other)
    joined = _joined(view)

    assert "> ### OtherPlayer" in joined
    assert "**1 500 ELO**" in joined


@pytest.mark.asyncio
async def test_stats_survive_restart_roundtrip():
    """Данные профиля сериализуются/десериализуются без потерь."""
    stats = PlayerStats(
        guild_id=1, user_id=42, name="P", elo=1300, wins=3, games=5,
        current_streak=-2, best_win_streak=4, best_loss_streak=2,
        total_kills=40, total_deaths=30, best_match_kills=12,
        last_elo_change=25, xp=90, level=3, description="bio",
        reputation=2, birthday="02.02.1990", spouse_id=7,
    )
    restored = PlayerStats.from_dict(stats.to_dict())
    assert restored.wins == 3 and restored.games == 5
    assert restored.current_streak == -2
    assert restored.best_loss_streak == 2
    assert restored.description == "bio"
    assert restored.spouse_id == 7
    assert restored.xp == 90 and restored.level == 3


def test_collect_profile_data_keys(monkeypatch):
    """collect_profile_data отдаёт все поля, нужные виду."""
    import asyncio

    stats = PlayerStats(guild_id=1, user_id=42, name="P", elo=1000)
    _stub_stores(monkeypatch, stats)

    data = asyncio.run(
        profile_card.collect_profile_data(_guild(), _user())
    )
    for key in (
        "name", "description", "reputation", "partner", "birthday",
        "level", "rank_name", "xp", "xp_to_next_level", "elo",
        "last_elo_change", "skill_rating", "matches", "wins",
        "losses", "winrate", "kills", "deaths", "kd", "avg_kills",
        "max_kills", "finals", "current_streak", "best_win_streak",
        "best_loss_streak", "balance", "items",
    ):
        assert key in data, key


@pytest.mark.asyncio
async def test_profile_uses_latest_match_elo_delta_and_date(monkeypatch):
    from datetime import datetime

    stats = PlayerStats(guild_id=1, user_id=42, name="Player",
                        elo=1260, last_elo_change=999)
    # Store returns newest first; collect_profile_data reverses to chronology.
    history = [
        types.SimpleNamespace(elo_change=30, result="win",
                              date=datetime(2026, 12, 8)),
        types.SimpleNamespace(elo_change=-10, result="loss",
                              date=datetime(2026, 12, 7)),
    ]
    _stub_stores(monkeypatch, stats, history=history)

    view = await build_profile_layout(_guild(), _user())
    joined = _joined(view)
    assert "**1 260 ELO** `+30`" in joined
    assert "Последний матч : 08.12.2026" in joined
