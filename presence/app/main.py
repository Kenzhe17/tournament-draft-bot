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
from .routers import auth, internal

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

# Security-заголовки для всех ответов (HTML, JSON, статика, ошибки).
# CSP рассчитан на текущные страницы: same-origin статика, inline <style>
# в OAuth-callback, data:/same-origin изображения, без сторонних скриптов.
_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "Content-Security-Policy": _CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}


async def security_headers_middleware(request, call_next):
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


app.middleware("http")(security_headers_middleware)

app.include_router(auth.router)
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
async def not_found(full_path: str):
    from fastapi.responses import JSONResponse

    return JSONResponse({"detail": "not_found"}, status_code=404)
