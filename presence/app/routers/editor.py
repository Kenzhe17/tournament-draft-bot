"""Editor API: Discord OAuth, серверные сессии, проверка буста.

Flow:
  GET /api/editor/auth/discord  → Discord authorize (state+PKCE в PG)
  GET /api/editor/auth/callback → обмен кода, upsert editor_auth,
                                  новая editor-сессия + cookie, redirect /editor
  GET /api/editor/auth/me       → профиль + membership/boost/can_edit
  GET /api/editor/access        → свежая проверка доступа
  POST /api/editor/auth/logout  → отзыв сессии
  GET /api/editor/auth/avatar   → same-origin прокси аватара (CSP img-src 'self')

Токены Discord никогда не покидают backend: в editor_auth они лежат
зашифрованными (Fernet), во frontend не отдаются.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from .. import crypto, db, discord_api, editor
from ..config import SETTINGS, base_path

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/editor", tags=["editor"])


def _editor_url() -> str:
    return f"{SETTINGS.public_url}{base_path()}/editor"


def _callback_url() -> str:
    return f"{SETTINGS.public_url}{base_path()}/api/editor/auth/callback"


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return request.client.host if request.client else "unknown"


def _auth_redirect(result: str) -> RedirectResponse:
    return RedirectResponse(f"{_editor_url()}?auth={result}", status_code=303)


async def _rate_limited(request: Request, bucket: str, limit: int) -> bool:
    return not editor.rate_limiter.allow(
        f"{bucket}:{_client_ip(request)}", limit=limit, window_seconds=60
    )


async def _require_session(request: Request) -> str | JSONResponse:
    discord_id = await editor.get_session(request.cookies.get(editor.SESSION_COOKIE))
    if discord_id is None:
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    return discord_id


# -------------------------------------------------------------------- OAuth


@router.get("/auth/discord")
async def auth_discord(request: Request) -> Response:
    ip = _client_ip(request)
    if not editor.rate_limiter.allow(f"oauth-start:{ip}", limit=10, window_seconds=60):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)

    try:
        state, challenge = await editor.create_oauth_state()
    except Exception:  # noqa: BLE001
        logger.exception("oauth state create failed")
        return JSONResponse({"detail": "oauth_unavailable"}, status_code=503)

    url = discord_api.editor_authorize_url(state, challenge, _callback_url())
    return RedirectResponse(url, status_code=302)


@router.get("/auth/callback")
async def auth_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> Response:
    ip = _client_ip(request)
    if not editor.rate_limiter.allow(f"oauth-cb:{ip}", limit=20, window_seconds=60):
        return _auth_redirect("error")

    if error or not code or not state:
        # Отказ пользователя (access_denied) и битые callback — назад в editor.
        return _auth_redirect("denied" if error else "error")

    try:
        verifier = await editor.consume_oauth_state(state)
    except Exception:  # noqa: BLE001
        logger.exception("oauth state consume failed")
        return _auth_redirect("error")
    if verifier is None:
        return _auth_redirect("state")

    try:
        tokens = await discord_api.exchange_code(code, verifier, _callback_url())
        user_info = await discord_api.get_user(tokens.access_token)
    except discord_api.DiscordAuthError as exc:
        logger.warning("editor oauth exchange failed: %s", exc.error)
        return _auth_redirect("exchange")
    except Exception:  # noqa: BLE001
        logger.exception("editor oauth callback failed")
        return _auth_redirect("error")

    discord_id = str(user_info.get("id") or "")
    if not discord_id.isdigit():
        logger.warning("editor oauth: invalid user id")
        return _auth_redirect("error")

    username = str(user_info.get("global_name") or user_info.get("username") or "")
    avatar = user_info.get("avatar")

    try:
        await db.execute(
            """INSERT INTO presence.editor_auth
                 (discord_id, username, global_name, avatar, access_token,
                  refresh_token, token_expires_at, scope)
               VALUES ($1, $2, $3, $4, $5, $6, to_timestamp($7), $8)
               ON CONFLICT (discord_id) DO UPDATE SET
                 username = EXCLUDED.username,
                 global_name = EXCLUDED.global_name,
                 avatar = EXCLUDED.avatar,
                 access_token = EXCLUDED.access_token,
                 refresh_token = EXCLUDED.refresh_token,
                 token_expires_at = EXCLUDED.token_expires_at,
                 scope = EXCLUDED.scope,
                 updated_at = now()""",
            discord_id,
            username,
            user_info.get("global_name"),
            avatar,
            crypto.encrypt(tokens.access_token),
            crypto.encrypt(tokens.refresh_token) if tokens.refresh_token else None,
            tokens.expires_at,
            tokens.scope,
        )
        session_token = await editor.create_session(discord_id)
    except Exception:  # noqa: BLE001
        logger.exception("editor auth persist failed")
        return _auth_redirect("error")

    resp = _auth_redirect("ok")
    resp.set_cookie(
        editor.SESSION_COOKIE,
        session_token,
        max_age=editor.SESSION_TTL_SECONDS,
        path=editor.session_cookie_path(),
        httponly=True,
        secure=editor.session_cookie_secure(),
        samesite="lax",
    )
    return resp


# ------------------------------------------------------------------ session


@router.get("/auth/me")
async def auth_me(request: Request) -> JSONResponse:
    if await _rate_limited(request, "me", 60):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_session(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id

    profile = await editor.get_editor_profile(discord_id)
    if profile is None:
        # Сессия без auth-записи — не должно случаться, но не доверяем.
        return JSONResponse({"detail": "unauthorized"}, status_code=401)

    access = await editor.evaluate_access(discord_id)
    return JSONResponse(_me_payload(discord_id, profile, access))


def _me_payload(discord_id: str, profile: dict, access: editor.AccessInfo) -> dict:
    username = profile.get("username") or ""
    global_name = profile.get("global_name") or ""
    return {
        "authenticated": True,
        "user": {
            "id": discord_id,
            "username": profile.get("username") or "",
            "display_name": global_name or username,
            "avatar_url": f"{base_path()}/api/editor/auth/avatar",
        },
        "membership": access.membership,
        "boost": access.boost,
        "can_edit": access.can_edit,
        "reason": access.reason,
        "checked_at": datetime.now(UTC).isoformat(),
    }


@router.get("/access")
async def access(request: Request) -> JSONResponse:
    if await _rate_limited(request, "access", 60):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_session(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    access = await editor.evaluate_access(discord_id)
    return JSONResponse(
        {
            "can_edit": access.can_edit,
            "reason": access.reason,
            "membership": access.membership,
            "boost": access.boost,
            "checked_at": datetime.now(UTC).isoformat(),
        }
    )


@router.post("/auth/logout")
async def auth_logout(request: Request) -> JSONResponse:
    if await _rate_limited(request, "logout", 30):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    token = request.cookies.get(editor.SESSION_COOKIE)
    try:
        await editor.revoke_session(token)
    except Exception:  # noqa: BLE001
        logger.exception("session revoke failed")
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(
        editor.SESSION_COOKIE,
        path=editor.session_cookie_path(),
    )
    return resp


@router.get("/auth/avatar")
async def auth_avatar(request: Request) -> Response:
    if await _rate_limited(request, "avatar", 120):
        return Response(status_code=429)
    discord_id = await _require_session(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    profile = await editor.get_editor_profile(discord_id)
    avatar = profile.get("avatar") if profile else None
    got = await editor.fetch_avatar(discord_id, avatar)
    if got is None:
        return Response(status_code=404)
    body, ctype = got
    return Response(
        content=body,
        media_type=ctype,
        headers={"Cache-Control": "private, max-age=3600"},
    )
