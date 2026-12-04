"""Централизованный migration gate — Social Experience 5.0, P0.

Все ОДНОРАЗОВЫЕ миграционные операции запускаются только при
явно включённом флаге ``migration.operations_enabled``
(settings, scope=global, default OFF) или env
``MIGRATION_OPERATIONS_ENABLED=1`` для изолированного
ops-запуска на отдельной БД.

Под gate попадают:
- ``drain_blocked_minigame_sessions`` (on_ready);
- ``_recover_removed_op`` — recovery pet/egg/wardrobe операций;
- settlement операций ``kind='minigame_refund'`` (включая уже
  созданные до отключения gate — они остаются pending,
  обязательство сохраняется до явного разрешения).

НЕ под gate: обычный recovery сохранённых функций
(shop purchase/case/sell, nickname, blackjack, room publish,
settle_refund_debts для обычных kind).

Fail-closed: любая ошибка чтения флага трактуется как gate
закрыт. Обхода через on_ready / periodic sweep / Control Center /
ручные callbacks нет — все точки входа проверяют этот модуль.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

FLAG_KEY = "migration.operations_enabled"
ENV_VAR = "MIGRATION_OPERATIONS_ENABLED"

# shop_operations.kind, чьё авто-settlement является
# migration-specific операцией.
MIGRATION_OP_KINDS = frozenset({"minigame_refund"})

_TRUTHY = {"1", "true", "yes", "on"}


def _env_enabled() -> bool:
    return os.getenv(ENV_VAR, "").strip().lower() in _TRUTHY


async def migration_ops_enabled() -> bool:
    """True только при явном разрешении. Fail-closed."""
    if _env_enabled():
        return True
    try:
        from services.settings_service import settings_service

        return bool(await settings_service.get(None, FLAG_KEY))
    except Exception:
        logger.warning(
            "migration gate: flag read failed — treating as OFF",
            exc_info=True,
        )
        return False


def is_migration_op_kind(kind: str | None) -> bool:
    """Является ли shop_operations.kind миграционной операцией."""
    return kind in MIGRATION_OP_KINDS
