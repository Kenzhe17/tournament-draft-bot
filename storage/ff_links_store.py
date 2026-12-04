"""Привязка Free Fire UID к Discord-пользователю (Profile Hub 4.0).

Изолированное JSON-хранилище: guild_id:user_id ->
{ff_uid, region, linked_at, rev, info, stats, fetched_at}.

``info``/``stats`` — последние успешно полученные ответы API
(кэш для отображения в профиле); ``fetched_at`` — unix-время.
Хранение снапшотов позволяет показывать FF-блок без запроса к API
на каждый просмотр профиля; обновление — только по кнопке
(с действующими cooldown'ами /ff info|stats).

Wave I hardening:
- ``rev`` — monotonically increasing fencing token. Смена
  UID/region инвалидирует старый API-кэш и делает in-flight
  запросы, стартовавшие для старой привязки, неспособными
  записать результат (update_snapshot проверяет rev + uid/region).
- Ошибка durable-записи — исключение, а не «успешная привязка».
- Повреждённый JSON не перезаписывается пустым состоянием:
  после CorruptLoad все мутации fail-closed до исправления файла.

Никаких токенов/ключей здесь нет — только публичные данные API.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from config import DATA_DIR
from storage.json_atomic import atomic_write_json

logger = logging.getLogger(__name__)

LINKS_FILE = DATA_DIR / "ff_links.json"
# Счётчики rev хранятся ОТДЕЛЬНО от записей привязок: unlink
# удаляет link, но rev-монотонность обязана пережить relink —
# in-flight API-ответ старой привязки не должен записаться
# в новую с тем же rev.
REV_FILE = DATA_DIR / "ff_links_rev.json"

# Снапшот старше этого возраста считается устаревшим для отображения
# «свежих» данных — карточка показывает его с пометкой.
SNAPSHOT_TTL_SECONDS = 6 * 3600


class FFLinksStoreError(RuntimeError):
    """Durable-запись не удалась — операция НЕ считается успешной."""


class FFLinksCorruptError(FFLinksStoreError):
    """Файл привязок повреждён — запись заблокирована (fail-closed)."""


class FFLinksStore:
    """Привязки FF UID + кэш последних ответов API."""

    def __init__(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._corrupt = False
        self._links: dict[str, dict[str, Any]] = self._load()
        self._revs: dict[str, int] = self._load_revs()

    def _load_revs(self) -> dict[str, int]:
        try:
            if REV_FILE.exists():
                with open(REV_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return {
                        str(k): int(v) for k, v in data.items()
                        if isinstance(v, (int, float))
                    }
        except Exception:
            logger.exception(
                "FFLinksStore: %s unreadable — revs reset "
                "(monotonicity degraded, not reset to known values)",
                REV_FILE)
        # Fallback: не ниже rev существующих записей — счётчик
        # никогда не откатывается ниже уже выданных значений.
        revs: dict[str, int] = {}
        for k, link in self._links.items():
            try:
                revs[k] = max(0, int(link.get("rev") or 0))
            except (TypeError, ValueError):
                pass
        return revs

    def _save_revs(self) -> None:
        """Rev-счётчики — часть fencing-контракта: ошибка durable
        записи обязана прерывать мутацию, иначе после рестарта rev
        может повториться и stale API-ответ запишется в новую
        привязку. Не «проглатываем» как раньше."""
        try:
            atomic_write_json(REV_FILE, self._revs, indent=None)
        except Exception as exc:
            logger.exception(
                "FFLinksStore: failed to save %s", REV_FILE)
            raise FFLinksStoreError(
                f"{REV_FILE.name} write failed: {exc}") from exc

    def _next_rev(self, key: str) -> int:
        """Монотонный rev для ключа — никогда не повторяется,
        в т.ч. после unlink/relink."""
        current = self._links.get(key) or {}
        try:
            link_rev = int(current.get("rev") or 0)
        except (TypeError, ValueError):
            link_rev = 0
        rev = max(int(self._revs.get(key) or 0), link_rev) + 1
        self._revs[key] = rev
        self._save_revs()
        return rev

    @staticmethod
    def _key(guild_id: int, user_id: int) -> str:
        return f"{guild_id}:{user_id}"

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            if LINKS_FILE.exists():
                with open(LINKS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return {
                        str(k): v for k, v in data.items()
                        if isinstance(v, dict)
                    }
                # Валидный JSON, но не объект — считаем corrupt.
                raise ValueError("ff_links.json: not a dict")
        except FileNotFoundError:
            return {}
        except Exception:
            # Файл есть, но не читается/не парсится → corrupt-флаг:
            # _save() будет отказываться, чтобы не затереть данные.
            logger.exception(
                "FFLinksStore: %s is corrupt — writes disabled", LINKS_FILE)
            self._corrupt = True
        return {}

    def _save(self) -> None:
        if self._corrupt:
            raise FFLinksCorruptError(
                "ff_links.json повреждён — запись заблокирована")
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            atomic_write_json(LINKS_FILE, self._links, indent=None)
        except Exception as exc:
            logger.exception("FFLinksStore: failed to save %s", LINKS_FILE)
            raise FFLinksStoreError(
                f"ff_links.json write failed: {exc}") from exc

    # ------------------------------------------------------------- API

    def get_link(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        """Привязка пользователя или None. Копия — мутации не пишутся."""
        link = self._links.get(self._key(guild_id, user_id))
        return dict(link) if link else None

    def set_link(
        self,
        guild_id: int,
        user_id: int,
        *,
        ff_uid: str,
        region: str,
        info: dict[str, Any] | None = None,
        stats: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Создать/обновить привязку. Возвращает сохранённую запись.

        Смена UID или region инвалидирует старый API-кэш
        (info/stats/fetched_at/last_errors) и увеличивает ``rev`` —
        in-flight запросы для старой привязки не смогут записать
        результат. Исключение FFLinksStoreError — привязка НЕ
        считается сохранённой.
        """
        key = self._key(guild_id, user_id)
        existing = self._links.get(key) or {}
        now = time.time()
        uid = str(ff_uid)
        reg = str(region or "ru").lower()
        identity_changed = bool(existing) and (
            str(existing.get("ff_uid") or "") != uid
            or str(existing.get("region") or "").lower() != reg
        )
        link = {
            "ff_uid": uid,
            "region": reg,
            "linked_at": existing.get("linked_at") or now,
            # fencing token: инвалидирует старые API-снапшоты.
            # Монотонен через _next_rev — после unlink/relink
            # значение никогда не повторяется.
            "rev": (
                self._next_rev(key)
                if identity_changed or not existing
                else int(existing.get("rev") or 0) + 1
            ),
            "info": (
                None if identity_changed
                else (info if info is not None else existing.get("info"))
            ),
            "stats": (
                None if identity_changed
                else (stats if stats is not None else existing.get("stats"))
            ),
            "fetched_at": (
                None if identity_changed
                else (
                    now if (info is not None or stats is not None)
                    else existing.get("fetched_at")
                )
            ),
        }
        # Copy-on-write + durable rollback: in-memory состояние
        # меняется только после подтверждённой записи — иначе
        # читатели видели бы «committed-looking» привязку,
        # которой нет на диске.
        had_key = key in self._links
        old_link = self._links.get(key)
        self._links[key] = link
        try:
            self._save()
        except Exception:
            if had_key:
                self._links[key] = old_link
            else:
                self._links.pop(key, None)
            raise
        return dict(link)

    def update_snapshot(
        self,
        guild_id: int,
        user_id: int,
        *,
        info: dict[str, Any] | None = None,
        stats: dict[str, Any] | None = None,
        expected_rev: int | None = None,
        ff_uid: str | None = None,
        region: str | None = None,
    ) -> bool:
        """Обновить кэш API-данных привязки. False — запись отклонена.

        Fencing: ``expected_rev`` и/или ``ff_uid``+``region`` должны
        соответствовать ТЕКУЩЕЙ привязке — результат API-запроса,
        стартовавшего для старого UID, не перезапишет новую привязку.
        Подтверждённый снапшот сохраняется только для того же
        UID/region (partial failure: передаются только успешные поля).
        """
        key = self._key(guild_id, user_id)
        link = self._links.get(key)
        if link is None:
            return False
        if expected_rev is not None and (
            int(link.get("rev") or 0) != int(expected_rev)
        ):
            return False
        if ff_uid is not None and str(link.get("ff_uid")) != str(ff_uid):
            return False
        if region is not None and (
            str(link.get("region") or "").lower()
            != str(region or "").lower()
        ):
            return False
        # Snapshot изменяемых полей для durable rollback:
        # in-memory link мутируется только после _save().
        old_info = link.get("info")
        old_stats = link.get("stats")
        old_fetched = link.get("fetched_at")
        if info is not None:
            link["info"] = info
        if stats is not None:
            link["stats"] = stats
        link["fetched_at"] = time.time()
        try:
            self._save()
        except Exception:
            link["info"] = old_info
            link["stats"] = old_stats
            link["fetched_at"] = old_fetched
            raise
        return True

    def remove_link(self, guild_id: int, user_id: int) -> bool:
        """Удалить привязку. True — запись существовала."""
        key = self._key(guild_id, user_id)
        if key not in self._links:
            return False
        # Bump rev-монотонность: relink после unlink получит
        # новый rev, старый in-flight ответ не совпадёт.
        self._next_rev(key)
        old_link = self._links.pop(key)
        try:
            self._save()
        except Exception:
            # Durable-запись не подтверждена — возвращаем
            # in-memory состояние: unlink не «псевдо-успешен».
            self._links[key] = old_link
            raise
        return True

    @staticmethod
    def snapshot_age(link: dict[str, Any]) -> float | None:
        """Возраст кэша в секундах (None — снапшота не было)."""
        ts = link.get("fetched_at")
        try:
            ts = float(ts)
        except (TypeError, ValueError):
            return None
        return max(0.0, time.time() - ts)


ff_links_store = FFLinksStore()
