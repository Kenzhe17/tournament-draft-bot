"""Персистентный учёт квот AI Chat (ai_quota.json).

Файл переживает рестарт/редеплой (DATA_DIR — Railway volume).
Запись атомарная (tmp + os.replace) под threading.Lock.
При повреждённом файле — degraded-режим: счётчики в памяти,
файл не трогаем, ошибка логируется (безопасный режим: лимит
не сбрасывается молча и не обходится).
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_VERSION = 1


def _utc_today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def default_quota_path() -> Path:
    override = os.getenv("AI_QUOTA_FILE", "").strip()
    if override:
        return Path(override)
    data_dir = os.getenv("DATA_DIR", "").strip()
    base = Path(data_dir) if data_dir else Path("data")
    return base / "ai_quota.json"


class QuotaStore:
    """Дневные счётчики успешных ответов и статистика слотов.

    - ``successes`` — доставленные ответы за UTC-сутки
      (глобальный лимит);
    - ``reserved`` — зарезервированные, но ещё не завершённые
      запросы (защита от превышения при конкурентности);
    - ``stats[group:model]`` — requests/successes/errors/
      tokens_in/tokens_out/switches/last_ok.
    """

    def __init__(self, path: str | os.PathLike | None = None):
        self.path = Path(path) if path else default_quota_path()
        self._lock = threading.Lock()
        self.degraded = False
        self._day = _utc_today()
        self._successes = 0
        self._reserved = 0
        self._stats: dict[str, dict[str, Any]] = {}
        self._load()

    # -- persistence -------------------------------------------------

    def _empty(self) -> dict[str, Any]:
        return {
            "version": _VERSION,
            "day": self._day,
            "successes": 0,
            "reserved": 0,
            "stats": {},
        }

    def _load(self) -> None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as exc:
            self.degraded = True
            logger.error(
                "AI quota store unreadable %s: %s — degraded mode",
                self.path, exc,
            )
            return
        try:
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get("version") != _VERSION:
                raise ValueError("bad quota file shape")
        except (ValueError, json.JSONDecodeError) as exc:
            self.degraded = True
            logger.error(
                "AI quota store corrupt %s: %s — degraded mode, "
                "file left untouched",
                self.path, exc,
            )
            return
        if data.get("day") != _utc_today():
            # Новый UTC-день: старые счётчики не переносим.
            self._rollover()
            return
        self._day = data["day"]
        self._successes = int(data.get("successes", 0))
        self._reserved = int(data.get("reserved", 0))
        stats = data.get("stats")
        if isinstance(stats, dict):
            self._stats = {
                str(k): dict(v) for k, v in stats.items()
                if isinstance(v, dict)
            }

    def _rollover(self) -> None:
        self._day = _utc_today()
        self._successes = 0
        self._reserved = 0
        self._stats = {}

    def _persist(self) -> None:
        if self.degraded:
            return
        payload = {
            "version": _VERSION,
            "day": self._day,
            "successes": self._successes,
            "reserved": self._reserved,
            "stats": self._stats,
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            os.replace(tmp, self.path)
        except OSError as exc:
            # Не даём ошибке записи отключить AI — но и не
            # сбрасываем лимиты: переходим в degraded до рестарта.
            self.degraded = True
            logger.error(
                "AI quota store write failed %s: %s — degraded mode",
                self.path, exc,
            )

    # -- daily limit ---------------------------------------------------

    def try_reserve(self, limit: int) -> bool:
        """Зарезервировать место под ответ. False — лимит исчерпан."""
        if limit <= 0:
            return True
        with self._lock:
            self._check_day()
            if self._successes + self._reserved >= limit:
                return False
            self._reserved += 1
            self._persist()
            return True

    def commit_success(
        self,
        slot_key: str,
        *,
        tokens_in: int = 0,
        tokens_out: int = 0,
    ) -> None:
        """Успешный ответ: резерв → успех, статистика слота."""
        with self._lock:
            self._check_day()
            self._reserved = max(0, self._reserved - 1)
            self._successes += 1
            st = self._slot_stats(slot_key)
            st["successes"] = int(st.get("successes", 0)) + 1
            st["tokens_in"] = int(st.get("tokens_in", 0)) + tokens_in
            st["tokens_out"] = int(st.get("tokens_out", 0)) + tokens_out
            st["last_ok"] = datetime.now(timezone.utc).isoformat()
            self._persist()

    def release_reservation(self) -> None:
        """Освободить резерв после неудачной попытки."""
        with self._lock:
            self._check_day()
            self._reserved = max(0, self._reserved - 1)
            self._persist()

    # -- slot stats ----------------------------------------------------

    def _slot_stats(self, slot_key: str) -> dict[str, Any]:
        st = self._stats.get(slot_key)
        if st is None:
            st = {
                "requests": 0,
                "successes": 0,
                "errors": 0,
                "tokens_in": 0,
                "tokens_out": 0,
                "switches": 0,
                "last_ok": "",
            }
            self._stats[slot_key] = st
        return st

    def record_attempt(self, slot_key: str) -> None:
        """Попытка запроса к провайдеру (до результата)."""
        with self._lock:
            self._check_day()
            st = self._slot_stats(slot_key)
            st["requests"] = int(st.get("requests", 0)) + 1
            self._persist()

    def record_error(self, slot_key: str) -> None:
        with self._lock:
            self._check_day()
            st = self._slot_stats(slot_key)
            st["errors"] = int(st.get("errors", 0)) + 1
            self._persist()

    def record_switch(self) -> None:
        """Переключение между провайдерами внутри одного ответа."""
        with self._lock:
            self._check_day()
            st = self._slot_stats("_chain")
            st["switches"] = int(st.get("switches", 0)) + 1
            self._persist()

    def slot_usage(self, slot_key: str) -> dict[str, Any]:
        with self._lock:
            self._check_day()
            return dict(self._slot_stats(slot_key))

    # -- introspection --------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            self._check_day()
            return {
                "day": self._day,
                "successes": self._successes,
                "reserved": self._reserved,
                "degraded": self.degraded,
                "stats": {k: dict(v) for k, v in self._stats.items()},
            }

    def _check_day(self) -> None:
        today = _utc_today()
        if today != self._day:
            self._rollover()
