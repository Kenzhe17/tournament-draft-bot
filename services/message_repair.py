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
import re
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


# ------------------------------------------------------------------
# R1: durable attempt identity (marker)
# ------------------------------------------------------------------
#
# Каждый repair-attempt получает уникальный token (uuid), который
# хранится в durable intent И рендерится в само Discord-сообщение
# как muted-строка ``-# rz3 repair · <token>``. Reconciliation
# доказывает владение по marker'у (exact match), а payload hash —
# только вторичное integrity-доказательство: hash-only matching
# остаётся для legacy intent'ов без marker'а.

MARKER_PREFIX = "rz3 repair · "


def repair_marker_line(token: str) -> str:
    """Muted-строка маркера для встраивания в карточку."""
    return f"-# {MARKER_PREFIX}{token}"


def append_repair_marker(payload: Any, token: str) -> bool:
    """Добавить marker-строку в карточку (top-level TextDisplay).

    Top-level LayoutView-компонент — ActionRow'ы остаются
    последними внутри Container, порядок компонентов Discord
    не нарушается. Одна muted-строка, без redesign карточки.
    """
    try:
        payload.add_item(discord.ui.TextDisplay(
            content=repair_marker_line(token)))
        return True
    except Exception:
        return False


def marker_in_texts(texts: str, token: str) -> bool:
    """Точный маркер attempt'а: token — hex-идентификатор, не
    substring (вхождение внутри более длинной hex-строки не
    засчитывается)."""
    if not token:
        return False
    return re.search(
        rf"(?<![0-9A-Za-z]){re.escape(token)}(?![0-9A-Za-z])",
        texts) is not None


async def verify_known_receipt(
    msg,
    *,
    bot_user,
    guild_id: int,
    channel_id: int,
    marker: Optional[str] = None,
    payload_sig: Optional[str] = None,
) -> bool:
    """P2: durable receipt identity — существование сообщения
    НЕ доказывает владение. Проверяем:

    - автор — сам бот;
    - guild и channel совпадают с durable binding;
    - attempt marker (token) при наличии в intent;
    - payload hash (payload_sig) — обязательно для legacy
      intent без token; при наличии token hash проверяется
      как secondary integrity.

    Непроверяемая/чужая/legacy-unverifiable identity → False:
    вызывающий трактует исход как ambiguous/review, НИКОГДА
    не release и не commit по одному факту существования.
    """
    bot_id = getattr(bot_user, "id", bot_user)
    if not bot_id or getattr(getattr(msg, "author", None),
                             "id", None) != bot_id:
        return False
    msg_guild = getattr(msg, "guild", None)
    if msg_guild is not None and getattr(msg_guild, "id", None) \
            != guild_id:
        return False
    msg_channel = getattr(msg, "channel", None)
    if msg_channel is not None and getattr(msg_channel, "id", None) \
            != channel_id:
        return False
    try:
        texts = message_text_dump(msg)
    except Exception:
        return False
    # Channel-bound fetch уже гарантирует channel, но проверяем
    # явно: receipt из чужого канала не является нашим.
    if not marker and not payload_sig:
        # Нет ни attempt marker, ни payload hash — identity
        # недоказуема даже при bot author: fail closed.
        return False
    if marker and not marker_in_texts(texts, marker):
        return False
    if payload_sig and dump_hash(texts) != payload_sig:
        return False
    return True


async def find_replacement_message(
    channel,
    *,
    after_id: int,
    expected_hash: str,
    bot_user,
    exclude_ids: Optional[set[int]] = None,
    guild_id: Optional[int] = None,
    scan_limit: int = RECONCILE_SCAN_LIMIT,
    expected_marker: Optional[str] = None,
) -> tuple[str, Optional[discord.Message]]:
    """Найти отправленную нами замену карточки в истории канала.

    Возвращает ("found", msg) | ("absent", None) | ("ambiguous", None).

    - found: РОВНО ОДНО сообщение бота в канале/guild после after_id,
      проходящее identity-проверку. Несколько совпадений —
      ambiguous (неоднозначная идентичность).
    - absent: скан ЗАВЕРШЁН (выборка не уперлась в лимит), все
      сообщения идентифицированы и совпадений нет — send точно
      не состоялся.
    - ambiguous: скан неполный (упёрся в лимит), совпадений
      несколько, identity parse failure, marker найден но hash
      разошёлся, или история недоступна — fail closed.

    R1 identity: при ``expected_marker`` (attempt token из
    durable intent) совпадение требует И marker, И payload hash —
    marker доказывает попытку, hash — целостность контента.
    Marker без hash-match → ambiguous (integrity-конфликт, не
    auto-adoption). Hash без marker → НЕ совпадение: одинаковый
    контент без нашего attempt-маркера не усыновляется.
    Без ``expected_marker`` (legacy intent) — hash-only matching,
    консервативно как раньше.

    Bounded scan никогда не трактуется как доказанное отсутствие.
    """
    exclude = set(exclude_ids or set())
    exclude.add(after_id)
    bot_id = getattr(bot_user, "id", bot_user)
    matches: list[discord.Message] = []
    marker_conflicts = 0
    parse_failed = False
    scanned = 0
    try:
        async for msg in channel.history(
            limit=scan_limit,
            after=discord.Object(after_id),
        ):
            scanned += 1
            if guild_id is not None:
                msg_guild = getattr(msg, "guild", None)
                if msg_guild is not None and msg_guild.id != guild_id:
                    continue
            if not bot_id or getattr(msg.author, "id", None) != bot_id:
                continue
            if msg.id in exclude:
                continue
            try:
                texts = message_text_dump(msg)
            except Exception:
                # Идентичность сообщения не проверена — не
                # «совпадения нет».
                parse_failed = True
                continue
            hash_hit = dump_hash(texts) == expected_hash
            if expected_marker:
                if marker_in_texts(texts, expected_marker):
                    if hash_hit:
                        matches.append(msg)
                    else:
                        # Наш attempt-маркер есть, контент
                        # разошёлся — integrity-конфликт.
                        marker_conflicts += 1
                # hash_hit без marker — чужое/legacy сообщение,
                # не наш attempt: не считаем.
            elif hash_hit:
                matches.append(msg)
            if len(matches) > 1:
                return "ambiguous", None
    except discord.HTTPException:
        return "ambiguous", None
    except Exception:
        return "ambiguous", None
    if scanned >= scan_limit:
        # Скан упёрся в лимит — за окном могли быть ещё сообщения.
        # Неполный скан ≠ доказанное отсутствие И не доказанная
        # уникальность: даже единственный match не принимается.
        return "ambiguous", None
    if marker_conflicts:
        return "ambiguous", None
    if parse_failed:
        # Хотя бы одно сообщение не удалось идентифицировать —
        # отсутствие/уникальность НЕ доказаны.
        return "ambiguous", None
    if len(matches) == 1:
        return "found", matches[0]
    if len(matches) > 1:
        return "ambiguous", None
    return "absent", None
