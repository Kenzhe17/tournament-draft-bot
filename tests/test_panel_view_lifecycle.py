"""Persistent panel dispatcher recovery tests for the pre-READY startup lifecycle."""

from types import SimpleNamespace

import pytest

from cogs import d8_panels, social_panels


class FakeBot:
    def __init__(self):
        self.guilds = []
        self.views = []
        self.dynamic_items = []

    def add_view(self, view):
        self.views.append(view)

    def add_dynamic_items(self, *items):
        self.dynamic_items.extend(items)


@pytest.mark.asyncio
async def test_d8_views_restore_after_ready_without_duplicate_registration(
    monkeypatch,
):
    bot = FakeBot()
    guild = SimpleNamespace(id=101)
    binding = SimpleNamespace(
        active=True, channel_id=202, message_id=303, generation=4
    )
    view = object()

    async def install_schema():
        return None

    async def get_binding(guild_id, slot):
        assert guild_id == guild.id
        assert slot == "info"
        return binding

    async def build_slot_view(slot, current_guild, channel_id):
        assert slot == "info"
        assert current_guild is guild
        assert channel_id == binding.channel_id
        return view, None

    monkeypatch.setattr(d8_panels, "DB_ENABLED", False)
    monkeypatch.setattr(d8_panels.ui_bindings_store, "install_schema", install_schema)
    monkeypatch.setattr(d8_panels.ui_bindings_store, "get", get_binding)
    monkeypatch.setattr(d8_panels.d8_panels, "ALL_SLOTS", ["info"])
    monkeypatch.setattr(d8_panels.d8_panels, "build_slot_view", build_slot_view)

    cog = d8_panels.D8PanelsCog(bot)
    await cog.cog_load()
    assert bot.views == []

    bot.guilds = [guild]
    await cog.on_ready()
    assert bot.views == [view]

    # READY may fire again after reconnect; same binding is registered once.
    await cog.on_ready()
    assert bot.views == [view]


@pytest.mark.asyncio
async def test_social_panel_restores_after_ready_without_duplicate_registration(
    monkeypatch,
):
    bot = FakeBot()
    guild = SimpleNamespace(id=111)
    binding = SimpleNamespace(
        active=True, channel_id=222, message_id=333, generation=5
    )
    view = object()

    async def install_schema():
        return None

    async def get_binding(guild_id, slot):
        assert guild_id == guild.id
        assert slot == social_panels.SLOT
        return binding

    monkeypatch.setattr(
        social_panels.ui_bindings_store, "install_schema", install_schema
    )
    monkeypatch.setattr(social_panels.ui_bindings_store, "get", get_binding)
    monkeypatch.setattr(
        social_panels, "_panel_view",
        lambda *, guild_id, channel_id: view,
    )

    cog = social_panels.SocialPanelsCog(bot)
    await cog.cog_load()
    assert bot.views == []

    bot.guilds = [guild]
    await cog.on_ready()
    assert bot.views == [view]

    await cog.on_ready()
    assert bot.views == [view]

    # A newly bound message/generation gets its own dispatcher registration.
    binding.message_id = 334
    binding.generation = 6
    await cog.on_ready()
    assert bot.views == [view, view]
