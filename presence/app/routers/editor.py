"""Editor API: Discord OAuth, серверные сессии, проверка доступа.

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
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from .. import (catalog, crypto, db, discord_api, editor,
                editor_autoswitch, editor_presets, editor_publisher)
from ..config import SETTINGS, base_path
from ..worker import _refresh_invite_link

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


async def _require_member(request: Request) -> str | JSONResponse:
    """Сессия + свежая проверка членства в гильдии (буст не требуется).
    Возвращает discord_id или JSONResponse с 401/403. Используется для
    всех изменяющих действий и загрузки пресета."""
    discord_id = await _require_session(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    access = await editor.evaluate_access(discord_id)
    if not access.can_edit:
        return JSONResponse(
            {"detail": access.reason or "not_member"}, status_code=403
        )
    return discord_id


async def _member_gate_error(discord_id: str) -> JSONResponse | None:
    """Member-check для чтения чужих данных (каталог/пресеты
    участников): свежий evaluate_access на каждый запрос.
    None — доступ есть; JSONResponse — 403 not_member / 503
    check_failed (fail-closed)."""
    access = await editor.evaluate_access(discord_id)
    if access.membership != "member":
        if access.reason == "check_failed":
            return JSONResponse({"detail": "check_failed"}, status_code=503)
        return JSONResponse({"detail": "not_member"}, status_code=403)
    return None


def _preset_error(exc: editor_presets.PresetError) -> JSONResponse:
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


async def _json_body(request: Request) -> dict | JSONResponse:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"detail": "invalid_json"}, status_code=422)
    if not isinstance(body, dict):
        return JSONResponse({"detail": "invalid_json"}, status_code=422)
    return body


def _valid_preset_id(preset_id: str) -> bool:
    try:
        uuid.UUID(preset_id)
        return True
    except (ValueError, AttributeError):
        return False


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


# ------------------------------------------------------------------ presets
#
# Чтение (список/карточка/пресеты участников) — любому авторизованному
# пользователю: при потере членства данные не блокируются. Запись и
# загрузка конфига — только участнику гильдии (проверка на каждый
# запрос, кэша нет).


@router.get("/presets")
async def presets_list(request: Request) -> JSONResponse:
    if await _rate_limited(request, "presets-read", 60):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_session(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    try:
        items = await editor_presets.list_presets(discord_id)
        count = await editor_presets.count_presets(discord_id)
    except Exception:  # noqa: BLE001
        logger.exception("editor presets list failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    return JSONResponse(
        {
            "presets": items,
            "count": count,
            "max": editor_presets.MAX_PRESETS_PER_USER,
        }
    )


@router.post("/presets")
async def presets_create(request: Request) -> JSONResponse:
    if await _rate_limited(request, "presets-write", 30):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_member(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    body = await _json_body(request)
    if isinstance(body, JSONResponse):
        return body

    try:
        name = editor_presets.validate_name(body.get("name"))
        visibility = editor_presets.validate_visibility(body.get("visibility"))
        payload = editor_presets.validate_payload(
            {"config": body.get("config"), "settings": body.get("settings")}
        )
    except editor_presets.PresetError as exc:
        return _preset_error(exc)

    try:
        item = await editor_presets.create_preset(
            discord_id, name, payload, visibility=visibility
        )
    except editor_presets.PresetError as exc:
        return _preset_error(exc)
    except Exception:  # noqa: BLE001
        logger.exception("editor preset create failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    return JSONResponse(item, status_code=201)


# ВАЖНО: статические пути /presets/public* объявлены ДО параметризованного
# /presets/{preset_id} — иначе 'public' совпадёт с preset_id.


@router.get("/presets/public")
async def presets_public_catalog(request: Request) -> JSONResponse:
    """Публичный каталог «Кастомки»: только visibility='public'.
    Member-check как у member-presets — fail-closed."""
    if await _rate_limited(request, "presets-read", 60):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_session(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    gate = await _member_gate_error(discord_id)
    if gate is not None:
        return gate
    try:
        items = await editor_presets.list_public_presets()
    except Exception:  # noqa: BLE001
        logger.exception("public presets catalog failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    return JSONResponse({"presets": items})


@router.get("/presets/public/{preset_id}")
async def presets_public_get(request: Request, preset_id: str) -> JSONResponse:
    """Полная публичная кастомка (config+settings) для превью и
    копирования. Private/чужие/несуществующие → 404."""
    if await _rate_limited(request, "presets-read", 60):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_session(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    gate = await _member_gate_error(discord_id)
    if gate is not None:
        return gate
    if not _valid_preset_id(preset_id):
        return JSONResponse({"detail": "not_found"}, status_code=404)
    try:
        item = await editor_presets.get_public_preset(preset_id)
    except Exception:  # noqa: BLE001
        logger.exception("public preset get failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    if item is None:
        return JSONResponse({"detail": "not_found"}, status_code=404)
    return JSONResponse(item)


@router.get("/presets/{preset_id}")
async def presets_get(request: Request, preset_id: str) -> JSONResponse:
    if await _rate_limited(request, "presets-read", 60):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_session(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    if not _valid_preset_id(preset_id):
        return JSONResponse({"detail": "not_found"}, status_code=404)
    try:
        item = await editor_presets.get_preset(discord_id, preset_id)
    except Exception:  # noqa: BLE001
        logger.exception("editor preset get failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    if item is None:
        return JSONResponse({"detail": "not_found"}, status_code=404)
    return JSONResponse(item)


@router.put("/presets/{preset_id}")
async def presets_update(request: Request, preset_id: str) -> JSONResponse:
    if await _rate_limited(request, "presets-write", 30):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_member(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    if not _valid_preset_id(preset_id):
        return JSONResponse({"detail": "not_found"}, status_code=404)
    body = await _json_body(request)
    if isinstance(body, JSONResponse):
        return body

    has_name = "name" in body
    has_config = "config" in body or "settings" in body
    has_visibility = "visibility" in body
    if not has_name and not has_config and not has_visibility:
        return JSONResponse({"detail": "nothing_to_update"}, status_code=422)

    name: str | None = None
    payload: dict | None = None
    visibility: str | None = None
    try:
        if has_name:
            name = editor_presets.validate_name(body.get("name"))
        if has_visibility:
            visibility = editor_presets.validate_visibility(body.get("visibility"))
        if has_config:
            # config/settings заменяются целиком; отсутствующая часть
            # сохраняет прежнее значение из записи.
            existing = await editor_presets.get_preset_payload(
                discord_id, preset_id
            )
            if existing is None:
                return JSONResponse({"detail": "not_found"}, status_code=404)
            payload = editor_presets.validate_payload(
                {
                    "config": body["config"]
                    if "config" in body
                    else existing.get("config"),
                    "settings": body["settings"]
                    if "settings" in body
                    else existing.get("settings"),
                }
            )
    except editor_presets.PresetError as exc:
        return _preset_error(exc)

    try:
        item = await editor_presets.update_preset(
            discord_id, preset_id, name=name, payload=payload,
            visibility=visibility,
        )
    except Exception:  # noqa: BLE001
        logger.exception("editor preset update failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    if item is None:
        return JSONResponse({"detail": "not_found"}, status_code=404)
    return JSONResponse(item)


@router.delete("/presets/{preset_id}")
async def presets_delete(request: Request, preset_id: str) -> JSONResponse:
    if await _rate_limited(request, "presets-write", 30):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_member(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    if not _valid_preset_id(preset_id):
        return JSONResponse({"detail": "not_found"}, status_code=404)
    try:
        deleted = await editor_presets.delete_preset(discord_id, preset_id)
    except Exception:  # noqa: BLE001
        logger.exception("editor preset delete failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    if not deleted:
        return JSONResponse({"detail": "not_found"}, status_code=404)
    # Удалённый пресет не должен оставаться активной ссылкой
    # в правилах Auto-switch.
    await editor_autoswitch.detach_preset(discord_id, preset_id)
    return JSONResponse({"ok": True})


@router.post("/presets/{preset_id}/copy")
async def presets_copy(request: Request, preset_id: str) -> JSONResponse:
    """Скопировать публичную кастомку: независимая приватная запись
    в аккаунте пользователя (лимит 20, images клонируются)."""
    if await _rate_limited(request, "presets-write", 30):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_member(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    if not _valid_preset_id(preset_id):
        return JSONResponse({"detail": "not_found"}, status_code=404)
    try:
        item = await editor_presets.copy_preset(discord_id, preset_id)
    except editor_presets.PresetError as exc:
        return _preset_error(exc)
    except Exception:  # noqa: BLE001
        logger.exception("editor preset copy failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    if item is None:
        return JSONResponse({"detail": "not_found"}, status_code=404)
    return JSONResponse(item, status_code=201)


@router.get("/templates")
async def editor_templates_list(request: Request) -> JSONResponse:
    """16 официальных шаблонов в конфиге редактора (раздел
    «Шаблоны»). Данные не приватные — достаточно сессии,
    member-check не нужен."""
    if await _rate_limited(request, "presets-read", 60):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_session(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    return JSONResponse(
        {"templates": catalog.editor_templates(SETTINGS.public_url)}
    )


@router.get("/member-presets")
async def member_presets(request: Request) -> JSONResponse:
    """Публичные пресеты всех editor-пользователей — диалог
    «Пресеты участников». Приватные записи сюда не попадают."""
    if await _rate_limited(request, "member-presets", 30):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_session(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    gate = await _member_gate_error(discord_id)
    if gate is not None:
        return gate
    try:
        items = await editor_presets.list_member_presets()
    except Exception:  # noqa: BLE001
        logger.exception("member presets list failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    return JSONResponse({"presets": items})


# ------------------------------------------------------- custom presence
#
# PUT применяет конфигурацию и публикует headless-session; GET — только
# чтение состояния (без member-check); DELETE — остановка (с member-check).
# Scope sdk.social_layer_presence проверяется внутри publisher.


@router.put("/presence")
async def presence_apply(request: Request) -> JSONResponse:
    if await _rate_limited(request, "presence-write", 20):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_member(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    body = await _json_body(request)
    if isinstance(body, JSONResponse):
        return body
    try:
        payload = editor_presets.validate_payload(
            {"config": body.get("config"), "settings": body.get("settings")}
        )
    except editor_presets.PresetError as exc:
        return _preset_error(exc)
    # Необязательный источник: публичный пресет, из которого развернули
    # Custom Presence — для usage-статистики каталога «Кастомки».
    source_id = body.get("source_preset_id")
    if source_id is not None:
        if not isinstance(source_id, str) or not _valid_preset_id(source_id):
            return JSONResponse({"detail": "invalid_source"}, status_code=422)
        public = await db.fetch_val(
            """SELECT 1 FROM presence.editor_presets
               WHERE id = $1::uuid AND visibility = 'public'""",
            source_id,
        )
        if not public:
            return JSONResponse({"detail": "invalid_source"}, status_code=422)
    # Ручной Apply приостанавливает Auto-switch ДО publish: updated_at
    # меняется сразу, и уже выбранный maybe_switch отменяется guard'ом.
    await editor_autoswitch.note_manual_action(discord_id)
    try:
        invite_url = await _refresh_invite_link()
        state = await editor_publisher.apply_presence(discord_id, payload, invite_url)
    except editor_publisher.PublishError as exc:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    except Exception:  # noqa: BLE001
        logger.exception("editor presence apply failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    # Атрибуция источника — только для реально применённого состояния:
    # 'failed' не должен засчитываться в usage публичного пресета.
    # Без source_id ручной Apply сбрасывает атрибуцию (свой черновик).
    # Best-effort: ошибка записи не должна ломать уже выполненный apply.
    if isinstance(state, dict) and state.get("state") != "failed":
        try:
            await db.execute(
                """UPDATE presence.editor_presence
                   SET source_preset_id = $2::uuid
                   WHERE discord_id = $1""",
                discord_id,
                source_id if source_id else None,
            )
        except Exception:  # noqa: BLE001
            logger.warning("editor presence source attribution failed")
    return JSONResponse(state)


@router.get("/presence")
async def presence_state(request: Request) -> JSONResponse:
    if await _rate_limited(request, "presence-read", 60):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_session(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    try:
        state = await editor_publisher.get_state(discord_id)
    except Exception:  # noqa: BLE001
        logger.exception("editor presence state failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    return JSONResponse(state)


@router.delete("/presence")
async def presence_stop(request: Request) -> JSONResponse:
    if await _rate_limited(request, "presence-write", 20):
        return JSONResponse({"detail": "rate_limited"}, status_code=429)
    discord_id = await _require_member(request)
    if isinstance(discord_id, JSONResponse):
        return discord_id
    # Как и Apply: Stop помечается до операции, чтобы Auto-switch не
    # успел переопубликовать статус между DELETE и manual_override.
    await editor_autoswitch.note_manual_action(discord_id)
    try:
        state = await editor_publisher.stop_presence(discord_id)
    except Exception:  # noqa: BLE001
        logger.exception("editor presence stop failed")
        return JSONResponse({"detail": "db_error"}, status_code=503)
    return JSONResponse(state)
