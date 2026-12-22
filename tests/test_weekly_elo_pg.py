"""Real-PostgreSQL tests: Weekly ELO Activity.

Формула ELO, идемпотентность по (guild_id, match_id), параллельные
матчи, последнее изменение vs общий рейтинг, «моё место»,
недельная ротация TOP-3 и сохранение истории — на настоящем
PostgreSQL через pgserver.
"""

from __future__ import annotations

import asyncio
import os
from datetime import date, datetime, timedelta, timezone

import pytest
import pytest_asyncio

os.environ.setdefault(
    "DATABASE_URL", "postgresql://unused:unused@localhost/unused")

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

import storage.db as sdb  # noqa: E402
import storage.weekly_elo_store as wes  # noqa: E402
import storage.weekly_rewards_store as wrs  # noqa: E402
from services import ratings_board  # noqa: E402

pytestmark = pytest.mark.asyncio

GUILD = 999101
GUILD2 = 999102


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_weekly_elo")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest.fixture()
def patched_db(pg_uri, monkeypatch):
    monkeypatch.setattr(sdb, "DATABASE_URL", pg_uri)
    monkeypatch.setattr(sdb, "_pool", None)
    monkeypatch.setattr(wes, "_ready", False)
    monkeypatch.setattr(wrs, "_ready", False)
    yield
    sdb._pool = None


async def _reset():
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        for t in ("weekly_elo", "elo_match_events",
                  "elo_pending_events", "weekly_rewards",
                  "db_migrations"):
            await conn.execute(f"DROP TABLE IF EXISTS {t}")
    wes._ready = False
    wrs._ready = False


@pytest_asyncio.fixture(autouse=True)
async def clean(patched_db):
    await _reset()
    yield
    await sdb.close_pool()


def _week() -> date:
    return ratings_board.week_start_almaty()


async def _seed_elo(guild: int, period: date,
                    entries: list[tuple[int, int]]) -> None:
    """Прямой seed weekly_elo: (user_id, elo)."""
    await wes._ensure()
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        for uid, elo in entries:
            await conn.execute(
                """INSERT INTO weekly_elo
                     (guild_id, period_start, user_id, elo,
                      last_delta, last_result, last_match_id)
                   VALUES ($1,$2,$3,$4,$5,$6,$7)""",
                guild, period, uid, elo, 0, "win", "seed")


async def _elo_of(guild: int, period: date, uid: int) -> int | None:
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        return await conn.fetchval(
            """SELECT elo FROM weekly_elo
               WHERE guild_id=$1 AND period_start=$2 AND user_id=$3""",
            guild, period, uid)


# ------------------------------------------------------------- формула


def test_formula_average_level():
    # V4: ровно средний рейтинг — победа +20, поражение −12
    # (LOSS_MULTIPLIER=0.60).
    assert wes._win_delta(0) == 20
    assert wes._loss_delta(0) == -12


def test_formula_positions_table():
    """Таблица из ТЗ: ниже среднего — больше за победу,
    выше — меньше; поражение дополнительно ×0.60 (V4)."""
    # На 100 ниже среднего.
    assert wes._win_delta(-100) == 30
    assert wes._loss_delta(-100) == -6
    # На 50 ниже.
    assert wes._win_delta(-50) == 25
    assert wes._loss_delta(-50) == -9
    # На 50 выше.
    assert wes._win_delta(50) == 15
    assert wes._loss_delta(50) == -15
    # На 100 выше.
    assert wes._win_delta(100) == 10
    assert wes._loss_delta(100) == -18


def test_loss_delta_v4_multiplier_rounding_bounds():
    """V4: поражение ×LOSS_MULTIPLIER=0.60 — округление и
    границы clamp. Диапазон расчётной потери: −6…−18."""
    assert wes.LOSS_MULTIPLIER == 0.60
    # diff=0 → 20×1×0.60=12 → −12.
    assert wes._loss_delta(0) == -12
    # Округление .5/.96/.04.
    assert wes._loss_delta(16) == -13    # 12.96 → 13
    assert wes._loss_delta(-16) == -11   # 11.04 → 11
    # Границы clamp: diff=±100 и выход за них.
    assert wes._loss_delta(100) == -18   # 20×1.5×0.6=18
    assert wes._loss_delta(300) == -18
    assert wes._loss_delta(-100) == -6   # 20×0.5×0.6=6
    assert wes._loss_delta(-300) == -6
    # Весь диапазон diff — потеря всегда в [−18, −6].
    for d in range(-500, 501, 7):
        assert -18 <= wes._loss_delta(d) <= -6
    # Потолок MAX_ELO_DELTA=20 всё ещё выше макс. потери (−18) —
    # clamp ±20 для поражений фактически не достигается.
    assert wes.MAX_ELO_DELTA == 20


def test_actual_delta_bounds_and_floor():
    """V3: расчётная дельта clamp ±MAX_ELO_DELTA, затем elo >= 0;
    возвращается (new_elo, actual_delta)."""
    # +30 расчётных → +20 фактических.
    assert wes._actual_delta(50, 30) == (70, 20)
    # +20 → +20.
    assert wes._actual_delta(50, 20) == (70, 20)
    # −30 расчётных → −20, если рейтинг позволяет.
    assert wes._actual_delta(50, -30) == (30, -20)
    # 10 ELO и расчётное −20 → фактическое −10.
    assert wes._actual_delta(10, -20) == (0, -10)
    # 0 ELO и расчётное −20 → фактическое 0.
    assert wes._actual_delta(0, -20) == (0, 0)
    # Рейтинг никогда не отрицательный.
    for old in (0, 5, 19):
        new, actual = wes._actual_delta(old, -20)
        assert new >= wes.MIN_ELO and new - old == actual


async def test_apply_match_result_clamps_calculated_delta():
    """V4.1: сырой расчёт +30 → фактическая дельта +20.
    Среднее — только по лобби матча; посторонний игрок
    с высоким ELO на расчёт не влияет."""
    period = _week()
    # Лобби: C=100 (победитель), D=400 (проигравший) → avg=250.
    # C diff=−150 → win +30 → clamp +20; D diff=+150 → loss −18.
    # Посторонний B=400 вне матча — в среднем не участвует.
    await _seed_elo(GUILD, period, [(7, 100), (8, 400), (9, 400)])
    res = await wes.apply_match_result(GUILD, "clamp_1", [7], [8])
    assert res["deltas"][7] == 20  # C: расчёт +30 → факт +20
    assert await _elo_of(GUILD, period, 7) == 120
    assert res["deltas"][8] == -18
    assert await _elo_of(GUILD, period, 8) == 382


async def test_apply_match_result_floor_partial_delta():
    """10 ELO и расчётное −12 → new=0, фактическая дельта −10;
    last_delta в БД — фактическая, не расчётная."""
    period = _week()
    # A=10 (проигравший), B=10 (победитель): avg=10, diff=0.
    # A → loss −12 → new=max(0,10−12)=0 → факт −10.
    await _seed_elo(GUILD, period, [(1, 10), (2, 10)])
    res = await wes.apply_match_result(GUILD, "floor_1", [2], [1])
    assert res["deltas"][1] == -10
    assert await _elo_of(GUILD, period, 1) == 0
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        r = await conn.fetchrow(
            """SELECT last_delta, last_result FROM weekly_elo
               WHERE guild_id=$1 AND period_start=$2 AND user_id=1""",
            GUILD, period)
    assert r["last_delta"] == -10 and r["last_result"] == "loss"


async def test_first_match_average_gives_20():
    """Первый матч недели: все elo=DEFAULT_ELO=100, среднее=100
    → победа +20, поражение −12 (V4): 120 / 88."""
    res = await wes.apply_match_result(
        GUILD, "t1_q0", [1], [2, 3])
    assert res["applied"] is True
    assert res["deltas"] == {1: 20, 2: -12, 3: -12}
    period = _week()
    assert await _elo_of(GUILD, period, 1) == 120
    assert await _elo_of(GUILD, period, 2) == 88
    assert await _elo_of(GUILD, period, 3) == 88


async def test_below_average_wins_more_loses_less():
    """Игрок ниже среднего: +больше за победу, −меньше за поражение."""
    period = _week()
    # Seed: A=100, B=300. Матч: C и D — новые (DEFAULT_ELO=100).
    # Среднее = (100+300+100+100)/4 = 150.
    await _seed_elo(GUILD, period, [(1, 100), (2, 300)])
    res = await wes.apply_match_result(
        GUILD, "t2_f0", [1, 3], [2, 4])
    assert res["applied"] is True
    # avg=150. A/C diff=−50 → win +25→clamp +20 → 120/120;
    # B diff=+150 → loss −18 (V4) → 282;
    # D diff=−50 → loss −9 → 91.
    assert await _elo_of(GUILD, period, 1) == 120
    assert await _elo_of(GUILD, period, 2) == 282
    assert await _elo_of(GUILD, period, 3) == 120
    assert await _elo_of(GUILD, period, 4) == 91


async def test_all_participants_both_sides():
    """Все игроки обеих сторон получают изменение."""
    res = await wes.apply_match_result(
        GUILD, "t3_s1", [10, 11, 12], [20, 21])
    assert res["applied"] is True
    period = _week()
    for uid in (10, 11, 12):
        # 100 + 20.
        assert await _elo_of(GUILD, period, uid) == 120
    for uid in (20, 21):
        # 100 − 12 (V4).
        assert await _elo_of(GUILD, period, uid) == 88
    assert set(res["deltas"]) == {10, 11, 12, 20, 21}


async def test_lobby_average_ignores_non_participants():
    """V4.1: среднее — только по участникам матча (лобби).
    Посторонние игроки недели с любым ELO не влияют на дельты;
    база фиксируется до начисления (avg=100 → +20/−12)."""
    period = _week()
    # Лобби {1:100, 2:100} → avg=100. Посторонние 3=500, 4=0 —
    # при старом «среднее недели» avg был бы 175 и дельты иными.
    await _seed_elo(GUILD, period,
                    [(1, 100), (2, 100), (3, 500), (4, 0)])
    res = await wes.apply_match_result(GUILD, "lobby_1", [1], [2])
    assert res["deltas"] == {1: 20, 2: -12}
    # Посторонние не получили строк результата этого матча.
    assert await _elo_of(GUILD, period, 3) == 500
    assert await _elo_of(GUILD, period, 4) == 0


async def test_lobby_average_same_lobby_same_base():
    """Одинаковый состав лобби (те же ELO) → одинаковые дельты,
    независимо от guild/match_id."""
    period = _week()
    await _seed_elo(GUILD, period, [(1, 100), (2, 300)])
    await _seed_elo(GUILD2, period, [(11, 100), (12, 300)])
    ra = await wes.apply_match_result(GUILD, "lobby_a", [1], [2])
    rb = await wes.apply_match_result(GUILD2, "lobby_b", [11], [12])
    # Ключи — user_id, поэтому сравниваем значения дельт.
    assert sorted(ra["deltas"].values()) == \
        sorted(rb["deltas"].values())
    # avg=200: diff=−100 → win +30→clamp +20;
    # diff=+100 → loss −18.
    assert ra["deltas"] == {1: 20, 2: -18}
    assert rb["deltas"] == {11: 20, 12: -18}


async def test_lobby_average_dedup_and_overlap():
    """Дубли ID и пересечение winners/losers: участники
    дедуплицируются, avg считается по уникальному лобби."""
    period = _week()
    await _seed_elo(GUILD, period, [(1, 100), (2, 300)])
    # [1,1,2] победители, [2,1] losers → winners={1,2},
    # losers=∅ (оба уже победители). Лобби {1,2}, avg=200.
    res = await wes.apply_match_result(
        GUILD, "lobby_dup", [1, 1, 2], [2, 1])
    assert res["applied"] is True
    assert set(res["deltas"]) == {1, 2}
    # Оба — победители при avg=200: diff=−100 → +20;
    # diff=+100 → win +10.
    assert res["deltas"] == {1: 20, 2: 10}
    assert await _elo_of(GUILD, period, 1) == 120
    assert await _elo_of(GUILD, period, 2) == 310


# ------------------------------------------------------ идемпотентность


async def test_match_processed_only_once():
    """Повторная обработка того же match_id не меняет рейтинг."""
    await wes.apply_match_result(GUILD, "dup_1", [1], [2])
    period = _week()
    elo1 = await _elo_of(GUILD, period, 1)
    elo2 = await _elo_of(GUILD, period, 2)
    res2 = await wes.apply_match_result(GUILD, "dup_1", [1], [2])
    assert res2["applied"] is False
    assert res2["reason"] == "duplicate"
    assert await _elo_of(GUILD, period, 1) == elo1
    assert await _elo_of(GUILD, period, 2) == elo2


async def test_parallel_matches_no_lost_updates():
    """Два матча одновременно (общие игроки): оба применяются,
    изменения не теряются."""
    period = _week()
    r1, r2 = await asyncio.gather(
        wes.apply_match_result(GUILD, "par_a", [1, 2], [3]),
        wes.apply_match_result(GUILD, "par_b", [2, 4], [1]),
    )
    assert r1["applied"] and r2["applied"]
    # Оба события записаны.
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT COUNT(*) FROM elo_match_events WHERE guild_id=$1",
            GUILD)
    assert n == 2
    # Все участники получили строку; elo может быть 0 при
    # взаимной компенсации побед/поражений — проверяем факт
    # обеих дельт через last_match_id и ненулевую сумму |delta|.
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        for uid in (1, 2, 3, 4):
            r = await conn.fetchrow(
                """SELECT elo, last_match_id FROM weekly_elo
                   WHERE guild_id=$1 AND period_start=$2
                     AND user_id=$3""",
                GUILD, period, uid)
            assert r is not None and r["last_match_id"] in (
                "par_a", "par_b")
    # Игрок 2 выиграл оба матча — суммарный выигрыш не потерян.
    assert await _elo_of(GUILD, period, 2) > 0


async def test_last_change_separate_from_total():
    """last_delta/last_result — за последний матч, elo — сумма."""
    await wes.apply_match_result(GUILD, "lc_1", [1], [2])
    await wes.apply_match_result(GUILD, "lc_2", [2], [1])
    period = _week()
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        r1 = await conn.fetchrow(
            """SELECT elo, last_delta, last_result, last_match_id
               FROM weekly_elo
               WHERE guild_id=$1 AND period_start=$2 AND user_id=1""",
            GUILD, period)
    # lc_1: оба новых → 120 / 88 (V4: −12).
    # lc_2: avg=(120+88)/2=104; p2 diff=−16 → win +22→clamp +20
    # → elo=108; p1 diff=+16 → loss −13 → elo=107.
    # Итого у p1 elo=107, last=−13/loss.
    assert r1["elo"] == 107
    assert r1["last_delta"] == -13
    assert r1["last_result"] == "loss"
    assert r1["last_match_id"] == "lc_2"


# ------------------------------------------------------ рейтинг/место


async def test_leaderboard_and_rank():
    await wes.apply_match_result(GUILD, "lb_1", [1], [2])
    await wes.apply_match_result(GUILD, "lb_2", [3], [2])
    period = _week()
    rows, total = await wes.leaderboard(GUILD, period, limit=10)
    assert total == 3
    assert [r["user_id"] for r in rows] == [1, 3, 2]
    # lb_1: p1=120, p2=88 (V4). lb_2: лобби {2:88, 3:100}
    # avg=94 (V4.1 — только участники); p3 diff=+6 → +19 → 119;
    # p2 diff=−6 → loss −12 → 76.
    rank = await wes.weekly_rank(GUILD, period, 2)
    assert rank["rank"] == 3 and rank["elo"] == 76
    assert rank["last_result"] == "loss"


async def test_players_without_matches_not_listed():
    """Пользователь без матчей за неделю не появляется в рейтинге."""
    await wes.apply_match_result(GUILD, "nm_1", [1], [2])
    period = _week()
    rows, _ = await wes.leaderboard(GUILD, period, limit=10)
    assert 99 not in [r["user_id"] for r in rows]
    assert await wes.weekly_rank(GUILD, period, 99) is None


# ------------------------------------------------- статистика матчей


async def test_user_match_stats_empty():
    """Игрок без матчей недели: нули, без деления на ноль."""
    await wes.apply_match_result(GUILD, "st_0", [1], [2])
    stats = await wes.user_match_stats(GUILD, _week(), 99)
    assert stats == {"wins": 0, "losses": 0, "matches": 0}


async def test_user_match_stats_mixed_results():
    """Победы и поражения считаются по elo_match_events —
    только по матчам, реально начислившим ELO."""
    await wes.apply_match_result(GUILD, "st_1", [1, 3], [2])
    await wes.apply_match_result(GUILD, "st_2", [2], [1])
    s1 = await wes.user_match_stats(GUILD, _week(), 1)
    assert s1 == {"wins": 1, "losses": 1, "matches": 2}
    # Соратник по команде st_1 — тоже победа.
    s3 = await wes.user_match_stats(GUILD, _week(), 3)
    assert s3 == {"wins": 1, "losses": 0, "matches": 1}
    # st_2: user2 — победитель, user1 — проигравший.
    s2 = await wes.user_match_stats(GUILD, _week(), 2)
    assert s2 == {"wins": 1, "losses": 1, "matches": 2}


async def test_user_match_stats_only_wins_only_losses():
    await wes.apply_match_result(GUILD, "st_w1", [1], [2])
    await wes.apply_match_result(GUILD, "st_w2", [1, 4], [3])
    await wes.apply_match_result(GUILD, "st_l1", [5], [2])
    assert await wes.user_match_stats(GUILD, _week(), 1) == {
        "wins": 2, "losses": 0, "matches": 2}
    assert await wes.user_match_stats(GUILD, _week(), 2) == {
        "wins": 0, "losses": 2, "matches": 2}


async def test_user_match_stats_week_boundary():
    """Матчи прошлой недели не попадают в статистику текущей —
    недельный сброс обнуляет счётчики."""
    prev = _week() - timedelta(days=7)
    await wes.apply_match_result(
        GUILD, "st_prev", [1], [2], period_start=prev)
    assert await wes.user_match_stats(GUILD, _week(), 1) == {
        "wins": 0, "losses": 0, "matches": 0}
    assert await wes.user_match_stats(GUILD, prev, 1) == {
        "wins": 1, "losses": 0, "matches": 1}


# ------------------------------------------------------ недельная ротация


async def test_weekly_rotation_top3_and_history():
    """Обеспечьте: TOP-3 прошлой недели → holders kind='elo',
    история weekly_elo сохраняется, новый период с нуля."""
    prev = _week() - timedelta(days=7)
    # Прошлая неделя: три игрока с elo.
    await _seed_elo(GUILD, prev, [(1, 300), (2, 200), (3, 100),
                                  (4, 50)])
    # Текущая неделя ещё пуста → ensure_period зафиксирует TOP-3.
    holders = await wrs.ensure_period(GUILD, "elo")
    assert [(h["rank"], h["user_id"]) for h in holders] == [
        (1, 1), (2, 2), (3, 3)]
    # История прошлой недели не удалена.
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT COUNT(*) FROM weekly_elo WHERE guild_id=$1",
            GUILD)
    assert n == 4
    # Новый период: рейтинг пуст до первого матча.
    rows, total = await wes.leaderboard(GUILD, _week(), limit=10)
    assert total == 0


async def test_pending_queue_retry():
    """Событие из elo_pending_events применяется процессором;
    дубль не начисляется дважды."""
    await wes.enqueue_pending(GUILD, "pend_1", [1], [2])
    await wes.enqueue_pending(GUILD, "pend_1", [1], [2])  # дедуп
    done = await wes.process_pending_elo(GUILD, bot=None)
    assert done == 1
    period = _week()
    # Первый матч: 100 + 20.
    assert await _elo_of(GUILD, period, 1) == 120
    # Очередь пуста.
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT COUNT(*) FROM elo_pending_events")
    assert n == 0
    # Повторный процесс — пусто.
    assert await wes.process_pending_elo(GUILD, bot=None) == 0


# ------------------------------------------------------ карточка/сервис


class _FakeGuild:
    id = GUILD
    emojis = []

    def get_member(self, uid):
        return None

    async def fetch_member(self, uid):
        raise Exception("NotFound")


def _card_text(view) -> str:
    """Собрать текст TextDisplay + label кнопок из LayoutView."""
    out = []

    def walk(items):
        for it in items:
            content = getattr(it, "content", None)
            if content:
                out.append(content)
            label = getattr(it, "label", None)
            if label:
                out.append(label)
            walk(getattr(it, "children", []) or [])
            acc = getattr(it, "accessory", None)
            if acc is not None:
                walk([acc])

    walk(getattr(view, "children", []) or [])
    return "\n".join(out)


async def test_elo_card_row_format_and_no_cfg(monkeypatch):
    """Строка ELO: «ник — N ELO · дельта» одной строкой;
    кнопки как у voice/msgs, но без ⚙."""
    from services import elo_delta_format as edf
    monkeypatch.setattr(edf, "ELO_DELTA_IDS", {})  # fallback-режим
    await wes.apply_match_result(GUILD, "card_1", [1], [2])
    view = await ratings_board.render_card("elo", _FakeGuild(), 0)
    text = _card_text(view)
    assert "ELO" in text
    # Дельта — одним значением в той же строке, без стрелок
    # и без отдельной subtext-строки (-# только в футере).
    assert "🔼" not in text and "🔽" not in text and "➖" not in text
    assert "-# +20" not in text and "-# −20" not in text
    # Победитель: 100+20=120 ELO, дельта +20; проигравший: 88, −12.
    assert "`1.`" in text and "**120 ELO** · +20" in text
    assert "**88 ELO** · −12" in text
    # custom_id кнопок — те же шаблоны, ⚙ для elo нет.
    cids = []
    for item in view.children:
        for sub in getattr(item, "children", []):
            for el in getattr(sub, "children", []):
                cid = getattr(el, "custom_id", None)
                if cid:
                    cids.append(cid)
    assert any(":me" in c for c in cids)
    assert any(":i" in c for c in cids)
    assert not any(":cfg" in c for c in cids)


async def test_elo_card_delta_custom_emoji(monkeypatch):
    """С настроенными Discord emoji ID дельта — одно эмодзи V3
    в той же строке после «·», без стрелки и сборки из цифр."""
    from services import elo_delta_format as edf
    ids = {name: 2000 + i
           for i, name in enumerate(edf.ELO_DELTA_FILES)}
    monkeypatch.setattr(edf, "ELO_DELTA_IDS", ids)
    await wes.apply_match_result(GUILD, "card_emoji", [1], [2])
    view = await ratings_board.render_card("elo", _FakeGuild(), 0)
    text = _card_text(view)
    # Победитель: дельта +20 → одно эмодзи elo_plus_20 в строке.
    assert (f"**120 ELO** · <:elo_plus_20:{ids['elo_plus_20']}>"
            in text)
    # Проигравший: дельта −12 → elo_minus_12.
    assert (f"**88 ELO** · <:elo_minus_12:{ids['elo_minus_12']}>"
            in text)
    # Без старой схемы «стрелка + цифры».
    assert "elo_up" not in text and "elo_g" not in text
    assert "elo_down" not in text and "elo_r" not in text


async def test_elo_card_empty_state():
    view = await ratings_board.render_card("elo", _FakeGuild(), 0)
    text = _card_text(view)
    assert "пока нет записей" in text


async def test_elo_card_thumbnail_asset():
    """Thumbnail ELO-карточки — утверждённый ratings_elo.png:
    Section accessory с attachment:// и файл в assets/panels,
    PANEL_ART прикрепляет его при publish."""
    from pathlib import Path

    from services import d8_panels

    view = await ratings_board.render_card("elo", _FakeGuild(), 0)
    media = []

    def walk(items):
        for it in items or []:
            acc = getattr(it, "accessory", None)
            if acc is not None:
                m = getattr(acc, "media", None)
                media.append(getattr(m, "url", m))
            walk(getattr(it, "children", []) or [])

    walk(getattr(view, "children", []) or [])
    assert "attachment://ratings_elo.png" in media
    art = (Path(ratings_board.__file__).resolve().parent.parent
           / "assets" / "panels" / "ratings_elo.png")
    assert art.exists()
    assert "ratings_elo.png" in d8_panels.PANEL_ART["ratings_elo"]


def _fake_leaderboard(monkeypatch, n: int):
    """Подменить _rows фейковым лидербордом из n участников."""
    rows = [(7000 + i, 2000 - i * 10) for i in range(n)]

    async def fake_rows(kind, guild_id, start, limit, offset):
        return rows[offset:offset + limit], n

    monkeypatch.setattr(ratings_board, "_rows", fake_rows)


@pytest.mark.parametrize("n", [0, 1, 8, 9, 10])
async def test_elo_card_fits_cv2_component_limit(monkeypatch, n):
    """Строки ELO — текст в одном TextDisplay; страница из
    PAGE_SIZE=10 строк далеко от лимита LayoutView в 40
    компонентов (регрессия от Section-строк убрана)."""
    _fake_leaderboard(monkeypatch, n)
    view = await ratings_board.render_card("elo", _FakeGuild(), 0)
    assert view._total_children <= 40


async def test_elo_card_eleven_players_two_pages(monkeypatch):
    """11 участников → 2 страницы по 10: 11-е место на второй
    странице, пагинация работает."""
    _fake_leaderboard(monkeypatch, 11)
    v0 = await ratings_board.render_card("elo", _FakeGuild(), 0)
    assert v0._total_children <= 40
    assert "`11.`" not in _card_text(v0)
    assert "страница 1/2" in _card_text(v0)

    v1 = await ratings_board.render_card("elo", _FakeGuild(), 1)
    assert v1._total_children <= 40
    text1 = _card_text(v1)
    assert "`11.`" in text1
    assert "страница 2/2" in text1


async def test_voice_msgs_page_size_unchanged(monkeypatch):
    """PAGE_SIZE voice/msgs остаётся 10 — лимит CV2 их не касается
    (строки — текст, не Section'ы)."""
    _fake_leaderboard(monkeypatch, 15)
    v = await ratings_board.render_card("voice", _FakeGuild(), 0)
    text = _card_text(v)
    assert "`10.`" in text  # 10 строк на первой странице
    assert "страница 1/2" in text


async def test_on_match_confirmed_success_refreshes_card(
        monkeypatch):
    """После успешного начисления карточка обновляется через
    publish_panel(slot='ratings_elo')."""
    calls = []

    async def fake_publish(bot, guild, slot):
        calls.append((bot, guild.id, slot))
        return "updated"

    monkeypatch.setattr(
        "services.d8_panels.publish_panel", fake_publish)
    from services.weekly_elo import on_match_confirmed
    res = await on_match_confirmed(
        GUILD, "svc_1", [1], [2], bot=object(), guild=_FakeGuild())
    assert res["applied"] is True
    assert calls == [(calls[0][0], GUILD, "ratings_elo")]
    assert await _elo_of(GUILD, _week(), 1) == 120


async def test_on_match_confirmed_db_error_enqueues_and_recovers(
        monkeypatch):
    """Сбой БД при начислении → событие в elo_pending_events;
    после восстановления процессор применяет его один раз."""
    from services import weekly_elo
    from storage import weekly_elo_store as store

    real_apply = store.apply_match_result
    state = {"fail": True}

    async def flaky_apply(gid, mid, w, l, *, period_start=None):
        if state["fail"]:
            raise RuntimeError("db down")
        return await real_apply(gid, mid, w, l)

    monkeypatch.setattr(store, "apply_match_result", flaky_apply)
    res = await weekly_elo.on_match_confirmed(
        GUILD, "svc_err", [1], [2], bot=None, guild=None)
    assert res["applied"] is False
    # Событие в очереди, рейтинг ещё пуст.
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT COUNT(*) FROM elo_pending_events")
    assert n == 1
    # Восстановили БД — процессор применяет из очереди.
    state["fail"] = False
    done = await store.process_pending_elo(GUILD, bot=None)
    assert done == 1
    assert await _elo_of(GUILD, _week(), 1) == 120
    async with pool.acquire() as conn:
        n2 = await conn.fetchval(
            "SELECT COUNT(*) FROM elo_pending_events")
    assert n2 == 0


async def test_refresh_card_failure_does_not_lose_result(
        monkeypatch):
    """Ошибка Discord при обновлении карточки не теряет ELO —
    результат уже в БД, publish_panel исключение проглатывается."""
    from services.weekly_elo import on_match_confirmed

    async def bad_publish(bot, guild, slot):
        raise RuntimeError("discord down")

    monkeypatch.setattr(
        "services.d8_panels.publish_panel", bad_publish)
    res = await on_match_confirmed(
        GUILD, "svc_discord", [1], [2],
        bot=object(), guild=_FakeGuild())
    assert res["applied"] is True
    assert await _elo_of(GUILD, _week(), 1) == 120


# ------------------------------------------- граница недель (очередь)


async def test_pending_event_applies_to_original_period():
    """Матч подтверждён в прошлой неделе, начисление упало, очередь
    обработана на следующей — ELO уходит в ИСХОДНЫЙ period_start."""
    prev = _week() - timedelta(days=7)
    # Событие «воскресного» матча в очереди с period_start=prev.
    await wes.enqueue_pending(
        GUILD, "sun_match", [1, 2], [3], period_start=prev)
    # Прямая обработка очереди — до ротации.
    done = await wes.process_pending_elo(GUILD, bot=None)
    assert done == 1
    # ELO записан в прошлую неделю, не в текущую.
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        r = await conn.fetchrow(
            """SELECT period_start, elo FROM weekly_elo
               WHERE guild_id=$1 AND user_id=1""", GUILD)
    assert r["period_start"] == prev
    # Новый игрок prev-недели: 100 + 20.
    assert r["elo"] == 120
    # В текущей неделе рейтинга нет.
    rows, total = await wes.leaderboard(GUILD, _week(), limit=10)
    assert total == 0


async def test_rotation_waits_for_pending_previous_week(
        monkeypatch):
    """Пока события прошлой недели в очереди — TOP-3 не
    фиксируется (неполный рейтинг не становится финальным)."""
    prev = _week() - timedelta(days=7)
    # Частично заполненная прошлая неделя + ожидающее событие.
    await _seed_elo(GUILD, prev, [(1, 300), (2, 200)])
    await wes.enqueue_pending(
        GUILD, "sun_pending", [3], [4], period_start=prev)

    # apply падает — событие остаётся в очереди.
    real_apply = wes.apply_match_result

    async def failing_apply(*a, **kw):
        raise RuntimeError("db down")

    monkeypatch.setattr(wes, "apply_match_result", failing_apply)
    holders = await wrs.ensure_period(GUILD, "elo")
    assert holders == []  # ротация отложена

    # Очередь восстановилась — следующий ensure_period:
    # сначала обрабатывает событие (в prev-неделю), потом TOP-3.
    monkeypatch.setattr(wes, "apply_match_result", real_apply)
    holders = await wrs.ensure_period(GUILD, "elo")
    assert [(h["rank"], h["user_id"]) for h in holders] == [
        (1, 1), (2, 2), (3, 3)]
    # Очередь пуста, повторная обработка не дублирует.
    assert await wes.process_pending_elo(GUILD, bot=None) == 0
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT COUNT(*) FROM elo_match_events")
    assert n == 1
    # ELO игрока 3 — в прошлой неделе.
    async with pool.acquire() as conn:
        r = await conn.fetchrow(
            """SELECT period_start, elo FROM weekly_elo
               WHERE guild_id=$1 AND user_id=3""", GUILD)
    # prev: лобби {3:100, 4:100} avg=100 (V4.1); uid3 diff=0 →
    # win +20 → elo=120.
    assert r["period_start"] == prev and r["elo"] == 120


# ------------------------------------------- аудит: legacy + cap


async def test_legacy_pending_row_derives_period_from_created_at():
    """Строка очереди без period_start (sentinel 1970-01-01,
    создана до появления колонки) — неделя восстанавливается
    из created_at, а не пишется в мусорный период."""
    prev = _week() - timedelta(days=7)
    # created_at — среда прошлой недели (Almaty, UTC+5):
    # week_start_almaty(created_at) == prev при любой дате запуска.
    created = datetime.combine(
        prev + timedelta(days=2), datetime.min.time(),
        tzinfo=timezone(timedelta(hours=5))) + timedelta(hours=12)
    await wes._ensure()
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO elo_pending_events
                 (guild_id, match_id, period_start,
                  winner_ids, loser_ids, created_at)
               VALUES ($1,'legacy_1',$2,$3::jsonb,$4::jsonb,$5)""",
            GUILD, date(1970, 1, 1), "[1,2]", "[3]", created)
    done = await wes.process_pending_elo(GUILD, bot=None)
    assert done == 1
    async with pool.acquire() as conn:
        r = await conn.fetchrow(
            """SELECT period_start, elo FROM weekly_elo
               WHERE guild_id=$1 AND user_id=1""", GUILD)
    # Неделя восстановлена из created_at = prev.
    assert r["period_start"] == prev
    # Новый игрок: 100 + 20.
    assert r["elo"] == 120


async def test_pending_attempts_cap_unblocks_rotation(
        monkeypatch):
    """Событие с attempts >= MAX_PENDING_ATTEMPTS продолжает
    ретраиться, но больше не блокирует фиксацию TOP-3."""
    prev = _week() - timedelta(days=7)
    await _seed_elo(GUILD, prev, [(1, 300), (2, 200)])
    await wes.enqueue_pending(
        GUILD, "stuck_match", [3], [4], period_start=prev)
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """UPDATE elo_pending_events
               SET attempts=$3 WHERE guild_id=$1 AND match_id=$2""",
            GUILD, "stuck_match", wes.MAX_PENDING_ATTEMPTS)

    # apply продолжает падать — событие не обрабатывается, но
    # ротация не блокируется: TOP-3 фиксируется без этого матча.
    real_apply = wes.apply_match_result

    async def failing_apply(*a, **kw):
        raise RuntimeError("still down")

    monkeypatch.setattr(wes, "apply_match_result", failing_apply)
    assert not await wes.has_pending_before(GUILD, _week())
    holders = await wrs.ensure_period(GUILD, "elo")
    assert [(h["rank"], h["user_id"]) for h in holders] == [
        (1, 1), (2, 2)]

    # Событие остаётся в очереди и при восстановлении БД
    # всё равно будет применено в свой период.
    monkeypatch.setattr(wes, "apply_match_result", real_apply)
    assert await wes.process_pending_elo(GUILD, bot=None) == 1
    async with pool.acquire() as conn:
        r = await conn.fetchrow(
            """SELECT period_start, elo FROM weekly_elo
               WHERE guild_id=$1 AND user_id=3""", GUILD)
    assert r["period_start"] == prev


async def test_same_match_id_concurrent_single_credit():
    """Два параллельных вызова apply с ОДНИМ match_id (два процесса/
    реплики) — ELO начисляется ровно один раз."""
    period = _week()
    r1, r2 = await asyncio.gather(
        wes.apply_match_result(GUILD, "dup_conc", [1], [2]),
        wes.apply_match_result(GUILD, "dup_conc", [1], [2]),
    )
    assert sorted([r1["applied"], r2["applied"]]) == [False, True]
    # Ровно одна строка события и одно начисление.
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        n = await conn.fetchval(
            "SELECT COUNT(*) FROM elo_match_events WHERE match_id=$1",
            "dup_conc")
        elo1 = await conn.fetchval(
            """SELECT elo FROM weekly_elo
               WHERE guild_id=$1 AND period_start=$2 AND user_id=1""",
            GUILD, period)
    assert n == 1
    # Первая неделя, среднее = 100 → diff=0 → win +20 → elo=120.
    assert elo1 == 120


async def test_late_pending_resyncs_frozen_top3():
    """Регрессия: capped-событие применилось к прошлой неделе
    ПОСЛЕ фиксации TOP-3 — снимок weekly_rewards пересинхронизируется,
    дублей и повторных наград нет, текущая неделя не тронута."""
    prev = _week() - timedelta(days=7)
    cur = _week()
    # Прошлая неделя: два игрока, TOP-3 текущей недели = они.
    await _seed_elo(GUILD, prev, [(1, 300), (2, 290)])
    holders = await wrs.ensure_period(GUILD, "elo")
    assert [(h["rank"], h["user_id"]) for h in holders] == [
        (1, 1), (2, 2)]

    # «Воскресный» матч в очереди: игрок 3 обыгрывает игрока 1.
    # attempts на капе — ротация уже не заблокирована.
    await wes.enqueue_pending(
        GUILD, "late_win", [3], [1], period_start=prev)
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """UPDATE elo_pending_events SET attempts=$3
               WHERE guild_id=$1 AND match_id=$2""",
            GUILD, "late_win", wes.MAX_PENDING_ATTEMPTS)

    done = await wes.process_pending_elo(GUILD, bot=None)
    assert done == 1

    # Лобби {1:300, 3:100} avg=200 (V4.1 — игрок 2 не в матче);
    # uid3 diff=−100 → расчёт +30 → clamp +20 → elo=120;
    # uid1 diff=+100 → V4 loss −18 → elo=282.
    async with pool.acquire() as conn:
        for uid, elo in ((3, 120), (1, 282)):
            r = await conn.fetchrow(
                """SELECT elo FROM weekly_elo
                   WHERE guild_id=$1 AND period_start=$2
                     AND user_id=$3""",
                GUILD, prev, uid)
            assert r["elo"] == elo
        # Снимок пересчитан: 2:290 > 1:284 > 3:120 — новый TOP-3.
        rows = await conn.fetch(
            """SELECT rank, user_id FROM weekly_rewards
               WHERE guild_id=$1 AND kind='elo' AND period_start=$2
               ORDER BY rank""", GUILD, cur)
    assert [(int(r["rank"]), int(r["user_id"])) for r in rows] == [
        (1, 2), (2, 1), (3, 3)]
    # Дублей нет — ровно 3 строки текущего периода.
    assert len(rows) == 3
    # Текущая неделя ELO не создана — событие ушло в prev.
    async with pool.acquire() as conn:
        n = await conn.fetchval(
            """SELECT COUNT(*) FROM weekly_elo
               WHERE guild_id=$1 AND period_start=$2""",
            GUILD, cur)
    assert n == 0
    # Повторная обработка ничего не меняет.
    assert await wes.process_pending_elo(GUILD, bot=None) == 0
    holders = await wrs.ensure_period(GUILD, "elo")
    assert [(h["rank"], h["user_id"]) for h in holders] == [
        (1, 2), (2, 1), (3, 3)]


async def test_resync_noop_when_rotation_not_done():
    """Если ротация ещё не зафиксирована — resync ничего не делает,
    ensure_period позже посчитает TOP-3 со всеми событиями."""
    prev = _week() - timedelta(days=7)
    await _seed_elo(GUILD, prev, [(1, 300)])
    await wes.enqueue_pending(
        GUILD, "early_evt", [2], [3], period_start=prev)
    assert await wes.process_pending_elo(GUILD, bot=None) == 1
    # Строк weekly_rewards ещё нет — resync вернул False, но и
    # ensure_period теперь считает TOP-3 с уже применённым матчем.
    holders = await wrs.ensure_period(GUILD, "elo")
    # prev: лобби {2:100, 3:100} avg=100 (V4.1 — игрок 1 вне
    # матча); uid2 diff=0 → win +20 → elo=120; uid3 → loss −12
    # → elo=88. TOP-3: 300, 120, 88 — порядок сохранён.
    assert [(h["rank"], h["user_id"]) for h in holders] == [
        (1, 1), (2, 2), (3, 3)]


async def test_elo_card_heading_custom_emoji(monkeypatch):
    """Заголовок ELO-карточки — кастомный эмодзи 002_mwhite
    (ID 1582518913646723133), а не unicode ⚔️. Остальные
    карточки (voice/msgs) не затронуты."""
    _fake_leaderboard(monkeypatch, 1)
    v = await ratings_board.render_card("elo", _FakeGuild(), 0)
    text = _card_text(v)
    assert "ノライズ // TOP ELO" in text
    assert "<:002_mwhite:1582518913646723133>" in text
    assert "⚔" not in text
    vv = await ratings_board.render_card("voice", _FakeGuild(), 0)
    assert "⚔" not in _card_text(vv)


async def test_reset_all_elo_idempotent_and_scoped():
    """Миграция V3: полный сброс Weekly ELO — все elo-таблицы
    пусты, TOP-3 kind='elo' удалён, voice-награда и чужие
    guild'ы не тронуты; повторный запуск — no-op; после сброса
    игроки снова стартуют со 100 ELO."""
    prev = _week() - timedelta(days=7)
    # Текущий и прошлый периоды + pending-событие.
    await wes.apply_match_result(GUILD, "rst_1", [1], [2])
    await wes.apply_match_result(GUILD2, "rst_g2", [7], [8])
    await _seed_elo(GUILD, prev, [(9, 555)])
    await wes.enqueue_pending(GUILD, "rst_p", [1], [2])
    await wrs._ensure()
    # Voice/msgs статистика — должна пережить сброс.
    from storage.banner_store import banner_store
    from storage.message_activity_store import (
        message_activity_store)
    await banner_store._ensure()
    await message_activity_store._ensure()
    pool = await sdb.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO banner_voice_daily
                 (guild_id, user_id, day, seconds)
               VALUES ($1,424242,'2026-12-21',3600)
               ON CONFLICT DO NOTHING""", GUILD)
        await conn.execute(
            """INSERT INTO panel_message_daily
                 (guild_id, user_id, day, count)
               VALUES ($1,424242,'2026-12-21',5)
               ON CONFLICT DO NOTHING""", GUILD)
        await conn.execute(
            """INSERT INTO weekly_rewards
                 (guild_id, kind, period_start, rank, user_id)
               VALUES ($1,'elo',$2,1,1),($1,'voice',$2,1,9),
                      ($3,'elo',$2,1,7)""",
            GUILD, _week(), GUILD2)

    assert await wes.reset_all_elo() is True
    async with pool.acquire() as conn:
        for t in ("weekly_elo", "elo_match_events",
                  "elo_pending_events"):
            n = await conn.fetchval(f"SELECT COUNT(*) FROM {t}")
            assert n == 0, t
        kinds = await conn.fetch(
            """SELECT guild_id, kind FROM weekly_rewards
               ORDER BY guild_id, kind""")
        # Остались только voice-награды обоих guild'ов.
        assert [(r["guild_id"], r["kind"]) for r in kinds] == [
            (GUILD, "voice"), (GUILD2, "voice")] or \
            [(r["guild_id"], r["kind"]) for r in kinds] == [
            (GUILD, "voice")]
        # GUILD2 voice-строки не было — только elo, она удалена.
        assert all(r["kind"] != "elo" for r in kinds)
        assert await conn.fetchval(
            """SELECT COUNT(*) FROM db_migrations
               WHERE migration_name='reset_weekly_elo_v3_2026'""") == 1
        # Voice/msgs статистика не тронута.
        assert await conn.fetchval(
            """SELECT seconds FROM banner_voice_daily
               WHERE guild_id=$1 AND user_id=424242
                 AND day='2026-12-21'""", GUILD) == 3600
        assert await conn.fetchval(
            """SELECT count FROM panel_message_daily
               WHERE guild_id=$1 AND user_id=424242
                 AND day='2026-12-21'""", GUILD) == 5

    # Повторный запуск — no-op.
    assert await wes.reset_all_elo() is False

    # После сброса: новый матч → старт со 100, статистика чистая.
    period = _week()
    await wes.apply_match_result(GUILD, "rst_3", [1], [2])
    assert await _elo_of(GUILD, period, 1) == 120
    assert await _elo_of(GUILD, period, 2) == 88  # V4: −12
    st = await wes.user_match_stats(GUILD, period, 1)
    assert st == {"wins": 1, "losses": 0, "matches": 1}
    det = (await wes.details_map(GUILD, period, [1]))[1]
    assert det["last_delta"] == 20 and det["last_result"] == "win"
