"""Клиент Discord API: OAuth2 (public client + PKCE) и headless sessions."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx

from .config import SETTINGS

logger = logging.getLogger(__name__)

API = "https://discord.com/api/v10"
OAUTH_SCOPE = "openid sdk.social_layer_presence"
# Editor: профиль + список гильдий + publish-capable scope для
# headless-сессий Custom Presence. Старые токены только с identify+guilds
# не проходят проверку scope в editor_publisher (reauthorization_required).
EDITOR_OAUTH_SCOPE = "identify guilds sdk.social_layer_presence"

_client: httpx.AsyncClient | None = None


async def http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=8.0))
    return _client


async def close() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


# ---------------------------------------------------------------- PKCE / state


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    return verifier, challenge


def authorize_url(state: str, code_challenge: str, redirect_uri: str) -> str:
    return _authorize_url(state, code_challenge, redirect_uri, OAUTH_SCOPE)


def editor_authorize_url(state: str, code_challenge: str, redirect_uri: str) -> str:
    return _authorize_url(state, code_challenge, redirect_uri, EDITOR_OAUTH_SCOPE)


def _authorize_url(
    state: str, code_challenge: str, redirect_uri: str, scope: str
) -> str:
    params = {
        "client_id": SETTINGS.discord_client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": scope,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{API}/oauth2/authorize?{urlencode(params)}"


# ------------------------------------------------------------------- tokens


@dataclass
class TokenSet:
    access_token: str
    refresh_token: str | None
    expires_in: int
    scope: str

    @property
    def expires_at(self) -> float:
        import time

        return time.time() + self.expires_in


class DiscordAuthError(Exception):
    def __init__(self, error: str, description: str = ""):
        super().__init__(f"{error}: {description}")
        self.error = error
        self.description = description


class DiscordAPIError(Exception):
    """Сбой Discord API (не OAuth): сеть, 5xx, неожиданный статус.

    Используется там, где «неизвестно» не должно превращаться в доступ.
    """

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


async def _token_request(data: dict[str, str]) -> TokenSet:
    form = {"client_id": SETTINGS.discord_client_id, **data}
    if SETTINGS.discord_client_secret:
        form["client_secret"] = SETTINGS.discord_client_secret
    client = await http()
    resp = await client.post(f"{API}/oauth2/token", data=form)
    body: dict[str, Any] = resp.json() if resp.content else {}
    if resp.status_code != 200:
        raise DiscordAuthError(
            str(body.get("error", f"http_{resp.status_code}")),
            str(body.get("error_description", "")),
        )
    return TokenSet(
        access_token=body["access_token"],
        refresh_token=body.get("refresh_token"),
        expires_in=int(body.get("expires_in", 604800)),
        scope=body.get("scope", ""),
    )


async def exchange_code(code: str, verifier: str, redirect_uri: str) -> TokenSet:
    return await _token_request(
        {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
        }
    )


async def refresh(refresh_token: str) -> TokenSet:
    return await _token_request(
        {"grant_type": "refresh_token", "refresh_token": refresh_token}
    )


async def revoke(token: str, hint: str) -> None:
    try:
        client = await http()
        await client.post(
            f"{API}/oauth2/token/revoke",
            data={
                "client_id": SETTINGS.discord_client_id,
                "token": token,
                "token_type_hint": hint,
            },
        )
    except Exception:  # noqa: BLE001 — revoke best-effort
        logger.warning("token revoke failed")


async def get_user(access_token: str) -> dict[str, Any]:
    client = await http()
    resp = await client.get(
        f"{API}/users/@me", headers={"Authorization": f"Bearer {access_token}"}
    )
    if resp.status_code != 200:
        raise DiscordAuthError(f"users_me_{resp.status_code}")
    return resp.json()


# ------------------------------------------------------------- headless session


@dataclass
class HeadlessResult:
    ok: bool
    session_token: str | None = None
    status: int = 0
    error: str = ""
    retry_after: float = 0.0
    unauthorized: bool = False


async def headless_session(access_token: str, activity: dict, session_token: str | None) -> HeadlessResult:
    payload: dict[str, Any] = {"activities": [activity]}
    if session_token:
        payload["token"] = session_token
    client = await http()
    try:
        resp = await client.post(
            f"{API}/users/@me/headless-sessions",
            json=payload,
            headers={"Authorization": f"Bearer {access_token}"},
        )
    except httpx.HTTPError as exc:
        return HeadlessResult(ok=False, error=f"network: {exc}")
    if resp.status_code == 200:
        body = resp.json()
        return HeadlessResult(
            ok=True,
            session_token=body.get("token") or session_token,
            status=200,
        )
    if resp.status_code == 202:
        try:
            retry = float(resp.json().get("retry_after", 5))
        except Exception:  # noqa: BLE001
            retry = 5.0
        # application_not_cached возвращает retry_after в миллисекундах
        if retry > 300:
            retry /= 1000.0
        return HeadlessResult(ok=False, status=202, error="application_not_cached", retry_after=retry)
    if resp.status_code == 429:
        try:
            retry = float(resp.json().get("retry_after", 5))
        except Exception:  # noqa: BLE001
            retry = 5.0
        return HeadlessResult(ok=False, status=429, error="rate_limited", retry_after=retry)
    if resp.status_code == 401:
        return HeadlessResult(ok=False, status=401, error="unauthorized", unauthorized=True)
    # Диагностика: код/сообщение/пути полей из тела ошибки Discord.
    # Тело не содержит токенов — логируем усечённо.
    detail = ""
    discord_code = None
    try:
        body = resp.json()
        detail = _summarize_error(body)
        if isinstance(body, dict):
            discord_code = body.get("code")
    except Exception:  # noqa: BLE001
        detail = (resp.text or "")[:300]
    # Discord отдаёт 400 + code 50014 при невалидном access token —
    # это auth-проблема, а не ошибка payload: нужен refresh.
    unauthorized = discord_code == 50014
    logger.warning(
        "headless-session rejected: status=%s code=%s detail=%s",
        resp.status_code, discord_code, detail,
    )
    return HeadlessResult(
        ok=False,
        status=resp.status_code,
        error=f"http_{resp.status_code}: {detail}"[:400],
        unauthorized=unauthorized,
    )


def _summarize_error(body: Any) -> str:
    """Извлечь безопасную диагностику из ошибки Discord (без секретов).

    Рекурсивно обходит errors/_errors, собирая полные пути полей
    вида activities.0.buttons._errors.0.
    """
    if not isinstance(body, dict):
        return str(body)[:300]
    parts = []
    for key in ("code", "message", "error"):
        if body.get(key) is not None:
            parts.append(f"{key}={body[key]}")
    paths: list[str] = []

    def walk(node: Any, path: str, depth: int) -> None:
        if depth > 6 or len(paths) >= 15:
            return
        if isinstance(node, dict):
            for k, v in node.items():
                p = f"{path}.{k}" if path else str(k)
                if k in ("_errors", "errors") and isinstance(v, list):
                    for i, item in enumerate(v[:5]):
                        if isinstance(item, dict):
                            msg = item.get("message") or item.get("code") or item
                            paths.append(f"{p}[{i}]={str(msg)[:120]}")
                        else:
                            paths.append(f"{p}[{i}]={str(item)[:120]}")
                elif k in ("code", "message") and isinstance(v, (str, int)):
                    paths.append(f"{p}={v}")
                else:
                    walk(v, p, depth + 1)
        elif isinstance(node, list):
            for i, item in enumerate(node[:10]):
                walk(item, f"{path}[{i}]", depth + 1)

    walk(body.get("errors"), "errors", 0)
    if paths:
        parts.append("fields=" + "; ".join(paths))
    return "; ".join(parts)[:900] or str(body)[:300]


async def headless_delete(access_token: str, session_token: str) -> bool:
    client = await http()
    try:
        resp = await client.post(
            f"{API}/users/@me/headless-sessions/delete",
            json={"token": session_token},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        return resp.status_code in (200, 204)
    except httpx.HTTPError:
        return False


async def get_guild_member(guild_id: str, discord_id: str) -> dict[str, Any] | None:
    """Member-объект пользователя на гильдии (bot token).

    None — пользователя нет на сервере (404). Любая другая проблема
    (сеть, 401/403/5xx, нет bot token) — DiscordAPIError: вызывающий код
    обязан трактовать это как «доступ неизвестен», а не разрешать.
    """
    if not SETTINGS.bot_token:
        raise DiscordAPIError("bot_token_not_configured")
    client = await http()
    try:
        resp = await client.get(
            f"{API}/guilds/{guild_id}/members/{discord_id}",
            headers={"Authorization": f"Bot {SETTINGS.bot_token}"},
        )
    except httpx.HTTPError as exc:
        raise DiscordAPIError(f"network: {exc}") from exc
    if resp.status_code == 200:
        return resp.json()
    if resp.status_code == 404:
        return None
    if resp.status_code == 429:
        raise DiscordAPIError("rate_limited")
    raise DiscordAPIError(f"http_{resp.status_code}")


# ------------------------------------------------------------------ invites


async def invite_uses(code: str) -> int | None:
    """Текущее число использований инвайта (нужен bot token)."""
    if not SETTINGS.bot_token or not code:
        return None
    client = await http()
    try:
        resp = await client.get(
            f"{API}/invites/{code}",
            params={"with_counts": "true"},
            headers={"Authorization": f"Bot {SETTINGS.bot_token}"},
        )
        if resp.status_code == 200:
            return int(resp.json().get("uses", 0))
    except Exception:  # noqa: BLE001
        logger.warning("invite uses fetch failed")
    return None


async def guild_vanity(guild_id: str) -> str | None:
    """Vanity URL гильдии, если настроен и бот имеет право."""
    if not SETTINGS.bot_token or not guild_id:
        return None
    client = await http()
    try:
        resp = await client.get(
            f"{API}/guilds/{guild_id}/vanity-url",
            headers={"Authorization": f"Bot {SETTINGS.bot_token}"},
        )
        if resp.status_code == 200:
            code = resp.json().get("code")
            if code:
                return f"https://discord.gg/{code}"
    except Exception:  # noqa: BLE001
        logger.warning("vanity fetch failed")
    return None
