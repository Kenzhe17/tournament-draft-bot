"""CI smoke-check для r!z3 MINIMAL (feat/riz3-minimal).

Проверяет без Discord-токена и сети:
1. ``python bot.py`` без DISCORD_TOKEN завершается с кодом 1 и
   понятной ошибкой (не traceback).
2. MinimalBot загружает ровно 6 разрешённых extensions.
3. Slash-дерево содержит только утверждённый набор команд.

Запуск: python scripts/ci_minimal_check.py
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

EXPECTED_EXTENSIONS = {
    "cogs.riz3",
    "cogs.vac",
    "cogs.voice_control",
    "cogs.presence",
    "cogs.d8_panels",
    "cogs.ai_chat",
}

EXPECTED_COMMANDS = {
    "create",
    "delete",
    "tournament",
    "randomizer",
    "vac",
    "unvac",
    "vacs",
    "voice",
    "voice_emergency",
    "d8panel",
}

# /info slash-команда архивирована (archive/info_command/) —
# в активном дереве групп нет.
EXPECTED_GROUPS: set[str] = set()

FORBIDDEN_COMMANDS = {
    "status", "top", "help", "balance", "daily", "shop", "inventory",
    "rob", "sell", "bank", "quiz", "bet", "leaderboard", "elo",
    "br", "cashcup", "ultimatum", "mm", "ticket", "info",
}


def check_missing_token() -> None:
    env = dict(os.environ)
    env.pop("DISCORD_TOKEN", None)
    env["DATA_DIR"] = env.get("DATA_DIR", os.path.join(ROOT, ".ci-data"))
    env.setdefault("PYTHONIOENCODING", "utf-8")
    proc = subprocess.run(
        [sys.executable, "bot.py"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode == 0:
        raise SystemExit("FAIL: bot.py exited 0 without DISCORD_TOKEN")
    if proc.returncode != 1:
        raise SystemExit(
            f"FAIL: bot.py exit code {proc.returncode} (expected 1)\n{out[-2000:]}")
    if "DISCORD_TOKEN" not in out:
        raise SystemExit(
            f"FAIL: missing-token error message not found\n{out[-2000:]}")
    if "Traceback" in out:
        raise SystemExit(f"FAIL: traceback on missing token\n{out[-2000:]}")
    print("OK  bot.py без DISCORD_TOKEN: exit 1, чистая ошибка")


async def check_minimal_bot() -> None:
    import bot_minimal  # noqa: WPS433 — late import keeps env clean

    bot = bot_minimal.MinimalBot()
    for ext in sorted(EXPECTED_EXTENSIONS):
        await bot.load_extension(ext)
    loaded = set(bot.extensions)
    if loaded != EXPECTED_EXTENSIONS:
        raise SystemExit(
            f"FAIL: extensions mismatch\n"
            f"  expected: {sorted(EXPECTED_EXTENSIONS)}\n"
            f"  loaded:   {sorted(loaded)}")
    print(f"OK  MinimalBot extensions ({len(loaded)}): {sorted(loaded)}")

    top_names = {c.name for c in bot.tree.get_commands()}
    names = {c.name for c in bot.tree.walk_commands()}
    groups = {c.name for c in bot.tree.get_commands()
              if hasattr(c, "commands")}
    missing = EXPECTED_COMMANDS - top_names
    if missing:
        raise SystemExit(f"FAIL: missing commands {sorted(missing)}")
    missing_groups = EXPECTED_GROUPS - groups
    if missing_groups:
        raise SystemExit(f"FAIL: missing command groups {sorted(missing_groups)}")
    forbidden = FORBIDDEN_COMMANDS & top_names
    if forbidden:
        raise SystemExit(f"FAIL: forbidden commands present {sorted(forbidden)}")

    # Подкоманды групп тоже проверяем.
    sub_names = set()
    for group in bot.tree.get_commands():
        for sub in getattr(group, "commands", []):
            sub_names.add(f"{group.name} {sub.name}")
    expected_subs = {"tournament log"}
    missing_subs = expected_subs - sub_names
    if missing_subs:
        raise SystemExit(
            f"FAIL: missing subcommands {sorted(missing_subs)}")
    forbidden_subs = {s for s in sub_names
                      if s.split()[0] in FORBIDDEN_COMMANDS}
    if forbidden_subs:
        raise SystemExit(
            f"FAIL: forbidden subcommands {sorted(forbidden_subs)}")

    print(f"OK  slash commands: {sorted(names)}")
    print(f"OK  groups: {sorted(groups)}; subcommands verified")
    await bot.close()


def main() -> None:
    os.environ.setdefault("DATA_DIR", os.path.join(ROOT, ".ci-data"))
    check_missing_token()
    asyncio.run(check_minimal_bot())
    print("CI minimal check: PASS")


if __name__ == "__main__":
    main()
