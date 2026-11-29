"""BR Results 2.0: компактная публичная карточка итогов и
ephemeral-карточки результатов карт с персональной навигацией.

Покрывает: структуру CV2-карточки (победитель, медали, Separator),
Solo/Duo/Squad, лимиты Components V2, ephemeral-навигацию ◀ ▶ / Select,
persistent DynamicItem dispatch, архивные/старые турниры, read-only
гарантии и проверки доступа.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import discord
import pytest

from models.br_tournament import (
    BRFormat,
    BRTournament,
    BRTournamentFormation,
    BRTournamentPhase,
)
from storage.br_store import br_store
from views import br_results_view as brv
from views import br_view

# ---------------------------------------------------------------------------
# Фейки Discord
# ---------------------------------------------------------------------------


class FakeResponse:
    def __init__(self):
        self.messages = []
        self.edits = []
        self.deferred = False
        self.defer_kwargs = None

    def is_done(self):
        return self.deferred

    async def defer(self, **kwargs):
        if self.deferred:
            raise discord.InteractionResponded(self)
        self.deferred = True
        self.defer_kwargs = kwargs

    async def send_message(self, *args, **kwargs):
        self.messages.append((args, kwargs))

    async def edit_message(self, *args, **kwargs):
        self.edits.append((args, kwargs))


class FakeFollowup:
    def __init__(self, response):
        self._response = response

    async def send(self, *args, **kwargs):
        self._response.messages.append((args, kwargs))


class FakeGuild:
    def __init__(self, gid=1):
        self.id = gid


class FakeUser:
    def __init__(self, uid=999):
        self.id = uid
        self.display_name = f"User{uid}"
        self.name = f"user{uid}"


def _interaction(guild=None, user_id=999, data=None):
    resp = FakeResponse()
    return SimpleNamespace(
        user=FakeUser(user_id),
        guild=guild if guild is not None else FakeGuild(1),
        channel=None,
        response=resp,
        followup=FakeFollowup(resp),
        data=data or {},
    )


def _walk(view):
    for child in getattr(view, "children", []):
        yield child
        yield from _walk(child)


def _texts(view) -> str:
    return "\n".join(
        c.content for c in _walk(view)
        if isinstance(c, discord.ui.TextDisplay))


def _buttons(view):
    return [c for c in _walk(view) if isinstance(c, discord.ui.Button)]


def _selects(view):
    return [c for c in _walk(view) if isinstance(c, discord.ui.Select)]


def _containers(view):
    return [c for c in _walk(view) if isinstance(c, discord.ui.Container)]


# ---------------------------------------------------------------------------
# Турниры
# ---------------------------------------------------------------------------


def _published_tournament(fmt="squad", n_slots=5, maps=2, gid=1, cid=2,
                          tid="tid-1", is_test=True):
    """Опубликованный BR с полными результатами по всем картам."""
    t = BRTournament(
        id=tid, guild_id=gid, channel_id=cid,
        formation=BRTournamentFormation.RANDOM,
        format=BRFormat(fmt), map_count=maps,
        message_id=555, is_test=is_test)
    for i in range(n_slots * t.slot_size):
        ok, err = t.register_player(f"P{i}", 1000 + i)
        assert ok, err
    t.draw()
    if t.phase == BRTournamentPhase.DRAFT:
        t.begin_games()
    t.finish_games()
    for si in range(n_slots):
        for m in range(maps):
            # разные места на разных картах — победитель по сумме
            ok, err = t.set_result_entry(
                m, si, place=((si + m) % t.place_cap) + 1, kills=m + 1)
            assert ok, err
    t.phase = BRTournamentPhase.RESULTS
    t.results_published = True
    t.results_snapshot = t.calculate_final_results()
    return t


@pytest.fixture
def patched_store(monkeypatch):
    """br_store → активный + архивный турниры в памяти."""
    state = {"active": None, "history": []}

    def _get(gid, cid):
        t = state["active"]
        return t if t and t.guild_id == gid and t.channel_id == cid else None

    def _history():
        return list(state["history"])

    monkeypatch.setattr(br_store, "get", _get)
    monkeypatch.setattr(br_store, "get_any", _get)
    monkeypatch.setattr(br_store, "history", _history)
    monkeypatch.setattr(br_store, "set", lambda t: None)
    monkeypatch.setattr(br_view, "can_manage_br", lambda user, guild=None: True)
    return state


# ---------------------------------------------------------------------------
# Публичная карточка итогов
# ---------------------------------------------------------------------------


def test_public_card_structure(patched_store):
    t = _published_tournament(maps=3)
    view = brv.build_public_results_layout(t)
    assert isinstance(view, discord.ui.LayoutView)

    text = _texts(view)
    assert "BATTLE ROYALE CUP" in text
    assert "Турнир завершён" in text
    assert "ПОБЕДИТЕЛЬ ТУРНИРА" in text
    assert "Итоговая таблица" in text
    assert "K — убийства · B — Booyah" in text

    # native Separator — не текстовые линии
    seps = [c for c in _walk(view) if isinstance(c, discord.ui.Separator)]
    assert len(seps) >= 3
    assert "─────" not in text and "-----" not in text

    # победитель — заголовок ### и полные слова один раз
    results = t.calculate_final_results()
    wname = results[0]["name"]
    assert f"### {wname}" in text
    assert f"**{results[0]['total_points']}** очков" in text

    # таблица: медали топ-3, номера остальных, без inline-code номеров
    assert "🥇" in text and "🥈" in text and "🥉" in text
    assert "`1.`" not in text and "`01.`" not in text
    # все команды в таблице, не только топ
    assert text.count(" — **") >= len(results)

    # одна кнопка с persistent custom_id
    buttons = _buttons(view)
    assert len(buttons) == 1
    assert buttons[0].label == "Результаты по картам"
    assert buttons[0].custom_id == f"brmapres:1:2:{t.id}"


def test_public_card_no_top4_duplication(patched_store):
    """Места 2–4 не дублируются отдельными строками перед таблицей."""
    t = _published_tournament(maps=2)
    text = _texts(brv.build_public_results_layout(t))
    results = t.calculate_final_results()
    # имя победителя — один раз в блоке победителя + один раз в таблице
    wname = results[0]["name"]
    assert text.count(wname) == 2
    for r in results[1:4]:
        # имена 2–4 места встречаются только в таблице
        assert text.count(r["name"]) == 1


def test_public_card_solo_uses_player_names(patched_store):
    t = _published_tournament(fmt="solo", n_slots=12, maps=2)
    view = brv.build_public_results_layout(t)
    text = _texts(view)
    assert "12 игроков" in text
    results = t.calculate_final_results()
    assert results[0]["name"] in text
    # у solo нет строки состава победителя (имя = игрок)
    buttons = _buttons(view)
    assert buttons[0].custom_id.startswith("brmapres:")


def test_public_card_duo_squad(patched_store):
    duo = _published_tournament(fmt="duo", n_slots=5, maps=2)
    assert "5 пар" in _texts(brv.build_public_results_layout(duo))
    squad = _published_tournament(fmt="squad", n_slots=5, maps=2)
    assert "5 команд" in _texts(brv.build_public_results_layout(squad))


def test_public_card_escapes_mentions_and_markdown(patched_store):
    t = _published_tournament(maps=1)
    slot = t.teams[0]
    slot["name"] = "Evil <@123> @everyone **bold**"
    t.results_snapshot = t.calculate_final_results()
    text = _texts(brv.build_public_results_layout(t))
    assert "<@123>" not in text
    assert "@everyone" not in text
    # markdown-символы экранированы — «**bold**» не станет жирным
    assert "\\*\\*bold\\*\\*" in text or "**bold**" not in text


def test_public_card_many_players_fits_cv2_limits(patched_store):
    """48 solo-игроков × 10 карт: контейнеры не превышают лимит."""
    from utils.design.constants import MAX_COMPONENTS, MAX_CONTAINER_CHILDREN
    t = _published_tournament(fmt="solo", n_slots=48, maps=10)
    view = brv.build_public_results_layout(t)
    for c in _containers(view):
        assert len(c.children) <= MAX_CONTAINER_CHILDREN
    # общее число компонентов в пределах лимита
    total = sum(1 for _ in _walk(view))
    assert total <= MAX_COMPONENTS + 8  # walk считает и контейнеры


def test_public_card_empty_results(patched_store):
    # турнир без составов — calculate_final_results пуст
    t = BRTournament(
        id="tid-empty", guild_id=1, channel_id=2,
        formation=BRTournamentFormation.RANDOM,
        format=BRFormat.SQUAD, map_count=1,
        message_id=555, is_test=True)
    t.phase = BRTournamentPhase.RESULTS
    t.results_published = True
    view = brv.build_public_results_layout(t)
    assert "Нет данных" in _texts(view)


# ---------------------------------------------------------------------------
# Ephemeral-карточка карты
# ---------------------------------------------------------------------------


def test_map_card_first_map_structure(patched_store):
    t = _published_tournament(maps=3)
    view = brv.build_map_results_layout(t, 0)
    text = _texts(view)
    assert "Карта 1 из 3" in text
    assert "Победитель карты" in text
    assert "Результаты карты" in text
    # победитель — по placement (place==1), не по очкам
    placed, _ = brv._map_entries(t, 0)
    winner = next(r for r in placed if r["place"] == 1)
    assert winner["name"] in text
    assert "Booyah" in text

    buttons = _buttons(view)
    labels = [b.label for b in buttons]
    assert labels == ["◀", "Карта 1 из 3", "▶"]
    assert buttons[0].disabled and not buttons[2].disabled
    selects = _selects(view)
    assert len(selects) == 1
    assert selects[0].custom_id.startswith("brmapsel:")
    # все команды карты в таблице
    assert len(placed) + len(brv._map_entries(t, 0)[1]) == len(t.teams)


def test_map_card_last_map_next_disabled(patched_store):
    t = _published_tournament(maps=3)
    view = brv.build_map_results_layout(t, 2)
    buttons = _buttons(view)
    assert not buttons[0].disabled and buttons[2].disabled
    assert "Карта 3 из 3" in _texts(view)


def test_map_card_single_map_hides_nav(patched_store):
    t = _published_tournament(maps=1)
    view = brv.build_map_results_layout(t, 0)
    assert _buttons(view) == []
    assert _selects(view) == []
    assert "Карта 1 из 1" in _texts(view)


def test_map_card_ten_maps(patched_store):
    t = _published_tournament(maps=10)
    for mid in (0, 5, 9):
        view = brv.build_map_results_layout(t, mid)
        assert f"Карта {mid + 1} из 10" in _texts(view)
    # select — все 10 карт
    selects = _selects(brv.build_map_results_layout(t, 0))
    assert len(selects[0].options) == 10


def test_map_card_missing_results_status(patched_store):
    t = _published_tournament(maps=2)
    # удалить результат одного слота на карте 0
    slot = t.teams[0]
    stats = slot.get("stats") or {}
    stats.pop("map_0", None)
    stats.pop("bermuda", None)
    slot["stats"] = stats
    _, rest = brv._map_entries(t, 0)
    assert any(r["status"] == "нет данных" for r in rest)
    view = brv.build_map_results_layout(t, 0)
    assert "нет данных" in _texts(view)


def test_map_card_dns_status(patched_store):
    t = _published_tournament(maps=1)
    slot = t.teams[0]
    stats = slot.setdefault("stats", {})
    stats["map_0"] = {"place": None, "kills": 2, "dns": True}
    _, rest = brv._map_entries(t, 0)
    dns_rows = [r for r in rest if r["status"].startswith("не участвов")]
    assert dns_rows and dns_rows[0]["kills"] == 2


# ---------------------------------------------------------------------------
# Открытие ephemeral-карточки
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_open_map_results_defers_then_sends(patched_store):
    t = _published_tournament(maps=2)
    patched_store["active"] = t
    inter = _interaction(data={"custom_id": f"brmapres:1:2:{t.id}"})
    item = brv.BRMapResultsBtn(f"brmapres:1:2:{t.id}")
    await item.callback(inter)

    # ранний ACK: ephemeral + thinking до любых данных
    assert inter.response.defer_kwargs == {"ephemeral": True,
                                           "thinking": True}
    assert inter.response.deferred
    # ответ — followup с LayoutView, ephemeral, без mentions
    assert len(inter.response.messages) == 1
    _, kwargs = inter.response.messages[0]
    assert kwargs.get("ephemeral") is True
    assert isinstance(kwargs.get("view"), discord.ui.LayoutView)
    am = kwargs.get("allowed_mentions")
    assert am is not None and not (am.everyone or am.users or am.roles)
    assert "Карта 1 из 2" in _texts(kwargs["view"])


@pytest.mark.asyncio
async def test_open_map_results_unknown_tournament(patched_store):
    inter = _interaction(data={"custom_id": "brmapres:1:2:nope"})
    item = brv.BRMapResultsBtn("brmapres:1:2:nope")
    await item.callback(inter)
    assert inter.response.deferred
    assert any("не найден" in str(m[0][0]).lower()
               or "недоступн" in str(m[0][0]).lower()
               for m in inter.response.messages)


@pytest.mark.asyncio
async def test_open_map_results_guild_mismatch(patched_store):
    t = _published_tournament(maps=1)
    patched_store["active"] = t
    # interaction из другого guild — custom_id чужого сервера
    other = FakeGuild(999)
    inter = _interaction(guild=other,
                         data={"custom_id": f"brmapres:1:2:{t.id}"})
    item = brv.BRMapResultsBtn(f"brmapres:1:2:{t.id}")
    await item.callback(inter)
    assert not inter.response.messages or all(
        kwargs.get("view") is None for _, kwargs in inter.response.messages)


@pytest.mark.asyncio
async def test_open_map_results_test_tournament_non_org(patched_store,
                                                        monkeypatch):
    t = _published_tournament(maps=1, is_test=True)
    patched_store["active"] = t
    monkeypatch.setattr(br_view, "can_manage_br",
                        lambda user, guild=None: False)
    inter = _interaction(user_id=555,
                         data={"custom_id": f"brmapres:1:2:{t.id}"})
    item = brv.BRMapResultsBtn(f"brmapres:1:2:{t.id}")
    await item.callback(inter)
    texts = [str(m[0][0]) for m in inter.response.messages if m[0]]
    assert any("тестовый" in s for s in texts)


# ---------------------------------------------------------------------------
# Навигация по картам
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_nav_next_edits_same_message(patched_store):
    t = _published_tournament(maps=3)
    patched_store["active"] = t
    cid = f"brmapnav:1:2:{t.id}:0:1"
    inter = _interaction(data={"custom_id": cid})
    item = brv.BRMapNavBtn(cid)
    await item.callback(inter)

    # edit_message — не новое сообщение, не edit публичной карточки
    assert len(inter.response.edits) == 1
    view = inter.response.edits[0][1]["view"]
    assert isinstance(view, discord.ui.LayoutView)
    assert "Карта 2 из 3" in _texts(view)
    # кнопки обновились: теперь prev активна, next активна
    buttons = _buttons(view)
    assert not buttons[0].disabled and not buttons[2].disabled
    # custom_id навигации несут новую карту — глобального индекса нет
    assert ":1:1" in buttons[0].custom_id or buttons[0].custom_id.endswith(":-1")
    assert "brmapnav:1:2:" in buttons[2].custom_id


@pytest.mark.asyncio
async def test_nav_prev_from_last(patched_store):
    t = _published_tournament(maps=3)
    patched_store["active"] = t
    cid = f"brmapnav:1:2:{t.id}:2:-1"
    inter = _interaction(data={"custom_id": cid})
    await brv.BRMapNavBtn(cid).callback(inter)
    view = inter.response.edits[0][1]["view"]
    assert "Карта 2 из 3" in _texts(view)


@pytest.mark.asyncio
async def test_nav_clamps_out_of_range(patched_store):
    t = _published_tournament(maps=2)
    patched_store["active"] = t
    # delta +1 на последней карте не должен выйти за границы
    cid = f"brmapnav:1:2:{t.id}:1:1"
    inter = _interaction(data={"custom_id": cid})
    await brv.BRMapNavBtn(cid).callback(inter)
    view = inter.response.edits[0][1]["view"]
    assert "Карта 2 из 2" in _texts(view)


@pytest.mark.asyncio
async def test_select_jumps_to_map(patched_store):
    t = _published_tournament(maps=4)
    patched_store["active"] = t
    cid = f"brmapsel:1:2:{t.id}:0"
    data = {"custom_id": cid, "values": ["3"]}
    inter = _interaction(data=data)
    item = brv.BRMapSelBtn(cid, [])
    await item.callback(inter)
    view = inter.response.edits[0][1]["view"]
    assert "Карта 4 из 4" in _texts(view)


@pytest.mark.asyncio
async def test_two_users_independent_navigation(patched_store):
    """Пользователь A на карте 1, B на карте 3 — custom_id несёт
    позицию каждой ephemeral-карточки, глобального индекса нет."""
    t = _published_tournament(maps=3)
    patched_store["active"] = t
    # A жмёт «вперёд» с карты 0
    cid_a = f"brmapnav:1:2:{t.id}:0:1"
    inter_a = _interaction(user_id=111, data={"custom_id": cid_a})
    await brv.BRMapNavBtn(cid_a).callback(inter_a)
    view_a = inter_a.response.edits[0][1]["view"]
    assert "Карта 2 из 3" in _texts(view_a)
    # B жмёт «назад» с карты 2 — не зависит от A
    cid_b = f"brmapnav:1:2:{t.id}:2:-1"
    inter_b = _interaction(user_id=222, data={"custom_id": cid_b})
    await brv.BRMapNavBtn(cid_b).callback(inter_b)
    view_b = inter_b.response.edits[0][1]["view"]
    assert "Карта 2 из 3" in _texts(view_b)
    # состояние турнира не изменилось — view_page не тронут
    assert getattr(t, "view_page", -1) == -1


# ---------------------------------------------------------------------------
# Архив, старые турниры, read-only
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_archived_tournament_results(patched_store):
    """Турнир в истории (не активный) — кнопка продолжает работать."""
    old = _published_tournament(maps=2, tid="old-tid")
    patched_store["history"] = [old]
    # новый активный турнир в том же канале
    new = _published_tournament(maps=1, tid="new-tid")
    patched_store["active"] = new

    cid = "brmapres:1:2:old-tid"
    inter = _interaction(data={"custom_id": cid})
    await brv.BRMapResultsBtn(cid).callback(inter)
    view = inter.response.messages[0][1]["view"]
    assert "Карта 1 из 2" in _texts(view)  # карты СТАРОГО турнира


@pytest.mark.asyncio
async def test_viewing_does_not_write_store(patched_store):
    """Просмотр итогов и карт — строго read-only: ни set(), ни
    изменений results_snapshot/results_history."""
    t = _published_tournament(maps=3)
    patched_store["active"] = t
    snap_before = [dict(r) for r in t.results_snapshot]
    hist_before = len(t.results_history)

    sets = []
    monkeypatch_set = br_store.set
    br_store.set = lambda x: sets.append(x)
    try:
        cid = f"brmapres:1:2:{t.id}"
        inter = _interaction(data={"custom_id": cid})
        await brv.BRMapResultsBtn(cid).callback(inter)
        cid2 = f"brmapnav:1:2:{t.id}:0:1"
        inter2 = _interaction(data={"custom_id": cid2})
        await brv.BRMapNavBtn(cid2).callback(inter2)
    finally:
        br_store.set = monkeypatch_set

    assert sets == []
    assert t.results_snapshot == snap_before
    assert len(t.results_history) == hist_before


# ---------------------------------------------------------------------------
# Persistent dispatch / сериализация
# ---------------------------------------------------------------------------


def test_dynamic_item_templates_match():
    for cls, cid in (
        (brv.BRMapResultsBtn, "brmapres:1:2:abc-def"),
        (brv.BRMapNavBtn, "brmapnav:1:2:abc-def:0:-1"),
        (brv.BRMapNavBtn, "brmapnav:1:2:abc-def:9:1"),
        (brv.BRMapSelBtn, "brmapsel:1:2:abc-def:0"),
    ):
        rx = cls.__discord_ui_compiled_template__
        assert rx.fullmatch(cid), (cls.__name__, cid)
    # чужие custom_id не матчатся
    rx = brv.BRMapResultsBtn.__discord_ui_compiled_template__
    assert not rx.fullmatch("brmapres:1:2")
    assert not rx.fullmatch("br_rpage:1:2:tid:1")
    rx2 = brv.BRMapNavBtn.__discord_ui_compiled_template__
    assert not rx2.fullmatch("brmapnav:1:2:tid:0:x")


def test_dynamic_items_registered_in_bot():
    """bot.py регистрирует DynamicItem-шаблоны при setup_hook."""
    src = (Path(__file__).resolve().parents[1] / "bot.py").read_text(
        encoding="utf-8")
    assert "BRMapResultsBtn" in src
    assert "BRMapNavBtn" in src
    assert "BRMapSelBtn" in src
    assert "add_dynamic_items" in src


def test_legacy_custom_ids_still_registered():
    """BRCardView для RESULTS/COMPLETE по-прежнему содержит legacy
    кнопки (◀/Итоги/Мой слот/▶) — dispatch старых карточек жив."""
    t = _published_tournament(maps=2)
    view = br_view.BRCardView(t.guild_id, t.channel_id, t)
    cids = [b.custom_id for b in _buttons(view)]
    assert any(c.startswith("br_rpage:") for c in cids)
    assert any(c.startswith("br_rhome:") for c in cids)
    assert any(c.startswith("br_my_slot:") for c in cids)
