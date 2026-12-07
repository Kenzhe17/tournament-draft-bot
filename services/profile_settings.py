"""Настройки профиля для D8-эфемерных интерфейсов.

Те же правила, что у /player set bio|birthday: валидация,
7-дневный кулдаун на поле (storage/profile_cooldowns), владелец
бота без кулдауна. Не меняет расчёт рейтинга и не обходит
существующие проверки — только переиспользует stores.
"""

from __future__ import annotations

import logging
from datetime import datetime

from config import BOT_OWNER_ID
from storage.player_stats_store import player_stats_store
from storage.profile_cooldowns import profile_cooldowns

logger = logging.getLogger(__name__)

BIO_MAX = 256
BIRTHDAY_FORMATS = ("%d.%m.%Y", "%Y-%m-%d")
_BIRTHDAY_CLEAR = {"-", "—", "none", "нет"}


async def _save_field(
    guild_id: int, user_id: int, name: str, field: str, value: str
) -> None:
    """Как _save_profile_field у /player set: set для новых, update для старых."""
    from views.profile_view import _default_stats

    stats = await player_stats_store.get(guild_id, user_id)
    if stats is None:
        stats = _default_stats(guild_id, user_id, name)
        setattr(stats, field, value)
        await player_stats_store.set(stats)
    else:
        setattr(stats, field, value)
        await player_stats_store.update(guild_id, user_id, stats)


async def _cooldown_left(guild_id: int, user_id: int, field: str) -> int:
    if user_id == BOT_OWNER_ID:
        return 0
    return profile_cooldowns.seconds_left(guild_id, user_id, field)


async def set_description(
    guild_id: int, user_id: int, name: str, text: str
) -> tuple[bool, str]:
    """Установить bio. -> (ok, user-facing message)."""
    text = (text or "").strip()
    if not text:
        return False, "Описание не может быть пустым."
    if len(text) > BIO_MAX:
        return False, f"Описание слишком длинное (максимум {BIO_MAX} символов)."
    left = await _cooldown_left(guild_id, user_id, "description")
    if left > 0:
        from storage.profile_cooldowns import format_remaining
        return False, (
            "Это поле можно менять раз в 7 дней. "
            f"Осталось: {format_remaining(left)}"
        )
    await _save_field(guild_id, user_id, name, "description", text)
    profile_cooldowns.mark_changed(guild_id, user_id, "description")
    return True, "Описание профиля обновлено."


async def set_birthday(
    guild_id: int, user_id: int, name: str, raw: str
) -> tuple[bool, str]:
    """Установить день рождения ДД.ММ.ГГГГ. -> (ok, message)."""
    raw = (raw or "").strip()
    new_value = ""
    if raw not in _BIRTHDAY_CLEAR:
        normalized = None
        for fmt in BIRTHDAY_FORMATS:
            try:
                normalized = datetime.strptime(raw, fmt).strftime("%d.%m.%Y")
                break
            except ValueError:
                continue
        if not normalized:
            return False, (
                "Неверный формат даты. Используйте ДД.ММ.ГГГГ "
                "(например, 25.12.2004)."
            )
        new_value = normalized
    left = await _cooldown_left(guild_id, user_id, "birthday")
    if left > 0:
        from storage.profile_cooldowns import format_remaining
        return False, (
            "Это поле можно менять раз в 7 дней. "
            f"Осталось: {format_remaining(left)}"
        )
    await _save_field(guild_id, user_id, name, "birthday", new_value)
    profile_cooldowns.mark_changed(guild_id, user_id, "birthday")
    suffix = "" if new_value else " Дата убрана."
    return True, f"День рождения обновлён.{suffix}"
