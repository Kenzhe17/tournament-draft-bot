"""Smoke-тесты запуска: каждый extension минимального runtime
(bot_minimal.py) должен иметь entry point setup(), иначе bot
падает на старте с NoEntryPointError."""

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

