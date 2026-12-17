"""Smoke-тесты запуска: каждый extension из bot.load_extension
должен иметь entry point setup(), иначе bot падает на старте
с NoEntryPointError (инцидент: cogs.br после PR #43)."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _module_file(dotted: str) -> Path:
    parts = dotted.split(".")
    py = REPO.joinpath(*parts).with_suffix(".py")
    if py.exists():
        return py
    init = REPO.joinpath(*parts) / "__init__.py"
    assert init.exists(), f"module file not found for {dotted}"
    return init


def _defines_setup(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "setup"
        for node in tree.body
    )


def _load_extension_modules() -> list[str]:
    """Extensions минимального runtime.

    Реальный entrypoint — bot.py → main() → MinimalBot
    (bot_minimal.py). Полный TournamentBot в bot.py — мёртвый
    legacy-класс, его setup_hook не выполняется; сканируем
    кортеж ext в bot_minimal.setup_hook.
    """
    src = (REPO / "bot_minimal.py").read_text(encoding="utf-8")
    m = re.search(r"for ext in \((.*?)\)\s*:", src, re.S)
    assert m, "bot_minimal.py: кортеж ext не найден"
    return re.findall(r'"([\w\.]+)"', m.group(1))


def test_all_load_extension_modules_define_setup():
    modules = _load_extension_modules()
    assert modules, "bot_minimal.py: список extension не найден"
    missing = [m for m in modules if not _defines_setup(_module_file(m))]
    assert not missing, f"extensions без setup(): {missing}"


@pytest.mark.asyncio
async def test_cogs_br_load_extension_and_binds_subcommands():
    """Реальный путь prod: commands.Bot.load_extension('cogs.br')
    без подключения к Discord. Проверяет entry point, BRCog,
    вложение /tournament br и binding подкоманд (test_* — только
    при BR_TEST_ENABLED=1)."""
    import asyncio

    import discord
    from discord import app_commands
    from discord.ext import commands

    import cogs.br as _br_cog
    _saved_test_cmds = {n: _br_cog.br_group.get_command(n)
                        for n in ("test_fill", "test_teams", "test_stats")}

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
    try:
        # /tournament регистрируется класс-атрибутом TournamentCog;
        # здесь — пустая группа с тем же именем.
        bot.tree.add_command(app_commands.Group(
            name="tournament", description="Управление турнирами"))
        await bot.load_extension("cogs.br")  # именно этот вызов падал в prod

        cog = bot.get_cog("BRCog")
        assert cog is not None

        tourney = bot.tree.get_command("tournament")
        assert isinstance(tourney, app_commands.Group)
        br = next((c for c in tourney.commands
                   if getattr(c, "name", None) == "br"), None)
        assert isinstance(br, app_commands.Group), "/tournament br не найден"

        names = {c.name for c in br.commands}
        # BR_TEST_ENABLED=0 (default): test_fill/test_teams/test_stats
        # не регистрируются — runtime-проверка в cogs/br.py остаётся.
        from config import BR_TEST_ENABLED
        expected = {"create", "delete"}
        if BR_TEST_ENABLED:
            expected |= {"test_fill", "test_teams", "test_stats"}
        assert names == expected, names
        for cmd in br.commands:
            assert getattr(cmd, "binding", None) is cog, (
                f"{cmd.name}: binding не указывает на BRCog")
    finally:
        # cog_load при выключенном флаге удаляет test_* из общего
        # br_group — возвращаем сохранённые Command-объекты,
        # чтобы не влиять на другие тесты.
        for _n, _c in _saved_test_cmds.items():
            if (_c is not None
                    and _br_cog.br_group.get_command(_n) is None):
                _br_cog.br_group.add_command(_c)
        await asyncio.sleep(0)
