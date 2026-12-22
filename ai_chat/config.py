"""r!z3 AI Chat — конфигурация из env."""

from __future__ import annotations

import os
from dataclasses import dataclass

_TRUE = {"1", "true", "yes", "on"}


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in _TRUE


def _int(name: str, default: int, minimum: int = 0) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float, minimum: float = 0.0) -> float:
    try:
        return max(minimum, float(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class AIChatConfig:
    """Настройки AI Chat. Все значения переопределяются env."""

    enabled: bool = False
    provider: str = "groq"
    api_key: str = ""
    model: str = "qwen/qwen3.8-27b"
    base_url: str = ""
    max_response_chars: int = 300
    max_request_chars: int = 1000
    user_cooldown: float = 5.0
    server_cooldown: float = 3.0
    max_concurrent: int = 2
    timeout: float = 20.0
    max_completion_tokens: int = 512
    daily_limit: int = 0  # 0 = без локального дневного лимита
    duplicate_window: float = 15.0
    temperature: float = 0.9
    reasoning_effort: str = ""
    reasoning_format: str = ""
    error_replies: bool = True
    memory_messages: int = 10
    provider_chain: str = ""
    global_daily_limit: int = 1000
    quota_file: str = ""
    memory_enabled: bool = True
    memory_file: str = ""
    memory_extract_every: int = 8
    proactive_enabled: bool = True
    proactive_interval: float = 900.0
    proactive_chance: float = 0.25
    proactive_tz: str = "Asia/Almaty"
    proactive_quiet_start: int = 23
    proactive_quiet_end: int = 9
    proactive_idle_min: float = 7200.0
    proactive_user_idle: float = 86400.0

    @classmethod
    def from_env(cls) -> "AIChatConfig":
        return cls(
            enabled=_bool("AI_ENABLED", False),
            provider=os.getenv("AI_PROVIDER", "groq").strip().lower(),
            api_key=os.getenv("AI_API_KEY", "").strip(),
            model=os.getenv("AI_MODEL", "qwen/qwen3.8-27b").strip(),
            base_url=os.getenv("AI_BASE_URL", "").strip(),
            max_response_chars=min(
                _int("AI_MAX_RESPONSE_CHARS", 300, 1), 1900
            ),
            max_request_chars=min(
                _int("AI_MAX_REQUEST_CHARS", 1000, 1), 4000
            ),
            user_cooldown=_float("AI_USER_COOLDOWN", 5.0),
            server_cooldown=_float("AI_SERVER_COOLDOWN", 3.0),
            max_concurrent=max(1, _int("AI_MAX_CONCURRENT", 2, 1)),
            timeout=_float("AI_TIMEOUT", 20.0, 1.0),
            max_completion_tokens=min(
                max(32, _int("AI_MAX_COMPLETION_TOKENS", 512, 32)), 4096
            ),
            daily_limit=_int("AI_DAILY_LIMIT", 0),
            duplicate_window=_float("AI_DUPLICATE_WINDOW", 15.0),
            temperature=_float("AI_TEMPERATURE", 0.9),
            reasoning_effort=os.getenv("AI_REASONING_EFFORT", "").strip(),
            reasoning_format=os.getenv("AI_REASONING_FORMAT", "").strip(),
            error_replies=_bool("AI_ERROR_REPLIES", True),
            memory_messages=min(_int("AI_MEMORY_MESSAGES", 10), 50),
            provider_chain=os.getenv("AI_PROVIDER_CHAIN", "").strip(),
            global_daily_limit=_int("AI_GLOBAL_DAILY_LIMIT", 1000),
            quota_file=os.getenv("AI_QUOTA_FILE", "").strip(),
            memory_enabled=_bool("AI_MEMORY_ENABLED", True),
            memory_file=os.getenv("AI_MEMORY_FILE", "").strip(),
            memory_extract_every=max(
                1, _int("AI_MEMORY_EXTRACT_EVERY", 8, 1)
            ),
            proactive_enabled=_bool("AI_PROACTIVE_ENABLED", True),
            proactive_interval=_float("AI_PROACTIVE_INTERVAL", 900.0),
            proactive_chance=_float("AI_PROACTIVE_CHANCE", 0.25),
            proactive_tz=os.getenv(
                "AI_PROACTIVE_TZ", "Asia/Almaty"
            ).strip() or "Asia/Almaty",
            proactive_quiet_start=_int("AI_PROACTIVE_QUIET_START", 23),
            proactive_quiet_end=_int("AI_PROACTIVE_QUIET_END", 9),
            proactive_idle_min=_float("AI_PROACTIVE_IDLE_MIN", 7200.0),
            proactive_user_idle=_float("AI_PROACTIVE_USER_IDLE", 86400.0),
        )
