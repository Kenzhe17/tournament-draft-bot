"""OAuth2: /api/auth/start и /api/auth/callback."""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Query
from fastapi.responses import RedirectResponse

from .. import catalog, crypto, db, discord_api, presence, session
from ..config import SETTINGS, base_path

logger = logging.getLogger(__name__)
router = APIRouter()

STATE_TTL = timedelta(minutes=10)


@router.get("/api/auth/start")
async def auth_start(
    template: str | None = Query(default=None),
    next_path: str | None = Query(default="/"),
) -> RedirectResponse:
    verifier, challenge = discord_api.pkce_pair()
    state = secrets.token_urlsafe(24)
    safe_next = next_path if next_path and next_path.startswith("/") else "/"
    await db.execute(
        """INSERT INTO presence.oauth_states (state, code_verifier, template_id, next_path, expires_at)
           VALUES ($1, $2, $3, $4, $5)""",
        state,
        verifier,
        template if template and catalog.exists(template) else None,
        safe_next,
        datetime.now(UTC) + STATE_TTL,
    )
    redirect_uri = f"{SETTINGS.public_url}/api/auth/callback"
    url = discord_api.authorize_url(state, challenge, redirect_uri)
    return RedirectResponse(url=url, status_code=302)


@router.get("/api/auth/callback")
async def auth_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    base = base_path()
    if error or not code or not state:
        return RedirectResponse(url=f"{base}/#/error?reason=denied", status_code=302)

    row = await db.fetch_one(
        """UPDATE presence.oauth_states SET used = true
           WHERE state = $1 AND used = false AND expires_at > now()
           RETURNING code_verifier, template_id, next_path""",
        state,
    )
    if row is None:
        return RedirectResponse(url=f"{base}/#/error?reason=state", status_code=302)

    redirect_uri = f"{SETTINGS.public_url}/api/auth/callback"
    try:
        tokens = await discord_api.exchange_code(code, row["code_verifier"], redirect_uri)
        user_info = await discord_api.get_user(tokens.access_token)
    except discord_api.DiscordAuthError as exc:
        logger.warning("oauth exchange failed: %s %s", exc.error, exc.description)
        return RedirectResponse(url=f"{base}/#/error?reason=exchange", status_code=302)
    except Exception:  # noqa: BLE001
        logger.exception("oauth callback failed")
        return RedirectResponse(url=f"{base}/#/error?reason=exchange", status_code=302)

    discord_id = str(user_info["id"])
    username = user_info.get("global_name") or user_info.get("username", "")
    avatar = user_info.get("avatar")

    existing = await db.fetch_one(
        "SELECT template_id, details_override, state_override FROM presence.users WHERE discord_id = $1",
        discord_id,
    )
    template_id = (row["template_id"] if row["template_id"] else None) or (
        existing["template_id"] if existing else "closer"
    )

    await db.execute(
        """INSERT INTO presence.users
             (discord_id, username, avatar, access_token, refresh_token,
              token_expires_at, scope, template_id, enabled, status)
           VALUES ($1, $2, $3, $4, $5, to_timestamp($6), $7, $8, true, 'active')
           ON CONFLICT (discord_id) DO UPDATE SET
             username = EXCLUDED.username,
             avatar = EXCLUDED.avatar,
             access_token = EXCLUDED.access_token,
             refresh_token = EXCLUDED.refresh_token,
             token_expires_at = EXCLUDED.token_expires_at,
             scope = EXCLUDED.scope,
             template_id = EXCLUDED.template_id,
             status = 'active',
             updated_at = now()""",
        discord_id,
        username,
        avatar,
        crypto.encrypt(tokens.access_token),
        crypto.encrypt(tokens.refresh_token) if tokens.refresh_token else None,
        tokens.expires_at,
        tokens.scope,
        template_id,
    )

    user_row = await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", discord_id
    )
    if user_row is not None:
        try:
            await presence.publish_user(dict(user_row), SETTINGS.public_url)
        except Exception:  # noqa: BLE001
            logger.exception("initial publish failed for %s", discord_id)

    next_path = row["next_path"] or "/#/manage"
    if not next_path.startswith("/"):
        next_path = "/#/manage"
    resp = RedirectResponse(url=f"{base}{next_path}", status_code=302)
    resp.set_cookie(
        session.COOKIE_NAME,
        session.make_cookie_value(discord_id),
        max_age=session.COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=SETTINGS.public_url.startswith("https"),
        path=base_path() or "/",
    )
    return resp
