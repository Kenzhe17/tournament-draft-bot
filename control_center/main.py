"""FastAPI-приложение Control Center.

Запуск: uvicorn control_center.main:app --host 0.0.0.0 --port 8080

Отдельный Railway-сервис; использует ту же DATABASE_URL,
что и бот. Discord OAuth2 настраивается через env
(control_center/config.py).
"""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from control_center import config
from control_center.auth import router as auth_router
from control_center.routers import (
    admin_modules,
    blackjack_api,
    economy_api,
    event_content_api,
    games_api,
    ops_api,
    players_api,
    quiz_library,
    quiz_review,
    settings_api,
    shop_api,
    system_api,
)

logger = logging.getLogger(__name__)


async def _record_monitor_failure(guild_id: int) -> None:
    try:
        from storage import economy_cases as ec
        from storage.db import get_pool
        pool = await get_pool()
        async with pool.acquire() as conn:
            await ec.record_run(
                conn, guild_id=guild_id, kind="integrity",
                status="failed",
                summary={"error": "monitor pass raised"})
    except Exception as exc:  # noqa: BLE001
        logger.warning("failed to persist monitor failure: %s", exc)


async def _monitor_loop(guild_id: int, interval: int) -> None:
    """Scheduled read-only economy checks. Sequential per guild —
    bounded by construction; single-flight via advisory lock inside
    run_monitor_checks; alerts deduplicate on fingerprint."""
    from services import economy_reports as reports
    from storage.db import get_pool
    pool = await get_pool()
    while True:
        try:
            async with pool.acquire() as conn:
                await reports.run_monitor_checks(conn, guild_id=guild_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — monitor must not kill app
            logger.warning("economy monitor pass failed: %s", exc)
            await _record_monitor_failure(guild_id)
        await asyncio.sleep(interval)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # Startup migration: complete economy_cases schema BEFORE the API
    # serves Economy Center traffic. Failure is fail-closed — the
    # econ_schema dependency 503s every econ endpoint.
    schema_ok = False
    try:
        from storage import economy_cases as ec
        from storage.db import get_pool
        pool = await get_pool()
        async with pool.acquire() as conn:
            await ec.ensure_schema(conn)
        schema_ok = True
        logger.info("economy control center schema ready")
    except Exception as exc:  # noqa: BLE001
        logger.critical(
            "economy control center schema init FAILED: %s", exc)
    app.state.econ_schema_ok = schema_ok

    interval = int(os.environ.get(
        "ECONOMY_MONITOR_INTERVAL_SECONDS", "300"))
    task = None
    # Monitoring requires BOTH a successful schema migration AND an
    # explicit CONTROL_CENTER_GUILD_ID — no fallback to arbitrary
    # guild lists. Otherwise the loop never starts (manual
    # POST /monitor/run remains available once configured).
    guild_id = config.PANEL_GUILD_ID
    if interval > 0 and schema_ok and guild_id:
        task = asyncio.create_task(_monitor_loop(guild_id, interval))
        logger.info("economy monitor: guild=%s interval=%ss",
                    guild_id, interval)
    elif interval > 0:
        logger.warning(
            "economy monitor NOT started: schema_ok=%s "
            "guild_configured=%s", schema_ok, bool(guild_id))
    # r!z3 Presence: изолированный модуль (своя схема presence.*).
    # Ошибки не должны влиять на Control Center.
    presence_started = False
    try:
        from presence.app import db as presence_db
        from presence.app import worker as presence_worker
        from presence.app.config import SETTINGS as PRESENCE_SETTINGS
        if PRESENCE_SETTINGS.database_url:
            await presence_db.init()
            presence_worker.start()
            presence_started = True
            logger.info("presence module started")
    except Exception as exc:  # noqa: BLE001
        logger.warning("presence module init failed: %s", exc)
    try:
        yield
    finally:
        if task:
            task.cancel()
        if presence_started:
            try:
                from presence.app import db as presence_db
                from presence.app import worker as presence_worker
                await presence_worker.stop()
                await presence_db.close()
            except Exception:  # noqa: BLE001
                pass


def create_app() -> FastAPI:
    app = FastAPI(
        title="r!z3 Control Center API",
        version="0.1.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=_lifespan,
    )

    # Панель и API могут быть на разных origin (Vite dev / Railway).
    # SameSite=Lax + CSRF-dependency остаются основной защитой;
    # CORS открываем только для credentialed-запросов с явных origin.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[config.PUBLIC_BASE_URL],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-CC-Request"],
    )

    app.include_router(auth_router)
    app.include_router(system_api.router)
    app.include_router(settings_api.router)
    app.include_router(shop_api.router)
    app.include_router(games_api.router)
    app.include_router(ops_api.router)
    app.include_router(players_api.router)
    app.include_router(admin_modules.router)
    app.include_router(blackjack_api.router)
    app.include_router(event_content_api.router)
    app.include_router(economy_api.router)
    app.include_router(quiz_library.router)
    app.include_router(quiz_review.router)

    @app.middleware("http")
    async def economy_cc_audit(request, call_next):
        """Uniform audit envelope for every Economy Center request:
        access, denials (401/403), failures (5xx) and exports are all
        recorded with actor/guild/path. Detail audits (filters, case
        payloads) are written by the endpoints themselves."""
        if not request.url.path.startswith("/api/economy-center"):
            return await call_next(request)
        from control_center import security
        from storage import admin_config_store as audit_store
        token = request.cookies.get("cc_session", "")
        payload = security.verify_session(token) if token else None
        resp = await call_next(request)
        code = resp.status_code
        result = ("success" if code < 400
                  else "denied" if code in (401, 403) else "error")
        try:
            await audit_store.insert_audit(
                guild_id=int((payload or {}).get("guild_id") or 0),
                actor_id=int((payload or {}).get("sub") or 0),
                action=(f"economy_cc.http.{request.method} "
                        f"{request.url.path}"),
                object_type="economy_center",
                object_id=(request.url.path + "?"
                           + request.url.query)[:200],
                result=result)
        except Exception as exc:  # noqa: BLE001
            logger.warning("economy_cc audit middleware failed: %s", exc)
        return resp

    missing = config.missing_required()
    if missing:
        logger.error(
            "Control Center: отсутствуют обязательные переменные: %s",
            ", ".join(missing),
        )
    else:
        logger.info("Control Center: все обязательные переменные заданы")

    # r!z3 Presence: публичный сервис Rich Presence на /status/*.
    # Монтируется до panel static (catch-all "/"), поэтому свой
    # catch-all внутри подприложения не конфликтует с API.
    try:
        from presence.app.main import app as presence_app
        app.mount("/status", presence_app, name="presence")
        logger.info("presence app mounted at /status")
    except Exception as exc:  # noqa: BLE001
        logger.warning("presence app mount failed: %s", exc)

    # React-сборка панели (panel/dist). Если каталог отсутствует
    # (dev-окружение без frontend build), API продолжает работать —
    # статика просто не монтируется.
    _panel_dist = Path(__file__).resolve().parent.parent / "panel" / "dist"
    if _panel_dist.is_dir():
        app.mount(
            "/",
            StaticFiles(directory=str(_panel_dist), html=True),
            name="panel",
        )
    else:
        @app.get("/")
        async def root() -> dict:
            return {"service": config.SERVICE_NAME, "docs": "/api/docs"}

    return app


app = create_app()
