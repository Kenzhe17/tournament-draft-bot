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
