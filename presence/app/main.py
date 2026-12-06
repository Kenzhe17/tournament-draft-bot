"""r!z3 Presence — FastAPI приложение."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import db, discord_api, worker
from .config import SETTINGS
from .routers import admin, auth, internal, public, user

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.init()
    worker.start()
    yield
    await worker.stop()
    await discord_api.close()
    await db.close()


app = FastAPI(title="r!z3 Presence", lifespan=lifespan, docs_url=None, redoc_url=None)

app.include_router(public.router)
app.include_router(auth.router)
app.include_router(user.router)
app.include_router(admin.router)
app.include_router(internal.router)


@app.get("/healthz")
async def healthz() -> dict:
    try:
        await db.fetch_val("SELECT 1")
        db_ok = True
    except Exception:  # noqa: BLE001
        db_ok = False
    return {
        "status": "ok" if db_ok else "degraded",
        "database": "up" if db_ok else "down",
        "kill_switch": await _kill_switch(),
    }


async def _kill_switch() -> bool:
    try:
        return bool(await db.kv_get("kill_switch", SETTINGS.kill_switch))
    except Exception:  # noqa: BLE001
        return SETTINGS.kill_switch


@app.get("/privacy")
async def privacy() -> FileResponse:
    return FileResponse(WEB_DIR / "privacy.html")


# Статика: assets + SPA (index.html для всех остальных путей)
app.mount("/assets", StaticFiles(directory=WEB_DIR / "assets"), name="assets")
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/{full_path:path}", include_in_schema=False)
async def spa(full_path: str):
    if full_path.startswith("api/"):
        from fastapi.responses import JSONResponse

        return JSONResponse({"detail": "not_found"}, status_code=404)
    candidate = WEB_DIR / full_path
    if full_path and candidate.is_file() and WEB_DIR in candidate.resolve().parents:
        return FileResponse(candidate)
    return FileResponse(WEB_DIR / "index.html")
