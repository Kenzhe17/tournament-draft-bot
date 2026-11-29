"""Кулдауны кнопки «Уведомить» орг-панели турнира.

Единый кулдаун на конкретный турнир (guild_id + tournament_id)
для всех организаторов и администраторов — 60 секунд между
публичными уведомлениями. Ключ "guild_id:tournament_id" ->
{"until": unix timestamp}.

Хранится в DATA_DIR/notify_cooldowns.json (атомарная запись) —
переживает переоткрытие панели и перезапуск бота.

Атомарное резервирование: try_reserve() под threading.Lock
одновременно проверяет cooldown и помечает отправку как
in-flight (процессный набор _inflight — не персистентен,
после перезапуска действует только cooldown_until, что
консервативно блокирует повторную отправку).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Literal

from config import DATA_DIR
from storage.json_atomic import atomic_write_json

logger = logging.getLogger(__name__)

DATA_FILE = DATA_DIR / "notify_cooldowns.json"

COOLDOWN_SECONDS = 60
# Записи старше суток после истечения кулдауна — мусор.
_PRUNE_AFTER = 24 * 3600

ReserveStatus = Literal["ok", "cooldown", "sending"]


class NotifyCooldownStore:
    """JSON-хранилище кулдаунов уведомлений + in-flight резервы."""

    def __init__(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._data: dict[str, float] = self._load()
        # Ключи с currently-выполняющейся отправкой (только память).
        self._inflight: set[str] = set()

    def _load(self) -> dict[str, float]:
        try:
            if DATA_FILE.exists():
                with open(DATA_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    out = {}
                    for k, v in data.items():
                        try:
                            if isinstance(v, dict):
                                out[str(k)] = float(v.get("until", 0))
                            else:
                                out[str(k)] = float(v)
                        except (TypeError, ValueError):
                            continue
                    return out
        except Exception:
            logger.exception(
                "NotifyCooldownStore: failed to load %s", DATA_FILE)
        return {}

    def _save(self) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            now = time.time()
            # Чистим давно истёкшие записи, чтобы файл не рос вечно.
            live = {k: v for k, v in self._data.items()
                    if v > now - _PRUNE_AFTER}
            if len(live) != len(self._data):
                self._data = live
            payload = {k: {"until": v} for k, v in self._data.items()}
            atomic_write_json(DATA_FILE, payload, indent=None)
        except Exception:
            logger.exception(
                "NotifyCooldownStore: failed to save %s", DATA_FILE)

    @staticmethod
    def _key(guild_id: int, tournament_id: str) -> str:
        return f"{int(guild_id)}:{tournament_id}"

    def _until(self, key: str) -> float:
        return float(self._data.get(key, 0.0))

    def try_reserve(self, guild_id: int,
                    tournament_id: str) -> tuple[ReserveStatus, float]:
        """Атомарно зарезервировать право отправки уведомления.

        Возвращает (status, next_ts):
        - "ok" — резерв получен, cooldown_until уже записан
          провизорно (now + 60с); подтвердить finish() или
          освободить release() после channel.send;
        - "cooldown" — кулдаун активен, next_ts = момент снятия;
        - "sending" — отправка уже выполняется (in-flight).
        """
        key = self._key(guild_id, tournament_id)
        now = time.time()
        with self._lock:
            if key in self._inflight:
                return "sending", self._until(key)
            until = self._until(key)
            if until > now:
                return "cooldown", until
            # Провизорный cooldown: перезапись до реального send
            # закрывает окно дублирования при crash — после рестарта
            # повторная отправка возможна только по истечении 60с.
            self._data[key] = now + COOLDOWN_SECONDS
            self._inflight.add(key)
            self._save()
            return "ok", now + COOLDOWN_SECONDS

    def finish(self, guild_id: int, tournament_id: str, *,
               keep_cooldown: bool = True) -> None:
        """Завершить резерв после попытки отправки.

        keep_cooldown=True — отправка подтверждена или результат
        неоднозначен (возможный дубль): cooldown остаётся.
        keep_cooldown=False — подтверждённая ошибка Discord API:
        резерв освобождается, повторная отправка разрешена сразу.
        """
        key = self._key(guild_id, tournament_id)
        with self._lock:
            self._inflight.discard(key)
            if not keep_cooldown:
                self._data.pop(key, None)
                self._save()


notify_cooldown_store = NotifyCooldownStore()
