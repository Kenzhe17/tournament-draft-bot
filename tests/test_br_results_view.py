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
    state = {"active": None, "history": [], "sets": []}

    def _get(gid, cid):
        t = state["active"]
        return t if t and t.guild_id == gid and t.channel_id == cid else None

    def _history():
        return list(state["history"])

    monkeypatch.setattr(br_store, "get", _get)
    monkeypatch.setattr(br_store, "get_any", _get)
    monkeypatch.setattr(br_store, "history", _history)
    monkeypatch.setattr(br_store, "set",
                        lambda t: state["sets"].append(t))
    monkeypatch.setattr(br_view, "can_manage_br",
                        lambda user, guild=None: True)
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
    # удалить результат одного слота на карте 0 — и в живой статистике,
    # и в замороженном снимке (snapshot — источник истины для
    # опубликованных турниров)
    slot = t.teams[0]
    stats = slot.get("stats") or {}
    stats.pop("map_0", None)
    stats.pop("bermuda", None)
    slot["stats"] = stats
    for r in t.results_snapshot:
        if r.get("slot_index") == 0:
            (r.get("map_stats") or {}).pop("map_0", None)
    _, rest = brv._map_entries(t, 0)
    assert any(r["status"] == "нет данных" for r in rest)
    view = brv.build_map_results_layout(t, 0)
    assert "нет данных" in _texts(view)


def test_map_card_dns_status(patched_store):
    t = _published_tournament(maps=1)
    # DNS фиксируется в опубликованном снимке — он источник истины
    t.results_snapshot[0]["map_stats"]["map_0"] = {
        "place": None, "kills": 2, "dns": True, "points": 0,
        "map": "bermuda"}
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
    # турнир не найден — ошибка без defer (нечего «думать»)
    assert not inter.response.deferred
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


# ---------------------------------------------------------------------------
# P0: legacy-кнопки br_rpage/br_rhome → ephemeral, без записи и edit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_legacy_rpage_opens_ephemeral_map(patched_store):
    """Старая стрелка ▶ на опубликованной карточке открывает
    ephemeral-карточку карты — публичное сообщение и view_page
    не меняются, br_store.set не вызывается."""
    t = _published_tournament(maps=3)
    patched_store["active"] = t
    vp = t.view_page
    inter = _interaction(data={"custom_id": f"br_rpage:1:2:{t.id}:1"})
    await br_view.ResultsPageButton(1, 2, t.id, 1).callback(inter)

    assert inter.response.edits == []          # публичная не тронута
    assert t.view_page == vp                    # состояние не пишется
    assert patched_store["sets"] == []          # store не записывался
    assert inter.response.deferred
    assert inter.response.defer_kwargs.get("ephemeral") is True
    _, kwargs = inter.response.messages[-1]
    assert kwargs.get("ephemeral") is True
    assert isinstance(kwargs.get("view"), discord.ui.LayoutView)
    assert "Карта 1 из 3" in _texts(kwargs["view"])


@pytest.mark.asyncio
async def test_legacy_rpage_prev_opens_last_map(patched_store):
    """◀ из сводки (view_page=-1) открывает последнюю карту —
    та же wrap-схема, что была у публичной пагинации."""
    t = _published_tournament(maps=3)
    patched_store["active"] = t
    inter = _interaction(data={"custom_id": f"br_rpage:1:2:{t.id}:-1"})
    await br_view.ResultsPageButton(1, 2, t.id, -1).callback(inter)
    view = inter.response.messages[-1][1]["view"]
    assert "Карта 3 из 3" in _texts(view)
    assert t.view_page == -1
    assert patched_store["sets"] == []


@pytest.mark.asyncio
async def test_legacy_rpage_respects_stored_view_page(patched_store):
    """Если у старого турнира view_page>=0 (сохранён до обновления),
    стрелка продолжает с этой позиции — read-only."""
    t = _published_tournament(maps=3)
    t.view_page = 1
    patched_store["active"] = t
    inter = _interaction(data={"custom_id": f"br_rpage:1:2:{t.id}:1"})
    await br_view.ResultsPageButton(1, 2, t.id, 1).callback(inter)
    view = inter.response.messages[-1][1]["view"]
    assert "Карта 3 из 3" in _texts(view)
    assert t.view_page == 1  # не перезаписан


@pytest.mark.asyncio
async def test_legacy_rhome_sends_private_summary(patched_store):
    """«Итоги» → ephemeral-карточка сводки BR Results 2.0 —
    публичная карточка не редактируется."""
    t = _published_tournament(maps=2)
    patched_store["active"] = t
    inter = _interaction(data={"custom_id": f"br_rhome:1:2:{t.id}"})
    await br_view.ResultsHomeButton(1, 2, t.id).callback(inter)

    assert inter.response.edits == []
    assert patched_store["sets"] == []
    _, kwargs = inter.response.messages[-1]
    assert kwargs.get("ephemeral") is True
    view = kwargs["view"]
    assert isinstance(view, discord.ui.LayoutView)
    text = _texts(view)
    assert "ПОБЕДИТЕЛЬ ТУРНИРА" in text
    assert "Итоговая таблица" in text


@pytest.mark.asyncio
async def test_legacy_buttons_wrong_guild_rejected(patched_store):
    """Поддельный custom_id чужого сервера не открывает результаты."""
    t = _published_tournament(maps=2)
    patched_store["active"] = t
    inter = _interaction(guild=FakeGuild(999),
                         data={"custom_id": f"br_rpage:1:2:{t.id}:1"})
    await br_view.ResultsPageButton(1, 2, t.id, 1).callback(inter)
    assert not any(kwargs.get("view") is not None
                   for _, kwargs in inter.response.messages)
    assert patched_store["sets"] == []


@pytest.mark.asyncio
async def test_legacy_buttons_archived_tournament(patched_store):
    """Legacy-кнопки работают и для архивного турнира после того,
    как в канале появился новый активный BR."""
    old = _published_tournament(maps=2, tid="old-tid")
    patched_store["history"] = [old]
    new = _published_tournament(maps=1, tid="new-tid")
    patched_store["active"] = new
    inter = _interaction(data={"custom_id": "br_rpage:1:2:old-tid:1"})
    await br_view.ResultsPageButton(1, 2, "old-tid", 1).callback(inter)
    view = inter.response.messages[-1][1]["view"]
    assert "Карта 1 из 2" in _texts(view)  # карты СТАРОГО турнира
    assert new.view_page == -1
    assert patched_store["sets"] == []


# ---------------------------------------------------------------------------
# P1: on_ready не перерисовывает архивные карточки массово
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_restore_active_cards_skips_archive(patched_store,
                                                  monkeypatch):
    """Startup-sync затрагивает только активные турниры: архивные
    карточки не редактируются, results_card_version не переписывается."""
    active = _published_tournament(maps=1, tid="act-tid")
    archived = _published_tournament(maps=1, tid="arc-tid")
    archived.results_card_version = 0
    patched_store["active"] = active
    patched_store["history"] = [archived]
    monkeypatch.setattr(br_store, "all", lambda: [active])

    synced, resumed = [], []

    async def _sync(t, client=None):
        synced.append(t.id)
        return True

    async def _resume(t, client=None):
        resumed.append(t.id)

    monkeypatch.setattr(br_view, "sync_public_card", _sync)
    monkeypatch.setattr(br_view, "resume_pending_publish", _resume)

    await br_view.restore_active_cards(client=None)

    assert synced == ["act-tid"]
    assert resumed == ["act-tid"]
    assert archived.results_card_version == 0
    assert archived.results_snapshot is not None  # снимок не тронут


# ---------------------------------------------------------------------------
# P1: историческая целостность очков по картам
# ---------------------------------------------------------------------------


def test_snapshot_freezes_map_points(patched_store):
    """Новые снимки содержат замороженные points на каждую карту."""
    from models.br_tournament import PLACE_POINTS
    t = _published_tournament(maps=2)
    for r in t.results_snapshot:
        for e in (r.get("map_stats") or {}).values():
            assert "points" in e
            expected = (0 if e["dns"] else
                        PLACE_POINTS.get(e["place"], 0) + e["kills"])
            assert e["points"] == expected


def test_map_entries_snapshot_points_immutable(patched_store, monkeypatch):
    """Изменение PLACE_POINTS не переписывает очки опубликованной
    карты — берутся замороженные points из results_snapshot."""
    t = _published_tournament(maps=1)
    snap_entry = t.results_snapshot[0]["map_stats"]["map_0"]
    frozen = snap_entry["points"]
    # «будущее» изменение таблицы очков
    monkeypatch.setattr(brv, "PLACE_POINTS",
                        {p: 9999 for p in range(1, 30)})
    placed, _ = brv._map_entries(t, 0)
    row = next(r for r in placed if r["place"] == snap_entry["place"])
    assert row["points"] == frozen
    assert row["points"] != 9999 + (snap_entry["kills"] or 0)


def test_map_entries_legacy_snapshot_fallback(patched_store):
    """Снимок без points (старые публикации) — совместимый read-only
    пересчёт PLACE_POINTS + kills, без перезаписи снимка."""
    from models.br_tournament import PLACE_POINTS
    t = _published_tournament(maps=1)
    for r in t.results_snapshot:
        for e in (r.get("map_stats") or {}).values():
            e.pop("points", None)
    placed, _ = brv._map_entries(t, 0)
    assert placed
    for r in placed:
        assert r["points"] == (PLACE_POINTS.get(r["place"], 0)
                               + (r["kills"] or 0))
    # сам снимок не изменился
    for r in t.results_snapshot:
        for e in (r.get("map_stats") or {}).values():
            assert "points" not in e


def test_map_entries_unpublished_uses_live_stats(patched_store):
    """Турнир до публикации (без снимка) — points из текущих
    результатов карты по PLACE_POINTS."""
    from models.br_tournament import PLACE_POINTS
    t = _published_tournament(maps=1)
    t.results_snapshot = None
    t.publish_pending = None
    t.results_published = False
    t.phase = BRTournamentPhase.PLAYING
    placed, _ = brv._map_entries(t, 0)
    assert placed
    for r in placed:
        assert r["points"] == (PLACE_POINTS.get(r["place"], 0)
                               + (r["kills"] or 0))


# ---------------------------------------------------------------------------
# P2: плюрализация очков и убийств
# ---------------------------------------------------------------------------


def test_plural_rules():
    p = brv._plural
    assert p(1, "очко", "очка", "очков") == "очко"
    assert p(2, "очко", "очка", "очков") == "очка"
    assert p(4, "очко", "очка", "очков") == "очка"
    assert p(5, "очко", "очка", "очков") == "очков"
    assert p(11, "очко", "очка", "очков") == "очков"
    assert p(12, "очко", "очка", "очков") == "очков"
    assert p(21, "очко", "очка", "очков") == "очко"
    assert p(22, "очко", "очка", "очков") == "очка"
    assert p(25, "очко", "очка", "очков") == "очков"
    k = lambda n: p(n, "убийство", "убийства", "убийств")
    assert k(1) == "убийство" and k(2) == "убийства"
    assert k(5) == "убийств" and k(21) == "убийство"


def test_winner_block_uses_pluralized_words(patched_store):
    """Блоки победителя используют 1 очко / 2 очка / 5 очков и
    1 убийство / 2 убийства / 5 убийств."""
    import re
    t = _published_tournament(maps=1)  # у победителя kills=1
    text = _texts(brv.build_public_results_layout(t))
    assert re.search(r"\*\*\d+\*\* (очко|очка|очков)", text)
    map_text = _texts(brv.build_map_results_layout(t, 0))
    assert "1 убийство" in map_text


# ---------------------------------------------------------------------------
# Persistent dispatch — реальный механизм discord.py (from_custom_id)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dynamic_item_from_custom_id_roundtrip(patched_store):
    """Полный путь dispatch: template.fullmatch → from_custom_id →
    callback → ephemeral-карточка. Так discord.py восстанавливает
    DynamicItem после рестарта."""
    t = _published_tournament(maps=2)
    patched_store["active"] = t

    cid = f"brmapres:1:2:{t.id}"
    rx = brv.BRMapResultsBtn.__discord_ui_compiled_template__
    match = rx.fullmatch(cid)
    assert match is not None
    inter = _interaction(data={"custom_id": cid})
    btn = await brv.BRMapResultsBtn.from_custom_id(
        inter, SimpleNamespace(custom_id=cid), match)
    await btn.callback(inter)
    view = inter.response.messages[-1][1]["view"]
    assert "Карта 1 из 2" in _texts(view)

    # навигация — тот же roundtrip
    ncid = f"brmapnav:1:2:{t.id}:0:1"
    nmatch = brv.BRMapNavBtn.__discord_ui_compiled_template__.fullmatch(ncid)
    assert nmatch is not None
    inter2 = _interaction(data={"custom_id": ncid})
    nav = await brv.BRMapNavBtn.from_custom_id(
        inter2, SimpleNamespace(custom_id=ncid), nmatch)
    await nav.callback(inter2)
    assert "Карта 2 из 2" in _texts(inter2.response.edits[0][1]["view"])

    # select — roundtrip с восстановлением options из турнира
    scid = f"brmapsel:1:2:{t.id}:0"
    smatch = brv.BRMapSelBtn.__discord_ui_compiled_template__.fullmatch(scid)
    assert smatch is not None
    inter3 = _interaction(data={"custom_id": scid, "values": ["1"]})
    sel = await brv.BRMapSelBtn.from_custom_id(
        inter3, SimpleNamespace(custom_id=scid), smatch)
    assert len(sel.item.options) == 2
    await sel.callback(inter3)
    assert "Карта 2 из 2" in _texts(inter3.response.edits[0][1]["view"])
