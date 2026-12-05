"""Кулдауны кнопки «Уведомить» орг-панели турнира.

Единый кулдаун на конкретный турнир (guild_id + tournament_id)
для всех организаторов и администраторов. Ключ
"guild_id:tournament_id" -> {"until": unix timestamp}.

Хранится в DATA_DIR/notify_cooldowns.json (атомарная запись) —
переживает переоткрытие панели и перезапуск бота, включая
продлённый Retry-After от Discord 429.

Атомарное резервирование: try_reserve() под threading.Lock
одновременно проверяет cooldown/in-flight и пишет провизорный
until (now + 60с) — защита от параллельных кликов и crash между
резервом и send. finish() выставляет итоговый until по факту
исхода отправки.

Fail-closed: если запись резерва на диск не удалась, try_reserve
возвращает "error" — вызывающий код НЕ должен отправлять
публичное уведомление (cooldown integrity важнее доставки).
"""

from __future__ import annotations

import json
import logging
import math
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

ReserveStatus = Literal["ok", "cooldown", "sending", "error"]
FinishOutcome = Literal["sent", "uncertain", "confirmed",
                        "rate_limited"]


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

    def _save(self, *, retries: int = 1) -> bool:
        """Атомарная запись; False при ошибке — caller решает.

        Одна повторная попытка с короткой паузой: transient-сбой
        ФС не должен стоить кулдауну (finish-путь)."""
        for attempt in range(retries + 1):
            try:
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                now = time.time()
                # Чистим давно истёкшие записи, чтобы файл не рос.
                live = {k: v for k, v in self._data.items()
                        if v > now - _PRUNE_AFTER}
                if len(live) != len(self._data):
                    self._data = live
                payload = {k: {"until": v}
                           for k, v in self._data.items()}
                atomic_write_json(DATA_FILE, payload, indent=None)
                return True
            except Exception as exc:  # noqa: BLE001
                if attempt >= retries:
                    logger.error(
                        "NotifyCooldownStore: failed to save %s: %s",
                        DATA_FILE, exc)
                    return False
                time.sleep(0.05)

    @staticmethod
    def _key(guild_id: int, tournament_id: str) -> str:
        return f"{int(guild_id)}:{tournament_id}"

    def _until(self, key: str) -> float:
        return float(self._data.get(key, 0.0))

    def try_reserve(self, guild_id: int, tournament_id: str,
                    *, now: float | None = None
                    ) -> tuple[ReserveStatus, float]:
        """Атомарно зарезервировать право отправки уведомления.

        Возвращает (status, ts):
        - "ok" — резерв получен, провизорный until = now+60с уже
          записан; итог фиксируется finish() после channel.send;
        - "cooldown" — кулдаун активен, ts = момент снятия;
        - "sending" — отправка уже выполняется (in-flight);
        - "error" — резерв не удалось сохранить (fail-closed:
          публичную отправку выполнять нельзя).
        """
        key = self._key(guild_id, tournament_id)
        now = time.time() if now is None else float(now)
        with self._lock:
            if key in self._inflight:
                return "sending", self._until(key)
            until = self._until(key)
            if until > now:
                return "cooldown", until
            # Провизорный cooldown: перезапись до реального send
            # закрывает окно дублирования при crash — после рестарта
            # повторная отправка возможна только по истечении.
            self._data[key] = now + COOLDOWN_SECONDS
            self._inflight.add(key)
            if not self._save():
                # Fail-closed: без персистентного резерва отправка
                # запрещена — откатываем и сигналим caller'у.
                self._data.pop(key, None)
                self._inflight.discard(key)
                return "error", 0.0
            return "ok", now + COOLDOWN_SECONDS

    def finish(self, guild_id: int, tournament_id: str, *,
               outcome: FinishOutcome = "sent",
               retry_after: float = 0.0,
               now: float | None = None) -> float:
        """Завершить резерв после попытки отправки.

        outcome:
        - "sent" — подтверждённый успех: until = now + 60с;
        - "uncertain" — неоднозначный сетевой результат (5xx,
          timeout, network): until = now + 60с, автоповтора нет;
        - "rate_limited" — Discord 429: until = now + max(60с,
          retry_after) — полный Retry-After сохраняется на диске;
        - "confirmed" — подтверждённый отказ API (4xx): резерв
          освобождается, повторная отправка разрешена сразу.

        In-flight снимается при любом исходе. Возвращает итоговый
        until (0.0 — резерв освобождён).
        """
        key = self._key(guild_id, tournament_id)
        now = time.time() if now is None else float(now)
        with self._lock:
            self._inflight.discard(key)
            if outcome == "confirmed":
                self._data.pop(key, None)
                until = 0.0
            elif outcome == "rate_limited":
                # Только конечный положительный Retry-After —
                # NaN/inf/мусор не должны ломать until.
                try:
                    ra = float(retry_after)
                except (TypeError, ValueError):
                    ra = 0.0
                if not math.isfinite(ra) or ra <= 0:
                    ra = 0.0
                until = now + max(float(COOLDOWN_SECONDS), ra)
                self._data[key] = until
            else:  # sent / uncertain
                until = now + COOLDOWN_SECONDS
                self._data[key] = until
            # Финальная запись — с retry: ошибка ФС не должна
            # стоить кулдауну после рестарта.
            if not self._save(retries=1):
                logger.error(
                    "NotifyCooldownStore: finish %s outcome=%s "
                    "не сохранён на диск", key, outcome)
            return until


notify_cooldown_store = NotifyCooldownStore()
