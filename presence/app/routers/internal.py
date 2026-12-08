"""Внутренние эндпоинты для бота (/status) и Control Center.

Все требуют заголовок X-Internal-Token. Никаких пользовательских токенов здесь нет.
"""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from .. import catalog, db, discord_api, presence
from ..config import SETTINGS
from ..worker import (
    ONLINE_STATUSES,
    _refresh_invite_link,
    _tracker_alive,
)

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


class KillBody(BaseModel):
    enabled: bool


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
    state = _user_state(row)
    # Реальный Discord-статус из gateway (бот → presence.user_presence).
    # None — трекер ещё не видел пользователя: не показываем ложный
    # «оффлайн», UI опирается на connected/session.
    try:
        pres = await db.fetch_one(
            "SELECT status FROM presence.user_presence WHERE discord_id = $1",
            discord_id,
        )
        state["online"] = (
            pres["status"] in ("online", "idle", "dnd")
            if pres
            else None
        )
    except Exception:  # noqa: BLE001
        state["online"] = None
    return state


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
    # Session Timer действует только для scoped-пользователей:
    # non-scoped получают прежнюю семантику — без presence-gate
    # и без online_since-таймера (start = момент publish).
    scoped = SETTINGS.timer_active_for(body.discord_id)
    # Начало онлайн-сессии для elapsed-таймера: явная установка не
    # должна сбрасывать таймер Discord-присутствия.
    pres = await db.fetch_one(
        "SELECT online_since FROM presence.user_presence WHERE discord_id = $1",
        body.discord_id,
    )
    session_start = (
        pres["online_since"].timestamp()
        if pres and pres["online_since"]
        else None
    )
    if not scoped:
        session_start = None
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
    # Сериализация publish на пользователя: advisory lock на уровне БД —
    # работает между процессами/репликами, в отличие от asyncio-lock.
    # Два параллельных install не перезапишут друг друга: headless-
    # сессия и last_installed_template_id обновляются под одним замком.
    lock_key = f"presence-publish:{body.discord_id}"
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
                "UPDATE presence.users SET template_id = $2, enabled = true, updated_at = now() WHERE discord_id = $1",
                body.discord_id,
                body.template_id,
            )
            user = dict(await lock_conn.fetchrow(
                "SELECT * FROM presence.users WHERE discord_id = $1", body.discord_id
            ))
            # Presence-gate (только timer-scoped пользователи):
            # публикуем при ДОСТОВЕРНОМ online (gateway-статус +
            # живой tracker). Иначе — deferred: оформление
            # сохранено, worker опубликует при переходе в online.
            # Non-scoped — legacy: publish сразу, как раньше.
            if scoped:
                pres_status = await lock_conn.fetchval(
                    "SELECT status FROM presence.user_presence WHERE discord_id = $1",
                    body.discord_id,
                )
                tracker = await db.kv_get("presence_tracker_alive") or {}
                can_publish = (
                    pres_status in ONLINE_STATUSES
                    and _tracker_alive(tracker)
                )
            else:
                can_publish = True
            if can_publish:
                result = await presence.publish_user(
                    user, SETTINGS.public_url,
                    invite_url=await _refresh_invite_link(),
                    session_start=session_start,
                )
            else:
                result = {"ok": True, "deferred": True, "error": None}
        finally:
            await lock_conn.execute(
                "SELECT pg_advisory_unlock(hashtext($1)::bigint)", lock_key
            )
    if body.op_id:
        iop_status = (
            "deferred" if result.get("deferred")
            else "confirmed" if result["ok"] else "failed"
        )
        await db.execute(
            """UPDATE presence.install_ops
               SET status = $2,
                   confirmed_at = CASE WHEN $2 IN ('confirmed','deferred')
                                       THEN now() ELSE confirmed_at END
               WHERE op_id = $1""",
            body.op_id, iop_status,
        )
    out = {"ok": result["ok"], "error": result["error"]}
    if result.get("deferred"):
        out["deferred"] = True
    return out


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
        await db.execute(
            "UPDATE presence.users SET enabled = true, updated_at = now() WHERE discord_id = $1",
            body.discord_id,
        )
        # Тот же advisory lock, что у worker и /publish: включение не
        # должно гонять устаревший publish с worker-teardown/publish.
        deferred = False
        async with presence.user_lock(body.discord_id) as lock_conn:
            user = dict(await lock_conn.fetchrow(
                "SELECT * FROM presence.users WHERE discord_id = $1",
                body.discord_id,
            ))
            pres = await lock_conn.fetchrow(
                "SELECT online_since, status FROM presence.user_presence WHERE discord_id = $1",
                body.discord_id,
            )
            scoped = SETTINGS.timer_active_for(body.discord_id)
            session_start = (
                pres["online_since"].timestamp()
                if pres and pres["online_since"] and scoped else None
            )
            # Presence-gate: только timer-scoped пользователи
            # публикуют при достоверном online; non-scoped — legacy
            # publish сразу, как раньше.
            tracker = await db.kv_get("presence_tracker_alive") or {}
            if (
                not scoped
                or (
                    pres is not None
                    and pres["status"] in ONLINE_STATUSES
                    and _tracker_alive(tracker)
                )
            ):
                result = await presence.publish_user(
                    user, SETTINGS.public_url,
                    invite_url=await _refresh_invite_link(),
                    session_start=session_start,
                )
            else:
                deferred = True
                result = {"ok": True, "error": None}
        out = {"ok": result["ok"], "error": result["error"]}
        if deferred:
            out["deferred"] = True
        return out
    # disable/revoke — тот же per-user lock: не должны гонять
    # publish/teardown worker'а и /publish endpoint'а.
    async with presence.user_lock(body.discord_id):
        await presence.disable_user(body.discord_id)
    return {"ok": True}


@router.post("/revoke", dependencies=[Depends(require_internal)])
async def revoke(body: IdBody) -> dict:
    async with presence.user_lock(body.discord_id):
        await presence.delete_user_data(body.discord_id)
    return {"ok": True}


@router.get("/metrics", dependencies=[Depends(require_internal)])
async def metrics() -> dict:
    """Observability (P1.3): connected/online users, published activities,
    pending publish/teardown, tracker health, queue lag, heartbeat
    success rate, Discord rate limits."""
    tracker = await db.kv_get("presence_tracker_alive") or {}
    m = await db.kv_get("presence_metrics") or {}
    try:
        counts = await db.fetch_one(
            """SELECT
                 count(*) FILTER (WHERE enabled) AS users_enabled,
                 count(*) FILTER (WHERE enabled AND status = 'active'
                     AND session_at IS NOT NULL) AS sessions_active,
                 count(*) FILTER (WHERE enabled AND status = 'offline'
                     AND session_token IS NULL) AS offline_idle
               FROM presence.users"""
        )
        online = await db.fetch_val(
            """SELECT count(*) FROM presence.user_presence
               WHERE status IN ('online','idle','dnd')"""
        )
        presence_rows = await db.fetch_val(
            "SELECT count(*) FROM presence.user_presence"
        )
    except Exception:  # noqa: BLE001
        logger.warning("presence metrics counts unavailable", exc_info=True)
        counts, online, presence_rows = None, None, None
    total = m.get("total") or {}
    pub = int(total.get("published", 0))
    pub_fail = int(total.get("publish_failed", 0))
    return {
        "tracker": tracker,
        "metrics": m.get("last") or {},
        "totals": total,
        "heartbeat_success_rate": (
            round(pub / (pub + pub_fail), 4) if (pub + pub_fail) else None
        ),
        "counts": {
            "users_enabled": int(counts["users_enabled"] or 0) if counts else None,
            "sessions_active": int(counts["sessions_active"] or 0) if counts else None,
            "offline_idle": int(counts["offline_idle"] or 0) if counts else None,
            "online_now": int(online or 0) if online is not None else None,
            "tracked_presence_rows": int(presence_rows or 0) if presence_rows is not None else None,
        },
        "discord_rate_limits": dict(discord_api.RATE_LIMITS),
    }


@router.post("/kill-switch", dependencies=[Depends(require_internal)])
async def kill_switch(body: KillBody) -> dict:
    await db.kv_set("kill_switch", body.enabled)
    return {"kill_switch": body.enabled}
