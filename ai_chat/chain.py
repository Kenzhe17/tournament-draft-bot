"""AIProviderChain — цепочка бесплатных провайдеров с failover.

Слоты строятся из env (AI_PROVIDER_CHAIN + AI_<NAME>_*).
Квоты/счётчики — в QuotaStore (ai_quota.json на DATA_DIR).
Платные модели отсекаются архитектурно: у openrouter разрешены
только ``:free``, у остальных провайдеров — фиксированные
allowlist-модели из env/спеки.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from .config import AIChatConfig
from .provider import (
    AIAuthError,
    AIProvider,
    AIProviderError,
    AIUnavailableError,
    AIDailyLimitError,
    AIRateLimitError,
    OpenAICompatibleProvider,
    _endpoint,
    get_provider,
)
from .quota_store import QuotaStore

logger = logging.getLogger(__name__)

_COOLDOWN_429 = 60.0
_COOLDOWN_ERROR = 60.0

# name -> спецификация провайдера. models — allowlist бесплатных
# моделей через запятую; group — общий счётчик квоты (пусто =
# отдельный счётчик на модель); free_only — только :free id.
_PROVIDER_SPECS: dict[str, dict] = {
    "gemini": {
        "base": "https://generativelanguage.googleapis.com/v1beta/openai",
        "models": (
            "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemma-4-31b-it"
        ),
        "rpd": 450,
        "enabled": True,
        "key_envs": ("AI_GEMINI_API_KEY",),
    },
    "groq": {
        "base": "https://api.groq.com/openai/v1",
        "models": (
            "qwen/qwen3.8-27b,openai/gpt-oss-120b,openai/gpt-oss-20b"
        ),
        "rpd": 90,
        "enabled": True,
        "key_envs": ("AI_GROQ_API_KEY", "AI_API_KEY"),
    },
    "openrouter": {
        "base": "https://openrouter.ai/api/v1",
        "models": (
            "z-ai/glm-5.3:free,"
            "nvidia/nemotron-3-ultra-550b-a55b:free,"
            "google/gemma-4-31b-it:free"
        ),
        "rpd": 50,
        "enabled": True,
        "key_envs": ("AI_OPENROUTER_API_KEY",),
        "group": "openrouter",
        "free_only": True,
    },
    "nvidia": {
        "base": "https://integrate.api.nvidia.com/v1",
        "models": "meta/llama-3.3-70b-instruct",
        "rpd": 0,
        "enabled": False,
        "key_envs": ("AI_NVIDIA_API_KEY",),
        "group": "nvidia",
    },
    "cloudflare": {
        "base": "",
        "models": "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        "rpd": 500,
        "enabled": False,
        "key_envs": ("AI_CLOUDFLARE_API_TOKEN",),
        "group": "cloudflare",
        "account_env": "AI_CLOUDFLARE_ACCOUNT_ID",
    },
}

_TRUE = {"1", "true", "yes", "on"}


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if not raw:
        return default
    return raw.lower() in _TRUE


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    try:
        return max(minimum, int(_env(name, str(default))))
    except ValueError:
        return default


def _csv_env(name: str) -> list[str]:
    return [p.strip() for p in _env(name).split(",") if p.strip()]


def _seconds_to_utc_midnight() -> float:
    now = datetime.now(timezone.utc)
    midnight = (now + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return max(1.0, (midnight - now).total_seconds())


@dataclass
class ProviderSlot:
    """Один провайдер+модель в цепочке."""

    key: str                 # "provider:model" — ключ статистики
    provider: AIProvider
    name: str                # id провайдера для логов
    model: str
    group: str               # общий лимит квоты (openrouter/cloudflare)
    daily_estimate: int = 0  # локальная оценка RPD; 0 = без капа
    cooldown_until: float = 0.0
    disabled_reason: str = ""


class AIProviderChain(AIProvider):
    """Упорядоченный failover по слотам с квотами и cooldown."""

    def __init__(
        self,
        slots: list[ProviderSlot],
        store: QuotaStore,
        *,
        global_daily_limit: int = 0,
        monotonic=time.monotonic,
    ) -> None:
        self.slots = list(slots)
        self.store = store
        self.global_daily_limit = max(0, global_daily_limit)
        self._mono = monotonic
        self._group_keys: dict[str, list[str]] = {}
        for slot in self.slots:
            self._group_keys.setdefault(slot.group, []).append(slot.key)

    # -- quota helpers -------------------------------------------------

    def _group_used(self, group: str) -> int:
        stats = self.store.snapshot()["stats"]
        return sum(
            int(stats.get(key, {}).get("requests", 0))
            for key in self._group_keys.get(group, [])
        )

    def _slot_blocked(self, slot: ProviderSlot) -> bool:
        if slot.disabled_reason:
            return True
        if slot.cooldown_until > self._mono():
            return True
        if (
            slot.daily_estimate > 0
            and self._group_used(slot.group) >= slot.daily_estimate
        ):
            return True
        return False

    # -- error handling -------------------------------------------------

    def _cooldown_slot(self, slot: ProviderSlot, seconds: float) -> None:
        slot.cooldown_until = self._mono() + max(1.0, seconds)

    def _handle_slot_error(
        self, slot: ProviderSlot, exc: AIProviderError
    ) -> None:
        self.store.record_error(slot.key)
        if isinstance(exc, AIRateLimitError):
            if exc.daily:
                self._cooldown_slot(slot, _seconds_to_utc_midnight())
            else:
                self._cooldown_slot(
                    slot, exc.retry_after or _COOLDOWN_429
                )
        elif isinstance(exc, AIAuthError):
            # 401/403 — проблема ключа/доступа: слот выключаем до рестарта.
            slot.disabled_reason = str(exc)[:160]
            logger.warning(
                "AI slot %s disabled (auth): %s", slot.key, exc
            )
        elif getattr(exc, "status", None) == 400:
            # 400 бывает специфичен для запроса (длинный промпт,
            # неподдерживаемый параметр) — не выключаем навсегда,
            # даём длинный cooldown и идём к следующему слоту.
            self._cooldown_slot(slot, 300.0)
        else:
            self._cooldown_slot(slot, _COOLDOWN_ERROR)
        logger.info(
            "AI failover slot=%s model=%s error=%s",
            slot.name, slot.model, type(exc).__name__,
        )

    # -- main ------------------------------------------------------------

    async def generate(
        self, *, system: str, user: str, max_tokens: int
    ) -> str:
        if not self.slots:
            raise AIUnavailableError("no AI providers configured")
        if not self.store.try_reserve(self.global_daily_limit):
            raise AIDailyLimitError("global daily AI limit reached")

        last_exc: AIProviderError | None = None
        attempted = False
        try:
            for slot in self.slots:
                if self._slot_blocked(slot):
                    continue
                if attempted:
                    self.store.record_switch()
                attempted = True
                self.store.record_attempt(slot.key)
                try:
                    text = await slot.provider.generate(
                        system=system, user=user, max_tokens=max_tokens
                    )
                except AIProviderError as exc:
                    self._handle_slot_error(slot, exc)
                    last_exc = exc
                    continue
                except Exception as exc:
                    logger.exception(
                        "AI provider %s unexpected error", slot.name
                    )
                    self._cooldown_slot(slot, _COOLDOWN_ERROR)
                    last_exc = AIUnavailableError(
                        f"provider {slot.name} failed: {exc}"
                    )
                    continue

                usage = getattr(slot.provider, "last_usage", None) or {}
                tokens_in = int(usage.get("prompt_tokens") or 0)
                tokens_out = int(usage.get("completion_tokens") or 0)
                self.store.commit_success(
                    slot.key,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                )
                snap = self.store.snapshot()
                logger.info(
                    "AI ok provider=%s model=%s tokens_in=%d "
                    "tokens_out=%d daily=%d/%s",
                    slot.name,
                    slot.model,
                    tokens_in,
                    tokens_out,
                    snap["successes"],
                    self.global_daily_limit or "inf",
                )
                return text
        except BaseException:
            self.store.release_reservation()
            raise

        self.store.release_reservation()
        if last_exc is not None:
            raise last_exc
        raise AIUnavailableError(
            "all AI providers unavailable or rate limited"
        )

    async def close(self) -> None:
        for slot in self.slots:
            try:
                await slot.provider.close()
            except Exception:
                logger.debug(
                    "AI provider %s close failed", slot.name,
                    exc_info=True,
                )


# -- construction --------------------------------------------------------


def _slots_for_provider(
    name: str, spec: dict, config: AIChatConfig
) -> list[ProviderSlot]:
    prefix = f"AI_{name.upper()}"
    if not _env_bool(f"{prefix}_ENABLED", bool(spec["enabled"])):
        return []

    api_key = ""
    for env_name in spec["key_envs"]:
        api_key = _env(env_name)
        if api_key:
            break
    if not api_key:
        logger.info("AI provider %s disabled: no API key", name)
        return []

    base = _env(f"{prefix}_BASE_URL") or str(spec["base"])
    if name == "cloudflare":
        account_id = _env(str(spec.get("account_env", "")))
        if not account_id:
            logger.info(
                "AI provider cloudflare disabled: "
                "AI_CLOUDFLARE_ACCOUNT_ID missing"
            )
            return []
        base = (
            "https://api.cloudflare.com/client/v1/accounts/"
            f"{account_id}/ai/v1"
        )
    if not base:
        logger.info("AI provider %s disabled: no base url", name)
        return []

    models = _csv_env(f"{prefix}_MODELS") or [
        m.strip()
        for m in str(spec["models"]).split(",")
        if m.strip()
    ]
    rpd = _env_int(f"{prefix}_RPD", int(spec["rpd"]))
    group = str(spec.get("group") or "")
    free_only = bool(spec.get("free_only"))

    slots: list[ProviderSlot] = []
    for model in models:
        if free_only and not model.endswith(":free"):
            logger.warning(
                "AI %s model %r rejected: not a :free model "
                "(paid guard)", name, model,
            )
            continue
        slot_config = replace(
            config,
            provider=name,
            api_key=api_key,
            model=model,
            base_url=base,
        )
        provider = OpenAICompatibleProvider(
            slot_config, _endpoint(base, base)
        )
        key = f"{name}:{model}"
        slots.append(
            ProviderSlot(
                key=key,
                provider=provider,
                name=name,
                model=model,
                group=group or key,
                daily_estimate=rpd,
            )
        )
    return slots


def build_provider_chain(
    config: AIChatConfig, store: QuotaStore | None = None
) -> AIProviderChain | None:
    """Собрать цепочку провайдеров. None — если нет ни одного.

    Без AI_PROVIDER_CHAIN — legacy-режим: один провайдер из
    AI_PROVIDER/AI_API_KEY/AI_MODEL (Groq по умолчанию).
    """
    store = store or QuotaStore(config.quota_file or None)
    chain_spec = config.provider_chain or _env("AI_PROVIDER_CHAIN")

    slots: list[ProviderSlot] = []
    if chain_spec:
        for name in _csv_env("AI_PROVIDER_CHAIN"):
            spec = _PROVIDER_SPECS.get(name)
            if spec is None:
                logger.warning(
                    "AI provider %r is not supported, skipped", name
                )
                continue
            slots.extend(_slots_for_provider(name, spec, config))
    else:
        provider = get_provider(config)
        if provider is not None:
            slots.append(
                ProviderSlot(
                    key=f"{config.provider}:{config.model}",
                    provider=provider,
                    name=config.provider or "groq",
                    model=config.model,
                    group="",
                    daily_estimate=0,
                )
            )

    if not slots:
        return None
    logger.info(
        "AI chain built: %d slots [%s]",
        len(slots),
        ", ".join(f"{s.name}/{s.model}" for s in slots),
    )
    return AIProviderChain(
        slots,
        store,
        global_daily_limit=config.global_daily_limit,
    )
