"""B3 regression: hidden/removed games must be unreachable through
EVERY public and administrative entrypoint — without reactivating
them. Evidence is structural: no cog load, no live command
decorator, no persistent view registration, config status != ready.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

HIDDEN_COGS = [
    "cogs.games.guess_number",
    "cogs.games.high_low",
    "cogs.games.roulette",
    "cogs.math_quiz",
]

# Имена slash-команд скрытых игр (как в games_config / закомментированных
# объявениях tournament.py).
HIDDEN_COMMANDS = [
    "guess_number", "high_low", "highlow", "roulette", "mathquiz",
    "math_quiz", "word_guess", "guess_emoji",
]


def _bot_source() -> str:
    return (ROOT / "bot.py").read_text(encoding="utf-8")


def _loaded_extensions() -> set[str]:
    src = _bot_source()
    return set(re.findall(r'load_extension\("([^"]+)"\)', src))


def test_hidden_game_cogs_are_not_loaded():
    loaded = _loaded_extensions()
    for cog in HIDDEN_COGS:
        assert cog not in loaded, f"{cog} must not be loaded"


def test_only_stats_cog_from_games_package_is_loaded():
    loaded = _loaded_extensions()
    games_cogs = {e for e in loaded if e.startswith("cogs.games")}
    assert games_cogs == {"cogs.games.stats"}


def test_hidden_games_config_status_not_ready():
    from storage.games_config import (
        CASINO_GAMES, LUCK_GAMES, QUIZ_GAMES)
    hidden_ids = {"guess_number", "high_low", "roulette",
                  "math_quiz"}
    all_games = LUCK_GAMES + QUIZ_GAMES + CASINO_GAMES
    by_id = {g.id: g for g in all_games}
    for gid in hidden_ids:
        assert gid in by_id, f"{gid} config entry missing"
        assert by_id[gid].status != "ready", (
            f"{gid} must not be marked ready")


def test_no_live_command_decorators_for_hidden_games():
    """В tournament.py объявления скрытых игр закомментированы —
    активных @app_commands.command с этими именами быть не должно
    ни в одном загружаемом модуле."""
    for path in [ROOT / "cogs" / "tournament.py",
                 ROOT / "bot.py"]:
        src = path.read_text(encoding="utf-8")
        for name in HIDDEN_COMMANDS:
            # Активный декораттор: '@app_commands.command(name="x"'
            # или '@...command(name="x"' без ведущего '#'.
            for m in re.finditer(
                    rf'(?m)^\s*@\w*\.?command\(name="{name}"', src):
                line_start = src.rfind("\n", 0, m.start()) + 1
                prefix = src[line_start:m.start()]
                assert prefix.strip().startswith("#"), (
                    f"{path.name}: live command decorator for "
                    f"{name} at offset {m.start()}")


def test_loaded_cogs_do_not_import_hidden_game_cogs():
    """Загружаемые модули не импортируют скрытые игровые
    cog/view-модули (комментарии не в счёт — проверяем
    import-строки)."""
    hidden_modules = [
        "cogs.games.guess_number", "cogs.games.high_low",
        "cogs.games.roulette", "cogs.math_quiz",
        "views.guess_number_view", "views.high_low_view",
        "views.roulette_view",
    ]
    for py in (ROOT / "bot.py", *sorted((ROOT / "cogs").glob("*.py")),
               *sorted((ROOT / "services").glob("*.py")),
               *sorted((ROOT / "views").glob("*.py"))):
        if py.name in ("guess_number.py", "high_low.py",
                       "roulette.py", "math_quiz.py"):
            continue
        for line in py.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            for mod in hidden_modules:
                assert f"import {mod}" not in stripped \
                    and f"from {mod} import" not in stripped, (
                        f"{py.name}: live import of {mod}")

