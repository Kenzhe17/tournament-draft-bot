"""Runtime capability resolver — единая read-path точка для
feature-флагов и env-гейтов (UI_CONTRACT C-3, SESSION 01).

``resolve_capabilities(guild_id) -> frozenset[str]`` возвращает
набор строковых capability-ключей, которые UI может проверять
через ``UiAction.requires``. Поведение — fail closed:

- guild вне ``ALLOWED_GUILD_IDS`` (когда allowlist задан) → пустой
  набор;
- ``settings_service`` недоступен (БД/инициализация) → ни одна
  настройка из PG не считается включённой: capability не выдаётся
  при ошибке чтения;
- ключ ``feature.*`` отсутствует в реестре или guild-scope без
  guild_id → capability не выдаётся;
- env-гейты читаются из ``config`` (те же константы, что используют
  consumers) — ошибка чтения env невозможна по построению.

``diagnose_capabilities`` — тот же расчёт, но с типизированным
результатом: отличает «выключено флагом» от «не удалось прочитать
конфигурацию» (degraded) и от «guild не разрешён». Для различения
OFF и сбоя инфраструктуры используется она, а не frozenset.

Модуль ничего не кэширует сам — ``settings_service`` уже
кэширует значения и инвалидирует через LISTEN/NOTIFY + poll.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


# ----------------------------------------------------------------------
# Типизированный результат диагностики
# ----------------------------------------------------------------------

@dataclass(frozen=True)
class CapabilityStatus:
    """Состояние одного capability-ключа.

    ``source``:
      - ``"setting"`` — единственный источник feature.<name>_enabled;
      - ``"setting+env"`` — feature-флаг И env-гейт (напр. matchmaking);
      - ``"env"`` — только env-флаг (voice_control, cashcup, …);
      - ``"unregistered"`` — feature-ключ ещё не зарегистрирован
        (панели 05/06/07 добавят через patch request);
      - ``"degraded"`` — settings_service недоступен, значение
        прочитать нельзя (fail closed: capability НЕ выдан);
      - ``"error"`` — чтение завершилось исключением (fail closed).
    """

    name: str
    enabled: bool
    source: str
    detail: str = ""


@dataclass(frozen=True)
class CapabilitiesDiagnostics:
    """Полный снимок resolve_capabilities для diagnostics-вывода.

    Не содержит секретов: только имена capability-ключей, булевы
    статусы и машинные коды источников.
    """

    guild_id: int | None
    guild_permitted: bool
    settings_available: bool
    degraded: bool
    capabilities: frozenset[str]
    statuses: tuple[CapabilityStatus, ...] = field(default_factory=tuple)


# ----------------------------------------------------------------------
# Таблица capability → источники
# ----------------------------------------------------------------------

# Env-гейты: capability name → callable() -> bool.
# Читают config-константы (те же значения, что видят consumers) —
# поэтому поведение совпадает с runtime даже если env изменился
# после импорта (constants фиксируются при старте, как и гейты
# в cogs). Тесты могут подменять config-атрибуты через monkeypatch.
def _env_flag(attr: str) -> Any:
    import config
    return bool(getattr(config, attr, False))


def _env_br_test(guild_id: int | None) -> bool:
    """BR test-инструменты: env-флаг И guild allowlist."""
    import config
    if not getattr(config, "BR_TEST_ENABLED", False):
        return False
    if guild_id is None:
        return False
    return int(guild_id) in getattr(config, "BR_TEST_GUILD_IDS", set())


def _env_freefire() -> bool:
    """Free Fire quiz: включён наличием API-ключа (сам ключ — секрет,
    capability возвращает только факт настройки)."""
    return bool(os.getenv("FREEFIRE_API_KEY", "").strip())


# capability → (env_check|None, описание). Env-only capabilities
# не имеют feature.* ключа и работают как deployment kill-switch.
_ENV_CAPABILITIES: tuple[tuple[str, Any, str], ...] = (
    ("voice_control", lambda gid: _env_flag("VOICE_CONTROL_ENABLED"),
     "Voice Control Center (/voice)"),
    ("cashcup", lambda gid: _env_flag("CASHCUP_ENABLED"),
     "CASH CUP турнир (/cashcup)"),
    ("cashcup_test", lambda gid: (
        _env_flag("CASHCUP_TEST_ENABLED") and _env_flag("CASHCUP_ENABLED")),
     "Тестовая панель CASH CUP (/тест, staging only)"),
    ("br_test", _env_br_test,
     "BR test-инструменты (test_fill/test_teams/test_stats)"),
    ("freefire", lambda gid: _env_freefire(),
     "Free Fire профиль/статистика (/ff)"),
)

# Env-гейты, которые дополнительно ограничивают feature-флаги:
# capability → config attr, который должен быть True.
_FEATURE_ENV_GATES: dict[str, str] = {
    "matchmaking": "MM_ENABLED",
}

_FEATURE_PREFIX = "feature."
_FEATURE_SUFFIX = "_enabled"


def _feature_capability_name(key: str) -> str | None:
    """feature.<name>_enabled → <name>; прочие ключи → None."""
    if not (key.startswith(_FEATURE_PREFIX)
            and key.endswith(_FEATURE_SUFFIX)):
        return None
    name = key[len(_FEATURE_PREFIX):-len(_FEATURE_SUFFIX)]
    return name or None


def registered_capabilities() -> frozenset[str]:
    """Имена capability, для которых есть feature.* SettingDef.

    Синхронно, без обращения к БД — используется для документации
    и тестов. Новые панели 05/06/07 регистрируют
    ``feature.<name>_enabled`` через patch request — их ключи
    подхватываются автоматически.
    """
    from services import settings_registry as registry

    names = set()
    for d in registry.all_defs():
        if d.type != "bool":
            continue
        name = _feature_capability_name(d.key)
        if name:
            names.add(name)
    return frozenset(names)


# ----------------------------------------------------------------------
# Resolve
# ----------------------------------------------------------------------

async def diagnose_capabilities(
    guild_id: int | None,
) -> CapabilitiesDiagnostics:
    """Полный fail-closed расчёт capabilities с типизацией причин."""
    import config
    from services.settings_service import settings_service

    guild_permitted = True
    if guild_id is not None:
        guild_permitted = bool(config.guild_allowed(int(guild_id)))

    service_available = bool(getattr(settings_service, "available", False))
    statuses: list[CapabilityStatus] = []
    granted: set[str] = set()

    if not guild_permitted:
        return CapabilitiesDiagnostics(
            guild_id=guild_id,
            guild_permitted=False,
            settings_available=service_available,
            degraded=False,
            capabilities=frozenset(),
            statuses=(CapabilityStatus(
                name="*", enabled=False, source="guild_blocked",
                detail="guild is not in ALLOWED_GUILD_IDS"),),
        )

    # --- feature.* флаги (PG runtime) -------------------------------
    feature_names = registered_capabilities()
    for name in sorted(feature_names):
        key = f"{_FEATURE_PREFIX}{name}{_FEATURE_SUFFIX}"
        env_attr = _FEATURE_ENV_GATES.get(name)
        env_ok = _env_flag(env_attr) if env_attr else True

        if not service_available:
            statuses.append(CapabilityStatus(
                name=name, enabled=False, source="degraded",
                detail="settings_service unavailable"))
            continue

        try:
            value = await settings_service.get(guild_id, key)
        except KeyError:
            statuses.append(CapabilityStatus(
                name=name, enabled=False, source="unregistered",
                detail=f"{key} not in settings registry"))
            continue
        except Exception as exc:  # noqa: BLE001 — fail closed
            logger.warning("capabilities: read %s failed: %s", key, exc)
            statuses.append(CapabilityStatus(
                name=name, enabled=False, source="error",
                detail=type(exc).__name__))
            continue

        enabled = bool(value) and env_ok
        source = "setting+env" if env_attr else "setting"
        detail = ""
        if value and env_attr and not env_ok:
            detail = f"env gate {env_attr} is off"
        elif not value and env_attr and not env_ok:
            detail = f"flag off; env gate {env_attr} also off"
        statuses.append(CapabilityStatus(
            name=name, enabled=enabled, source=source, detail=detail))
        if enabled:
            granted.add(name)

    # --- env-only capabilities --------------------------------------
    for name, check, _desc in _ENV_CAPABILITIES:
        try:
            enabled = bool(check(guild_id))
        except Exception as exc:  # noqa: BLE001 — fail closed
            logger.warning("capabilities: env check %s failed: %s",
                           name, exc)
            enabled = False
        statuses.append(CapabilityStatus(
            name=name, enabled=enabled, source="env"))
        if enabled:
            granted.add(name)

    degraded = (not service_available) and bool(feature_names)
    return CapabilitiesDiagnostics(
        guild_id=guild_id,
        guild_permitted=True,
        settings_available=service_available,
        degraded=degraded,
        capabilities=frozenset(granted),
        statuses=tuple(statuses),
    )


async def resolve_capabilities(guild_id: int | None) -> frozenset[str]:
    """Эффективный набор capabilities для guild (fail closed).

    Пустой набор означает «ничего не разрешено» — это покрывает
    и явный OFF, и недоступность конфигурации, и чужой guild.
    Для различения причин использовать ``diagnose_capabilities``.
    """
    diag = await diagnose_capabilities(guild_id)
    return diag.capabilities


def capability_status_map(
    diag: CapabilitiesDiagnostics,
) -> dict[str, CapabilityStatus]:
    """statuses → {name: CapabilityStatus} для удобного доступа."""
    return {s.name: s for s in diag.statuses}
