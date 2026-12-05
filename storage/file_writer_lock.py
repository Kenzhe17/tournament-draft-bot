"""Cross-process single-writer lock для JSON durable-файлов.

Контракт B1 (SESSION 20B): ``player_inventory.json`` имеет
РОВНО ОДНОГО писателя — один процесс-владелец файла. asyncio-локи
и copy-on-write защищают только внутри процесса; между процессами
(nесколько инстансов бота, бот + отдельный web-процесс, recovery
worker) stale-snapshot перезапись теряла бы обновления.

Реализация — OS-level блокировка sibling-файла ``<name>.lock``:

- POSIX: ``fcntl.flock(LOCK_EX | LOCK_NB)``;
- Windows: ``msvcrt.locking(LK_NBLCK)`` по первому байту.

Блокировка удерживается processes-lifetime и освобождается ядром
при завершении/падении процесса — stale lock-файл не блокирует
следующий запуск (в отличие от O_EXCL-файла). Контеншн →
``WriterLockHeld`` — вызывающий обязан fail closed.

Внутри ОДНОГО процесса повторный ``acquire`` того же пути
возвращает уже удерживаемый lock (реестр по resolved path):
несколько InventoryStore-инстансов в одном процессе — это один
writer, что совместимо и с тестами, и с combined bot+web
single-process развёртыванием. Второй ПРОЦЕСС получает отказ.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger(__name__)


class WriterLockHeld(RuntimeError):
    """Файл уже захвачен другим процессом-писателем."""


class FileWriterLock:
    """Удерживаемая OS-блокировка на ``<path>.lock``.

    Экземпляр живёт до конца процесса; ``release`` предусмотрен
    для тестов/штатного shutdown, но не обязателен — ядро снимает
    блокировку при смерти процесса.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self._fd: int | None = None

    def acquire(self) -> "FileWriterLock":
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(
            str(self.lock_path),
            os.O_RDWR | os.O_CREAT,
        )
        try:
            if sys.platform == "win32":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            os.close(fd)
            raise WriterLockHeld(
                f"single-writer lock held: {self.lock_path}"
            ) from e
        self._fd = fd
        return self

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    def __del__(self) -> None:  # pragma: no cover - best effort
        try:
            self.release()
        except Exception:  # noqa: BLE001
            pass


# Process-local реестр: путь → удерживаемый lock. Держим до
# конца процесса — writer-контракт не предусматривает передачу
# владения между инстансами store внутри одного процесса.
_HELD: dict[str, FileWriterLock] = {}


def acquire_writer_lock(path: os.PathLike | str) -> FileWriterLock:
    """Захватить single-writer lock для ``path``.

    Идемпотентен внутри процесса: повторный вызов с тем же
    resolved-путём возвращает уже удерживаемый lock. Контеншн с
    ДРУГИМ процессом → WriterLockHeld.
    """
    key = str(Path(path).resolve())
    held = _HELD.get(key)
    if held is not None:
        return held
    lock = FileWriterLock(Path(path)).acquire()
    _HELD[key] = lock
    logger.info("single-writer lock acquired: %s", lock.lock_path)
    return lock


def writer_lock_held(path: os.PathLike | str) -> bool:
    """True — lock для пути уже удерживается ЭТИМ процессом."""
    return str(Path(path).resolve()) in _HELD
