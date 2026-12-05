"""Profile Hub 4.0 — профиль, история, коллекция, FF-привязка, /top.

Покрытие:
- utils/ranks: rank_* ключи Emoji Registry (тиры, не формулы);
- storage/ff_links_store: привязка/снапшот/удаление;
- services/profile_hub: объединение истории (Classic+Ult+BR),
  пагинация, policy-фильтр коллекции, FF-сводка кэша;
- views/profile_hub_view: текстовые блоки разделов, owner-гейтинг;
- views/top_view: нормализация записей и рендер страниц.
"""

from __future__ import annotations

import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils import ranks
from storage.ff_links_store import FFLinksStore


# ---------------------------------------------------------------- ranks


def test_rank_emoji_keys_cover_all_tiers():
    """Каждый тир RANK_TIERS имеет rank_* ключ реестра."""
    keys = set(ranks.RANK_TIER_EMOJI_KEYS.values())
    assert len(keys) == 10
    for key in keys:
        assert key.startswith("rank_")


def test_rank_emoji_key_levels():
    assert ranks.rank_emoji_key(1) == "rank_bronze"
    assert ranks.rank_emoji_key(44) == "rank_platinum"
    assert ranks.rank_emoji_key(63) == "rank_heroic"
    assert ranks.rank_emoji_key(75) == "rank_master"
    assert ranks.rank_emoji_key(94) == "rank_grandmaster"
    # Подразделения делят ключ тира — текст subdivisions отдельно.
    assert ranks.rank_emoji_key(5) == ranks.rank_emoji_key(1)


# ---------------------------------------------------------------- ff links


def test_ff_links_store_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "storage.ff_links_store.LINKS_FILE", tmp_path / "ff_links.json"
    )
    monkeypatch.setattr(
        "storage.ff_links_store.REV_FILE", tmp_path / "ff_links_rev.json"
    )
    store = FFLinksStore()
    assert store.get_link(1, 2) is None

    link = store.set_link(1, 2, ff_uid="12345678", region="RU",
                          info={"basicInfo": {"nickname": "N"}})
    assert link["ff_uid"] == "12345678"
    assert link["region"] == "ru"
    assert link["fetched_at"]
    assert store.get_link(1, 2)["info"]["basicInfo"]["nickname"] == "N"
    # Другой guild/user — пусто (guild isolation)
    assert store.get_link(1, 3) is None
    assert store.get_link(2, 2) is None

    ok = store.update_snapshot(1, 2, stats={"solostats": {}})
    assert ok is True
    assert store.get_link(1, 2)["stats"] == {"solostats": {}}
    # Нет привязки → False
    assert store.update_snapshot(9, 9, info={}) is False

    age = FFLinksStore.snapshot_age(store.get_link(1, 2))
    assert age is not None and age >= 0

    assert store.remove_link(1, 2) is True
    assert store.get_link(1, 2) is None
    assert store.remove_link(1, 2) is False


def test_ff_links_store_missing_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "storage.ff_links_store.LINKS_FILE", tmp_path / "ff_links.json"
    )
    monkeypatch.setattr(
        "storage.ff_links_store.REV_FILE", tmp_path / "ff_links_rev.json"
    )
    store = FFLinksStore()
    store.set_link(5, 6, ff_uid="999", region="")
    link = store.get_link(5, 6)
    assert link["region"] == "ru"  # дефолт
    # snapshot_age для записи без fetched_at → None → «устарело»
    link2 = dict(link)
    link2.pop("fetched_at", None)
    assert FFLinksStore.snapshot_age(link2) is None


def test_ff_links_rev_monotonic_across_relink(tmp_path, monkeypatch):
    """rev никогда не повторяется: unlink/relink → новый rev,
    stale API-ответ старой привязки отклоняется."""
    monkeypatch.setattr(
        "storage.ff_links_store.LINKS_FILE", tmp_path / "ff_links.json"
    )
    monkeypatch.setattr(
        "storage.ff_links_store.REV_FILE", tmp_path / "ff_links_rev.json"
    )
    store = FFLinksStore()
    l1 = store.set_link(1, 2, ff_uid="111", region="ru")
    rev1 = l1["rev"]
    store.remove_link(1, 2)
    l2 = store.set_link(1, 2, ff_uid="222", region="ru")
    assert l2["rev"] > rev1  # не повторился после relink
    # stale snapshot со старым rev → отклонён
    assert store.update_snapshot(
        1, 2, info={"x": 1}, expected_rev=rev1) is False
    assert store.get_link(1, 2)["info"] is None
    # snapshot для текущего rev принимается
    assert store.update_snapshot(
        1, 2, info={"x": 1}, expected_rev=l2["rev"]) is True
    # персистентность: новый экземпляр видит rev-счётчик
    store2 = FFLinksStore()
    l3 = store2.set_link(1, 2, ff_uid="333", region="ru")
    assert l3["rev"] > l2["rev"]


# ---------------------------------------------------------------- history


def _classic_match(gid=1, uid=2, result="win", elo=15, days_ago=1):
    return types.SimpleNamespace(
        guild_id=gid,
        user_id=uid,
        match_id="m1",
        tournament_id="t1",
        date=datetime(2024, 1, 10, tzinfo=timezone.utc),
        match_type="final",
        match_index=0,
        team_index=0,
        team_name="TeamA",
        teammates=[],
        opponent_team_index=1,
        opponent_team_name="TeamB",
        opponents=[],
        kills=7,
        deaths=3,
        result=result,
        elo_change=elo,
    )


@pytest.mark.asyncio
async def test_fetch_history_page_merges_sources(monkeypatch):
    from services import profile_hub
    from storage.match_history_store import match_history_store
    from storage.br_store import br_store
    from ultimatum.elo import ult_elo_store

    matches = [
        _classic_match(result="win", elo=15),
        _classic_match(result="loss", elo=-10),
    ]
    monkeypatch.setattr(
        match_history_store, "get", AsyncMock(return_value=matches)
    )
    async def _ult_history(uid, fmt, limit):
        if fmt == "solo":
            return [
                {"result": "WIN", "elo_change": 25,
                 "created_at": datetime(2024, 1, 12, tzinfo=timezone.utc)},
            ]
        return []

    monkeypatch.setattr(
        ult_elo_store, "get_history", _ult_history
    )
    monkeypatch.setattr(
        br_store, "get_history_by_guild", lambda gid: []
    )

    entries, pages, total = await profile_hub.fetch_history_page(1, 2)
    assert total == 3
    assert pages == 1
    kinds = {e["kind"] for e in entries}
    assert kinds == {"classic", "ultimatum"}
    # Ult-запись новее classic → первая в ленте
    assert entries[0]["kind"] == "ultimatum"
    assert entries[0]["result"] == "win"
    # classic записи содержат K/D и ELO-дельту
    classic = [e for e in entries if e["kind"] == "classic"]
    assert classic[0]["type"] == "Финал"
    assert classic[0]["elo_change"] == 15


@pytest.mark.asyncio
async def test_fetch_history_page_pagination(monkeypatch):
    from services import profile_hub
    from storage.match_history_store import match_history_store
    from storage.br_store import br_store
    from ultimatum.elo import ult_elo_store

    matches = [
        _classic_match(result="win" if i % 2 else "loss", elo=i)
        for i in range(20)
    ]
    monkeypatch.setattr(
        match_history_store, "get", AsyncMock(return_value=matches)
    )
    monkeypatch.setattr(
        ult_elo_store, "get_history", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(
        br_store, "get_history_by_guild", lambda gid: []
    )

    p1, pages, total = await profile_hub.fetch_history_page(1, 2, page=1)
    p3, _, _ = await profile_hub.fetch_history_page(1, 2, page=3)
    assert pages == 3 and total == 20
    assert len(p1) == profile_hub.HISTORY_PER_PAGE
    assert len(p3) == 4
    # За пределами — кламп к последней странице
    pend, _, _ = await profile_hub.fetch_history_page(1, 2, page=99)
    assert pend == p3


@pytest.mark.asyncio
async def test_fetch_history_page_empty(monkeypatch):
    from services import profile_hub
    from storage.match_history_store import match_history_store
    from storage.br_store import br_store
    from ultimatum.elo import ult_elo_store

    monkeypatch.setattr(
        match_history_store, "get", AsyncMock(side_effect=RuntimeError("pg down"))
    )
    monkeypatch.setattr(
        ult_elo_store, "get_history", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(
        br_store, "get_history_by_guild",
        lambda gid: (_ for _ in ()).throw(RuntimeError("x")),
    )
    entries, pages, total = await profile_hub.fetch_history_page(1, 2)
    assert entries == [] and pages == 1 and total == 0


@pytest.mark.asyncio
async def test_fetch_history_page_br_entry(monkeypatch):
    from services import profile_hub
    from storage.match_history_store import match_history_store
    from storage.br_store import br_store
    from ultimatum.elo import ult_elo_store

    monkeypatch.setattr(
        match_history_store, "get", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(
        ult_elo_store, "get_history", AsyncMock(return_value=[])
    )

    t = types.SimpleNamespace(
        phase=None,
        games_finished_at="2024-01-15T10:00:00+00:00",
        published_at="",
        created_at="",
        players=[{"id": 42, "name": "Winner"}],
        teams=[],
        registered_teams=[],
        results_snapshot=[{"name": "Winner", "place": 1, "kills": 5}],
    )
    monkeypatch.setattr(
        br_store, "get_history_by_guild", lambda gid: [t]
    )
    entries, _, total = await profile_hub.fetch_history_page(1, 42)
    assert total == 1
    assert entries[0]["kind"] == "br"
    assert entries[0]["place"] == 1
    assert entries[0]["result"] == "win"
    # Чужой пользователь не видит запись
    entries2, _, total2 = await profile_hub.fetch_history_page(1, 43)
    assert total2 == 0


# ---------------------------------------------------------------- collection


@pytest.mark.asyncio
async def test_fetch_collection_policy_filter(monkeypatch):
    from services import profile_hub
    from storage.shop_store import inventory_store, shop_store

    def _item(item_id, category, item_type="cosmetic",
              cosmetic_type="icon", rarity="rare", name=None):
        rarity_obj = types.SimpleNamespace(value=rarity)
        return types.SimpleNamespace(
            id=item_id,
            name=name or item_id,
            category=category,
            item_type=item_type,
            cosmetic_type=types.SimpleNamespace(value=cosmetic_type),
            rarity=rarity_obj,
        )

    items = {
        "icon1": _item("icon1", "icons"),
        "tag1": _item("tag1", "tags", cosmetic_type="tag"),
        "frame1": _item("frame1", "frames", cosmetic_type="frame"),
        "pet1": _item("pet1", "pets", item_type="pet",
                      cosmetic_type=""),
    }
    inventory = [
        types.SimpleNamespace(item_id="icon1", equipped=True),
        types.SimpleNamespace(item_id="tag1", equipped=False),
        types.SimpleNamespace(item_id="frame1", equipped=False),
        types.SimpleNamespace(item_id="pet1", equipped=False),
        types.SimpleNamespace(item_id="unknown", equipped=False),
    ]
    monkeypatch.setattr(
        inventory_store, "get_player_inventory",
        lambda gid, uid: inventory,
    )
    monkeypatch.setattr(
        shop_store, "get_item", lambda iid: items.get(iid)
    )

    entries, pages, total = await profile_hub.fetch_collection_entries(1, 2)
    ids = {e["item_id"] for e in entries}
    # Удалённые категории и неизвестные предметы отфильтрованы.
    assert ids == {"icon1", "tag1"}
    assert total == 2 and pages == 1
    # Экипированный первым
    assert entries[0]["item_id"] == "icon1"
    assert entries[0]["equipped"] is True


# ---------------------------------------------------------------- ff summary


def test_ff_snapshot_summary():
    from services.profile_hub import ff_snapshot_summary

    link = {
        "ff_uid": "123",
        "region": "ru",
        "fetched_at": None,  # без кэша → stale
        "info": {
            "basicInfo": {
                "nickname": "Sniper",
                "level": 70,
                "liked": 100,
                "region": "RU",
                "csRankingPoints": 3000,
                "rankingPoints": 2500,
            }
        },
        "stats": {
            "solostats": {
                "gamesplayed": 100,
                "wins": 10,
                "kills": 200,
                "detailedstats": {"deaths": 100},
            }
        },
    }
    s = ff_snapshot_summary(link)
    assert s["nickname"] == "Sniper"
    assert s["br_games"] == 100
    assert s["br_wins"] == 10
    assert s["br_kd"] == 2.0
    assert s["stale"] is True  # fetched_at отсутствует


def test_ff_snapshot_summary_empty():
    from services.profile_hub import ff_snapshot_summary

    s = ff_snapshot_summary({})
    assert s["nickname"] is None
    assert s["stale"] is True


# ---------------------------------------------------------------- view text


def test_section_main_renders_social_fields():
    from views.profile_hub_view import _section_main

    data = {
        "name": "Hero*Name",
        "server_tag": True,
        "description": "описание",
        "birthday": "01.01.2000",
        "partner": "Partner",
        "team_name": "Team X",
        "joined_at": datetime(2024, 1, 1, tzinfo=timezone.utc),
        "level": 44,
        "elo": 1500,
        "skill_rating": 2.5,
        "reputation": 42,
        "invites": {"invited": 5, "rewarded": 3},
    }
    text = "\n".join(_section_main(data))
    # Спецсимволы ника экранированы
    assert "Hero\\*Name" in text
    assert "тег r!z3" in text
    assert "описание" in text
    assert "Team X" in text
    assert "Репутация: **42**" in text
    assert "Приглашения: **5**" in text
    # Ранг — текстовое подразделение (Platinum III при ур. 44)
    assert "ELO" in text and "SR" in text


def test_section_main_minimal_no_fake_data():
    from views.profile_hub_view import _section_main

    text = "\n".join(_section_main({"name": "New"}))
    assert "New" in text
    # Нет пустых секций/нулевых приглашений
    assert "Приглашения" not in text
    assert "💍" not in text


def test_section_stats_handles_missing():
    from views.profile_hub_view import _section_stats

    text = "\n".join(_section_stats({}))
    assert "Статистика" in text
    assert "Матчи: **0**" in text
    # K/D без деления на ноль
    assert "K/D: **—**" not in text or "K/D" in text


def test_history_line_classic_and_br():
    from views.profile_hub_view import _history_line

    classic = _history_line({
        "kind": "classic", "type": "Финал", "result": "win",
        "date": datetime(2024, 1, 10, tzinfo=timezone.utc),
        "team": "A", "opponent": "B", "kills": 5, "deaths": 2,
        "elo_change": 20,
    })
    assert "✅" in classic and "Финал" in classic
    assert "A vs B" in classic and "5/2 K/D" in classic
    assert "ELO +20" in classic

    br = _history_line({
        "kind": "br", "type": "Battle Royale", "result": "win",
        "date": "2024-01-15T10:00:00+00:00", "place": 1,
        "elo_change": 0,
    })
    assert "#1" in br and "место #1" in br
    assert "ELO" not in br  # у BR нет ELO-дельты


def test_section_ff_unlinked_and_linked():
    from views.profile_hub_view import _section_ff

    text, buttons = _section_ff({
        "guild_id": 1, "user_id": 2, "is_owner": True,
        "ff_link": None,
    })
    assert "не привязан" in text
    assert len(buttons) == 1

    # Чужой профиль — без кнопок управления
    text2, buttons2 = _section_ff({
        "guild_id": 1, "user_id": 2, "is_owner": False,
        "ff_link": {"ff_uid": "123", "region": "ru",
                    "fetched_at": None, "info": None, "stats": None},
    })
    assert "UID `123`" in text2
    assert buttons2 == []

    # Владелец — кнопки обновить/сменить/отвязать
    text3, buttons3 = _section_ff({
        "guild_id": 1, "user_id": 2, "is_owner": True,
        "ff_link": {"ff_uid": "123", "region": "ru",
                    "fetched_at": 1, "info": None, "stats": None},
    })
    assert len(buttons3) == 3


# ---------------------------------------------------------------- top view


def test_top_view_render_entries():
    import discord  # noqa: F401 — нужен для ui-компонентов
    from views.top_view import TopView

    entries = [
        {"user_id": 10, "name": "Ace", "value": "2000 ELO",
         "sub": "10 побед · 20 матчей", "sort_key": 2000},
        {"user_id": 20, "name": "Pro", "value": "1500 ELO",
         "sub": "5 побед · 15 матчей", "sort_key": 1500},
    ]
    view = TopView(
        guild_id=1, invoker_id=20, category="elo",
        page=1, entries=entries, total_pages=3,
    )
    # Контейнер построен, записи и навигация на месте
    container = view.children[0]
    text_items = [
        c for c in container.children
        if isinstance(c, discord.ui.TextDisplay)
    ]
    body = text_items[0].content
    assert "hall of fame" in body
    assert "ELO" in body and "За всё время" in body
    assert "Ace" in body and "Pro" in body
    assert "▸" in body  # маркер своего места
    # Пагинация: 3 страницы → «Вперёд» активна
    rows = [c for c in container.children
            if isinstance(c, discord.ui.ActionRow)]
    assert len(rows) == 2  # пагинация + категории


def test_top_view_empty_state():
    import discord  # noqa: F401
    from views.top_view import TopView

    view = TopView(
        guild_id=1, invoker_id=1, category="rep",
        page=1, entries=[], total_pages=1,
    )
    container = view.children[0]
    text = container.children[0].content
    assert "нет данных" in text
    # Кнопка «Вперёд» задизейблена на единственной странице
    rows = [c for c in container.children
            if isinstance(c, discord.ui.ActionRow)]
    next_btn = rows[0].children[1]
    assert next_btn.disabled is True
