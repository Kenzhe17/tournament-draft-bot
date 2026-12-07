"""OAuth2 callback для привязки аккаунта из Discord /status.

Публичный GET /api/auth/callback — единственная публичная OAuth-точка.
Инициируется через internal API /api/internal/link/start (вызывается ботом).

Гарантии:
- state одноразовый и атомарно захватывается (pending -> processing);
- PKCE verifier хранится сервер-side;
- Discord ID инициатора сверяется ДО сохранения токенов;
- новый аккаунт создаётся с enabled=false — публикация только после
  явного выбора шаблона через /status;
- повторная авторизация не реактивирует отключённые статусы;
- ошибки не раскрывают токены/секреты и не дают HTTP 500.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Query
from fastapi.responses import HTMLResponse

from .. import crypto, db, discord_api, presence
from ..config import SETTINGS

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

    # Атомарный захват state: только один запрос может перевести
    # pending -> processing. Повторный/устаревший/чужой state
    # не проходит — гарантия одноразовости даже при гонке.
    try:
        link = await db.fetch_one(
            """UPDATE presence.link_sessions SET status = 'processing'
               WHERE state = $1 AND consumed = false AND status = 'pending'
                 AND expires_at > now()
               RETURNING discord_id, code_verifier""",
            state,
        )
    except Exception:  # noqa: BLE001
        logger.exception("link claim failed")
        return _page("Ошибка", "Что-то пошло не так. Попробуй ещё раз.", ok=False)

    if link is None:
        return _page("Ссылка устарела", "Запрос на подключение истёк или уже использован. Открой /status в Discord и начни заново.", ok=False)

    redirect_uri = f"{SETTINGS.public_url}/api/auth/callback"
    try:
        tokens = await discord_api.exchange_code(code, link["code_verifier"], redirect_uri)
        user_info = await discord_api.get_user(tokens.access_token)
    except discord_api.DiscordAuthError as exc:
        logger.warning("oauth exchange failed: %s", exc.error)
        await _fail_link(state)
        return _page("Ошибка авторизации", "Не удалось завершить вход через Discord. Попробуй ещё раз.", ok=False)
    except Exception:  # noqa: BLE001
        logger.exception("oauth callback failed")
        await _fail_link(state)
        return _page("Ошибка авторизации", "Что-то пошло не так. Попробуй ещё раз.", ok=False)

    oauth_discord_id = str(user_info.get("id", ""))

    # Привязка к инициатору: авторизоваться должен ТОТ ЖЕ аккаунт,
    # который запустил /status. Проверка ДО любых побочных эффектов —
    # токены чужого аккаунта не сохраняются.
    if not oauth_discord_id or oauth_discord_id != link["discord_id"]:
        logger.warning("oauth account mismatch for link")
        await db.execute(
            "UPDATE presence.link_sessions SET status = 'failed' WHERE state = $1",
            state,
        )
        return _page(
            "Другой аккаунт",
            "Авторизован не тот Discord-аккаунт. Вернись в Discord, нажми «Начать заново» и войди под своим аккаунтом.",
            ok=False,
        )

    discord_id = oauth_discord_id
    username = user_info.get("global_name") or user_info.get("username", "")
    avatar = user_info.get("avatar")

    try:
        # Новый аккаунт: enabled=false, template_id=NULL, status='pending'.
        # Активность публикуется ТОЛЬКО после явного выбора шаблона.
        # При повторной авторизации enabled/status/template_id
        # существующей записи не изменяются — отключённые статусы
        # не реактивируются.
        await db.execute(
            """INSERT INTO presence.users
                 (discord_id, username, avatar, access_token, refresh_token,
                  token_expires_at, scope, template_id, enabled, status)
               VALUES ($1, $2, $3, $4, $5, to_timestamp($6), $7, NULL, false, 'pending')
               ON CONFLICT (discord_id) DO UPDATE SET
                 username = EXCLUDED.username,
                 avatar = EXCLUDED.avatar,
                 access_token = EXCLUDED.access_token,
                 refresh_token = EXCLUDED.refresh_token,
                 token_expires_at = EXCLUDED.token_expires_at,
                 scope = EXCLUDED.scope,
                 updated_at = now()""",
            discord_id,
            username,
            avatar,
            crypto.encrypt(tokens.access_token),
            crypto.encrypt(tokens.refresh_token) if tokens.refresh_token else None,
            tokens.expires_at,
            tokens.scope,
        )

        await db.execute(
            """UPDATE presence.link_sessions
               SET status = 'authorized', oauth_discord_id = $2
               WHERE state = $1""",
            state,
            discord_id,
        )
    except Exception:  # noqa: BLE001
        logger.exception("oauth user upsert failed")
        return _page("Ошибка", "Что-то пошло не так. Попробуй ещё раз.", ok=False)

    # Авто-публикация только для уже включённых пользователей с
    # выбранным шаблоном (повторная авторизация). Новые/pending и
    # отключённые — без публикации до явной установки в /status.
    # Presence-gate: как в /publish — только достоверный online;
    # иначе worker опубликует при переходе в сеть.
    user_row = await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", discord_id
    )
    if (
        user_row is not None
        and user_row["enabled"]
        and user_row["template_id"]
        and not await presence.kill_switch_enabled()
    ):
        try:
            from ..worker import ONLINE_STATUSES, _tracker_alive

            pres = await db.fetch_one(
                "SELECT status, online_since FROM presence.user_presence "
                "WHERE discord_id = $1",
                discord_id,
            )
            scoped = SETTINGS.timer_active_for(discord_id)
            tracker = await db.kv_get("presence_tracker_alive") or {}
            if not scoped or (
                pres is not None
                and pres["status"] in ONLINE_STATUSES
                and _tracker_alive(tracker)
            ):
                session_start = (
                    pres["online_since"].timestamp()
                    if pres and pres["online_since"] and scoped
                    else None
                )
                invite_url = await _invite_url()
                async with presence.user_lock(discord_id):
                    await presence.publish_user(
                        dict(user_row), SETTINGS.public_url,
                        invite_url=invite_url, session_start=session_start,
                    )
        except Exception:  # noqa: BLE001
            logger.exception("initial publish failed for %s", discord_id)

    return _page("Готово", "Аккаунт подключён. Вернись в Discord и нажми «Я авторизовался».")


async def _fail_link(state: str) -> None:
    try:
        await db.execute(
            "UPDATE presence.link_sessions SET status = 'failed' WHERE state = $1",
            state,
        )
    except Exception:  # noqa: BLE001
        pass


async def _invite_url() -> str | None:
    from ..worker import _refresh_invite_link

    return await _refresh_invite_link()
