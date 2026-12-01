"""Реестр extension-игр спонтанных событий.

Источник истины для «поддерживаемых типов» за пределами 12
legacy-игр (services/event_games.GAME_DEFS). Legacy-типы
регистрировать ЗАПРЕЩЕНО — они обслуживаются встроенным
кодом engine; extension-реестр только добавляет новые id.

Обнаружение: ``discover()`` однократно импортирует все модули
``services.event_types.<game_id>`` через pkgutil — каждый
модуль обязан быть import-safe (без Discord/PG/сети на
верхнем уровне). ``register()`` также вызывается вручную
(тестовые fixture-модули).
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
import sys
from typing import Iterable

from services.event_types.spec import (
    CONTRACT_VERSION,
    RESERVED_GAME_IDS,
    GameSpec,
    default_action_allowed,
    default_attempt_shaped,
)

logger = logging.getLogger(__name__)

_PKG = "services.event_types"

_specs: dict[str, GameSpec] = {}
_discovered = False


def register(spec: GameSpec) -> GameSpec:
    """Зарегистрировать GameSpec. Идемпотентно для того же
    объекта; конфликт game_id — ошибка (тихий override
    запрещён: два модуля не должны владеть одним типом)."""
    gid = spec.game_id
    existing = _specs.get(gid)
    if existing is not None:
        if existing is spec:
            return spec
        raise ValueError(
            f"game_id {gid!r} already registered "
            f"(module conflict)")
    if gid in RESERVED_GAME_IDS:
        raise ValueError(f"game_id {gid!r} is a legacy type")
    _specs[gid] = spec
    return spec


def get_spec(game_id: str | None) -> GameSpec | None:
    if not game_id:
        return None
    return _specs.get(str(game_id))


def is_extension(game_id: str | None) -> bool:
    """True — тип обслуживается extension-контрактом (не legacy)."""
    return game_id in _specs


def extension_ids() -> tuple[str, ...]:
    return tuple(sorted(_specs))


def catalog_game_ids() -> tuple[str, ...]:
    """Extension-типы с каталогом контента (spec.catalog)."""
    return tuple(sorted(
        gid for gid, s in _specs.items() if s.catalog is not None))


def media_game_ids() -> tuple[str, ...]:
    return tuple(sorted(
        gid for gid, s in _specs.items() if s.media is not None))


def all_supported_ids() -> tuple[str, ...]:
    """Legacy 12 + зарегистрированные extension (для autocomplete
    и валидации настроек)."""
    from services import event_games
    return tuple(event_games.GAME_ORDER) + extension_ids()


def discover() -> None:
    """Однократный импорт ``services.event_types.*`` модулей.

    Каждый модуль сам вызывает ``register(SPEC)`` (обычно в
    конце файла). Ошибка одного модуля логируется и не роняет
    остальные — недоступный тип просто не регистрируется
    (fail-closed: неизвестный id никогда не выбирается).
    """
    global _discovered
    if _discovered:
        return
    _discovered = True
    try:
        pkg = importlib.import_module(_PKG)
    except Exception:
        logger.exception("event_types package import failed")
        return
    for info in pkgutil.iter_modules(pkg.__path__, pkg.__name__ + "."):
        name = info.name.rsplit(".", 1)[-1]
        if name.startswith("_"):
            continue
        mod = sys.modules.get(info.name)
        if mod is None:
            try:
                mod = importlib.import_module(info.name)
            except Exception:
                logger.exception("event_types module %s import failed",
                                 info.name)
                continue
        spec = getattr(mod, "SPEC", None)
        if isinstance(spec, GameSpec):
            try:
                register(spec)
            except ValueError:
                logger.exception("event_types module %s register failed",
                                 info.name)


def reset_for_tests() -> None:
    """Сброс реестра (только для тестов)."""
    global _discovered
    _specs.clear()
    _discovered = False


# ------------------------------------------------------------- helpers

def spec_action_allowed(spec: GameSpec, action: str) -> bool:
    if spec.action_allowed is not None:
        try:
            return bool(spec.action_allowed(action))
        except Exception:
            return False
    return default_action_allowed(spec, action)


def spec_attempt_shaped(spec: GameSpec, text: str) -> bool:
    fn = spec.attempt_shaped or default_attempt_shaped
    try:
        return bool(fn(text))
    except Exception:
        return default_attempt_shaped(text)


def spec_public_deadline(spec: GameSpec, config) -> float | None:
    if spec.public_deadline is None:
        return None
    try:
        v = spec.public_deadline(config)
        return float(v) if v is not None else None
    except Exception:
        return None


def spec_close_deadline(spec: GameSpec, config) -> float | None:
    if spec.close_deadline is None:
        return None
    try:
        v = spec.close_deadline(config)
        return float(v) if v is not None else None
    except Exception:
        return None


def spec_phase_boundaries(spec: GameSpec, config) -> list[float]:
    if spec.phase_boundaries is None:
        return []
    try:
        out = spec.phase_boundaries(config) or []
        return sorted(float(x) for x in out)
    except Exception:
        return []


def spec_result_extra(spec: GameSpec, config, outcome) -> list[str]:
    if spec.result_extra is None:
        return []
    try:
        out = spec.result_extra(config, outcome) or []
        return [str(x) for x in out][:8]
    except Exception:
        return []


def spec_reveal(spec: GameSpec, config) -> str | None:
    if spec.reveal is None:
        return None
    try:
        v = spec.reveal(config)
        return str(v) if v is not None else None
    except Exception:
        return None


def spec_public_payload(spec: GameSpec, config, *, now=None,
                        start_ts=None) -> dict:
    """Публичная часть карточки; ошибка spec → пустой dict
    (карточка всё равно рендерится с призом/дедлайном)."""
    if spec.public_payload is None:
        return {}
    try:
        out = spec.public_payload(
            config, now=now, start_ts=start_ts)
        return dict(out) if isinstance(out, dict) else {}
    except Exception:
        logger.exception("public_payload failed game=%s",
                         spec.game_id)
        return {}


def spec_compute_outcome(spec: GameSpec, config, actions, prize,
                         now) -> dict:
    """Outcome игры; ошибка spec → безопасный no_winner."""
    try:
        out = spec.compute_outcome(config, actions, prize, now)
        if isinstance(out, dict) and isinstance(
                out.get("winners"), list):
            return out
    except Exception:
        logger.exception("compute_outcome failed game=%s",
                         spec.game_id)
    return {"winners": [], "reason": "spec_error", "payout": None,
            "detail": "ошибка вычисления итога"}


def eligible_extensions(disabled: Iterable[str] | None,
                        enabled_types: Iterable[str] | None,
                        weights: dict | None = None
                        ) -> list[str]:
    """Extension-типы, доступные для выбора прямо сейчас.

    Явный rollout: тип участвует только если его id есть в
    ``enabled_types`` (events.extension_enabled_types,
    per-guild) И он не в ``disabled``. Вес 0 в type_weights
    дополнительно исключает тип на уровне pick_game.
    """
    disabled_set = {str(d) for d in (disabled or [])}
    enabled_set = {str(e) for e in (enabled_types or [])}
    out = []
    for gid in extension_ids():
        if gid in disabled_set or gid not in enabled_set:
            continue
        out.append(gid)
    return out


def contract_version() -> int:
    return CONTRACT_VERSION
