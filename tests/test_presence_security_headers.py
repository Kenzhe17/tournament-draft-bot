"""Security-заголовки presence-сервиса: HSTS, CSP, nosniff, frame, referrer."""

from __future__ import annotations

import os

os.environ.setdefault(
    "TOKEN_ENCRYPTION_KEY",
    "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost/unused")
os.environ.setdefault("PRESENCE_INTERNAL_TOKEN", "test-internal-token")
os.environ.setdefault("PRESENCE_PUBLIC_URL", "https://presence.example.test")

import pytest  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import HTMLResponse, JSONResponse  # noqa: E402

from presence.app.main import SECURITY_HEADERS, security_headers_middleware  # noqa: E402


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/privacy",
            "headers": [],
            "query_string": b"",
        }
    )


async def _call_next(response):
    async def _inner(request):
        return response

    return _inner


@pytest.mark.asyncio
async def test_all_security_headers_present():
    response = await security_headers_middleware(
        _request(), await _call_next(HTMLResponse("<html></html>"))
    )
    for name, value in SECURITY_HEADERS.items():
        assert response.headers.get(name) == value, name


@pytest.mark.asyncio
async def test_headers_on_json_and_static_too():
    response = await security_headers_middleware(
        _request(), await _call_next(JSONResponse({"ok": True}))
    )
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]


@pytest.mark.asyncio
async def test_does_not_override_existing_header():
    resp = HTMLResponse("x")
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    response = await security_headers_middleware(_request(), await _call_next(resp))
    assert response.headers["X-Frame-Options"] == "SAMEORIGIN"


def test_csp_allows_current_pages():
    csp = SECURITY_HEADERS["Content-Security-Policy"]
    # same-origin статика и API
    assert "default-src 'self'" in csp
    # inline <style> в OAuth-callback
    assert "style-src 'self' 'unsafe-inline'" in csp
    # data:-favicon и same-origin /assets/*.png
    assert "img-src 'self' data:" in csp
    # OAuth — top-level navigation, frame-ancestors не мешает
    assert "frame-ancestors 'none'" in csp
    # запрет плагинов/embedded контента
    assert "object-src 'none'" in csp
    # нет wildcard и unsafe-eval
    assert "*" not in csp.replace("'self'", "")
    assert "unsafe-eval" not in csp
    assert "unsafe-inline'" not in csp.split("style-src")[0]


def test_hsts_and_referrer_policy():
    assert "max-age=" in SECURITY_HEADERS["Strict-Transport-Security"]
    assert SECURITY_HEADERS["Referrer-Policy"]
