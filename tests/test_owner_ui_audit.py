from types import SimpleNamespace as NS
import discord

from services.approved_command_inventory import APPROVED_PATHS
from services.owner_ui_audit import compare_paths, remote_paths


def test_reference_inventory_handles_groups_disabled_and_conditional():
    assert len(APPROVED_PATHS) == len(set(APPROVED_PATHS)) == 134
    actual = set(APPROVED_PATHS) - {"/economy bank", "/economy gift", "/cashcup create",
                                   "/cashcup panel", "/alert", "/тест"}
    actual.update(("/economy bank status", "/economy bank deposit", "/economy bank withdraw"))
    result = compare_paths(actual)
    assert result["missing_required"] == []
    assert result["disabled_registered"] == []
    actual.remove("/economy bank withdraw")
    assert compare_paths(actual)["missing_required"] == ["/economy bank"]


def test_remote_tree_ignores_parameter_names():
    command = NS(name="player", type=discord.AppCommandType.chat_input, options=[
        NS(name="set", type=discord.AppCommandOptionType.subcommand_group, options=[
            NS(name="bio", type=discord.AppCommandOptionType.subcommand, options=[
                NS(name="text", type=discord.AppCommandOptionType.string, options=[])])])])
    assert remote_paths([command]) == {"/player set bio"}



def test_organizer_audit_reports_missing_binding_without_mutation(monkeypatch):
    from views import org_role_view
    from services.owner_ui_audit import organizer_status

    state = NS(guild_id=0, channel_id=0, message_id=0)
    monkeypatch.setattr(org_role_view, "load_state", lambda: state)

    class Bot:
        user = NS(id=10)

    class Guild:
        id = 20

    result = __import__("asyncio").run(organizer_status(Bot(), Guild()))
    assert result["status"] == "missing_binding"
    assert state.message_id == 0



def test_rating_audit_requires_two_persistent_page_controls():
    from services.owner_ui_audit import rating_control_pages

    assert rating_control_pages(
        {"rz3:rt:rep:-1", "rz3:rt:rep:1", "rz3:rt:voice:0"}, "rep"
    ) == {-1, 1}
    assert rating_control_pages(
        {"rz3:rt:msgs:0", "rz3:rt:msgs:1", "rz3:rt:msgs:bad"}, "msgs"
    ) == {0, 1}
    assert rating_control_pages({"rz3:rt:rep:0"}, "rep") == {0}
