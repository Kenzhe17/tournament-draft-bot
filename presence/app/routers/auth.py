"""OAuth2 callback для привязки аккаунта из Discord /status.

Публичный GET /api/auth/callback — единственная публичная OAuth-точка.
Инициируется через internal API /api/internal/link/start (вызывается ботом).
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse

from .. import crypto, db, discord_api, presence
from ..config import SETTINGS, base_path

logger = logging.getLogger(__name__)
router = APIRouter()

_DONE_OK = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>r!z3 Presence</title><style>
body{background:#0e0f14;color:#e8e6f0;font-family:system-ui,sans-serif;display:flex;
align-items:center;justify-content:center;min-height:100vh;margin:0}
.c{text-align:center;max-width:340px}h1{font-size:1.3rem;font-weight:600}
p{color:#9a97ad;font-size:.9rem;line-height:1.5}</style></head><body><div class="c">
<h1>{title}</h1><p>{text}</p></div></body></html>"""


def _page(title: str, text: str, ok: bool = True) -> HTMLResponse:
    html = _DONE_OK.replace("{title}", title).replace("{text}", text)
    return HTMLResponse(html, status_code=200 if ok else 400)


@router.get("/api/auth/callback")
async def auth_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    if error or not code or not state:
        return _page("Авторизация отменена", "Вернись в Discord и попробуй снова.", ok=False)

    link = await db.fetch_one(
        "SELECT * FROM presence.link_sessions WHERE state = $1 AND consumed = false AND expires_at > now()",
        state,
    )
    if link is None:
        return _page("Ссылка устарела", "Запрос на подключение истёк. Открой /status в Discord и начни заново.", ok=False)

    redirect_uri = f"{SETTINGS.public_url}/api/auth/callback"
    try:
        tokens = await discord_api.exchange_code(code, link["code_verifier"], redirect_uri)
        user_info = await discord_api.get_user(tokens.access_token)
    except discord_api.DiscordAuthError as exc:
        logger.warning("oauth exchange failed: %s %s", exc.error, exc.description)
        return _page("Ошибка авторизации", "Не удалось завершить вход через Discord. Попробуй ещё раз.", ok=False)
    except Exception:  # noqa: BLE001
        logger.exception("oauth callback failed")
        return _page("Ошибка авторизации", "Что-то пошло не так. Попробуй ещё раз.", ok=False)

    discord_id = str(user_info["id"])
    username = user_info.get("global_name") or user_info.get("username", "")
    avatar = user_info.get("avatar")

    existing = await db.fetch_one(
        "SELECT template_id FROM presence.users WHERE discord_id = $1",
        discord_id,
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
             template_id = COALESCE(presence.users.template_id, EXCLUDED.template_id),
             status = 'active',
             updated_at = now()""",
        discord_id,
        username,
        avatar,
        crypto.encrypt(tokens.access_token),
        crypto.encrypt(tokens.refresh_token) if tokens.refresh_token else None,
        tokens.expires_at,
        tokens.scope,
        existing["template_id"] if existing and existing["template_id"] else None,
    )

    await db.execute(
        """UPDATE presence.link_sessions
           SET status = 'authorized', oauth_discord_id = $2
           WHERE state = $1""",
        state,
        discord_id,
    )

    user_row = await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", discord_id
    )
    if user_row is not None and not await presence.kill_switch_enabled():
        try:
            invite_url = await _invite_url()
            await presence.publish_user(dict(user_row), SETTINGS.public_url, invite_url=invite_url)
        except Exception:  # noqa: BLE001
            logger.exception("initial publish failed for %s", discord_id)

    return _page("Готово", "Аккаунт подключён. Вернись в Discord и нажми «Я авторизовался».")


async def _invite_url() -> str | None:
    from ..worker import _refresh_invite_link

    return await _refresh_invite_link()
