"""Внутренние эндпоинты для бота (/status) и Control Center.

Все требуют заголовок X-Internal-Token. Никаких пользовательских токенов здесь нет.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from .. import catalog, db, discord_api, presence
from ..config import SETTINGS
from ..worker import _refresh_invite_link

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/internal")

LINK_TTL = timedelta(minutes=15)


async def require_internal(x_internal_token: str | None = Header(default=None)) -> None:
    if not SETTINGS.internal_token or x_internal_token != SETTINGS.internal_token:
        raise HTTPException(status_code=403, detail="forbidden")


class LinkStartBody(BaseModel):
    discord_id: str = Field(min_length=5, max_length=30)


class LinkFinishBody(BaseModel):
    link_id: str = Field(min_length=10, max_length=100)
    discord_id: str = Field(min_length=5, max_length=30)


class PublishBody(BaseModel):
    discord_id: str = Field(min_length=5, max_length=30)
    template_id: str = Field(min_length=1, max_length=60)
    # Durable op_id REP-списания: сервис фиксирует attempted→confirmed/
    # failed — recovery бота отличает успешную установку от неудачной.
    op_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{8,64}$")


class ToggleBody(BaseModel):
    discord_id: str = Field(min_length=5, max_length=30)
    enabled: bool


class IdBody(BaseModel):
    discord_id: str = Field(min_length=5, max_length=30)


class StatusTextBody(BaseModel):
    discord_id: str = Field(min_length=5, max_length=30)
    text: str | None = Field(default=None, max_length=140)


class KillBody(BaseModel):
    enabled: bool


class PresenceStateBody(BaseModel):
    discord_id: str = Field(min_length=5, max_length=30)
    online: bool


class PresenceStateBulkBody(BaseModel):
    # discord_id -> online; только существующие пользователи обновляются.
    states: dict[str, bool] = Field(max_length=5000)


from contextlib import asynccontextmanager


@asynccontextmanager
async def _user_lock(discord_id: str):
    """Per-user advisory lock: сериализует presence-state репорты,
    publish и toggle между эндпоинтами и репликами."""
    key = f"presence-user:{discord_id}"
    conn = await db.pool().acquire()
    try:
        await conn.execute(
            "SELECT pg_advisory_lock(hashtext($1)::bigint)", key)
        yield
    finally:
        try:
            await conn.execute(
                "SELECT pg_advisory_unlock(hashtext($1)::bigint)", key)
        finally:
            await db.pool().release(conn)


async def _apply_online_state(discord_id: str, online: bool,
                              *, republish: bool = False) -> None:
    """Перевести пользователя в online/offline с точки зрения Presence.

    Offline/Invisible = полная деактивация: headless-сессия удаляется
    (с retry-сохранением session_token при ошибке API), elapsed-таймер
    обнуляется (timer_started_at=NULL, paused_*=0), OAuth-токены,
    шаблон и пользовательские настройки сохраняются. Оффлайн-пауза
    с накоплением времени упразднена.

    Online/Idle/DND = активация: gateway_online=true; по запросу
    (republish, single-report) сразу публикуем сессию — таймер
    стартует с нуля, т.к. timer_started_at был обнулён.
    """
    row = await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", discord_id
    )
    if row is None:
        return
    if not online:
        await db.execute(
            """UPDATE presence.users
               SET gateway_online = false,
                   timer_started_at = NULL,
                   paused_seconds = 0, paused_at = NULL,
                   updated_at = now()
               WHERE discord_id = $1""",
            discord_id,
        )
        if row["session_token"]:
            # preserve_on_error: при сбое Discord API session_token
            # остаётся — следующий offline-репорт повторит удаление.
            await presence.drop_session(dict(row), preserve_on_error=True)
        return
    await db.execute(
        """UPDATE presence.users
           SET gateway_online = true,
               -- legacy-строки могли иметь паузу от старой модели —
               -- при возврате онлайн она больше не актуальна.
               paused_seconds = 0, paused_at = NULL,
               updated_at = now()
           WHERE discord_id = $1""",
        discord_id,
    )
    if not republish:
        return
    fresh = dict(await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", discord_id))
    if (fresh.get("enabled") and fresh.get("status") != "disabled"
            and fresh.get("template_id")
            and not await presence.kill_switch_enabled()):
        await presence.publish_user(
            fresh, SETTINGS.public_url,
            invite_url=await _refresh_invite_link())


@router.post("/presence-state", dependencies=[Depends(require_internal)])
async def presence_state(body: PresenceStateBody) -> dict:
    """Single-user online/offline репорт от бота (presence_update)."""
    async with _user_lock(body.discord_id):
        await _apply_online_state(body.discord_id, body.online,
                                  republish=True)
    return {"ok": True}


@router.post("/presence-state/bulk", dependencies=[Depends(require_internal)])
async def presence_state_bulk(body: PresenceStateBulkBody) -> dict:
    """Bulk-ресинк статусов (ready/periodic): без републикации —
    worker подхватит онлайн-пользователей ближайшим тиком.
    Применяется только к discord_id, реально присутствующим в
    member-cache бота: отсутствие в выборке ≠ offline."""
    # Лок держит одно pool-соединение + запросы внутри тоже идут
    # через pool (max_size=5): sem должен быть < размера пула,
    # иначе возможен deadlock на исчерпании соединений.
    sem = asyncio.Semaphore(4)

    async def _one(did: str, online: bool) -> None:
        async with sem:
            try:
                async with _user_lock(did):
                    await _apply_online_state(did, online)
            except Exception:  # noqa: BLE001
                logger.warning("presence-state failed for %s", did)

    await asyncio.gather(*(
        _one(did, online) for did, online in body.states.items()))
    return {"ok": True, "count": len(body.states)}


def _user_state(row) -> dict:
    connected = bool(
        row["enabled"] and row["status"] == "active" and row["session_at"] is not None
    )
    return {
        "linked": True,  # аккаунт подключён (токены есть), даже без активности
        "connected": connected,
        "template_id": row["template_id"],
        "enabled": bool(row["enabled"]),
        "status": row["status"],
        # История установок для REP-стоимости (I8): бот решает цену,
        # сервис остаётся авторитетным источником факта установки.
        "first_install_used": bool(row["first_install_used"]),
        "last_installed_template_id": row["last_installed_template_id"],
        "status_text": row["status_text"],
        "status_updated_at": (
            row["status_updated_at"].timestamp()
            if row["status_updated_at"] is not None
            else None
        ),
    }


_USAGE_TTL = 30.0
_usage_cache: dict = {"ts": 0.0, "data": None}


async def _usage_counts() -> dict[str, int] | None:
    """Популярность шаблонов: уникальные пользователи с подтверждённой
    активной сессией (тот же предикат, что и connected в _user_state).

    Один агрегирующий запрос на все шаблоны, кэш 30 секунд.
    None при недоступности БД — UI не должен показывать ложные нули.
    """
    import time

    now = time.time()
    cached = _usage_cache["data"]
    if cached is not None and now - _usage_cache["ts"] < _USAGE_TTL:
        return cached
    try:
        rows = await db.fetch_all(
            """SELECT template_id, count(DISTINCT discord_id)::int AS n
               FROM presence.users
               WHERE enabled = true
                 AND status = 'active'
                 AND session_at IS NOT NULL
                 AND template_id IS NOT NULL
               GROUP BY template_id"""
        )
    except Exception:  # noqa: BLE001
        logger.warning("presence usage stats unavailable")
        return None
    data = {str(r["template_id"]): int(r["n"]) for r in rows}
    _usage_cache["ts"] = now
    _usage_cache["data"] = data
    return data


@router.get("/catalog", dependencies=[Depends(require_internal)])
async def get_catalog() -> dict:
    templates = catalog.public_list(SETTINGS.public_url)
    usage = await _usage_counts()
    if usage is not None:
        for t in templates:
            t["users"] = usage.get(t["id"], 0)
    return {
        "templates": templates,
        "invite_url": await _refresh_invite_link(),
        "kill_switch": await db.kv_get("kill_switch", SETTINGS.kill_switch),
        # Publish с op_id поддерживается только этой версией сервиса —
        # бот по этому флагу запрещает платные переключения на старом API.
        "features": {"install_ops": True},
    }


@router.get("/status/{discord_id}", dependencies=[Depends(require_internal)])
async def user_status(discord_id: str) -> dict:
    row = await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", discord_id
    )
    if row is None:
        return {"connected": False, "linked": False}
    return _user_state(row)


async def _ensure_not_killed() -> None:
    if await presence.kill_switch_enabled():
        raise HTTPException(status_code=503, detail="kill_switch")


@router.post("/link/start", dependencies=[Depends(require_internal)])
async def link_start(body: LinkStartBody) -> dict:
    """Создать одноразовую OAuth-связку для Discord-пользователя."""
    await _ensure_not_killed()
    verifier, challenge = discord_api.pkce_pair()
    link_id = secrets.token_urlsafe(24)
    await db.execute(
        """INSERT INTO presence.link_sessions
             (link_id, discord_id, state, code_verifier, expires_at)
           VALUES ($1, $2, $3, $4, $5)""",
        link_id,
        body.discord_id,
        link_id,  # state == link_id: неугадываемый одноразовый идентификатор
        verifier,
        datetime.now(UTC) + LINK_TTL,
    )
    redirect_uri = f"{SETTINGS.public_url}/api/auth/callback"
    return {"link_id": link_id, "url": discord_api.authorize_url(link_id, challenge, redirect_uri)}


@router.post("/link/finish", dependencies=[Depends(require_internal)])
async def link_finish(body: LinkFinishBody) -> dict:
    """Завершить привязку: проверить, что OAuth прошёл тем же Discord-аккаунтом."""
    await _ensure_not_killed()
    # Поглощаем link только при совпадении аккаунта — попытка finish
    # чужим Discord ID не сжигает привязку инициатора.
    link = await db.fetch_one(
        """UPDATE presence.link_sessions SET consumed = true
           WHERE link_id = $1 AND consumed = false AND expires_at > now()
             AND status = 'authorized' AND oauth_discord_id = $2
           RETURNING discord_id""",
        body.link_id,
        body.discord_id,
    )
    if link is None:
        probe = await db.fetch_one(
            """SELECT status, oauth_discord_id, consumed, expires_at
               FROM presence.link_sessions WHERE link_id = $1""",
            body.link_id,
        )
        if (
            probe is not None
            and probe["status"] == "authorized"
            and not probe["consumed"]
            and probe["expires_at"] > datetime.now(UTC)
            and probe["oauth_discord_id"] != body.discord_id
        ):
            raise HTTPException(status_code=409, detail="account_mismatch")
        raise HTTPException(status_code=409, detail="link_not_ready")
    row = await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", body.discord_id
    )
    if row is None:
        raise HTTPException(status_code=409, detail="not_connected")
    return _user_state(row)


@router.post("/publish", dependencies=[Depends(require_internal)])
async def publish(body: PublishBody) -> dict:
    await _ensure_not_killed()
    if not catalog.exists(body.template_id):
        raise HTTPException(status_code=400, detail="unknown_template")
    row = await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", body.discord_id
    )
    if row is None:
        raise HTTPException(status_code=409, detail="not_connected")
    if body.op_id:
        # Операция должна существовать и быть 'charged': запоздавший
        # publish не должен устанавливать оформление по операции,
        # которую recovery уже вернул/закрыл. Fail-fast проверка;
        # авторитетная — повторно под advisory lock ниже.
        op = await db.fetch_one(
            "SELECT status FROM shop_operations WHERE op_id = $1", body.op_id
        )
        if op is None:
            raise HTTPException(status_code=409, detail="operation_missing")
        if op["status"] != "charged":
            raise HTTPException(status_code=409, detail="operation_closed")
    # Сериализация операций на пользователя: advisory lock на уровне
    # БД — работает между процессами/репликами. Тот же ключ, что у
    # presence-state (_user_lock): online/offline-репорт не должен
    # пересекаться с publish.
    lock_key = f"presence-user:{body.discord_id}"
    pool = db.pool()
    async with pool.acquire() as lock_conn:
        await lock_conn.execute(
            "SELECT pg_advisory_lock(hashtext($1)::bigint)", lock_key
        )
        try:
            if body.op_id:
                # Под замком: heartbeat + перепроверка статуса. Recovery
                # не тронет оп, свежую по updated_at, а op, закрытую
                # между pre-check и lock (refund), — отклоняем.
                alive = await lock_conn.fetchval(
                    """UPDATE shop_operations SET updated_at=now()
                       WHERE op_id=$1 AND status='charged'
                       RETURNING op_id""",
                    body.op_id,
                )
                if alive is None:
                    raise HTTPException(
                        status_code=409, detail="operation_closed"
                    )
                # Устаревшая операция: более новая op того же
                # пользователя уже charged/done/unknown — её publish
                # победит, этот запоздавший не должен перезаписывать.
                superseded = await lock_conn.fetchval(
                    """SELECT 1 FROM shop_operations newer
                       WHERE newer.kind = 'presence_template'
                         AND newer.op_id <> $1
                         AND newer.status IN ('charged','done','unknown')
                         AND newer.payload->>'discord_id' = $2
                         AND newer.created_at > (
                             SELECT created_at FROM shop_operations
                             WHERE op_id = $1)
                       LIMIT 1""",
                    body.op_id, str(body.discord_id),
                )
                if superseded:
                    raise HTTPException(
                        status_code=409, detail="superseded"
                    )
                await lock_conn.execute(
                    """INSERT INTO presence.install_ops
                           (op_id, discord_id, template_id, status)
                       VALUES ($1, $2, $3, 'attempted')
                       ON CONFLICT (op_id) DO NOTHING""",
                    body.op_id, body.discord_id, body.template_id,
                )
            # Явная установка шаблона = включение активности.
            # Под замком и только для прошедших проверку операций —
            # отклонённый publish не должен менять template_id.
            await lock_conn.execute(
                "UPDATE presence.users SET template_id = $2, enabled = true, updated_at = now(), status_updated_at = now() WHERE discord_id = $1",
                body.discord_id,
                body.template_id,
            )
            user = dict(await lock_conn.fetchrow(
                "SELECT * FROM presence.users WHERE discord_id = $1", body.discord_id
            ))
            result = await presence.publish_user(
                user, SETTINGS.public_url, invite_url=await _refresh_invite_link()
            )
        finally:
            await lock_conn.execute(
                "SELECT pg_advisory_unlock(hashtext($1)::bigint)", lock_key
            )
    if body.op_id:
        await db.execute(
            """UPDATE presence.install_ops
               SET status = $2,
                   confirmed_at = CASE WHEN $2 = 'confirmed' THEN now() ELSE confirmed_at END
               WHERE op_id = $1""",
            body.op_id, "confirmed" if result["ok"] else "failed",
        )
    return {"ok": result["ok"], "error": result["error"]}


@router.post("/toggle", dependencies=[Depends(require_internal)])
async def toggle(body: ToggleBody) -> dict:
    row = await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", body.discord_id
    )
    if row is None:
        raise HTTPException(status_code=409, detail="not_connected")
    if body.enabled:
        await _ensure_not_killed()
        # Повторное включение: enabled=true + шаблон должен быть выбран.
        row = await db.fetch_one(
            "SELECT template_id FROM presence.users WHERE discord_id = $1", body.discord_id
        )
        if row is None or not row["template_id"]:
            raise HTTPException(status_code=409, detail="no_template")
        async with _user_lock(body.discord_id):
            await db.execute(
                "UPDATE presence.users SET enabled = true, updated_at = now(), status_updated_at = now() WHERE discord_id = $1",
                body.discord_id,
            )
            user = dict(await db.fetch_one(
                "SELECT * FROM presence.users WHERE discord_id = $1", body.discord_id
            ))
            result = await presence.publish_user(user, SETTINGS.public_url, invite_url=await _refresh_invite_link())
        return {"ok": result["ok"], "error": result["error"]}
    await presence.disable_user(body.discord_id)
    await db.execute(
        "UPDATE presence.users SET status_updated_at = now() WHERE discord_id = $1",
        body.discord_id,
    )
    return {"ok": True}


@router.post("/status-text", dependencies=[Depends(require_internal)])
async def status_text(body: StatusTextBody) -> dict:
    """Пользовательский текст статус-карточки (display-only).

    Пустой/пробельный текст очищает поле. Не влияет на сессию,
    активность и механику Presence.
    """
    text = (body.text or "").strip()
    row = await db.fetch_one(
        "SELECT discord_id FROM presence.users WHERE discord_id = $1",
        body.discord_id,
    )
    if row is None:
        raise HTTPException(status_code=409, detail="not_connected")
    await db.execute(
        """UPDATE presence.users
           SET status_text = $2, status_updated_at = now()
           WHERE discord_id = $1""",
        body.discord_id,
        text or None,
    )
    return {"ok": True}


@router.post("/revoke", dependencies=[Depends(require_internal)])
async def revoke(body: IdBody) -> dict:
    await presence.delete_user_data(body.discord_id)
    return {"ok": True}


@router.post("/kill-switch", dependencies=[Depends(require_internal)])
async def kill_switch(body: KillBody) -> dict:
    await db.kv_set("kill_switch", body.enabled)
    return {"kill_switch": body.enabled}
