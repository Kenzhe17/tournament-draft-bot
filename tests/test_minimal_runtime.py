"""Guard-тесты минимального runtime riz3-clean.

Падают, если minimal-рантайм начинает импортировать или
инициализировать запрещённые старые системы (economy/ledger,
ставки, магазин, питомцы, quiz, MM, REP, ultimatum/elo, squad).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_IMPORTS = [
    "economy_ledger",
    "user_balance_store",
    "user_bank_store",
    "economy_bridge",
    "quiz_time",
    "ultimatum",
    "minigame_init",
    "squad_schema",
    "team_store",
    "mm_search_store",
    "ready_check_store",
    "moderation_store",
    "banner_store",
    "info_store",
]

FORBIDDEN_TABLES = [
    "user_balance", "user_bank", "bets", "match_odds",
    "betting_stats", "bet_settlements", "shop_items",
    "user_inventory", "shop_operations", "rep_balance",
    "cases", "case_history", "whoami_cooldowns", "whoami_history",
    "questions", "question_history", "minigames",
    "minigame_sessions", "minigame_stats", "pets",
    "pet_invitations", "mm_queues", "reputation_transactions",
    "rep_giver_state", "rep_invites", "rep_boosts",
    "rep_log_outbox", "rep_invite_events", "rep_invite_owners",
    "rep_user_invites", "economy_ledger", "economy_ops",
    "teams", "team_invites", "team_applications", "team_lfg",
    "team_audit", "squad_hub_state", "bot_settings",
    "ready_checks", "match_channel_slots",
]


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf8")


def _func_source(src: str, name: str) -> str:
    """Тело функции по имени (до следующего def на том же уровне)."""
    m = re.search(rf"^(?:async )?def {name}\(.*?(?=^\S|\Z)", src, re.M | re.S)
    return m.group(0) if m else ""


def _code_only(body: str) -> str:
    """Убрать docstring и #-комментарии — проверять только код."""
    body = re.sub(r'""".*?"""', "", body, flags=re.S)
    body = re.sub(r"#[^\n]*", "", body)
    return body


class TestMinimalRuntimeImports:
    def test_bot_minimal_no_full_init_db(self):
        src = _src("bot_minimal.py")
        assert "init_minimal_db" in src
        # Полный init_db запрещён в minimal runtime.
        assert not re.search(r"\binit_db\s*\(", src)

    def test_bot_minimal_no_economy_or_squad(self):
        src = _src("bot_minimal.py")
        # Проверяем код, а не комментарии: импорты и вызовы.
        code = "\n".join(
            l for l in src.splitlines() if not l.strip().startswith("#"))
        for pat in (r"import\s+.*economy", r"from\s+.*economy",
                    r"team_store", r"squad_schema", r"quiz_time",
                    r"ultimatum", r"minigame", r"casino",
                    r"load_from_postgres"):
            assert not re.search(pat, code), f"bot_minimal code: {pat}"

    def test_get_pool_has_no_economy_ledger(self):
        src = _src("storage/db.py")
        body = _func_source(src, "get_pool")
        assert body, "get_pool not found"
        assert "economy_ledger" not in body
        assert "ensure_schema" not in body

    def test_init_db_keeps_economy_explicit(self):
        """Полный init_db сохраняет ledger-ensure, но явно."""
        src = _src("storage/db.py")
        body = _func_source(src, "init_db")
        assert "economy_ledger" in body

    def test_init_minimal_db_scope(self):
        src = _src("storage/db.py")
        body = _code_only(_func_source(src, "init_minimal_db"))
        assert "ensure_player_stats_schema" in body
        assert "economy_ledger" not in body
        assert "init_db(" not in body.replace("init_minimal_db(", "")
        # Не вызывает legacy-миграции.
        for mod in FORBIDDEN_IMPORTS:
            assert mod not in body, f"init_minimal_db touches {mod}"

    def test_minimal_cogs_list(self):
        """MinimalBot грузит только разрешённые cogs."""
        src = _src("bot_minimal.py")
        m = re.search(r"for ext in \((.*?)\)\s*:", src, re.S)
        assert m, "cogs tuple not found"
        exts = re.findall(r'"([\w\.]+)"', m.group(1))
        allowed = {
            "cogs.riz3", "cogs.vac", "cogs.voice_control",
            "cogs.presence", "cogs.d8_panels", "cogs.info",
        }
        assert set(exts) <= allowed, f"unexpected cogs: {set(exts) - allowed}"
        # Классические системы не должны быть в списке.
        for bad in ("economy", "shop", "casino", "quiz", "bet",
                    "minigame", "br", "cashcup", "ultimatum", "mm"):
            assert not any(bad in e for e in exts)


class TestMinimalDbSchema:
    def test_minimal_schema_has_no_legacy_tables(self):
        """DDL внутри init_minimal_db/ensure_player_stats_schema
        не создаёт legacy-таблицы."""
        src = _src("storage/db.py")
        minimal = _code_only(_func_source(src, "init_minimal_db"))
        stats = _code_only(_func_source(src, "ensure_player_stats_schema"))
        combined = minimal + stats
        for table in FORBIDDEN_TABLES:
            # player_stats сам по себе допустим.
            if table == "player_stats":
                continue
            assert not re.search(
                rf"CREATE TABLE\s+(?:IF NOT EXISTS\s+)?{re.escape(table)}\b",
                combined,
            ), f"legacy table {table} in minimal schema"

    def test_minimal_schema_creates_player_stats(self):
        src = _src("storage/db.py")
        stats = _func_source(src, "ensure_player_stats_schema")
        assert "player_stats" in stats
        assert "CREATE TABLE" in stats


class TestTournamentViewsRestored:
    """f85127aa: persistent views должны восстанавливаться."""

    def test_room_card_template_registered(self):
        src = _src("bot_minimal.py")
        assert "RoomCardTemplateView" in src

    def test_tournament_views_restored(self):
        src = _src("bot_minimal.py")
        assert "build_view_for_tournament" in src
        assert re.search(r"store\.all\(\)", src)
