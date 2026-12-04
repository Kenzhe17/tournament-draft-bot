"""Тесты community-баннера Session 18: рендер, хэш, стиль, no-op."""

import hashlib
from pathlib import Path

import pytest

from services.banner import community
from services.banner.publisher import (
    BANNER_STYLES, build_synthetic_banner, resolve_banner_style,
)


def test_banner_styles():
    assert "community" in BANNER_STYLES
    assert "classic" in BANNER_STYLES


def test_content_hash_stable():
    h1 = community.community_content_hash(member_count=100)
    h2 = community.community_content_hash(member_count=100)
    assert h1 == h2
    h3 = community.community_content_hash(member_count=101)
    assert h1 != h3
    h4 = community.community_content_hash(member_count=100, online_count=5)
    assert h1 != h4


@pytest.mark.asyncio
async def test_render_community_png():
    png = await community.render_community_banner_png(
        member_count=42, online_count=None)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(png) > 10_000


@pytest.mark.asyncio
async def test_render_empty_metrics_no_crash():
    png = await community.render_community_banner_png(
        member_count=0, online_count=0)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.mark.asyncio
async def test_synthetic_banner():
    png, info = await build_synthetic_banner(style="community", member_count=99)
    assert info["synthetic"] is True
    assert info["style"] == "community"
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.mark.asyncio
async def test_resolve_style_env(monkeypatch):
    monkeypatch.setenv("BANNER_STYLE", "classic")
    style = await resolve_banner_style(999999)
    assert style == "classic"


@pytest.mark.asyncio
async def test_resolve_style_default_community(monkeypatch):
    monkeypatch.delenv("BANNER_STYLE", raising=False)
    style = await resolve_banner_style(999999)
    assert style == "community"
