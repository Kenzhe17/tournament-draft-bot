"""Foundation tests for r!z3 Social Experience 5.0 design batch.

Покрытие: approved color tokens + legacy aliases, provisional rz_*
emoji registry (aliases, Unicode fallback, animated, prod/staging env,
invalid/missing ID, guild cache), Button/SelectOption emoji helpers,
card families в response_renderer и единые system/status templates.
"""
from __future__ import annotations

import os
from types import SimpleNamespace

import discord
import pytest

from services import response_renderer as rr
from utils.design import colors, emojis
from utils.design.components import btn, option
from utils.design.emojis import emoji_component


@pytest.fixture(autouse=True)
def _clean_rz_env(monkeypatch):
    monkeypatch.delenv("RZ3_EMOJI_PROFILE", raising=False)
    for key in list(os.environ):
        if key.startswith("RZ3_EMOJI_"):
            monkeypatch.delenv(key, raising=False)


# ---------------------------------------------------------------------------
# Color tokens
# ---------------------------------------------------------------------------


def test_approved_color_tokens():
    assert colors.SIGNATURE == 0xB9A2DB
    assert colors.PEARL == 0xE1D9EC
    assert colors.BLUSH == 0xD6B2C8
    assert colors.MIST == 0xA8B8D0
    assert colors.SAGE == 0xAAC6B3
    assert colors.CHAMPAGNE == 0xD4C19F
    assert colors.ROSE == 0xCF9EA8
    assert colors.AMBER == 0xCEAF8C
    assert colors.NIGHT == 0x292630


def test_legacy_color_aliases_map_to_social_5_tokens():
    assert colors.BRAND == colors.SIGNATURE
    assert colors.INFO == colors.SIGNATURE
    assert colors.SUCCESS == colors.SAGE
    assert colors.ERROR == colors.ROSE
    assert colors.WARNING == colors.AMBER
    assert colors.ECONOMY == colors.CHAMPAGNE
    assert colors.NEUTRAL == colors.MIST
    assert colors.TOURNAMENT == colors.SIGNATURE
    assert colors.PROFILE == colors.BLUSH
    assert colors.CASE == colors.CHAMPAGNE
    assert colors.FAMILY_ACCENTS["social"] == colors.BLUSH
    assert colors.FAMILY_ACCENTS["competitive"] == colors.SIGNATURE


# ---------------------------------------------------------------------------
# rz_* emoji registry
# ---------------------------------------------------------------------------


def test_rz_registry_has_provisional_social_5_collection():
    assert len(emojis.RZ_EMOJI_SPECS) == 30
    for spec in emojis.RZ_EMOJI_SPECS.values():
        assert spec.discord_name == f"rz_{spec.key}"
        assert spec.provisional is True
        assert spec.category in {
            "decorative",
            "social",
            "gaming",
            "economy",
            "system",
        }


def test_rz_keys_aliases_and_fallbacks():
    assert emojis.em("rz_heart") == "❤️"
    assert emojis.em("heart") == "❤️"
    assert emojis.em("favorite") == "❤️"  # legacy alias
    assert emojis.em("profile") == "👤"
    assert emojis.em("team") == "👥"      # legacy alias -> friends
    assert emojis.em("comment") == "💬"   # legacy alias -> chat
    assert emojis.em("money") == "🪙"     # legacy alias -> coin
    assert emojis.em("bank") == "👛"      # legacy alias -> wallet
    assert emojis.em("winner") == "👑"    # legacy alias -> crown
    assert emojis.em("fire") == "🔥"      # legacy alias -> streak
    assert emojis.em("cloud") == ""       # decorative может отсутствовать


def test_legacy_unmapped_keys_keep_old_path():
    assert emojis.em("daily") == "📅"
    assert emojis.em("dice") == "🎲"
    assert emojis.em("unknown_emoji_key") == "unknown_emoji_key"


def test_rz_prod_staging_isolation(monkeypatch):
    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "staging")
    monkeypatch.setenv(
        "RZ3_EMOJI_STAGING_HEART", "rz_heart_staging:123456789012345678"
    )
    monkeypatch.setenv("RZ3_EMOJI_PRODUCTION_HEART", "223456789012345678")
    assert emojis.em("heart") == "<:rz_heart_staging:123456789012345678>"

    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "production")
    assert emojis.em("heart") == "<:rz_heart:223456789012345678>"


def test_rz_generic_env_and_animated_tag(monkeypatch):
    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "staging")
    monkeypatch.setenv(
        "RZ3_EMOJI_SPARKLE", "<a:rz_sparkle:323456789012345678>"
    )
    assert emojis.em("sparkle") == "<a:rz_sparkle:323456789012345678>"
    comp = emojis.emoji_component("sparkle")
    assert isinstance(comp, discord.PartialEmoji)
    assert comp.name == "rz_sparkle"
    assert comp.id == 323456789012345678
    assert comp.animated is True


def test_rz_invalid_id_falls_back(monkeypatch, caplog):
    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "production")
    monkeypatch.setenv("RZ3_EMOJI_PRODUCTION_HEART", "not-an-id")
    with caplog.at_level("WARNING"):
        assert emojis.em("heart") == "❤️"
    assert "Invalid emoji" in caplog.text


def test_rz_missing_emoji_in_guild_cache_falls_back(monkeypatch):
    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "production")
    monkeypatch.setenv("RZ3_EMOJI_PRODUCTION_HEART", "123456789012345678")
    guild = SimpleNamespace(emojis=[])
    assert emojis.em("heart", guild=guild) == "❤️"

    guild_with = SimpleNamespace(
        emojis=[SimpleNamespace(id=123456789012345678, name="rz_heart")]
    )
    assert emojis.em("heart", guild=guild_with) == "<:rz_heart:123456789012345678>"


def test_emoji_component_unicode_and_empty():
    assert emojis.emoji_component("check") == "✅"
    assert emojis.emoji_component("info") == "ℹ️"
    assert emojis.emoji_component("cloud") is None
    assert emojis.emoji_component("definitely_unknown_key") is None


def test_button_and_select_option_emoji_helpers():
    button = btn("OK", style="success", custom_id="ok", emoji=emoji_component("check"))
    assert getattr(button.emoji, "name", button.emoji) == "✅"

    opt = option("Info", "info", emoji=emoji_component("info"))
    assert getattr(opt.emoji, "name", opt.emoji) == "ℹ️"

    no_emoji = option("Cloud", "cloud", emoji=emoji_component("cloud"))
    assert no_emoji.emoji is None


# ---------------------------------------------------------------------------
# Response renderer card families
# ---------------------------------------------------------------------------


def test_render_result_defaults_to_system_family():
    result = rr.render_result(title="T", body="body")
    assert result.family == "system"
    ser = rr.serialize_result(result)
    assert ser["family"] == "system"


def test_social_result_uses_thumbnail_not_banner():
    result = rr.social_result(
        title="welcome to r!z3, enjoy your stay!",
        body="@user добро пожаловать ♡",
        thumbnail="https://example.com/social-thumb.png",
        footer="наше сообщество стало больше",
    )
    ser = rr.serialize_result(result)
    assert ser["family"] == "social"
    assert ser["view"]["thumbnails"] == ["https://example.com/social-thumb.png"]
    joined = "\n".join(ser["view"]["texts"])
    assert "welcome to r!z3" in joined
    assert "добро пожаловать" in joined


def test_utility_competitive_system_helpers():
    utility = rr.utility_result(title="Balance", body="Coins: 10")
    competitive = rr.competitive_result(title="Match", body="A vs B")
    system = rr.system_result(title="Done", body="ok", tone="success")
    status = rr.status_result(title="Wait", body="later", tone="warning")

    assert utility.family == "utility"
    assert competitive.family == "competitive"
    assert system.family == "system" and system.ephemeral is True
    assert status.family == "system" and status.ephemeral is True


def test_error_result_remains_system_and_ephemeral():
    err = rr.UiError(code="cooldown", text="Подожди", severity="warning")
    result = rr.error_result(err)
    assert result.family == "system"
    assert result.ephemeral is True
    joined = "\n".join(rr.serialize_result(result)["view"]["texts"])
    assert "Подожди" in joined


def test_render_result_has_no_mass_pings_by_default():
    result = rr.render_result(title="T", body="<@123> <#456> @everyone")
    assert result.allowed_mentions.everyone is False
    assert result.allowed_mentions.users is False
    assert result.allowed_mentions.roles is False
    assert result.allowed_mentions.replied_user is False
