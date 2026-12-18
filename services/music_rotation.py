"""Музыкальная ротация активности бота r!z3.

Отдельный сервис: отображает «сейчас играет» через Bot Presence
(ActivityType.LISTENING) и меняет строку активности по временной
шкале каждой композиции. Это НЕ музыкальный плеер и НЕ Spotify
Rich Presence — только текст статуса бота в Discord.

Механика:
- фиксированный плейлист из 10 треков, порядок не меняется;
- позиция внутри трека вычисляется из UTC-времени
  (track_started_at + длительность), поэтому рестарт бота
  корректно восстанавливает текущее место;
- состояние хранится в JSON (DATA_DIR/music_rotation_state.json),
  БД и её схема не затрагиваются;
- Discord Gateway не дёргается на каждом тике: change_presence
  вызывается только при смене отображаемой строки/трека
  и при повторе после ошибки;
- параллельных циклов нет: задача регистрируется через
  RecoveryTasks и запускается идемпотентно.

Конфигурация (env):
- MUSIC_ROTATION_ENABLED=0|1        — вкл/выкл (по умолчанию вкл);
- MUSIC_ROTATION_UPDATE_INTERVAL   — тик пересчёта позиции, сек
                                     (по умолчанию 15);
- MUSIC_ROTATION_RETRY_INTERVAL    — пауза перед повтором после
                                     ошибки Discord, сек (30);
- MUSIC_ROTATION_STATE_FILE        — переопределение пути state-файла;
- плейлист можно переопределить файлом DATA_DIR/music_playlist.json
  (та же схема; используется для будущих лицензированных текстов).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import discord

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Плейлист: 10 утверждённых композиций, фиксированный порядок.
# Строки — короткие авторские фразы по настроению (не тексты песен).
# Маркеры заданы долями длительности трека (0.0 .. <1.0); строка
# действует от своей отметки до следующей, последняя — до конца трека.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Track:
    artist: str
    title: str
    duration: float          # секунды
    lines: tuple[tuple[float, str], ...]  # (доля, текст), отсортировано


DEFAULT_PLAYLIST: tuple[Track, ...] = (
    Track("The Weeknd", "Blinding Lights", 202.0, (
        (0.00, "ночной город в неоновых огнях"),
        (0.25, "сердце бьётся в такт басу"),
        (0.50, "мы не спим — мы летим"),
        (0.75, "до рассвета — только музыка"),
    )),
    Track("The Neighbourhood", "Sweater Weather", 240.0, (
        (0.00, "плед, какао и дождь за окном"),
        (0.30, "тихий вечер, тёплый свет"),
        (0.60, "просто быть рядом — и этого хватит"),
    )),
    Track("The Weeknd, Daft Punk", "Starboy", 230.0, (
        (0.00, "космос зовёт — ответь"),
        (0.30, "мы звёзды на орбите"),
        (0.65, "танцуй, пока город спит"),
    )),
    Track("Billie Eilish", "BIRDS OF A FEATHER", 210.0, (
        (0.00, "мы как птицы — вместе и навсегда"),
        (0.35, "шёпот вместо слов"),
        (0.70, "тихо… и это громко"),
    )),
    Track("Harry Styles", "As It Was", 167.0, (
        (0.00, "вчерашний день не вернуть"),
        (0.35, "но музыка помнит всё"),
        (0.70, "живём здесь и сейчас"),
    )),
    Track("Lady Gaga, Bruno Mars", "Die With A Smile", 254.0, (
        (0.00, "улыбнись — и мир станет добрее"),
        (0.30, "эта песня — наш закат"),
        (0.65, "смеяться вместе до слёз"),
    )),
    Track("Post Malone, Swae Lee", "Sunflower", 158.0, (
        (0.00, "солнце встаёт — и мы тоже"),
        (0.40, "тёплый ветер в волосах"),
        (0.75, "лето длится дольше"),
    )),
    Track("Arctic Monkeys", "I Wanna Be Yours", 272.0, (
        (0.00, "я хочу быть твоим — всерьёз"),
        (0.35, "каждый день — как первый"),
        (0.70, "останься, я прошу"),
    )),
    Track("Coldplay", "Yellow", 269.0, (
        (0.00, "жёлтое солнце сквозь дождь"),
        (0.35, "ты хранила меня в темноте"),
        (0.70, "свет не гаснет — жди меня"),
    )),
    Track("Imagine Dragons", "Believer", 217.0, (
        (0.00, "боль — это топливо"),
        (0.35, "мы встаём — и снова летим"),
        (0.70, "не сдаваться — вот сила"),
    )),
)

def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


# Автоповтор плейлиста после 10-й песни (MUSIC_ROTATION_AUTOREPEAT=0
# — однократный прогон с фиксацией на финальной строке).
AUTOREPEAT = _env_flag("MUSIC_ROTATION_AUTOREPEAT", True)


# ---------------------------------------------------------------------------
# Конфигурация и плейлист (env + опциональный JSON-override).
# ---------------------------------------------------------------------------

def _env_float(name: str, default: float) -> float:
    try:
        return max(1.0, float(os.getenv(name, "") or default))
    except (TypeError, ValueError):
        return default


def playlist_version(playlist: tuple[Track, ...]) -> str:
    """Стабильная версия конфигурации плейлиста (для state-файла)."""
    payload = [
        {"artist": t.artist, "title": t.title,
         "duration": t.duration, "lines": list(t.lines)}
        for t in playlist
    ]
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _load_playlist_override(data_dir: Path) -> tuple[Track, ...] | None:
    """Опциональный DATA_DIR/music_playlist.json — тот же формат,
    что и DEFAULT_PLAYLIST (удобно для будущих лицензированных
    текстов без правки кода)."""
    path = data_dir / "music_playlist.json"
    try:
        if not path.is_file():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        tracks = []
        for item in raw.get("tracks", []):
            lines = tuple(
                (float(frac), str(text))
                for frac, text in item.get("lines", [])
            )
            if not lines:
                lines = ((0.0, str(item.get("title", ""))),)
            tracks.append(Track(
                artist=str(item.get("artist", "")),
                title=str(item.get("title", "")),
                duration=float(item.get("duration", 0.0)),
                lines=lines,
            ))
        if not tracks or any(t.duration <= 0 for t in tracks):
            logger.warning("music_playlist.json invalid — using default")
            return None
        return tuple(tracks)
    except Exception as exc:
        logger.warning("music_playlist.json load failed: %s", exc)
        return None


def load_playlist(data_dir: Path) -> tuple[Track, ...]:
    override = _load_playlist_override(data_dir)
    return override if override else DEFAULT_PLAYLIST


# ---------------------------------------------------------------------------
# Состояние (restart-safe, UTC).
# ---------------------------------------------------------------------------

@dataclass
class RotationState:
    playlist_version: str
    track_index: int
    track_started_at: float   # epoch UTC старта текущего трека
    updated_at: float

    def to_dict(self) -> dict:
        return {
            "playlist_version": self.playlist_version,
            "track_index": self.track_index,
            "track_started_at": self.track_started_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "RotationState":
        return cls(
            playlist_version=str(data.get("playlist_version", "")),
            track_index=int(data.get("track_index", 0)),
            track_started_at=float(data.get("track_started_at", 0.0)),
            updated_at=float(data.get("updated_at", 0.0)),
        )


class StateStore:
    """JSON-персистентность состояния ротации (без БД)."""

    def __init__(self, path: Path):
        self.path = path

    def load(self) -> RotationState | None:
        try:
            if not self.path.is_file():
                return None
            return RotationState.from_dict(
                json.loads(self.path.read_text(encoding="utf-8")))
        except Exception as exc:
            logger.warning("music rotation state load failed: %s", exc)
            return None

    def save(self, state: RotationState) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(
                json.dumps(state.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as exc:
            logger.warning("music rotation state save failed: %s", exc)


# ---------------------------------------------------------------------------
# Позиция внутри плейлиста — чистая логика (тестируется без Discord).
# ---------------------------------------------------------------------------

def track_line_at(track: Track, position: float) -> tuple[int, str]:
    """Индекс и текст строки для позиции (секунды) внутри трека.

    Маркеры отсортированы по доле; строка действует до следующего
    маркера, последняя — до конца трека.
    """
    idx = 0
    for i, (frac, _text) in enumerate(track.lines):
        if position >= frac * track.duration:
            idx = i
        else:
            break
    return idx, track.lines[idx][1]


def advance_position(
    playlist: tuple[Track, ...],
    track_index: int,
    track_started_at: float,
    now: float,
) -> tuple[int, float, float]:
    """Сдвинуть позицию вперёд на elapsed = now - track_started_at.

    Если бот «проспал» несколько треков (долгий рестарт/даунтайм),
    индекс проходит по ним все — песни не пропускаются в ротации,
    просто время внутри них уже истекло. Возвращает
    (track_index, elapsed_inside_track, track_started_at).
    Пустой плейлист и AUTOREPEAT=False обработаны вызывающим кодом.
    """
    elapsed = now - track_started_at
    if elapsed < 0:
        # Скачок часов назад — не уходим в прошлое.
        elapsed = 0.0
        track_started_at = now
    n = len(playlist)
    if AUTOREPEAT:
        # Долгий простой: вычитаем целые циклы плейлиста сразу —
        # позиция остаётся точной при даунтайме в часы/дни,
        # а не только в пределах n*4 треков.
        total = sum(t.duration for t in playlist)
        if elapsed >= total > 0:
            cycles = int(elapsed // total)
            elapsed -= cycles * total
            track_started_at += cycles * total
    guard = 0
    while guard <= n + 1:  # не более n переходов + финальная проверка
        guard += 1
        duration = playlist[track_index].duration
        if elapsed < duration:
            return track_index, elapsed, track_started_at
        elapsed -= duration
        track_started_at += duration
        track_index += 1
        if track_index < n:
            continue
        if AUTOREPEAT:
            track_index = 0
            continue
        # Однократный плейлист: фиксируемся на финальной строке
        # последнего трека (позиция прижата к концу длительности).
        pos = playlist[n - 1].duration - 0.001
        return n - 1, pos, now - pos
    return track_index, elapsed, track_started_at


# ---------------------------------------------------------------------------
# Сервис: один фоновый цикл, идемпотентный старт.
# ---------------------------------------------------------------------------

class MusicRotationService:
    """Единственный владелец Bot Presence ротации.

    change_presence вызывается только при изменении отображаемой
    строки (трек/строка сменились) или для повтора после ошибки —
    лишних Gateway-запросов нет. Позиция всегда выводится из UTC,
    поэтому ошибка Discord не сбрасывает прогресс.
    """

    def __init__(
        self,
        bot,
        *,
        playlist: tuple[Track, ...] | None = None,
        state_path: Path | None = None,
        clock: Callable[[], float] = time.time,
        enabled: bool | None = None,
        update_interval: float | None = None,
        retry_interval: float | None = None,
        sleep: Callable[[float], "asyncio.Future"] | None = None,
    ):
        from config import DATA_DIR

        self.bot = bot
        self.playlist = playlist if playlist is not None else load_playlist(DATA_DIR)
        self.version = playlist_version(self.playlist)
        if state_path is None:
            override = os.getenv("MUSIC_ROTATION_STATE_FILE", "").strip()
            self.state_path = (
                Path(override) if override else DATA_DIR / "music_rotation_state.json"
            )
        else:
            self.state_path = Path(state_path)
        self.store = StateStore(self.state_path)
        self.clock = clock
        self.enabled = (
            _env_flag("MUSIC_ROTATION_ENABLED", True)
            if enabled is None else enabled
        )
        self.update_interval = (
            _env_float("MUSIC_ROTATION_UPDATE_INTERVAL", 15.0)
            if update_interval is None else max(1.0, update_interval)
        )
        self.retry_interval = (
            _env_float("MUSIC_ROTATION_RETRY_INTERVAL", 30.0)
            if retry_interval is None else max(1.0, retry_interval)
        )
        self._sleep = sleep or asyncio.sleep
        self._task: asyncio.Task | None = None
        self._applied_sig: tuple[int, int] | None = None  # (track, line) на Discord

    # -- public API -------------------------------------------------------

    def start(self) -> asyncio.Task | None:
        """Идемпотентный запуск: повторный вызов не плодит циклы."""
        if not self.enabled or not self.playlist:
            return None
        if self._task is not None and not self._task.done():
            return self._task
        self._task = asyncio.create_task(
            self._run(), name="music_rotation")
        return self._task

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass

    # -- internals --------------------------------------------------------

    def _restore(self) -> RotationState:
        """Восстановить состояние после рестарта.

        Несовпадение версии плейлиста → старт с первой песни.
        Иначе позиция вычисляется из track_started_at (UTC):
        сколько треков «прошло» за время простоя — по ним и идём.
        """
        now = self.clock()
        state = self.store.load()
        if (
            state is None
            or state.playlist_version != self.version
            or not (0 <= state.track_index < len(self.playlist))
        ):
            state = RotationState(self.version, 0, now, now)
            self.store.save(state)
            return state
        idx, elapsed, started = advance_position(
            self.playlist, state.track_index, state.track_started_at, now)
        state.track_index = idx
        state.track_started_at = started
        state.updated_at = now
        self.store.save(state)
        return state

    def _current(self, state: RotationState) -> tuple[int, Track, float, int, str]:
        now = self.clock()
        idx, elapsed, started = advance_position(
            self.playlist, state.track_index, state.track_started_at, now)
        if (idx, started) != (state.track_index, state.track_started_at):
            state.track_index = idx
            state.track_started_at = started
            state.updated_at = now
            self.store.save(state)
        track = self.playlist[idx]
        line_idx, line = track_line_at(track, elapsed)
        return idx, track, elapsed, line_idx, line

    def build_activity(self, track: Track, line: str) -> discord.Activity:
        """Bot Presence Listening: название + исполнитель в name,
        меняющаяся строка — в details (отображается клиентом
        настолько, насколько Discord Bot API это позволяет)."""
        return discord.Activity(
            type=discord.ActivityType.listening,
            name=f"{track.artist} — {track.title}",
            details=line,
        )

    async def _apply(self, track_index: int, line_idx: int,
                     track: Track, line: str) -> bool:
        sig = (track_index, line_idx)
        if sig == self._applied_sig:
            return True
        activity = self.build_activity(track, line)
        try:
            await self.bot.change_presence(activity=activity)
        except Exception as exc:
            logger.warning(
                "music rotation: change_presence failed: %s", exc)
            return False
        self._applied_sig = sig
        return True

    def _seconds_to_next_change(self, track: Track, elapsed: float) -> float:
        """Секунды до ближайшей смены строки или конца трека."""
        position = elapsed
        candidates = [
            frac * track.duration - position
            for frac, _ in track.lines
            if frac * track.duration > position + 1e-6
        ]
        candidates.append(track.duration - position)
        nxt = min(candidates) if candidates else track.duration - position
        return max(0.5, nxt)

    async def _run(self) -> None:
        state = self._restore()
        last_error_backoff = 0.0
        while True:
            try:
                idx, track, elapsed, line_idx, line = self._current(state)
                ok = await self._apply(idx, line_idx, track, line)
                if ok:
                    last_error_backoff = 0.0
                    sleep_for = min(
                        self._seconds_to_next_change(track, elapsed),
                        self.update_interval,
                    )
                else:
                    sleep_for = self.retry_interval
                # Не спим вечно: тик update_interval — «безопасный
                    # интервал», но реальное пробуждение раньше,
                    # если до смены строки осталось меньше.
                await self._sleep(sleep_for)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("music rotation loop error: %s", exc,
                             exc_info=True)
                await self._sleep(
                    max(self.retry_interval, last_error_backoff))
                last_error_backoff = min(last_error_backoff + 5.0, 60.0)


# ---------------------------------------------------------------------------
# Точка входа для CoreBot: запускается из _recover_on_ready.
# ---------------------------------------------------------------------------

_SERVICE_ATTR = "_music_rotation_service"


def ensure_started(bot) -> MusicRotationService | None:
    """Создать сервис на боте и запустить цикл (идемпотентно).

    Хранит сервис на атрибуте бота — повторные on_ready/reconnect
    не создают второй цикл. Возвращает None, если ротация выключена.
    """
    service = getattr(bot, _SERVICE_ATTR, None)
    if service is None:
        service = MusicRotationService(bot)
        setattr(bot, _SERVICE_ATTR, service)
    service.start()
    return service


async def stop_service(bot) -> None:
    """Остановить цикл ротации при shutdown бота."""
    service = getattr(bot, _SERVICE_ATTR, None)
    if service is not None:
        await service.stop()
