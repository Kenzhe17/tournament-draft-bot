import asyncio
from types import SimpleNamespace

import pytest


@pytest.mark.asyncio
async def test_presence_view_replace_defers_before_editing_component(monkeypatch):
    import cogs.presence as presence

    events = []

    class ReplacementView:
        def __init__(self, *args, **kwargs):
            events.append(("build", kwargs.get("selected")))

    class Response:
        def __init__(self):
            self.done = False

        def is_done(self):
            return self.done

        async def defer(self):
            events.append(("defer",))
            self.done = True

    class Interaction:
        def __init__(self):
            self.response = Response()

        async def edit_original_response(self, **kwargs):
            assert self.response.done
            events.append(("edit", kwargs["view"]))

    replace_view = presence.StatusView._replace
    monkeypatch.setattr(presence, "StatusView", ReplacementView)
    view = SimpleNamespace(
        guild_id=123,
        selected="template_b",
        rep_balance=10,
        discord_id=456,
        catalog={"templates": []},
        user={"linked": True},
        stop=lambda: events.append(("stop",)),
    )
    interaction = Interaction()

    await replace_view(view, interaction)

    assert [event[0] for event in events] == ["defer", "build", "edit", "stop"]


@pytest.mark.asyncio
async def test_presence_view_replace_does_not_double_defer(monkeypatch):
    import cogs.presence as presence

    events = []

    class ReplacementView:
        def __init__(self, *args, **kwargs):
            pass

    class Response:
        def is_done(self):
            return True

        async def defer(self):
            raise AssertionError("already acknowledged")

    class Interaction:
        response = Response()

        async def edit_original_response(self, **kwargs):
            events.append("edit")

    replace_view = presence.StatusView._replace
    monkeypatch.setattr(presence, "StatusView", ReplacementView)
    view = SimpleNamespace(
        guild_id=123,
        selected="template_b",
        rep_balance=10,
        discord_id=456,
        catalog={"templates": []},
        user={"linked": True},
        stop=lambda: events.append("stop"),
    )

    await replace_view(view, Interaction())

    assert events == ["edit", "stop"]
