"""AI provider abstraction: OpenAI-compatible chat completions."""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod

import aiohttp

from .config import AIChatConfig

logger = logging.getLogger(__name__)


class AIProviderError(Exception):
    """Базовая ошибка провайдера. Не содержит API-ключа."""

    retryable = False

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retry_after: float | None = None,
        daily: bool = False,
    ):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
        self.daily = daily


class AIUnavailableError(AIProviderError):
    retryable = True


class AIRateLimitError(AIProviderError):
    pass


class AIAuthError(AIProviderError):
    pass


class AIResponseError(AIProviderError):
    pass


class AIDailyLimitError(AIProviderError):
    """Глобальный дневной лимит успешных ответов исчерпан."""


class AIProvider(ABC):
    @abstractmethod
    async def generate(
        self, *, system: str, user: str, max_tokens: int
    ) -> str:
        """Вернуть текст ответа модели."""

    async def close(self) -> None:
        """Освободить сетевые ресурсы провайдера."""


class OpenAICompatibleProvider(AIProvider):
    """Минимальный OpenAI-compatible /chat/completions клиент."""

    def __init__(self, config: AIChatConfig, endpoint: str):
        self.config = config
        self.endpoint = endpoint
        self._session: aiohttp.ClientSession | None = None
        self.last_usage: dict | None = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self.config.timeout)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    def _payload(self, *, system: str, user: str, max_tokens: int) -> dict:
        payload = {
            "model": self.config.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self.config.temperature,
            "max_completion_tokens": max_tokens,
            "stream": False,
        }
        if self.config.reasoning_effort:
            payload["reasoning_effort"] = self.config.reasoning_effort
        if self.config.reasoning_format:
            payload["reasoning_format"] = self.config.reasoning_format
        return payload

    async def generate(
        self, *, system: str, user: str, max_tokens: int
    ) -> str:
        session = await self._get_session()
        payload = self._payload(system=system, user=user, max_tokens=max_tokens)
        headers = {"Authorization": f"Bearer {self.config.api_key}"}
        last_error: AIProviderError | None = None

        for attempt in range(2):
            try:
                async with session.post(
                    self.endpoint, json=payload, headers=headers
                ) as response:
                    if 200 <= response.status < 300:
                        try:
                            data = await response.json()
                        except Exception as exc:
                            raise AIResponseError(
                                "provider returned invalid JSON"
                            ) from exc
                        return self._parse(data)
                    error = await self._error_for_status(response)
            except (asyncio.TimeoutError, aiohttp.ClientError) as exc:
                last_error = AIUnavailableError(f"provider request failed: {exc}")
                if attempt == 0:
                    await asyncio.sleep(0.4)
                    continue
                raise last_error from exc

            if error.retryable and attempt == 0:
                await asyncio.sleep(0.4)
                continue
            raise error

        if last_error is not None:
            raise last_error
        raise AIUnavailableError("provider request failed")

    def _parse(self, data: dict) -> str:
        usage = data.get("usage")
        self.last_usage = usage if isinstance(usage, dict) else None
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AIResponseError("provider returned malformed response") from exc
        if isinstance(content, list):
            content = "".join(
                part.get("text", "")
                for part in content
                if isinstance(part, dict)
            )
        if not isinstance(content, str) or not content.strip():
            raise AIResponseError("provider returned empty response")
        return content.strip()

    async def _error_for_status(self, response: aiohttp.ClientResponse) -> AIProviderError:
        status = response.status
        try:
            body = await response.text()
        except Exception:
            body = ""
        safe_body = body.replace(self.config.api_key, "***")[:200]

        if status == 429:
            retry_after = _parse_retry_after(response)
            daily = "day" in body.lower() or "daily" in body.lower()
            return AIRateLimitError(
                f"provider rate limit (429): {safe_body}",
                status=status,
                retry_after=retry_after,
                daily=daily,
            )
        if status in (401, 403):
            return AIAuthError(
                f"provider auth failed ({status}): {safe_body}", status=status
            )
        if status == 400:
            return AIProviderError(
                f"provider bad request (400): {safe_body}", status=status
            )
        if status in (408, 409) or status >= 500:
            return AIUnavailableError(
                f"provider unavailable ({status}): {safe_body}", status=status
            )
        return AIProviderError(
            f"provider error ({status}): {safe_body}", status=status
        )

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None


def _parse_retry_after(response: aiohttp.ClientResponse) -> float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return None


def _endpoint(base_url: str, fallback: str) -> str:
    if not base_url:
        return fallback
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def get_provider(config: AIChatConfig) -> AIProvider | None:
    """Создать провайдера по конфигу. Без ключа/поддержки — None."""
    if not config.enabled or not config.api_key:
        return None
    provider = config.provider or "groq"
    if provider == "groq":
        base = config.base_url or "https://api.groq.com/openai/v1"
    elif provider == "openai":
        base = config.base_url or "https://api.openai.com/v1"
    elif provider == "openai_compatible":
        base = config.base_url
        if not base:
            logger.warning("AI_PROVIDER=openai_compatible requires AI_BASE_URL")
            return None
    else:
        logger.warning("AI provider %r is not supported", provider)
        return None
    return OpenAICompatibleProvider(config, _endpoint(base, base))
