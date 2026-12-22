"""Guard-тесты минимального runtime riz3-clean.

Падают, если minimal-рантайм начинает импортировать или
инициализировать запрещённые старые системы (economy/ledger,
ставки, магазин, питомцы, quiz, MM, REP, ultimatum/elo, squad),
если minimal-схема player_stats обрастает legacy-колонками,
или если MinimalBot снова начинает зависеть от bot.py/TournamentBot.

Проверки выполняются по AST (исполняемый код), а не по
поиску слов в комментариях/docstring'ах.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Модули старых систем: не должны попадать в граф импортов
# минимального runtime (даже ленивых — внутри функций).
FORBIDDEN_MODULE_PARTS = [
    "economy_ledger",
    "user_balance_store",
    "user_bank_store",
    "economy_bridge",
    "economy_reports",
    "quiz_time",
    "ultimatum",
    "minigame",
    "squad_schema",
    "team_store",
    "squad_service",
    "mm_search_store",
    "ready_check_store",
    "ready_check",
    "info_store",
    # storage.shop_store/inventory_store — JSON-файлы (косметика имён
    # в карточках), не PG legacy; запрещены только PG/командные части.
    "shop_purchase_service",
    "shop_view",
    "gift_service",
    "event_rewards",
    "admin_actions",
    "admin_snapshots",
    "hall_of_fame",
    "profile_card",
    "profile_settings",
    "profile_cooldowns",
    "progress_reset",
    "marriage_store",
    "social_panels",
    "social.proposal",
    "bank_wallet_view",
    "birthdays_view",
    "squad_panels",
    "casino",
    "pets_store",
    "case_store",
    "br_view",
    "br_results_view",
    "br_rooms",
    "nickname_service",
    "games.blackjack",
    "games.",
    "cogs.bank",
    "cogs.reputation",
    "cogs.social",
    "cogs.mmarena",
    "cogs.mm",
    "cogs.quiz",
    "cogs.shop",
    "cogs.economy",
    "cogs.casino",
    "cogs.minigames",
    "cogs.br",
    "cogs.cashcup",
    "cogs.ultimatum",
]

# Исключение: storage.banner_store — это хранилище дневного
# баннера голосовой активности (banner_voice_daily и др.),
# нужное минимальному runtime (cogs.banner / Voice Activity).
# Это НЕ legacy-система баннеров профиля.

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

# Колонки player_stats, запрещённые в МИНИМАЛЬНОЙ схеме.
FORBIDDEN_STATS_COLUMNS = [
    "wins", "finals", "current_streak", "best_win_streak",
    "best_loss_streak", "best_match_kills", "total_elo_change",
    "xp", "level", "xp_to_next_level", "total_earnings",
    "tournament_participations", "description", "avatar_url",
    "reputation", "birthday", "spouse_id",
    "daily_tournament_coins", "daily_coins_date",
]

REQUIRED_STATS_COLUMNS = [
    "guild_id", "user_id", "name", "elo", "games",
    "total_kills", "total_deaths", "last_elo_change",
]

# Файлы, образующие executable-граф минимального runtime:
# entrypoint + ядро + все cogs, загружаемые setup_hook
# (cogs.tournament импортируется cogs.riz3 и сидится явно).
GRAPH_SEEDS = [
    "bot.py",
    "bot_minimal.py",
    "bot_core.py",
    "cogs/riz3.py",
    "cogs/tournament.py",
    "cogs/vac.py",
    "cogs/voice_control.py",
    "cogs/presence.py",
    "cogs/d8_panels.py",
    "cogs/ai_chat.py",
    "cogs/banner.py",
    "cogs/ktoya.py",
]


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf8")


def _tree(rel: str) -> ast.AST:
    return ast.parse(_src(rel))


def _func_node(tree: ast.AST, name: str) -> ast.AST | None:
    """Первый FunctionDef/AsyncFunctionDef с именем name."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name == name:
            return node
    return None


def _module_file(dotted: str) -> Path | None:
    """Первый party-модуль dotted.name -> Path или None."""
    rel = dotted.replace(".", "/")
    for cand in (ROOT / f"{rel}.py", ROOT / rel / "__init__.py"):
        if cand.exists():
            return cand
    return None


def _top_level_imports(rel: str) -> set[str]:
    """Dotted-имена модулей, импортируемых на верхнем уровне файла.

    Импорты внутри функций не считаются — они не выполняются при
    загрузке модуля (ленивые зависимости по требованию).
    """
    tree = _tree(rel)
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 \
                and node.module:
            names.add(node.module)
            # `from pkg import submodule` — submodule тоже first-party.
            names.update(f"{node.module}.{a.name}" for a in node.names)
    return names


def _all_imports(rel: str) -> set[str]:
    """ВСЕ импорты файла, включая ленивые внутри функций (ast.walk)."""
    tree = _tree(rel)
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def _reachable_modules(seeds: list[str]) -> dict[str, str]:
    """BFS по top-level импортам: {module_dotted: rel_path}."""
    seen: dict[str, str] = {}
    queue = list(seeds)
    while queue:
        rel = queue.pop()
        if rel in seen:
            continue
        path = ROOT / rel
        if not path.exists():
            continue
        seen[rel] = rel
        dotted = rel[:-3].replace("/", ".") if rel.endswith(".py") \
            else rel.replace("/", ".")
        for mod in _top_level_imports(rel):
            f = _module_file(mod)
            if f is None:
                continue
            child = str(f.relative_to(ROOT)).replace("\\", "/")
            if child not in seen:
                queue.append(child)
        # package __init__ pulls siblings? keep simple: file itself only
    return seen


class TestMinimalRuntimeImports:
    def test_bot_minimal_no_full_init_db(self):
        src = _src("bot_minimal.py")
        assert "init_minimal_db" in src
        # Полный init_db запрещён в minimal runtime (AST: вызовы).
        tree = _tree("bot_minimal.py")
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                f = node.func
                name = f.id if isinstance(f, ast.Name) else \
                    (f.attr if isinstance(f, ast.Attribute) else "")
                assert name != "init_db", "bot_minimal calls init_db()"

    def test_bot_minimal_no_economy_or_squad_code(self):
        """Запрещённые модули не импортируются даже лениво."""
        imports = _all_imports("bot_minimal.py")
        for mod in imports:
            for bad in FORBIDDEN_MODULE_PARTS:
                assert bad not in mod, f"bot_minimal imports {mod}"

    def test_minimal_bot_not_tournament_bot(self):
        """MinimalBot наследуется от CoreBot, а не от TournamentBot;
        bot.py не загружается через importlib."""
        tree = _tree("bot_minimal.py")
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == "MinimalBot":
                bases = [ast.unparse(b) for b in node.bases]
                assert bases == ["CoreBot"], f"MinimalBot bases: {bases}"
        src = _src("bot_minimal.py")
        assert "importlib" not in src
        assert "spec_from_file_location" not in src
        # TournamentBot не должен встречаться в исполняемом коде
        # (комментарии не считаем).
        tree = _tree("bot_minimal.py")
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                assert node.id != "TournamentBot"
            elif isinstance(node, ast.Attribute):
                assert node.attr != "TournamentBot"
            elif isinstance(node, ast.ImportFrom):
                assert node.module != "bot"

    def test_get_pool_has_no_economy_ledger(self):
        """AST: тело get_pool не содержит economy_ledger/ensure_schema."""
        tree = _tree("storage/db.py")
        fn = _func_node(tree, "get_pool")
        assert fn is not None, "get_pool not found"
        names = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Name):
                names.add(node.id)
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                names.update(a.name for a in node.names)
        assert "economy_ledger" not in names
        assert "ensure_schema" not in names

    def test_init_db_keeps_economy_explicit(self):
        """Полный init_db сохраняет ledger-ensure, но явно (legacy)."""
        tree = _tree("storage/db.py")
        fn = _func_node(tree, "init_db")
        assert fn is not None
        names = {
            n.attr if isinstance(n, ast.Attribute) else n.id
            for n in ast.walk(fn)
            if isinstance(n, (ast.Name, ast.Attribute))
        }
        # `from storage import economy_ledger as _el` — имя в alias.
        for node in ast.walk(fn):
            if isinstance(node, ast.ImportFrom):
                names.update(a.name for a in node.names)
        assert "economy_ledger" in names

    def test_init_minimal_db_scope(self):
        """init_minimal_db вызывает только minimal-схему."""
        tree = _tree("storage/db.py")
        fn = _func_node(tree, "init_minimal_db")
        assert fn is not None
        called = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Call):
                f = node.func
                called.add(f.id if isinstance(f, ast.Name)
                           else getattr(f, "attr", ""))
        assert "ensure_player_stats_minimal_schema" in called
        assert "ensure_player_stats_schema" not in called
        assert "init_db" not in called
        # Имена в исполняемом коде (docstring не считается).
        idents = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Name):
                idents.add(node.id)
            elif isinstance(node, ast.Attribute):
                idents.add(node.attr)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                idents.update(a.name for a in node.names)
                if getattr(node, "module", None):
                    idents.add(node.module)
        for mod in FORBIDDEN_MODULE_PARTS:
            assert not any(mod in i for i in idents), \
                f"init_minimal_db touches {mod}"

    def test_minimal_cogs_list(self):
        """MinimalBot грузит только разрешённые cogs."""
        src = _src("bot_minimal.py")
        m = re.search(r"for ext in \((.*?)\)\s*:", src, re.S)
        assert m, "cogs tuple not found"
        exts = re.findall(r'"([\w\.]+)"', m.group(1))
        allowed = {
            "cogs.riz3", "cogs.vac", "cogs.voice_control",
            "cogs.presence", "cogs.d8_panels", "cogs.ktoya",
            "cogs.ai_chat",
        }
        assert set(exts) <= allowed, f"unexpected cogs: {set(exts) - allowed}"
        for bad in ("economy", "shop", "casino", "quiz", "bet",
                    "minigame", "br", "cashcup", "ultimatum", "mm"):
            assert not any(bad in e for e in exts)


class TestMinimalDbSchema:
    def _minimal_schema_src(self) -> str:
        tree = _tree("storage/db.py")
        fn = _func_node(tree, "ensure_player_stats_minimal_schema")
        assert fn is not None, "minimal schema fn missing"
        return ast.unparse(fn)

    @staticmethod
    def _sql_literals(fn: ast.AST) -> str:
        """Реальный SQL-текст: значения строковых констант функции."""
        return "\n".join(
            n.value for n in ast.walk(fn)
            if isinstance(n, ast.Constant) and isinstance(n.value, str))

    def test_minimal_schema_has_no_legacy_tables(self):
        combined = self._minimal_schema_src() + ast.unparse(
            _func_node(_tree("storage/db.py"), "init_minimal_db"))
        for table in FORBIDDEN_TABLES:
            assert not re.search(
                rf"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
                rf"{re.escape(table)}\b", combined, re.I,
            ), f"legacy table {table} in minimal schema"

    def test_minimal_schema_columns(self):
        """CREATE TABLE player_stats содержит только нужные колонки."""
        fn = _func_node(_tree("storage/db.py"),
                        "ensure_player_stats_minimal_schema")
        sql = self._sql_literals(fn)
        m = re.search(r"CREATE\s+TABLE\s+player_stats\s*\((.*?)\)",
                      sql, re.S | re.I)
        assert m, "CREATE TABLE player_stats not found"
        body = m.group(1)
        cols = set(re.findall(
            r"^\s*(\w+)\s+(?:BIGINT|INTEGER|TEXT|BOOLEAN|TIMESTAMPTZ|"
            r"DATE|JSONB|NUMERIC|REAL|DOUBLE|SMALLINT|SERIAL)",
            body, re.M))
        assert set(REQUIRED_STATS_COLUMNS) <= cols, \
            f"missing columns: {REQUIRED_STATS_COLUMNS - cols}"
        extra = cols - set(REQUIRED_STATS_COLUMNS)
        assert not extra, f"unexpected columns in minimal schema: {extra}"
        for bad in FORBIDDEN_STATS_COLUMNS:
            assert bad not in cols, f"legacy column {bad} in minimal schema"
        # И_tuple миграций ALTER TABLE содержит те же колонки.
        tree = _tree("storage/db.py")
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name)
                    and t.id == "PLAYER_STATS_MINIMAL_COLUMNS"
                    for t in node.targets):
                vals = set(ast.literal_eval(node.value))
                assert vals == set(REQUIRED_STATS_COLUMNS) - {
                    "guild_id", "user_id", "name"}, \
                    f"migration columns mismatch: {vals}"

    def test_full_schema_untouched(self):
        """ensure_player_stats_schema (legacy init_db) не изменена:
        она всё ещё создаёт расширенную таблицу."""
        fn = _func_node(_tree("storage/db.py"),
                        "ensure_player_stats_schema")
        assert fn is not None
        src = ast.unparse(fn)
        for col in ("xp", "level", "reputation", "spouse_id"):
            assert col in src, f"legacy schema lost column {col}"


class TestImportGraph:
    """BFS по top-level импортам: старые системы не должны
    попадать в исполняемый граф минимального runtime."""

    def _graph(self) -> dict[str, str]:
        return _reachable_modules(GRAPH_SEEDS)

    def test_no_forbidden_modules_in_graph(self):
        graph = self._graph()
        assert graph, "empty import graph"
        for rel in graph:
            dotted = rel[:-3].replace("/", ".") if rel.endswith(".py") \
                else rel.replace("/", ".")
            for bad in FORBIDDEN_MODULE_PARTS:
                assert bad not in dotted, \
                    f"forbidden module {dotted} (via {bad})"
                assert bad not in rel.replace("/", "."), \
                    f"forbidden path {rel} (via {bad})"

    def test_graph_contains_core(self):
        graph = self._graph()
        for need in ("bot_minimal.py", "bot_core.py",
                     "cogs/riz3.py", "cogs/tournament.py",
                     "cogs/vac.py", "cogs/d8_panels.py"):
            assert need in graph, f"{need} missing from graph"

    def test_no_lazy_forbidden_imports_in_reachable_cogs(self):
        """Даже ленивые (in-function) импорты запрещённых модулей
        не должны встречаться в ключевых minimal-файлах.
        cogs/tournament.py исключён: его legacy-команды не
        регистрируются (вызываются только 4 метода через riz3)."""
        for rel in ("bot_minimal.py", "bot_core.py", "cogs/riz3.py",
                    "cogs/vac.py", "cogs/voice_control.py",
                    "cogs/presence.py", "cogs/d8_panels.py",
                    "cogs/ai_chat.py", "cogs/banner.py",
                    "cogs/ktoya.py"):
            if rel == "cogs/vac.py":
                # _eject_from_mm: MM-импорты за guard'ом
                # `get_cog("MMCog") is None → return` — в minimal
                # runtime ветка недостижима (проверяется отдельным
                # тестом TestVacMmDecoupling).
                tree = _tree(rel)
                fn = _func_node(tree, "_eject_from_mm")
                skip = set()
                if fn is not None:
                    for node in ast.walk(fn):
                        skip.add(id(node))
                mods = set()
                for node in ast.walk(tree):
                    if id(node) in skip:
                        continue
                    if isinstance(node, ast.Import):
                        mods.update(a.name for a in node.names)
                    elif isinstance(node, ast.ImportFrom) \
                            and node.module:
                        mods.add(node.module)
            else:
                mods = _all_imports(rel)
            for mod in mods:
                for bad in FORBIDDEN_MODULE_PARTS:
                    assert bad not in mod, \
                        f"{rel} lazily imports {mod} ({bad})"


class TestVacMmDecoupling:
    """VAC не должен трогать MM, когда MMCog не загружен."""

    def test_eject_from_mm_guarded(self):
        tree = _tree("cogs/vac.py")
        fn = _func_node(tree, "_eject_from_mm")
        assert fn is not None
        # Первый исполняемый оператор — guard на отсутствие MMCog.
        body = [n for n in fn.body
                if not (isinstance(n, ast.Expr)
                        and isinstance(n.value, ast.Constant))]
        assert body, "_eject_from_mm empty"
        first = body[0]
        assert isinstance(first, ast.If), \
            "_eject_from_mm must start with MMCog guard"
        src = ast.unparse(first.test)
        assert "get_cog" in src and "MMCog" in src, \
            f"guard does not check MMCog: {src}"
        # Ветка guard'а должна завершаться return.
        assert any(isinstance(s, ast.Return) for s in first.body)

    def test_no_top_level_mm_imports_in_vac(self):
        for mod in _top_level_imports("cogs/vac.py"):
            assert "mm_search_store" not in mod
            assert "ready_check" not in mod


class TestTournamentViewsRestored:
    """f85127aa: persistent views должны восстанавливаться."""

    def test_room_card_template_registered(self):
        src = _src("bot_minimal.py")
        assert "RoomCardTemplateView" in src

    def test_tournament_views_restored(self):
        src = _src("bot_core.py")
        assert "build_view_for_tournament" in src
        assert re.search(r"store\.all\(\)", src)

    def test_core_bot_has_required_methods(self):
        """CoreBot предоставляет всё, что нужно minimal runtime."""
        tree = _tree("bot_core.py")
        methods = {n.name for n in ast.walk(tree)
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        required = {
            "__init__", "setup_hook" , "on_app_command_error",
            "_view_key", "_register_view", "build_view_for_tournament",
            "update_tournament_message", "draft_timer_loop",
            "on_ready", "_recover_on_ready", "close",
            "on_guild_join", "on_member_join",
        }
        # setup_hook живёт в MinimalBot, не в CoreBot.
        required.discard("setup_hook")
        missing = required - methods
        assert not missing, f"CoreBot missing: {missing}"
