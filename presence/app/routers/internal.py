"""Внутренние эндпоинты для бота (/status) и Control Center.

Все требуют заголовок X-Internal-Token. Никаких пользовательских токенов здесь нет.
"""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from .. import catalog, db, discord_api, editor_publisher, presence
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


async def _stop_custom_locked(conn, discord_id: str) -> None:
    """Desliga Custom Presence dentro do advisory lock compartilhado.

    Usado quando o usuário instala explicitamente um template pela
    cartão do Discord: equivale ao Stop do editor — sessão headless
    removida best-effort e state='idle'. Config e presets são
    preservados (reativação manual no editor continua possível).
    """
    session_enc = await conn.fetchval(
        "SELECT session_token FROM presence.editor_presence "
        "WHERE discord_id = $1",
        discord_id,
    )
    try:
        await editor_publisher._delete_headless(discord_id, session_enc)
    except Exception:  # noqa: BLE001
        logger.warning("custom headless delete failed for %s", discord_id)
    await conn.execute(
        """UPDATE presence.editor_presence
           SET state = 'idle', session_token = NULL, session_at = NULL,
               last_error = NULL, next_retry_at = NULL, updated_at = now()
           WHERE discord_id = $1""",
        discord_id,
    )


async def _publish_template(discord_id: str, *, stop_custom: bool = False) -> dict:
    """Публикация шаблона под общим advisory lock.

    Сериализуется с custom apply/stop/heartbeat и internal publish.
    Если у пользователя активный Custom Presence — шаблон НЕ
    публикуется (выбор сохраняется, custom имеет приоритет), a
    menos que stop_custom=True: aí o install explícito desliga o
    custom e publica o template.
    """
    lock_key = f"presence-publish:{discord_id}"
    pool = db.pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "SELECT pg_advisory_lock(hashtext($1)::bigint)", lock_key
        )
        try:
            custom_state = await conn.fetchval(
                "SELECT state FROM presence.editor_presence "
                "WHERE discord_id = $1",
                discord_id,
            )
            custom_stopped = False
            if custom_state in editor_publisher.CUSTOM_SUPPRESS_STATES:
                if not stop_custom:
                    return {"ok": True, "error": None, "custom_active": True}
                await _stop_custom_locked(conn, discord_id)
                custom_stopped = True
            row = await conn.fetchrow(
                "SELECT * FROM presence.users WHERE discord_id = $1",
                discord_id,
            )
            if row is None:
                return {"ok": False, "error": "not_connected"}
            result = await presence.publish_user(
                dict(row), SETTINGS.public_url,
                invite_url=await _refresh_invite_link())
            if custom_stopped:
                result["custom_stopped"] = True
            return result
        finally:
            await conn.execute(
                "SELECT pg_advisory_unlock(hashtext($1)::bigint)", lock_key
            )


async def _apply_online_state(discord_id: str, online: bool,
                              *, republish: bool = False) -> None:
    """Перевести пользователя в online/offline с точки зрения таймера.

    Оффлайн: фиксируем paused_at (если ещё не на паузе) и удаляем
    headless-сессию — активность пропадает. Онлайн: закрываем паузу
    (paused_seconds += длительность) и по запросу сразу републикуем.
    Custom Presence подчиняется тому же lifecycle: оффлайн удаляет
    его сессию (state → paused_offline, конфиг и timer_started_at
    сохраняются), онлайн автоматически возобновляет его через
    heartbeat_presence с access-check — до template republish.
    """
    row = await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", discord_id
    )
    if row is None:
        # Пользователь может существовать только в editor-контуре:
        # offline → пауза custom, online → resume paused_offline
        # (force_online: само событие — сигнал онлайна).
        # Маркер offline ставится БЕЗ advisory lock — publish-пути
        # видят его сразу, даже пока ждут Discord API.
        if online:
            await editor_publisher.mark_online(discord_id)
            await editor_publisher.heartbeat_presence(
                discord_id, await _refresh_invite_link(), force_online=True
            )
        else:
            await editor_publisher.mark_offline(discord_id)
            await editor_publisher.pause_for_offline(discord_id)
        return
    if not online:
        # Маркер — до любых lock'ов: in-flight publish увидит offline
        # сразу после ответа Discord API и не запишет 'active'.
        await editor_publisher.mark_offline(discord_id)
        if row["paused_at"] is None:
            await db.execute(
                "UPDATE presence.users SET paused_at = now(), "
                "updated_at = now() WHERE discord_id = $1",
                discord_id,
            )
            row = dict(await db.fetch_one(
                "SELECT * FROM presence.users WHERE discord_id = $1",
                discord_id))
        if row["session_token"]:
            await presence.drop_session(dict(row))
        await editor_publisher.pause_for_offline(discord_id)
        return
    # Online: маркер снимаем до resume/republish — publish-пути
    # больше не считают пользователя offline.
    await editor_publisher.mark_online(discord_id)
    if row["paused_at"] is not None:
        await db.execute(
            """UPDATE presence.users
               SET paused_seconds = paused_seconds +
                       GREATEST(0, EXTRACT(EPOCH FROM (now() - paused_at)))::bigint,
                   paused_at = NULL, updated_at = now()
               WHERE discord_id = $1""",
            discord_id,
        )
    if not republish:
        return
    # Custom resume имеет приоритет над template republish: если custom
    # на паузе — сначала пробуем восстановить его (под общим lock,
    # с access-check). Успех → state active и _publish_template
    # подавится; check_failed/boost_lost → template решает сам
    # (paused_offline тоже suppress — custom повторит позже).
    try:
        custom_state = await db.fetch_val(
            "SELECT state FROM presence.editor_presence "
            "WHERE discord_id = $1",
            discord_id,
        )
        if custom_state == "paused_offline":
            await editor_publisher.heartbeat_presence(
                discord_id, await _refresh_invite_link(), force_online=True
            )
    except Exception:  # noqa: BLE001
        logger.exception("custom resume failed for %s", discord_id)
    fresh = dict(await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", discord_id))
    if (fresh.get("enabled") and fresh.get("status") != "disabled"
            and fresh.get("template_id")
            and not await presence.kill_switch_enabled()):
        await _publish_template(discord_id)


@router.post("/presence-state", dependencies=[Depends(require_internal)])
async def presence_state(body: PresenceStateBody) -> dict:
    """Single-user online/offline репорт от бота (presence_update)."""
    await _apply_online_state(body.discord_id, body.online,
                              republish=True)
    return {"ok": True}


@router.post("/presence-state/bulk", dependencies=[Depends(require_internal)])
async def presence_state_bulk(body: PresenceStateBulkBody) -> dict:
    """Bulk-ресинк статусов (ready/periodic): без републикации —
    worker подхватит онлайн-пользователей ближайшим тиком."""
    import asyncio
    sem = asyncio.Semaphore(16)

    async def _one(did: str, online: bool) -> None:
        async with sem:
            try:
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
        # Мёртвый OAuth (refresh отозван): аккаунт формально linked,
        # но публикация невозможна — UI предлагает переподключение.
        # Только no_access_token: http_403 и прочие ошибки токеном
        # не лечатся и повторную авторизацию не требуют.
        "needs_reauth": bool(
            row["enabled"] and row["status"] == "error"
            and row["last_error"] == "no_access_token"),
        "status_updated_at": (
            row["status_updated_at"].timestamp()
            if row["status_updated_at"] is not None
            else None
        ),
    }


_USAGE_TTL = 30.0
_usage_cache: dict = {"ts": 0.0, "data": None}


async def _usage_counts() -> dict[str, int] | None:
    """Установки по шаблонам: уникальные пользователи с сохранённой
    установкой (enabled + выбранный шаблон, не disabled, OAuth жив).

    Не зависит от online/session/paused — считаем факт установки,
    а не факт текущей публикации. Один агрегирующий запрос на все
    шаблоны, кэш 30 секунд.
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
                 AND template_id IS NOT NULL
                 AND status <> 'disabled'
                 -- Установка существует, пока enabled и шаблон выбран:
                 -- онлайн/офлайн, paused_at и session_at не влияют.
                 -- Исключаем только мёртвый OAuth (status='error' после
                 -- no_access_token); транзиентные ошибки токена и
                 -- http_400-парковки остаются в счётчике.
                 AND (status <> 'error'
                      OR last_error IS NULL
                      OR last_error <> 'no_access_token')
               GROUP BY template_id"""
        )
    except Exception:  # noqa: BLE001
        logger.warning("presence usage stats unavailable")
        return None
    # Устаревшие template_id (удалённые из каталога шаблоны)
    # резолвим через тот же fallback, что и publish (catalog.get ->
    # DEFAULT_TEMPLATE), иначе их пользователи видны в total_users,
    # но «теряются» в статистике конкретных шаблонов Select Menu.
    # Множества disjoint (один template_id на пользователя),
    # поэтому сумма resolved-агрегатов = DISTINCT discord_id.
    data: dict[str, int] = {}
    for r in rows:
        resolved = catalog.get(str(r["template_id"])).id
        data[resolved] = data.get(resolved, 0) + int(r["n"])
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
    # «Участники с активным статусом» = уникальные Discord ID, у кого
    # установлен ЛЮБОЙ статус: шаблон (presence.users) или Custom
    # Presence из веб-редактора (editor_presence). Онлайн/офлайн в
    # Discord не важен — считаем факт установки. UNION даёт
    # DISTINCT по объединённому множеству: пользователь и с шаблоном,
    # и с custom считается один раз. Custom «установлен» = строка
    # editor_presence в любом состоянии кроме 'idle' (пользователь
    # выбрал custom-статус; 'failed' — установка есть, применение
    # временно не удалось, worker повторит).
    try:
        total_users = await db.fetch_val(
            """SELECT count(DISTINCT discord_id)
               FROM (
                 SELECT discord_id FROM presence.users
                  WHERE enabled = true
                    AND template_id IS NOT NULL
                    AND status <> 'disabled'
                    AND (status <> 'error'
                         OR last_error IS NULL
                         OR last_error <> 'no_access_token')
                 UNION
                 SELECT discord_id FROM presence.editor_presence
                  WHERE state <> 'idle'
               ) installed"""
        )
        custom_users = await db.fetch_val(
            """SELECT count(DISTINCT discord_id)
               FROM presence.editor_presence
               WHERE state <> 'idle'"""
        )
    except Exception:  # noqa: BLE001
        logger.warning("presence usage stats unavailable")
        total_users = None
        custom_users = None
    return {
        "templates": templates,
        "invite_url": await _refresh_invite_link(),
        "kill_switch": await db.kv_get("kill_switch", SETTINGS.kill_switch),
        # Участники с установленным статусом (шаблон или Custom
        # Presence), включая оффлайн — DISTINCT по UNION обоих
        # контуров, удалённые из каталога шаблоны учтены через
        # fallback в _usage_counts.
        "total_users": total_users,
        "custom_users": int(custom_users) if custom_users is not None else None,
        # Publish с op_id поддерживается только этой версией сервиса —
        # бот по этому флагу запрещает платные переключения на старом API.
        "features": {"install_ops": True},
    }


@router.get("/status/{discord_id}", dependencies=[Depends(require_internal)])
async def user_status(discord_id: str) -> dict:
    row = await db.fetch_one(
        "SELECT * FROM presence.users WHERE discord_id = $1", discord_id
    )
    custom_state = await db.fetch_val(
        "SELECT state FROM presence.editor_presence WHERE discord_id = $1",
        discord_id,
    )
    if row is None:
        return {"connected": False, "linked": False,
                "custom_state": custom_state}
    state = _user_state(row)
    state["custom_state"] = custom_state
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
            # 'disabled'/'error' — парковка до явного действия: publish
            # обязан её снять, иначе suppressed-путь (active Custom
            # Presence) оставляет status='disabled' навсегда и worker
            # не подхватит шаблон после завершения custom.
            await lock_conn.execute(
                """UPDATE presence.users
                   SET template_id = $2, enabled = true,
                       updated_at = now(), status_updated_at = now(),
                       status = CASE WHEN status IN ('disabled','error')
                                     THEN 'pending' ELSE status END,
                       next_retry_at = NULL, fail_count = 0
                   WHERE discord_id = $1""",
                body.discord_id,
                body.template_id,
            )
            user = dict(await lock_conn.fetchrow(
                "SELECT * FROM presence.users WHERE discord_id = $1", body.discord_id
            ))
            # Install explícito de template DESLIGA o Custom Presence:
            # equivale ao Stop do editor (sessão headless removida,
            # state='idle', config preservada) e o template publica
            # na sequência. Escolhas automáticas (republish, resume)
            # continuam com prioridade do custom via _publish_template.
            custom_state = await lock_conn.fetchval(
                "SELECT state FROM presence.editor_presence "
                "WHERE discord_id = $1",
                body.discord_id,
            )
            custom_stopped = False
            if custom_state in editor_publisher.CUSTOM_SUPPRESS_STATES:
                await _stop_custom_locked(lock_conn, body.discord_id)
                custom_stopped = True
            result = await presence.publish_user(
                user, SETTINGS.public_url, invite_url=await _refresh_invite_link()
            )
            if custom_stopped:
                result["custom_stopped"] = True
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
    return {
        "ok": result["ok"],
        "error": result.get("error"),
        "custom_active": bool(result.get("custom_active")),
        "custom_stopped": bool(result.get("custom_stopped")),
    }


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
            """UPDATE presence.users
               SET enabled = true, updated_at = now(), status_updated_at = now(),
                   status = CASE WHEN status IN ('disabled','error')
                                 THEN 'pending' ELSE status END,
                   next_retry_at = NULL, fail_count = 0
               WHERE discord_id = $1""",
            body.discord_id,
        )
        # Re--enable explícito: também desliga Custom Presence ativo
        # (mesma semântica do install) e publica o template.
        result = await _publish_template(body.discord_id, stop_custom=True)
        return {
            "ok": result["ok"],
            "error": result.get("error"),
            "custom_active": bool(result.get("custom_active")),
            "custom_stopped": bool(result.get("custom_stopped")),
        }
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
