"""Статическая раздача Lovable Rich Presence Editor через FastAPI.

Проверяем только frontend-слой: /editor отдаёт prerendered HTML, hashed
assets лежат под /editor/assets и CSP разрешает inline bootstrap по sha256.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

os.environ.setdefault(
    "TOKEN_ENCRYPTION_KEY",
    "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@localhost/unused")
os.environ.setdefault("PRESENCE_INTERNAL_TOKEN", "test-internal-token")
os.environ.setdefault("PRESENCE_PUBLIC_URL", "https://presence.example.test")

import httpx  # noqa: E402
import pytest  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from presence.app.main import app  # noqa: E402

EDITOR = ROOT / "presence" / "web" / "editor"


@pytest.mark.asyncio
async def test_editor_index_serves_prerendered_page_with_scoped_csp():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        resp = await client.get("/editor")
        resp_slash = await client.get("/editor/")

    assert resp.status_code == 200
    assert resp_slash.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")

    body = resp.text
    assert "/editor/assets/" in body
    assert "$_TSR" in body
    # Внешние шрифты/скрипты запрещены CSP и не должны присутствовать.
    assert "fonts.googleapis.com" not in body
    assert "fonts.gstatic.com" not in body
    assert "cdn." not in body

    script_srcs = re.findall(r"<script[^>]+src=\"([^\"]+)\"", body)
    assert script_srcs, "prerendered page must load the hashed client bundle"
    assert all(src.startswith("/editor/assets/") for src in script_srcs)

    csp = resp.headers["content-security-policy"]
    script_src = csp.split("script-src", 1)[1].split(";", 1)[0]
    assert "'self'" in script_src
    assert "sha256-" in script_src  # inline bootstrap TanStack Start
    assert "unsafe-inline" not in script_src
    assert "unsafe-eval" not in csp
    assert resp.headers["x-content-type-options"] == "nosniff"


def test_editor_build_assets_are_same_origin_files():
    html = (EDITOR / "index.html").read_text(encoding="utf-8")
    refs = set(re.findall(r'(?:src|href)="/editor/([^"]+)"', html))
    assert refs, "index.html must reference same-origin editor assets"
    for ref in refs:
        assert (EDITOR / ref).exists(), ref

    css_files = list((EDITOR / "assets").glob("styles-*.css"))
    assert css_files, "built CSS bundle is missing"
    css = css_files[0].read_text(encoding="utf-8")
    font_urls = set(re.findall(r"url\(/editor/assets/[^)]+\)", css))
    assert font_urls, "font files must be emitted as /editor/assets files"
    for url in font_urls:
        rel = url.removeprefix("url(").removesuffix(")")
        assert (EDITOR / rel.removeprefix("/editor/")).exists(), rel

    # Ни CSS, ни HTML не должны тянуть внешние ресурсы. Исключение —
    # xmlns="http://www.w3.org/2000/svg" внутри инлайн-SVG (namespace URI,
    # не сетевой запрос).
    assert "fonts.googleapis.com" not in css
    assert "fonts.gstatic.com" not in css
    html_without_xmlns = html.replace("http://www.w3.org/2000/svg", "")
    assert "http://" not in html_without_xmlns and "https://" not in html_without_xmlns


@pytest.mark.asyncio
async def test_editor_assets_are_served_under_editor_prefix():
    asset_names = [p.name for p in (EDITOR / "assets").iterdir() if p.is_file()]
    js = next(name for name in asset_names if name.endswith(".js") and name.startswith("index-"))
    css = next(name for name in asset_names if name.endswith(".css"))
    font = next(name for name in asset_names if name.endswith(".woff2"))

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        for name in (js, css, font):
            resp = await client.get(f"/editor/assets/{name}")
            assert resp.status_code == 200, name
            assert resp.content, name

        missing = await client.get("/editor/assets/does-not-exist.js")
        assert missing.status_code == 404


def test_editor_csp_is_not_weaker_than_base_policy():
    from presence.app.main import _editor_csp

    csp = _editor_csp()
    for directive in (
        "default-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "connect-src 'self'",
        "font-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ):
        assert directive in csp


def test_editor_csp_hashes_cover_every_inline_script():
    import base64
    import hashlib

    from presence.app.main import _editor_csp

    html = (EDITOR / "index.html").read_text(encoding="utf-8")
    csp = _editor_csp()
    inline = 0
    for attrs, body in re.findall(
        r"<script\b([^>]*)>(.*?)</script>", html, re.IGNORECASE | re.DOTALL
    ):
        if re.search(r"\bsrc\s*=", attrs, re.IGNORECASE):
            continue
        inline += 1
        digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        assert f"sha256-{digest}" in csp
    assert inline >= 2  # scroll restoration + TanStack Start bootstrap
