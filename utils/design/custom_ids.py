"""Единый реестр custom_id для новых UI-элементов Experience 4.0.

Правила (UI_CONTRACT C-2, DECISIONS D-4):
- Новые элементы обязаны использовать build_custom_id/parse_custom_id;
- префиксы-namespace: ``hub:`` (tournament), ``phub:`` (player),
  ``info:`` (info/help), ``cfg:`` (control/config) — существующие
  public custom_id НЕ меняются и не парсятся этим helper'ом;
- custom_id <= 100 символов (лимит Discord), только безопасный
  алфавит сегментов;
- парсинг всегда возвращает кортеж (namespace, *parts) — guild-check
  и валидация выполняются обработчиком, не здесь.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# Лимиты и алфавит
# ---------------------------------------------------------------------------

MAX_CUSTOM_ID_LENGTH = 100  # лимит Discord для custom_id

# Сегмент: латиница/цифры/_-. — без ':' (разделитель) и пробелов.
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")

# Зарегистрированные namespace-префиксы Experience 4.0.
PREFIX_HUB = "hub"
PREFIX_PHUB = "phub"
PREFIX_INFO = "info"
PREFIX_CFG = "cfg"

KNOWN_PREFIXES: frozenset[str] = frozenset(
    {PREFIX_HUB, PREFIX_PHUB, PREFIX_INFO, PREFIX_CFG}
)

_EXTRA_PREFIXES: set[str] = set()


class CustomIdError(ValueError):
    """Недопустимый custom_id (длина, символы, неизвестный префикс)."""


def register_prefix(namespace: str) -> None:
    """Зарегистрировать дополнительный namespace (только через PR 04/08).

    Использовать осознанно: новый префикс — это новый dispatch-контракт.
    """
    if not _SEGMENT_RE.match(namespace):
        raise CustomIdError(f"invalid namespace: {namespace!r}")
    _EXTRA_PREFIXES.add(namespace)


def known_prefixes() -> frozenset[str]:
    return KNOWN_PREFIXES | frozenset(_EXTRA_PREFIXES)


def _check_segment(part: object, *, field: str = "part") -> str:
    s = str(part)
    if not _SEGMENT_RE.match(s):
        raise CustomIdError(f"invalid {field}: {s!r}")
    return s


# ---------------------------------------------------------------------------
# Build / parse
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ParsedCustomId:
    """Результат parse_custom_id.

    ``namespace`` — один из hub/phub/info/cfg (или зарегистрированный);
    ``parts`` — кортеж сегментов после ``namespace:``.
    """

    namespace: str
    parts: tuple[str, ...]

    @property
    def kind(self) -> str:
        """Первый сегмент после namespace (подтип панели/действия)."""
        return self.parts[0] if self.parts else ""

    @property
    def action(self) -> str:
        """Последний сегмент — обычно имя действия."""
        return self.parts[-1] if self.parts else ""


def build_custom_id(namespace: str, *parts: object) -> str:
    """Собрать custom_id вида ``<ns>:<part>:<part>:...``.

    Пример::

        build_custom_id("hub", "tournament", 42, "open")
        # -> "hub:tournament:42:open"

    Бросает CustomIdError при неизвестном namespace, недопустимых
    символах или превышении лимита 100 символов.
    """
    ns = _check_segment(namespace, field="namespace")
    if ns not in known_prefixes():
        raise CustomIdError(f"unknown namespace: {ns!r}")
    if not parts:
        raise CustomIdError("custom_id requires at least one part")
    segments = [ns, *(_check_segment(p) for p in parts)]
    cid = ":".join(segments)
    if len(cid) > MAX_CUSTOM_ID_LENGTH:
        raise CustomIdError(
            f"custom_id too long ({len(cid)} > {MAX_CUSTOM_ID_LENGTH}): {cid!r}"
        )
    return cid


def parse_custom_id(custom_id: str | None) -> ParsedCustomId | None:
    """Разобрать custom_id, созданный build_custom_id.

    Возвращает None для чужих/legacy custom_id (без зарегистрированного
    префикса) — они не должны перехватываться новым dispatch'ем.
    Бросает CustomIdError только для строк, которые НАЧИНАЮТСЯ с
    известного префикса, но malformed (защита от подделки внутри
    собственного namespace).
    """
    if not custom_id or not isinstance(custom_id, str):
        return None
    if len(custom_id) > MAX_CUSTOM_ID_LENGTH:
        return None
    head, sep, rest = custom_id.partition(":")
    if not sep or head not in known_prefixes():
        return None
    if not rest:
        raise CustomIdError(f"empty custom_id body: {custom_id!r}")
    parts = tuple(rest.split(":"))
    for p in parts:
        if not _SEGMENT_RE.match(p):
            raise CustomIdError(f"invalid segment in {custom_id!r}")
    return ParsedCustomId(namespace=head, parts=parts)


def is_managed_custom_id(custom_id: str | None) -> bool:
    """True, если custom_id принадлежит Experience 4.0 namespace."""
    try:
        return parse_custom_id(custom_id) is not None
    except CustomIdError:
        # malformed внутри managed-префикса — считаем managed,
        # чтобы dispatch мог вернуть deactivated/ошибку, а не молчать.
        if custom_id and ":" in custom_id:
            head = custom_id.split(":", 1)[0]
            return head in known_prefixes()
        return False
