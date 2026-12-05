"""Foundation + hardening tests for r!z3 Social Experience 5.0.

Покрытие: approved color tokens + legacy aliases; разделение legacy
``em()`` и нового ``rz_*`` registry; aliases; Unicode fallback;
animated/invalid/missing IDs; prod/staging/generic env isolation;
guild-cache validation; Button/SelectOption emoji helpers; card
families в response_renderer; реальные Discord component payloads;
единые system/status templates; отсутствие массовых пингов.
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
# rz_* registry (new interfaces)
# ---------------------------------------------------------------------------


def test_rz_registry_final_catalog_77():
    """Финальный каталог Server Makeover 5.0: 77 логических ключей.

    73 статических + 4 анимированных. Emoji Registry 2.0.
    """
    assert len(emojis.RZ_EMOJI_SPECS) == 77
    from collections import Counter

    counts = Counter(s.category for s in emojis.RZ_EMOJI_SPECS.values())
    assert counts == {
        "identity": 5,
        "social": 8,
        "economy": 10,
        "competitive": 7,
        "system": 10,
        "hof": 8,
        "hof_badge": 5,
        "whoami": 6,
        "shop_rarity": 4,
        "rank": 10,
        "animated": 4,
    }
    static = sum(v for k, v in counts.items() if k != "animated")
    assert static == 73
    for spec in emojis.RZ_EMOJI_SPECS.values():
        assert spec.discord_name == f"rz_{spec.key}"
        assert spec.provisional is False


def test_rz_registry_hof_and_badge_groups():
    specs = emojis.RZ_EMOJI_SPECS
    assert {s.key for s in specs.values()
            if s.category == "hof"} == {
        "podium_gold", "podium_silver", "podium_bronze",
        "trend_up", "trend_down", "weekly", "achievement", "whoami",
    }
    assert {s.key for s in specs.values()
            if s.category == "hof_badge"} == {
        "hof_elo", "hof_ultimatum", "hof_economy",
        "hof_rep", "hof_xp",
    }


def test_rz_registry_rank_and_rarity_groups():
    specs = emojis.RZ_EMOJI_SPECS
    # 10 тиров — зеркало config.RANK_EMOJIS
    for tier in (
        "bronze", "silver", "gold", "platinum", "diamond",
        "heroic", "elite_heroic", "master", "elite_master",
        "grandmaster",
    ):
        spec = specs[f"rank_{tier}"]
        assert spec.category == "rank"
        assert spec.hierarchy == "rank"
        assert spec.fallback
    # 6 whoami + 4 shop rarities
    assert {s.key for s in specs.values()
            if s.category == "whoami"} == {
        "whoami_common", "whoami_uncommon", "whoami_rare",
        "whoami_epic", "whoami_legendary", "whoami_mythic",
    }
    assert {s.key for s in specs.values()
            if s.category == "shop_rarity"} == {
        "shop_basic", "shop_premium", "shop_elite", "shop_special",
    }
    # 4 анимированных — все animated=True
    anim = [s for s in specs.values() if s.category == "animated"]
    assert len(anim) == 4
    assert {s.key for s in anim} == {
        "confetti", "anim_mythic", "anim_wedding", "anim_case",
    }
    assert all(s.animated for s in anim)


def test_rz_registry_name_collisions_rejected():
    """Edge-case: alias, совпадающий с чужим key, — ошибка каталога."""
    import pytest

    fake_a = emojis.EmojiSpec(
        key="x_a", discord_name="rz_x_a", category="system",
        fallback="✅", aliases=("x_b",),
    )
    fake_b = emojis.EmojiSpec(
        key="x_b", discord_name="rz_x_b", category="system",
        fallback="❌",
    )
    with pytest.raises(ValueError, match="claimed by both"):
        emojis._validate_rz_registry({"x_a": fake_a, "x_b": fake_b})
    # Реальный каталог уже провалидирован при импорте — не падает.
    emojis._validate_rz_registry()


def test_rz_keys_aliases_and_fallbacks():
    assert emojis.rz_em("rz_heart") == "❤️"
    assert emojis.rz_em("heart") == "❤️"
    assert emojis.rz_em("favorite") == "❤️"  # compat -> heart
    assert emojis.rz_em("profile") == "👤"
    assert emojis.rz_em("team") == "🧑‍🤝‍🧑"  # compat -> friends
    assert emojis.rz_em("comment") == "💬"  # compat -> chat
    assert emojis.rz_em("money") == "🪙"  # compat -> coin
    assert emojis.rz_em("bank") == "🏦"  # bank — самостоятельный ключ
    assert emojis.rz_em("wallet") == "👛"
    assert emojis.rz_em("winner") == "👑"  # compat -> crown
    assert emojis.rz_em("fire") == "🔥"  # compat -> streak
    assert emojis.rz_em("cloud") == "✨"  # compat -> sparkle
    assert emojis.rz_em("hof_elo") == "🥇"
    assert emojis.rz_em("badge_mvp") == "🥇"  # compat -> podium_gold
    assert emojis.resolve_emoji("heart").source == "fallback"


def test_rz_compat_retired_keys_not_canonical():
    """Снятые ключи каталога 104 — compat-перенаправления, не члены реестра."""
    retired = (
        "cloud", "clover", "balloon", "party", "online", "kill",
        "dice", "slots", "target", "controller", "gem", "chest",
        "eye", "pin", "question", "link", "filter", "fireworks",
        "rocket", "tada", "disco", "jackpot", "badge_duelist",
        "badge_legend",
    )
    for key in retired:
        assert key not in emojis.RZ_EMOJI_SPECS
        assert key in emojis._RZ_COMPAT
    # Каждый compat-target — реальный канонический ключ.
    for target in emojis._RZ_COMPAT.values():
        assert target in emojis.RZ_EMOJI_SPECS


def test_em_rz_prefix_delegates_to_registry():
    assert emojis.em("rz_heart") == "❤️"
    assert emojis.em("RZ_HEART") == "❤️"


def test_rz_prod_staging_isolation(monkeypatch):
    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "staging")
    monkeypatch.setenv(
        "RZ3_EMOJI_STAGING_HEART", "rz_heart_staging:123456789012345678"
    )
    monkeypatch.setenv("RZ3_EMOJI_PRODUCTION_HEART", "223456789012345678")
    assert emojis.rz_em("heart") == "<:rz_heart_staging:123456789012345678>"

    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "production")
    assert emojis.rz_em("heart") == "<:rz_heart:223456789012345678>"


def test_rz_generic_env_and_animated_tag(monkeypatch):
    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "staging")
    monkeypatch.setenv(
        "RZ3_EMOJI_SPARKLE", "<a:rz_sparkle:323456789012345678>"
    )
    assert emojis.rz_em("sparkle") == "<a:rz_sparkle:323456789012345678>"
    comp = emojis.emoji_component("sparkle")
    assert isinstance(comp, discord.PartialEmoji)
    assert comp.name == "rz_sparkle"
    assert comp.id == 323456789012345678
    assert comp.animated is True


def test_rz_invalid_id_falls_back(monkeypatch, caplog):
    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "production")
    monkeypatch.setenv("RZ3_EMOJI_PRODUCTION_HEART", "not-an-id")
    with caplog.at_level("WARNING"):
        assert emojis.rz_em("heart") == "❤️"
    assert "Invalid emoji" in caplog.text


def test_rz_snowflake_range_validation(monkeypatch):
    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "production")
    monkeypatch.setenv(
        "RZ3_EMOJI_PRODUCTION_HEART", "99999999999999999999"
    )
    assert emojis.rz_em("heart") == "❤️"


def test_rz_malformed_animated_flag_falls_back(monkeypatch):
    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "production")
    monkeypatch.setenv(
        "RZ3_EMOJI_PRODUCTION_HEART", "rz_heart:123456789012345678:sometimes"
    )
    assert emojis.rz_em("heart") == "❤️"
    monkeypatch.setenv(
        "RZ3_EMOJI_PRODUCTION_HEART", "rz_heart:123456789012345678:false"
    )
    assert emojis.rz_em("heart") == "<:rz_heart:123456789012345678>"


def test_rz_missing_emoji_in_guild_cache_falls_back(monkeypatch):
    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "production")
    monkeypatch.setenv("RZ3_EMOJI_PRODUCTION_HEART", "123456789012345678")
    guild = SimpleNamespace(emojis=[])
    assert emojis.rz_em("heart", guild=guild) == "❤️"

    guild_with = SimpleNamespace(
        emojis=[SimpleNamespace(id=123456789012345678, name="rz_heart")]
    )
    assert (
        emojis.rz_em("heart", guild=guild_with)
        == "<:rz_heart:123456789012345678>"
    )


def test_guild_same_name_different_id_is_missing(monkeypatch):
    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "production")
    monkeypatch.setenv("RZ3_EMOJI_PRODUCTION_HEART", "123456789012345678")
    guild = SimpleNamespace(
        emojis=[SimpleNamespace(id=223456789012345678, name="rz_heart")]
    )
    assert emojis.rz_em("heart", guild=guild) == "❤️"


def test_guild_id_match_but_name_mismatch_is_missing(monkeypatch):
    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "production")
    monkeypatch.setenv("RZ3_EMOJI_PRODUCTION_HEART", "123456789012345678")
    guild = SimpleNamespace(
        emojis=[SimpleNamespace(id=123456789012345678, name="other_name")]
    )
    assert emojis.rz_em("heart", guild=guild) == "❤️"


def test_guild_animated_mismatch_is_missing(monkeypatch):
    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "production")
    monkeypatch.setenv(
        "RZ3_EMOJI_PRODUCTION_SPARKLE", "<a:rz_sparkle:123456789012345678>"
    )
    guild = SimpleNamespace(
        emojis=[
            SimpleNamespace(
                id=123456789012345678,
                name="rz_sparkle",
                animated=False,
            )
        ]
    )
    assert emojis.rz_em("sparkle", guild=guild) == "✨"


def test_env_isolation_invalid_and_conflicting_profiles(monkeypatch, caplog):
    # Invalid profile → generic: production-specific ID не применяется.
    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "prodution")
    monkeypatch.setenv("RZ3_EMOJI_PRODUCTION_HEART", "123456789012345678")
    with caplog.at_level("WARNING"):
        assert emojis.rz_em("heart") == "❤️"
    assert "Invalid RZ3_EMOJI_PROFILE" in caplog.text

    # Staging profile + только production var → fallback, без перехода в prod.
    monkeypatch.setenv("RZ3_EMOJI_PROFILE", "staging")
    monkeypatch.delenv("RZ3_EMOJI_PRODUCTION_HEART", raising=False)
    monkeypatch.setenv("RZ3_EMOJI_PRODUCTION_HEART", "223456789012345678")
    assert emojis.rz_em("heart") == "❤️"

    # Generic override применяется при generic/invalid profile.
    monkeypatch.setenv("RZ3_EMOJI_HEART", "123456789012345678")
    assert emojis.rz_em("heart") == "<:rz_heart:123456789012345678>"


def test_rz_emoji_ids_only_rz_names(monkeypatch):
    # Legacy EMOJI_IDS['coin'] не должен подменять rz_coin.
    monkeypatch.setitem(emojis.EMOJI_IDS, "coin", "123456789012345678")
    monkeypatch.setitem(emojis.EMOJI_IDS, "rz_heart", "223456789012345678")
    assert emojis.rz_em("coin") == "🪙"
    assert emojis.rz_em("heart") == "<:rz_heart:223456789012345678>"


# ---------------------------------------------------------------------------
# Legacy em() backward compatibility
# ---------------------------------------------------------------------------


def test_legacy_em_preserves_decorative_empty_semantics():
    # DECORATIVE_EMOJI_KEYS без custom ID → пустая строка, не unicode.
    assert emojis.em("check") == ""
    assert emojis.em("success") == ""
    assert emojis.em("game") == ""
    assert emojis.em("daily") == ""
    assert emojis.em("profile") == ""
    assert emojis.em("team") == ""


def test_legacy_em_does_not_apply_rz_aliases():
    # Старые ключи не должны неожиданно получать rz_* fallback.
    assert emojis.em("money") == "💰"       # config STANDARD, не rz coin 🪙
    assert emojis.em("bank") == ""          # decorative
    assert emojis.em("winner") == "🥇"      # FALLBACKS, не rz crown 👑
    assert emojis.em("heart") == "heart"    # неизвестный legacy → сам ключ
    assert emojis.em("favorite") == ""      # decorative


def test_legacy_em_emoji_ids_and_config_order(monkeypatch):
    monkeypatch.setitem(emojis.EMOJI_IDS, "coin", "123456789012345678")
    assert emojis.em("coin") == "<:coin:123456789012345678>"
    # EMOJI_IDS имеет приоритет даже для decorative-ключа.
    monkeypatch.setitem(emojis.EMOJI_IDS, "check", "223456789012345678")
    assert emojis.em("check") == "<:check:223456789012345678>"


def test_legacy_em_config_get_emoji_consumer(monkeypatch):
    import config

    monkeypatch.setattr(
        config, "get_emoji", lambda name: "<:custom_money:123456789012345678>"
    )
    # money не decorative → config.get_emoji используется.
    assert emojis.em("money") == "<:custom_money:123456789012345678>"
    # decorative-ключ не доходит до get_emoji.
    calls = []
    monkeypatch.setattr(
        config,
        "get_emoji",
        lambda name: calls.append(name) or "X",
    )
    assert emojis.em("check") == ""
    assert calls == []


def test_legacy_em_rank_keys_case_sensitive(monkeypatch):
    import config

    monkeypatch.setitem(config.RANK_EMOJIS, "Gold", "")
    assert emojis.em("Gold") == "🥇"
    assert emojis.em("gold") == "gold"
    monkeypatch.setitem(config.RANK_EMOJIS, "Gold", "123456789012345678")
    assert emojis.em("Gold") == "<:Gold:123456789012345678>"


# ---------------------------------------------------------------------------
# Component emoji helpers
# ---------------------------------------------------------------------------


def test_emoji_component_unicode_and_empty():
    assert emojis.emoji_component("check") == "✅"
    assert emojis.emoji_component("info") == "ℹ️"
    assert emojis.emoji_component("rz_heart") == "❤️"
    assert emojis.emoji_component("cloud") == "✨"  # compat -> sparkle
    # "game" — compat -> blackjack в каноническом каталоге 77 → 🃏
    assert emojis.emoji_component("game") == "🃏"
    # legacy decorative-ключ без rz-alias по-прежнему пуст:
    assert emojis.emoji_component("grow") is None
    assert emojis.emoji_component("definitely_unknown_key") is None


def test_emoji_component_rejects_arbitrary_text():
    assert emojis.emoji_component("hello world") is None
    assert emojis.emoji_component("→") is None
    assert emojis.emoji_component("not_an_emoji!") is None
    assert emojis.emoji_component("✅") == "✅"


def test_emoji_component_custom_tag(monkeypatch):
    comp = emojis.emoji_component("<:rz_heart:123456789012345678>")
    assert isinstance(comp, discord.PartialEmoji)
    assert comp.name == "rz_heart"
    assert comp.id == 123456789012345678


def test_button_and_select_option_emoji_helpers():
    button = btn("OK", style="success", custom_id="ok", emoji=emoji_component("check"))
    assert getattr(button.emoji, "name", button.emoji) == "✅"

    opt = option("Info", "info", emoji=emoji_component("info"))
    assert getattr(opt.emoji, "name", opt.emoji) == "ℹ️"

    no_emoji = option("Grow", "grow", emoji=emoji_component("grow"))
    assert no_emoji.emoji is None


# ---------------------------------------------------------------------------
# Response renderer card families + real payloads
# ---------------------------------------------------------------------------


def _container_dict(result):
    return result.view.to_components()[0]


def test_render_result_defaults_to_system_family():
    result = rr.render_result(title="T", body="body")
    assert result.family == "system"
    ser = rr.serialize_result(result)
    assert ser["family"] == "system"


def test_social_result_real_payload_uses_section_thumbnail():
    result = rr.social_result(
        title="welcome to r!z3, enjoy your stay!",
        body="@user добро пожаловать ♡",
        thumbnail="https://example.com/social-thumb.png",
        footer="наше сообщество стало больше",
    )
    payload = _container_dict(result)
    # Нет глобальной accent_color-полосы.
    assert payload.get("accent_color") is None
    comps = payload["components"]
    section = next(c for c in comps if c.get("type") == 9)
    accessory = section["accessory"]
    assert accessory["type"] == 11  # Thumbnail, не MediaGallery
    assert accessory["media"]["url"] == "https://example.com/social-thumb.png"
    assert not any(c.get("type") == 12 for c in comps)  # no MediaGallery
    ser = rr.serialize_result(result)
    assert ser["family"] == "social"
    assert ser["view"]["thumbnails"] == ["https://example.com/social-thumb.png"]
    joined = "\n".join(ser["view"]["texts"])
    assert "welcome to r!z3" in joined
    assert "добро пожаловать" in joined


def test_utility_competitive_system_helpers_real_payloads():
    utility = rr.utility_result(title="Balance", body="Coins: 10")
    competitive = rr.competitive_result(title="Match", body="A vs B")
    system = rr.system_result(title="Done", body="ok", tone="success")
    status = rr.status_result(title="Wait", body="later", tone="warning")

    assert utility.family == "utility"
    assert competitive.family == "competitive"
    assert system.family == "system" and system.ephemeral is True
    assert status.family == "system" and status.ephemeral is True
    for res in (utility, competitive, system, status):
        payload = _container_dict(res)
        assert payload.get("accent_color") is None
        assert not any(c.get("type") == 9 for c in payload["components"])


def test_ui_action_emoji_and_generator_confirm():
    def _actions():
        yield rr.UiAction(
            label="Claim",
            custom_id="legacy:claim",
            style="success",
            emoji="check",
            confirm=True,
        )
        yield rr.UiAction(label="Open", custom_id="legacy:open", emoji="✅")

    result = rr.render_result(title="T", body="b", actions=_actions())
    assert "has_confirm" in result.flags
    buttons = rr.serialize_layout_view(result.view)["buttons"]
    assert buttons[0]["emoji"] == {"type": "unicode", "value": "✅"}
    assert buttons[1]["emoji"] == {"type": "unicode", "value": "✅"}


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
