"""Тесты музыкальной ротации активности бота (services/music_rotation).

Покрывают ТЗ: порядок 10 треков и переход 10→1, смену строк по
отметкам, восстановление после рестарта (UTC), повтор после ошибки
Discord без сброса позиции, отсутствие параллельных циклов.
Discord и сон инжектируются — тесты быстрые и детерминированные.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import music_rotation as mr


# ---------------------------------------------------------------------------
# Фейки
# ---------------------------------------------------------------------------

class FakeClock:
    def __init__(self, now: float = 1_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeBot:
    """Записывает change_presence; может падать заданное число раз."""

    def __init__(self, fail_times: int = 0):
        self.calls = []
        self.fail_times = fail_times

    async def change_presence(self, *, activity):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("discord unavailable")
        self.calls.append(activity)


class InstantSleep:
    """«Сон», мгновенно сдвигающий фейковые часы."""

    def __init__(self, clock: FakeClock):
        self.clock = clock

    async def __call__(self, seconds: float) -> None:
        self.clock.advance(seconds)
        await asyncio.sleep(0)


def make_service(tmp_path, bot=None, clock=None, playlist=None, **kw):
    clock = clock or FakeClock()
    bot = bot or FakeBot()
    playlist = playlist if playlist is not None else mr.DEFAULT_PLAYLIST
    svc = mr.MusicRotationService(
        bot,
        playlist=playlist,
        state_path=tmp_path / "state.json",
        clock=clock,
        enabled=True,
        update_interval=kw.pop("update_interval", 15.0),
        retry_interval=kw.pop("retry_interval", 30.0),
        sleep=InstantSleep(clock),
        **kw,
    )
    return svc, bot, clock


def tiny_playlist(n: int = 3, duration: float = 10.0) -> tuple[mr.Track, ...]:
    return tuple(
        mr.Track(f"Artist{i}", f"Song{i}", duration,
                 ((0.0, f"line-a{i}"), (0.5, f"line-b{i}")))
        for i in range(n)
    )


# ---------------------------------------------------------------------------
# Чистая логика: трек и строка
# ---------------------------------------------------------------------------

def test_first_track_starts_at_index_zero(tmp_path):
    svc, _bot, clock = make_service(tmp_path)
    state = svc._restore()
    assert state.track_index == 0
    assert state.track_started_at == clock.now
    idx, _t, elapsed, line_idx, line = svc._current(state)
    assert idx == 0 and elapsed == 0.0 and line_idx == 0


def test_default_playlist_has_10_fixed_tracks_in_order():
    assert len(mr.DEFAULT_PLAYLIST) == 10
    expected = [
        ("The Weeknd", "Blinding Lights"),
        ("The Neighbourhood", "Sweater Weather"),
        ("The Weeknd, Daft Punk", "Starboy"),
        ("Billie Eilish", "BIRDS OF A FEATHER"),
        ("Harry Styles", "As It Was"),
        ("Lady Gaga, Bruno Mars", "Die With A Smile"),
        ("Post Malone, Swae Lee", "Sunflower"),
        ("Arctic Monkeys", "I Wanna Be Yours"),
        ("Coldplay", "Yellow"),
        ("Imagine Dragons", "Believer"),
    ]
    assert [(t.artist, t.title) for t in mr.DEFAULT_PLAYLIST] == expected
    for t in mr.DEFAULT_PLAYLIST:
        assert t.duration > 0
        assert t.lines[0][0] == 0.0
        fracs = [f for f, _ in t.lines]
        assert fracs == sorted(fracs) and all(0 <= f < 1 for f in fracs)


def test_line_changes_at_markers_and_last_line_persists():
    track = mr.DEFAULT_PLAYLIST[0]  # Blinding Lights, 202s
    # Доли: 0.0 / 0.25 / 0.5 / 0.75
    cases = [
        (0.0, 0), (50.0, 0), (50.5, 1), (100.9, 1),
        (101.0, 2), (151.4, 2), (151.5, 3), (201.9, 3),
    ]
    for pos, expected_idx in cases:
        idx, _line = mr.track_line_at(track, pos)
        assert idx == expected_idx, f"pos={pos}"
    # После последней отметки — финальная фраза до конца трека.
    _i, last_line = mr.track_line_at(track, track.duration - 0.01)
    assert last_line == track.lines[-1][1]


def test_transition_through_all_tracks_and_wrap(tmp_path):
    """Полный проход по всем трекам + переход 10→1 по внутреннему
    таймеру (advance_position по UTC)."""
    svc, _bot, clock = make_service(tmp_path)
    state = svc._restore()
    seen = []
    # Проходим весь плейлист + завершаем переход на первую.
    for _ in range(len(mr.DEFAULT_PLAYLIST) * 2 + 1):
        idx, _t, _e, _li, _line = svc._current(state)
        seen.append(idx)
        # Прыгаем к концу текущего трека.
        track = mr.DEFAULT_PLAYLIST[idx]
        clock.advance(track.duration - _e + 0.01)
    # Порядок: 0..9,0..9,0 — фиксированный, без перемешивания.
    assert seen[:10] == list(range(10))
    assert seen[10:20] == list(range(10))
    assert seen[20] == 0


def test_no_skipped_tracks_on_long_downtime(tmp_path):
    """Долгий «простой» (несколько треков) — индекс проходит все
    песни по порядку, цикл не сбрасывается на 0."""
    svc, _bot, clock = make_service(tmp_path, playlist=tiny_playlist(4, 10.0))
    state = svc._restore()
    # +35 секунд = ровно 3.5 трека → должен быть трек 3, позиция 5.
    clock.advance(35.0)
    idx, _t, elapsed, _li, _line = svc._current(state)
    assert idx == 3 and elapsed == pytest.approx(5.0)


# ---------------------------------------------------------------------------
# Восстановление после рестарта
# ---------------------------------------------------------------------------

def test_very_long_downtime_stays_exact(tmp_path):
    """Простой длиннее 4 полных циклов плейлиста — позиция всё равно
    вычисляется точно (mod-cycle), а не «застревает» на середине."""
    playlist = tiny_playlist(2, 10.0)  # цикл = 20 сек
    svc, _bot, clock = make_service(tmp_path, playlist=playlist)
    state = svc._restore()
    # +205 секунд = 10 циклов + 5 сек → трек 0, позиция 5.
    clock.advance(205.0)
    idx, _t, elapsed, _li, _line = svc._current(state)
    assert idx == 0 and elapsed == pytest.approx(5.0)


def test_restart_restores_track_and_position(tmp_path):
    path = tmp_path / "state.json"
    clock = FakeClock()
    bot = FakeBot()
    playlist = tiny_playlist(3, 10.0)
    svc1 = mr.MusicRotationService(
        bot, playlist=playlist, state_path=path, clock=clock,
        enabled=True, sleep=InstantSleep(clock))
    state = svc1._restore()
    assert state.track_index == 0
    # «Прошло» 12 секунд: трек 0 кончился (10s), 2s внутри трека 1.
    clock.advance(12.0)
    svc1._current(state)  # фиксируем состояние в файл
    # «Рестарт»: новый сервис, те же часы и state-файл.
    svc2 = mr.MusicRotationService(
        FakeBot(), playlist=playlist, state_path=path, clock=clock,
        enabled=True, sleep=InstantSleep(clock))
    state2 = svc2._restore()
    idx, _t, elapsed, _li, _line = svc2._current(state2)
    assert idx == 1 and elapsed == pytest.approx(2.0)


def test_playlist_version_change_resets_to_first(tmp_path):
    path = tmp_path / "state.json"
    clock = FakeClock()
    p1 = tiny_playlist(2, 10.0)
    svc1 = mr.MusicRotationService(
        FakeBot(), playlist=p1, state_path=path, clock=clock,
        enabled=True, sleep=InstantSleep(clock))
    state = svc1._restore()
    clock.advance(15.0)  # уже второй трек
    svc1._current(state)
    # Другой плейлист → другая версия → рестарт с первой песни.
    p2 = tiny_playlist(2, 10.0) + (mr.Track("X", "Y", 5.0, ((0.0, "z"),)),)
    svc2 = mr.MusicRotationService(
        FakeBot(), playlist=p2, state_path=path, clock=clock,
        enabled=True, sleep=InstantSleep(clock))
    state2 = svc2._restore()
    assert state2.track_index == 0


def test_corrupt_state_file_starts_fresh(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{not json", encoding="utf-8")
    clock = FakeClock()
    svc = mr.MusicRotationService(
        FakeBot(), playlist=tiny_playlist(2), state_path=path,
        clock=clock, enabled=True, sleep=InstantSleep(clock))
    state = svc._restore()
    assert state.track_index == 0
    assert state.playlist_version == svc.version


# ---------------------------------------------------------------------------
# Discord-ошибки и петля
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_discord_error_retries_without_position_reset(tmp_path):
    clock = FakeClock()
    bot = FakeBot(fail_times=2)
    svc, _b, _c = make_service(
        tmp_path, bot=bot, clock=clock, playlist=tiny_playlist(2, 10.0))
    task = svc.start()
    # Даём циклу сделать несколько тиков: 2 падения + успех.
    for _ in range(20):
        await asyncio.sleep(0)
        if len(bot.calls) >= 1:
            break
    assert len(bot.calls) == 1
    activity = bot.calls[0]
    assert activity.type.name == "listening"
    # Имя содержит исполнителя и название; details — строка фразы.
    assert "Artist0" in activity.name and "Song0" in activity.name
    assert activity.details == "line-a0"
    await svc.stop()
    assert task.done() or task.cancelled() or task.cancelling()


@pytest.mark.asyncio
async def test_line_change_updates_presence(tmp_path):
    clock = FakeClock()
    bot = FakeBot()
    playlist = tiny_playlist(1, 10.0)  # один трек, 2 строки: 0.0 и 0.5
    svc, _b, _c = make_service(
        tmp_path, bot=bot, clock=clock, playlist=playlist,
        update_interval=100.0)
    task = svc.start()
    for _ in range(50):
        await asyncio.sleep(0)
        if len(bot.calls) >= 2:
            break
    assert len(bot.calls) >= 2
    assert bot.calls[0].details == "line-a0"
    assert bot.calls[1].details == "line-b0"
    await svc.stop()


@pytest.mark.asyncio
async def test_no_parallel_loops(tmp_path):
    clock = FakeClock()
    bot = FakeBot()
    svc, _b, _c = make_service(
        tmp_path, bot=bot, clock=clock, playlist=tiny_playlist(1, 5.0))
    t1 = svc.start()
    t2 = svc.start()
    t3 = svc.start()
    assert t1 is t2 is t3
    await asyncio.sleep(0)
    await svc.stop()


@pytest.mark.asyncio
async def test_ensure_started_idempotent_across_ready_calls():
    """Повторный on_ready/reconnect не создаёт второй цикл;
    stop_service корректно останавливает задачу."""
    bot = FakeBot()
    s1 = mr.ensure_started(bot)
    s2 = mr.ensure_started(bot)
    assert s1 is s2
    await asyncio.sleep(0)
    await mr.stop_service(bot)
    assert s1._task is None or s1._task.done()
    # Повторный ready после stop — сервис переиспользуется,
    # новый цикл единственный.
    s3 = mr.ensure_started(bot)
    assert s3 is s1
    t = s3.start()
    assert t is not None and not t.done()
    await mr.stop_service(bot)


@pytest.mark.asyncio
async def test_disabled_service_does_not_start(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSIC_ROTATION_ENABLED", "0")
    clock = FakeClock()
    bot = FakeBot()
    svc = mr.MusicRotationService(
        bot, playlist=tiny_playlist(1), state_path=tmp_path / "s.json",
        clock=clock, sleep=InstantSleep(clock))
    assert svc.start() is None
    assert bot.calls == []


@pytest.mark.asyncio
async def test_full_cycle_track10_to_track1(tmp_path):
    """Сквозной цикл 0→…→9→0 через живой цикл сервиса на коротких
    треках: проверяем порядок индексов в вызовах change_presence."""
    clock = FakeClock()
    bot = FakeBot()
    playlist = tiny_playlist(4, 2.0)  # 4 трека по 2 сек
    svc, _b, _c = make_service(
        tmp_path, bot=bot, clock=clock, playlist=playlist,
        update_interval=100.0)
    task = svc.start()
    # Cycle: 4 трека * 2 строки = до 8 применений; ждём ~2 круга.
    for _ in range(200):
        await asyncio.sleep(0)
        if len(bot.calls) >= 16:
            break
    await svc.stop()
    # Каждый трек даёт 2 вызова (строка a → строка b); треки идут
    # по кругу 0→1→2→3→0… в фиксированном порядке.
    artists = [int(c.name.split(" ")[0][6:]) for c in bot.calls]
    expected = [i for rep in range(4) for i in range(4) for _ in range(2)]
    assert artists[:16] == expected[:16]


# ---------------------------------------------------------------------------
# Изоляция: ротация не трогает другие подсистемы
# ---------------------------------------------------------------------------

def test_module_does_not_import_forbidden_subsystems():
    """AST-проверка: music_rotation не импортирует presence-сервис,
    OAuth, user presence и запрещённые minimal-модули."""
    import ast
    src = Path(mr.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    for mod in imported:
        assert not mod.startswith("presence.app"), mod
        assert "oauth" not in mod, mod
        for forbidden in ("economy", "shop", "quiz", "br_", "casino"):
            assert forbidden not in mod, mod
