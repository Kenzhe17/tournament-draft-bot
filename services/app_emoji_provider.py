"""Application Emoji provider — SESSION 21 P1.1.

Кэш application-owned emoji (discord.py 2.7.1:
``Client.fetch_application_emojis()``). Приложение владеет
emoji с canonical ``rz_*`` именами — они доступны в сообщениях
и компонентах БЕЗ присутствия в ``guild.emojis``.

Контракт:
- fetch ОДИН раз при startup (``warm``), дальше — только
  bounded refresh по TTL (``maybe_refresh``, по умолчанию
  не чаще MIN_REFRESH_INTERVAL);
- НИКАКИХ HTTP-вызовов Discord на каждый render — резолвер
  синхронный, читает только in-memory кэш;
- валидация при загрузке: имя ``^[a-z0-9_]{2,32}$``, id —
  snowflake, animated — bool; невалидные записи отбрасываются;
- удалённый/отсутствующий emoji → miss → unicode fallback
  (fail-safe; кэш самоочищается bounded refresh'ем);
- lookup — по ТОЧНОМУ canonical Discord name;
- НИКАКИХ fabricated IDs, генерации/загрузки/удаления emoji.

Порядок резолва canonical ``rz_*`` (utils/design/emojis.py):
explicit override (RZ3_EMOJI_* env / EMOJI_IDS — существующий
production/staging контракт сохраняется) → application emoji
→ unicode fallback. Override и app-emoji не смешиваются:
наличие explicit override означает явную identity конфигурацию.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

logger = logging.getLogger(__name__)

_NAME_RE = re.compile(r"^[a-z0-9_]{2,32}$")
_SNOWFLAKE_MAX = (1 << 63) - 1
MIN_REFRESH_INTERVAL = 300.0  # 5 минут — bounded refresh

_cache: dict[str, Any] = {}
_loaded = False
_last_fetch = 0.0   # последний УСПЕШНЫЙ fetch
_last_attempt = 0.0  # последний fetch-ATTEMPT (успех или сбой)


def _valid(emoji: Any) -> bool:
    """Валидация name/id/animated перед кэшированием."""
    name = getattr(emoji, "name", None)
    if not name or not _NAME_RE.fullmatch(str(name)):
        return False
    try:
        eid = int(getattr(emoji, "id", 0) or 0)
    except (TypeError, ValueError):
        return False
    if not (15 <= len(str(eid)) <= 19) or eid > _SNOWFLAKE_MAX:
        return False
    anim = getattr(emoji, "animated", None)
    return anim is None or isinstance(anim, bool)


def _store(emojis: list[Any]) -> int:
    global _loaded
    new_cache: dict[str, Any] = {}
    for e in emojis or []:
        if _valid(e):
            new_cache[str(e.name)] = e
    _cache.clear()
    _cache.update(new_cache)
    _loaded = True
    return len(new_cache)


async def warm(client: Any) -> int:
    """Fetch application emojis один раз (startup lifecycle).

    Возвращает число валидных emoji в кэше; при ошибке fetch —
    0 и кэш остаётся пустым (все ключи → unicode fallback)."""
    global _last_fetch, _last_attempt
    if client is None:
        return 0
    _last_attempt = time.monotonic()
    try:
        emojis = await client.fetch_application_emojis()
    except Exception:
        logger.warning("app emoji fetch failed", exc_info=True)
        _loaded = True
        _last_fetch = _last_attempt
        return 0
    _last_fetch = _last_attempt
    count = _store(list(emojis or []))
    logger.info("app emoji provider: %d emoji cached", count)
    return count


async def maybe_refresh(client: Any) -> bool:
    """Bounded refresh: не чаще MIN_REFRESH_INTERVAL по ЛЮБОЙ
    попытке (включая сбойные — ошибка не должна превращать
    refresh в retry-storm).

    Вызывать из редких фоновых задач (startup/periodic),
    НЕ из render-path."""
    global _last_attempt
    if client is None:
        return False
    now = time.monotonic()
    if _last_attempt and now - _last_attempt < MIN_REFRESH_INTERVAL:
        return False
    _last_attempt = now
    try:
        emojis = await client.fetch_application_emojis()
    except Exception:
        logger.debug("app emoji refresh failed", exc_info=True)
        return False
    _last_fetch = now
    _store(list(emojis or []))
    return True


def get(name: str) -> Any | None:
    """Синхронный lookup по точному имени (без HTTP)."""
    if not _loaded:
        return None
    return _cache.get(str(name or ""))


def is_loaded() -> bool:
    return _loaded


def reset() -> None:
    """Test hook: очистить кэш."""
    global _loaded, _last_fetch, _last_attempt
    _cache.clear()
    _loaded = False
    _last_fetch = 0.0
    _last_attempt = 0.0
