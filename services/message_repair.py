"""Shared repair-intent helpers for tournament main cards.

Единый протокол для Classic (JsonStore) и Ultimatum (PG):
намерение repair резервируется ДО Discord send, исход send
фиксируется явно, а неизвестная доставка разрешается только
через reconciliation по истории канала — без blind retry.

Это НЕ отдельный publication framework: состояние intent
хранится в authoritative tournament binding (Tournament.card_repair
/ ult2_tournaments.repair_state), а не в новом реестре.
"""

from __future__ import annotations

import hashlib
from typing import Any, Optional

import discord

# Свежий claim считается живым владельцем; более старый —
# брошенный (restart/crash) и может быть перехвачен после
# reconciliation.
REPAIR_CLAIM_TTL = 600.0

# Сколько последних сообщений канала сканируем при reconcile.
RECONCILE_SCAN_LIMIT = 25

_STATE_CLAIMED = "claimed"
_STATE_UNKNOWN = "sent_unknown"

# Текстовые атрибуты компонентов, значимые для идентичности карточки.
_TEXT_ATTRS = (
    "content", "label", "placeholder", "title", "description",
    "value", "custom_id", "disabled",
)
# Атрибуты-контейнеры, которые обходятся рекурсивно.
_CHILD_ATTRS = ("children", "accessory", "options", "items")


def claim_is_fresh(repair: Optional[dict], now: Optional[float] = None) -> bool:
    """True — claim свежий: другой repair-владелец предположительно жив."""
    if not repair:
        return False
    if repair.get("state") != _STATE_CLAIMED:
        return False
    import time
    now = time.time() if now is None else now
    return (now - float(repair.get("claimed_at") or 0)) < REPAIR_CLAIM_TTL


def payload_text_dump(payload: Any) -> str:
    """Нормализованный текстовый дамп LayoutView/View payload.

    Одинаково работает для discord.ui.* (исходящий payload) и
    discord.components.* (полученное сообщение) — сравнение по
    значениям атрибутов, а не по классам.
    """
    parts: list[str] = []
    _iter_into(payload, parts)
    return "\x1f".join(parts)


def _iter_into(obj: Any, parts: list[str]) -> None:
    if obj is None:
        return
    for attr in _TEXT_ATTRS:
        value = getattr(obj, attr, None)
        if isinstance(value, str) and value:
            parts.append(value)
        elif isinstance(value, bool):
            parts.append("1" if value else "0")
    for child_attr in _CHILD_ATTRS:
        children = getattr(obj, child_attr, None)
        if children is None:
            continue
        if isinstance(children, (list, tuple)):
            for child in children:
                _iter_into(child, parts)
        else:
            _iter_into(children, parts)


def message_text_dump(message: discord.Message) -> str:
    """Текстовый дамп полученного Discord-сообщения."""
    parts: list[str] = [message.content or ""]
    for comp in getattr(message, "components", None) or []:
        _iter_into(comp, parts)
    # Обычные embed (не CV2) — title+description+fields+footer.
    for emb in getattr(message, "embeds", None) or []:
        parts.append(emb.title or "")
        parts.append(emb.description or "")
        for f in emb.fields:
            parts.append(f.name or "")
            parts.append(f.value or "")
        if emb.footer:
            parts.append(emb.footer.text or "")
    return "\x1f".join(p for p in parts if p)


def dump_hash(dump: str) -> str:
    return hashlib.sha1(dump.encode("utf-8")).hexdigest()


async def find_replacement_message(
    channel,
    *,
    after_id: int,
    expected_hash: str,
    bot_user,
    exclude_ids: Optional[set[int]] = None,
) -> tuple[str, Optional[discord.Message]]:
    """Найти отправленную нами замену карточки в истории канала.

    Возвращает ("found", msg) | ("absent", None) | ("ambiguous", None).

    - found: сообщение бота после after_id, чей текстовый дамп
      совпадает с ожидаемым payload;
    - absent: новых сообщений бота после after_id нет вообще —
      send точно не состоялся, blind retry безопасен;
    - ambiguous: новые сообщения есть, но совпадения нет —
      доставка не доказана, retry запрещён.
    """
    exclude = set(exclude_ids or set())
    exclude.add(after_id)
    saw_candidate = False
    try:
        async for msg in channel.history(
            limit=RECONCILE_SCAN_LIMIT,
            after=discord.Object(after_id),
        ):
            if not bot_user or msg.author != bot_user:
                continue
            if msg.id in exclude:
                continue
            saw_candidate = True
            if dump_hash(message_text_dump(msg)) == expected_hash:
                return "found", msg
    except discord.HTTPException:
        return "ambiguous", None
    except Exception:
        return "ambiguous", None
    return ("ambiguous", None) if saw_candidate else ("absent", None)
