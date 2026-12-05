"""Точка входа — Discord-бот для турнирного драфта."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sys
import os
import time
import uuid

import discord
from discord.ext import commands

from config import DATABASE_URL, DISCORD_TOKEN, GUILD_ID, guild_allowed, replace_emojis, CASHCUP_ENABLED, CASHCUP_TEST_ENABLED
from models.tournament import Tournament, TournamentPhase
from storage.json_store import store
from storage.player_stats_store import player_stats_store
from storage.user_balance_store import user_balance_store
from storage.bet_store import bet_store
from storage.betting_stats_store import betting_stats_store
from utils.design import compose
from utils.embeds import build_embed_for_phase
from views.draft_view import build_draft_view
from views.final_view import FinalView
from views.leaderboard_view import LeaderboardView
from views.matches_view import QualifiersView, SemifinalsView, TeamsView
from views.setup_view import build_setup_view

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Дедупликация обновлений главного сообщения турнира.
#
# Таймерные циклы (betting/draft) вызывают update_tournament_message
# каждые 5 секунд на каждый активный турнир. Раньше каждый вызов
# делал fetch_message + message.edit — Discord API получал десятки
# избыточных правок в минуту при неизменном контенте.
#
# Теперь: контент (embed + view) рендерится, вычисляется стабильная
# сигнатура; message.edit выполняется только при реальном изменении.
# Анонсирование матчей (announce_phase_matches) идемпотентно и
# вызывается на каждый апдейт — пропускать его при неизменном
# embed нельзя (смена фазы обязана анонсировать матчи).
# ---------------------------------------------------------------------------

_EDIT_LOCKS: dict[str, asyncio.Lock] = {}
_EDIT_LOCKS_MAX = 200
# channel_key -> {"sig": str, "message": discord.Message}
_EDIT_CACHE: dict[str, dict] = {}
_EDIT_CACHE_MAX = 200


def _edit_lock(key: str) -> asyncio.Lock:
    lock = _EDIT_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _EDIT_LOCKS[key] = lock
        if len(_EDIT_LOCKS) > _EDIT_LOCKS_MAX:
            _EDIT_LOCKS.pop(next(iter(_EDIT_LOCKS)))
    return lock


def _component_sig(item, parts: list[str]) -> None:
    """Рекурсивно собрать сигнатуру компонентов View/LayoutView."""
    parts.append(
        "|".join(
            str(getattr(item, attr, ""))
            for attr in (
                "custom_id", "label", "disabled", "style", "emoji",
                "content", "placeholder", "value", "title", "description",
            )
        )
    )
    for child in getattr(item, "children", []) or []:
        _component_sig(child, parts)


def _message_signature(embed, view) -> str:
    """Стабильная сигнатура отображаемого контента сообщения.

    Любое изменение embed (title/description/fields/image) или
    компонентов view (кнопки, тексты, disabled) меняет сигнатуру —
    пропустить edit можно только когда НИЧЕГО видимого не изменилось.
    """
    parts = [embed.to_dict().__repr__()]
    if view is not None:
        _component_sig(view, parts)
    return hashlib.sha1("\n".join(parts).encode("utf-8")).hexdigest()


# P1.2: дешёвый «предварительный» кэш для таймерных тиков. Позволяет
# пропустить build_embed + SQL-запросы, когда отображаемое состояние
# турнира не менялось. Ключ — tournament id (не channel): у турнира
# одно главное сообщение.
_TOURNAMENT_FP_CACHE: dict[str, dict] = {}
_TOURNAMENT_FP_CACHE_MAX = 200
# Максимальный возраст кэша: страховка от PG-изменений, которые не
# проходят через update_tournament_message (например расчёт ставок).
_TIMER_REBUILD_TTL = 60.0


def _tournament_display_fingerprint(tournament) -> str:
    """Сигнатура состояния, влияющего на отображаемый embed.

    Дешёвая (без SQL и без Discord API): сериализация to_dict()
    турнира + betting-поля, которых нет в to_dict, и флаг
    is_betting_open() — он зависит от времени и ловит момент
    закрытия окна ставок без изменения объекта.
    """
    try:
        extras = {
            "betting_open": bool(getattr(tournament, "betting_open", False)),
            "betting_phase": getattr(tournament, "betting_phase", None),
            "betting_results": getattr(tournament, "betting_results", {}),
            "betting_open_now": bool(tournament.is_betting_open()),
        }
        payload = repr((tournament.to_dict(), extras))
    except Exception:
        # Не смогли сериализовать — считаем состояние «грязным»,
        # пусть идёт полный rebuild.
        return ""
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


class TournamentBot(commands.Bot):
    """Основной класс бота."""

    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        if hasattr(intents, "auto_moderation_execution"):
            intents.auto_moderation_execution = True
        super().__init__(
            command_prefix="!",
            intents=intents,
            max_ratelimit_timeout=30.0,
            max_ratelimit_retries=5
        )
        self._registered_view_keys: set[str] = set()

    async def _app_command_guild_gate(self, interaction) -> bool:
        """F-12: guild allowlist для ВСЕХ slash-команд.

        ``guild_allowed`` раньше проверялся только в on_guild_join
        (auto-leave) и фоновых циклах — если ALLOWED_GUILD_IDS
        менялся при работающем боте, команды в неразрешённой гильдии
        продолжали работать. CommandTree.interaction_check —
        единая точка до dispatch любой app-команды/context-menu.
        """
        gid = getattr(interaction, "guild_id", None)
        if gid is not None and not guild_allowed(int(gid)):
            try:
                await interaction.response.send_message(
                    "Бот недоступен на этом сервере.",
                    ephemeral=True,
                )
            except Exception:  # noqa: BLE001 — не блокировать dispatch
                pass
            return False
        return True

    async def setup_hook(self) -> None:
        """Синхронизация slash-команд и восстановление View."""
        # F-12: единый guild-gate для всех application-команд.
        self.tree.interaction_check = self._app_command_guild_gate
        # Мониторинг производительности (ENABLE_PERF_METRICS).
        try:
            from utils import perf_metrics

            perf_metrics.start(self)

            def _pg_pool():
                try:
                    import storage.db as dbmod

                    pool = dbmod._pool
                    if pool is None:
                        return None
                    return {
                        "size": pool.get_size(),
                        "idle": pool.get_idle_size(),
                        "max": pool.get_max_size(),
                    }
                except Exception:
                    return None

            perf_metrics.register_gauge("pg_pool", _pg_pool)
        except Exception as exc:
            logger.warning("perf_metrics init failed: %s", exc)

        # Start betting timer background task
        self.loop.create_task(self.betting_timer_loop())
        # Start draft timer background task (for auto-random picks)
        self.loop.create_task(self.draft_timer_loop())
        # Start birthday greeting background task (00:00 Astana)
        try:
            self.loop.create_task(self.birthday_loop())
        except Exception as e:
            logger.error(f"Failed to create birthday loop task: {e}", exc_info=True)
        # SHOP 2.0: периодический досчёт непогашенных возвратов
        try:
            self.loop.create_task(self.shop_refund_sweeper_loop())
        except Exception as e:
            logger.error(f"Failed to create shop sweeper task: {e}", exc_info=True)
        # Hall of Fame 5.0: еженедельная финализация + prestige-роли
        try:
            self.loop.create_task(self.hof_weekly_loop())
        except Exception as e:
            logger.error(f"Failed to create hof weekly loop task: {e}", exc_info=True)
        # S21 P1.1: application emoji provider — fetch один раз,
        # дальше bounded refresh в hof_weekly_loop (TTL 5 мин).
        try:
            self.loop.create_task(self._app_emoji_warm())
        except Exception as e:
            logger.error(f"Failed to create app emoji warm task: {e}", exc_info=True)
        
        # Initialize shop items
        try:
            from storage.shop_items import initialize_shop_items
            initialize_shop_items()
            logger.info("Shop items initialized")
        except Exception as e:
            logger.error("Failed to initialize shop items: %s", e)

        # Initialize database if DATABASE_URL is set
        if DATABASE_URL:
            try:
                from storage.db import init_db
                from storage.bet_store import bet_store
                await init_db()
                player_stats_store.enable_db()
                user_balance_store.enable_db()
                bet_store.enable_db()
                betting_stats_store.enable_db()
                logger.info("Database initialized and enabled")

                # Sync games from config to database
                try:
                    from storage.games_config import sync_games_to_db
                    synced = await sync_games_to_db(0)  # guild_id not needed for sync
                    logger.info(f"Synced {synced} games from config to database")
                except Exception as e:
                    logger.error(f"Failed to sync games from config: {e}")

                # Магазин: PostgreSQL — авторитетный каталог.
                # Идемпотентная миграция JSON→PG при первом запуске,
                # далее каталог управляется через Control Center.
                try:
                    from storage import shop_catalog
                    from storage.shop_store import shop_store
                    mode = await shop_catalog.sync_to_store(shop_store)
                    logger.info("Shop catalog synced from %s", mode)
                except Exception as e:
                    logger.error("Failed to sync shop catalog: %s", e)
            except Exception as e:
                logger.error("Failed to initialize database: %s", e)

        # Control Center: движок динамической конфигурации.
        # PostgreSQL — источник истины; LISTEN/NOTIFY + poll-fallback
        # применяют изменения без рестарта. Без DATABASE_URL сервис
        # остаётся в degraded-режиме (defaults + legacy settings.json).
        try:
            from services.settings_service import settings_service
            await settings_service.init()
            if settings_service.available:
                await settings_service.start_sync()
                logger.info("Control Center settings engine active")

                # Каталог магазина: перечитывать PG по notify
                # (панель пишет shop_items + pg_notify).
                async def _resync_shop(gid, key):
                    try:
                        from storage import shop_catalog
                        from storage.shop_store import shop_store
                        await shop_catalog.sync_to_store(shop_store)
                    except Exception as exc:
                        logger.warning("shop catalog resync failed: %s", exc)

                settings_service.register_change_handler(
                    "shop.catalog", _resync_shop
                )

                # Очередь админ-действий Control Center: панель пишет
                # admin_action_requests, бот исполняет зарегистрированные
                # handlers и пишет статус обратно.
                from services import admin_actions
                admin_actions.bind_bot(self)
                self.loop.create_task(admin_actions.actions_loop())

                # Периодический снимок состояния для панели
                # (турниры, каналы/роли Discord).
                from services import admin_snapshots
                self.loop.create_task(admin_snapshots.snapshot_loop(self))
            else:
                logger.warning(
                    "Control Center settings engine unavailable "
                    "(no DATABASE_URL) — running on defaults"
                )
        except Exception as exc:
            logger.warning("settings service init failed: %s", exc)

        # Журнал аудита: привязка бота для публикации карточек
        # и восстановление pending-событий после рестарта/сбоя БД.
        try:
            from services import tournament_audit_service as audit_svc
            audit_svc.bind_bot(self)
            if DATABASE_URL:
                self.loop.create_task(audit_svc.flush_pending())
                self.loop.create_task(audit_svc.republish_unpublished())
        except Exception as exc:
            logger.warning("audit service init failed: %s", exc)

        await self.load_extension("cogs.tournament")
        await self.load_extension("cogs.games.stats")
        await self.load_extension("cogs.rob")
        await self.load_extension("cogs.bank")
        await self.load_extension("cogs.sell")
        await self.load_extension("cogs.thread")
        await self.load_extension("cogs.coin_drop")
        await self.load_extension("cogs.isolate")
        await self.load_extension("cogs.server_audit")
        await self.load_extension("cogs.br")
        await self.load_extension("cogs.ultimatum")
        await self.load_extension("cogs.elo")
        await self.load_extension("cogs.team")
        await self.load_extension("cogs.bot_settings")
        await self.load_extension("cogs.freefire")
        if CASHCUP_ENABLED:
            await self.load_extension("cogs.cashcup")
        if CASHCUP_ENABLED and CASHCUP_TEST_ENABLED:
            await self.load_extension("cogs.cashcup_test")
        if CASHCUP_ENABLED:
            await self.load_extension("cogs.cashcup_public")
        await self.load_extension("cogs.emoji")
        await self.load_extension("cogs.reputation")
        await self.load_extension("cogs.info")
        await self.load_extension("cogs.vac")
        await self.load_extension("cogs.banner")
        await self.load_extension("cogs.banner_admin")
        await self.load_extension("cogs.access")
        await self.load_extension("cogs.card_repair")
        await self.load_extension("cogs.admin_hub")
        await self.load_extension("cogs.social_panels")
        # Voice Control грузим всегда: при VOICE_CONTROL_ENABLED=0
        # админ-операции запрещены, но безопасная очистка ограничений
        # и фоновая сверка продолжают работать.
        await self.load_extension("cogs.voice_control")

        # Регистрация общих групп команд (/player, /economy, /games, ...)
        from cogs.groups import ROOT_GROUPS
        for _group in ROOT_GROUPS:
            try:
                self.tree.add_command(_group)
            except Exception as e:
                logger.warning("Не удалось зарегистрировать %s: %s", _group.name, e)

        # BLACKJACK 3.0: динамические кнопки раздач — dispatch по
        # custom_id bj2:<action>:<round_id> работает и после рестарта.
        try:
            from views.blackjack_view import BlackjackActionButton
            self.add_dynamic_items(BlackjackActionButton)
        except Exception as e:
            logger.warning("blackjack dynamic items init failed: %s", e)

        # Профиль 3.0: «Подробная статистика» — dispatch по
        # custom_id profstats:<guild>:<user> работает после рестарта.
        try:
            from views.profile_view import ProfileStatsButton
            self.add_dynamic_items(ProfileStatsButton)
        except Exception as e:
            logger.warning("profile stats dynamic items init failed: %s", e)

        # Components V2: author/аватар в командах + обёртки send/edit
        try:
            from utils.design import meta as _design_meta
            _design_meta.install()
            _design_meta.wrap_all_commands(self.tree)
        except Exception as e:
            logger.warning("Не удалось установить design-meta: %s", e)

        # Load teams from PostgreSQL after extensions are loaded
        from storage.team_store import team_store
        await team_store.load_from_postgres()

        # Load betting odds from PostgreSQL after extensions are loaded
        try:
            from storage.bet_store import bet_store
            await bet_store.load_from_db()
        except Exception as e:
            logger.error(f"Failed to load betting odds from DB: {e}", exc_info=True)

        # Startup-валидация серверной конфигурации.
        # Обязательные переменные → feature отключена без них.
        # Необязательные → fallback/автосоздание, не пугаем ERROR.
        # Формат ORG_ROLE_MAP: "channel_id:role_id,..." (csv).
        try:
            import config as _cfg

            # (env attr, env var, функция, обязательна?, fallback)
            _ENV_VARS = (
                ("GUILD_ID", "GUILD_ID", "привязка к серверу/tag-check", True, "нет"),
                ("TOURNAMENT_CHANNELS", "TOURNAMENT_CHANNELS", "каналы организаторов", True, "нет"),
                ("ORG_ROLE_MAP", "ORG_ROLE_MAP", "роли организаторов по каналам (cid:rid,...)", True, "нет"),
                ("NOTIFICATION_CHANNEL_ID", "NOTIFICATION_CHANNEL_ID", "анонсы турниров", False, "канал матчей/турниров"),
                ("REP_LOG_CHANNEL_ID", "REP_LOG_CHANNEL_ID", "публичный лог репутации", False, "канал создаётся автоматически"),
                ("WELCOME_CHANNEL_ID", "WELCOME_CHANNEL_ID", "приветствия новым участникам", False, "welcome отключён"),
            )
            missing_required = []
            missing_optional = []
            for attr, env_name, feature, required, fallback in _ENV_VARS:
                if getattr(_cfg, attr):
                    continue
                entry = f"{env_name} ({feature}; fallback: {fallback})"
                (missing_required if required else missing_optional).append(entry)
            for entry in missing_required:
                logger.warning(
                    "Обязательная переменная не задана — функция "
                    "отключена: %s. Задайте в Railway Variables.",
                    entry,
                )
            if missing_optional:
                logger.info(
                    "Необязательные переменные не заданы (fallback "
                    "или отключено): %s",
                    "; ".join(missing_optional),
                )
        except Exception as exc:
            logger.warning("Config validation failed: %s", exc)

        # Startup-диагностика окружения (без секретов).
        try:
            import os as _os

            commit = (
                _os.getenv("RAILWAY_GIT_COMMIT_SHA")
                or _os.getenv("GIT_COMMIT_SHA")
                or "unknown"
            )
            env_name = (
                _os.getenv("RAILWAY_ENVIRONMENT_NAME")
                or _os.getenv("APP_ENV")
                or "local/unknown"
            )
            logger.info("Startup: env=%s commit=%s", env_name, commit[:10])
        except Exception as exc:
            logger.warning("Startup diagnostics failed: %s", exc)

        # Sync commands globally
        try:
            synced = await self.tree.sync()
            logger.info(f"Slash-команды синхронизированы глобально: {len(synced)} команд")
            for cmd in synced:
                logger.info(f"  - {cmd.name}")
        except Exception as e:
            logger.error(f"Ошибка синхронизации команд: {e}")
        
        # Also sync for specific guilds for faster propagation
        if DATABASE_URL:
            try:
                from storage.db import get_pool
                pool = await get_pool()
                async with pool.acquire() as conn:
                    cursor = await conn.fetch("SELECT DISTINCT guild_id FROM player_stats")
                    guild_ids = [row[0] for row in cursor]

                for guild_id in guild_ids:
                    if not guild_allowed(guild_id):
                        continue
                    try:
                        guild_synced = await self.tree.sync(guild=discord.Object(id=guild_id))
                        logger.info(f"Синхронизировано {len(guild_synced)} команд для сервера {guild_id}")
                    except Exception as e:
                        logger.error(f"Ошибка синхронизации для сервера {guild_id}: {e}")
            except Exception as e:
                logger.error(f"Ошибка при получении серверов из БД: {e}")

        # Force sync для основного сервера (env GUILD_ID; 0/не разрешён — пропуск)
        if GUILD_ID and guild_allowed(GUILD_ID):
            try:
                guild_synced = await self.tree.sync(guild=discord.Object(id=GUILD_ID))
                logger.info(f"Синхронизировано {len(guild_synced)} команд для основного сервера {GUILD_ID}")
            except Exception as e:
                logger.error(f"Ошибка синхронизации для основного сервера: {e}")

        # Internal economy bridge for r!z3 Arcade (disabled unless
        # ECONOMY_BRIDGE_TOKEN/PORT are configured; runs on this event loop)
        try:
            from services.economy_bridge import start_bridge
            await start_bridge()
        except Exception as e:
            logger.error(f"Failed to start economy bridge: {e}", exc_info=True)

        # Store bot instance globally for logging
        from models.tournament import set_bot_instance
        set_bot_instance(self)

        # Критическая проверка целостности JSON-хранилища турниров:
        # при повреждённых данных без валидного backup стор в
        # unhealthy-режиме и не перезаписывает файл — требуются
        # действия администратора.
        try:
            if not store.is_healthy():
                from config import DATA_FILE
                logger.critical(
                    "tournaments.json повреждён и не восстановлен — "
                    "сохранения отключены. Проверьте %s и *.bak/*.corrupt-*",
                    DATA_FILE,
                )
        except Exception as exc:
            logger.warning("JSON store health check failed: %s", exc)

        # Восстановление persistent views активных турниров.
        for tournament in store.all():
            view = self.build_view_for_tournament(tournament)
            self._register_view(view)

        # BR турниры: persistent views публичных карточек (активные
        # и архивные с итогами — для пагинации «По картам»).
        # Только регистрация view — Discord-операции (resume pending
        # publish, sync карточек) выполняются в on_ready, когда кэш
        # гильдий уже заполнен.
        try:
            from storage.br_store import br_store
            from views.br_view import BRCardView
            for brt in list(br_store.all()) + br_store.history():
                self._register_view(BRCardView(brt.guild_id, brt.channel_id, brt))
        except Exception as exc:
            logger.warning("BR views restore failed: %s", exc)

        # Кнопка «📜 Правила» в карточках анонсов матчей турнира.
        try:
            from services.match_announcer import MatchRulesView

            self.add_view(MatchRulesView())
        except Exception as exc:
            logger.warning("Match rules view registration failed: %s", exc)

        # Кнопка «ID» на карточках «КОМНАТА ОТКРЫТА» в канале
        # данных комнат — persistent DynamicItem.
        try:
            from services.room_publisher import RoomCardTemplateView

            self.add_view(RoomCardTemplateView())
        except Exception as exc:
            logger.warning("Room card view registration failed: %s", exc)

        # BR Room System 2.0: persistent DynamicItem кнопки «ID»
        # на публичных карточках «Комната открыта».
        try:
            from services.br_rooms import BrRoomTemplateView

            self.add_view(BrRoomTemplateView())
        except Exception as exc:
            logger.warning("BR room view registration failed: %s", exc)

        # BR Results 2.0: persistent DynamicItem кнопок итогов —
        # «Результаты по картам» и ephemeral-навигация по картам.
        # Dispatch по custom_id brmapres/brmapnav/brmapsel — работает
        # для активных, архивных и старых опубликованных карточек.
        try:
            from views.br_results_view import (BRMapNavBtn, BRMapResultsBtn,
                                               BRMapSelBtn)
            self.add_dynamic_items(BRMapResultsBtn, BRMapNavBtn, BRMapSelBtn)
        except Exception as exc:
            logger.warning("BR results dynamic items failed: %s", exc)

        # Кнопки «Подать/Отозвать заявку» на панели ротации доступа.
        try:
            from views.access_panel import AccessPanelView

            self.add_view(AccessPanelView())
        except Exception as exc:
            logger.warning("Access panel view registration failed: %s", exc)

        # Кнопки ЛС-инструкции новому владельцу «Доступа».
        try:
            from services.access_academy import AccessDmView

            self.add_view(AccessDmView())
        except Exception as exc:
            logger.warning("Access DM view registration failed: %s", exc)


        # Set up error handler for app commands
        self.tree.on_error = self.on_app_command_error

    async def on_app_command_error(self, interaction: discord.Interaction, error: Exception) -> None:
        """Handle app command errors."""
        logger.error(f"App command error: {error}", exc_info=True)

        # Log to Discord
        if interaction.guild and interaction.user:
            from utils.logging import log_command_error
            command_name = interaction.command.name if interaction.command else "unknown"
            await log_command_error(self, interaction.guild, interaction.user, command_name, str(error))

    # custom_id-префиксы удалённых систем (SESSION 10). Старые
    # persistent-панели в Discord не должны молча падать с
    # «interaction failed» — отвечаем понятным ephemeral-сообщением.
    _REMOVED_COMPONENT_PREFIXES = (
        "mmatch:", "mm:", "wardrobe:", "pet_", "feed_pet:",
        "pet_coowner:", "pet_delete:", "pet_top_page:",
        "catalog_next", "catalog_prev",
    )

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        """Fallback для кнопок удалённых систем."""
        try:
            if interaction.type != discord.InteractionType.component:
                return
            data = interaction.data or {}
            cid = str(data.get("custom_id") or "")
            if not cid.startswith(self._REMOVED_COMPONENT_PREFIXES):
                return
            await interaction.response.send_message(
                "Эта функция больше недоступна.", ephemeral=True
            )
        except Exception:
            pass

    def _view_key(self, view: discord.ui.View) -> str:
        """Уникальный ключ View по custom_id его компонентов."""
        ids = sorted(item.custom_id for item in view.children if item.custom_id)
        return "|".join(ids)

    def _register_view(self, view: discord.ui.View | None) -> None:
        """Зарегистрировать persistent View (без дубликатов)."""
        if view is None:
            return
        key = self._view_key(view)
        # Always add the view - Discord handles replacements
        self.add_view(view)
        if key not in self._registered_view_keys:
            self._registered_view_keys.add(key)
        logger.debug("Зарегистрирован View: %s", key)

    def build_view_for_tournament(
        self, tournament: Tournament,
        *,
        journal_url: str | None = None,
    ) -> discord.ui.View | None:
        """Построить View в зависимости от фазы турнира."""
        phase = tournament.phase
        gid = tournament.guild_id

        if phase == TournamentPhase.SETUP:
            return build_setup_view(tournament)

        if phase == TournamentPhase.DRAFT:
            return build_draft_view(tournament)

        if phase == TournamentPhase.TEAMS:
            return TeamsView(gid, tournament.channel_id, tournament)

        if phase == TournamentPhase.QUALIFIERS:
            return QualifiersView(
                gid,
                tournament.channel_id,
                tournament.qualifier_matches,
                tournament.qualifier_winners,
                tournament,
            )

        if phase == TournamentPhase.SEMIFINALS:
            return SemifinalsView(
                gid,
                tournament.channel_id,
                tournament.semifinal_matches,
                tournament.semifinal_winners,
                tournament,
            )

        if phase == TournamentPhase.FINAL:
            return FinalView(gid, tournament.channel_id, tournament.final_teams, tournament)

        if phase == TournamentPhase.COMPLETE:
            # Итоговая карточка: единственная кнопка — ссылка
            # на карточку журнала турнира (если она опубликована).
            if journal_url:
                view = discord.ui.View(timeout=None)
                view.add_item(discord.ui.Button(
                    style=discord.ButtonStyle.link,
                    label="Журнал турнира",
                    url=journal_url,
                ))
                return view
            return None  # No buttons needed for completed tournament

        return None

    async def update_tournament_message(
        self,
        guild: discord.Guild,
        tournament: Tournament,
        *,
        from_timer: bool = False,
        force: bool = False,
    ) -> bool:
        """Отредактировать главное сообщение турнира.

        Возвращает True при успешном обновлении (или когда обновление
        не требовалось), False — если сообщение обновить не удалось
        (нет message_id, канал/сообщение недоступны, ошибка edit).
        Вызывающие коды могут сообщить пользователю о проблеме.

        Оптимизация P1: контент рендерится и сравнивается по
        сигнатуре — message.edit выполняется только при реальном
        изменении отображаемых данных. Сериализация правок одного
        сообщения — через per-channel lock. Анонс матчей фазы
        идемпотентен и вызывается на каждый апдейт.

        P1.2: при from_timer=True (вызовы из betting/draft loops)
        сначала считается дешёвый fingerprint состояния турнира.
        Если он совпадает с кэшем и кэшу меньше TTL — пропускаем
        build_embed и все SQL-запросы, но всё равно выполняем
        announce_phase_matches (он дешёвый и нужен для анонса
        матчей при смене фазы). Внешние вызовы (кнопки, модалы,
        ставки) идут с from_timer=False — они всегда делают
        полный rebuild, поэтому изменения от пользователя
        отражаются немедленно.

        force=True (owner repair): пропускает fingerprint-кэш
        и инвалидирует _EDIT_CACHE — карточка перезаписывается
        актуальным контентом даже при совпадающей подписи и
        проверяет существование сообщения через fetch_message.
        """
        # P0.1: authoritative re-read. Если store подтверждает, что
        # турнира в канале больше нет — НЕ восстанавливаем удалённый
        # турнир. Если канал занял другой турнир — пропускаем
        # запоздавшее обновление старого. Объект заменяем на
        # authoritative: рендерим актуальное состояние, а не stale
        # snapshot вызывающего.
        try:
            from storage.json_store import store as _tstore
            _current = _tstore.get(guild.id, tournament.channel_id)
        except Exception as exc:
            # R4: authoritative read недоступен — НЕ продолжаем
            # со stale-объектом вызывающего: edit/repair по
            # устаревшему состоянию может разрушить карточку.
            logger.warning(
                "update_tournament_message: authoritative read "
                "failed для %s: %s — fail closed", tournament.id, exc)
            return False
        if _current is None:
            logger.info(
                "update_tournament_message: турнир %s удалён из "
                "канала %s — обновление отменено",
                tournament.id, tournament.channel_id,
            )
            return False
        if str(_current.id) != str(tournament.id):
            logger.info(
                "update_tournament_message: пропуск устаревшего "
                "турнира %s (в канале %s активен %s)",
                tournament.id, tournament.channel_id, _current.id,
            )
            return True
        tournament = _current

        if not tournament.message_id:
            logger.warning("Нет message_id для сервера %s", guild.id)
            return False

        fp_key = str(tournament.id)
        fp = (
            _tournament_display_fingerprint(tournament)
            if from_timer and not force else ""
        )
        now = time.monotonic()
        if from_timer and fp:
            cached_fp = _TOURNAMENT_FP_CACHE.get(fp_key)
            if (
                cached_fp is not None
                and cached_fp.get("fp") == fp
                and now - cached_fp.get("ts", 0.0) < _TIMER_REBUILD_TTL
            ):
                # Состояние не менялось — embed не строим, edit не
                # нужен. Анонс матчей всё равно проверяем.
                try:
                    from services.match_announcer import (
                        announce_phase_matches,
                    )

                    await announce_phase_matches(tournament, guild, self)
                except Exception as exc:
                    logger.error("Match announce failed: %s", exc)
                return True

        if from_timer and fp:
            if len(_TOURNAMENT_FP_CACHE) >= _TOURNAMENT_FP_CACHE_MAX:
                _TOURNAMENT_FP_CACHE.pop(next(iter(_TOURNAMENT_FP_CACHE)))
            _TOURNAMENT_FP_CACHE[fp_key] = {"fp": fp, "ts": now}

        # Ключ кэша — по СООБЩЕНИЮ турнира (message_id уникален),
        # а не по каналу: два турнира в одном канале (старый
        # завершённый + новый) не должны делить кэш и редактировать
        # чужие карточки.
        key = (
            f"{guild.id}:{tournament.channel_id}:"
            f"{tournament.id}:{tournament.message_id}"
        )
        if force:
            # Принудительное восстановление карточки (repair):
            # игнорируем кэш подписи — сообщение редактируется
            # даже при совпадающем контенте, а кэшированный
            # Message инвалидируется (fetch_message заново
            # проверит существование сообщения).
            _EDIT_CACHE.pop(key, None)
        # P0.1: lock уровня ТУРНИРА, не сообщения — repair может
        # сменить message_id, и два update не должны работать
        # под разными lock'ами для одного турнира.
        lock_key = (
            f"{guild.id}:{tournament.channel_id}:{tournament.id}"
        )
        async with _edit_lock(lock_key):
            channel = guild.get_channel(tournament.channel_id)
            if channel is None:
                try:
                    channel = await guild.fetch_channel(tournament.channel_id)
                except discord.HTTPException as exc:
                    logger.error("Канал не найден: %s", exc)
                    return False

            # P0.1: повторный authoritative re-read внутри lock —
            # за время ожидания lock состояние могло измениться
            # (другой турнир занял канал, message_id перепривязан
            # repair'ом, фаза ушла вперёд).
            try:
                from storage.json_store import store as _fresh_store
                fresh = _fresh_store.get(guild.id, tournament.channel_id)
            except Exception as exc:
                # R4: authoritative re-read внутри lock упал —
                # НЕ редактируем по stale-объекту.
                logger.warning(
                    "update_tournament_message: inner authoritative "
                    "read failed для %s: %s — fail closed",
                    tournament.id, exc)
                return False
            if fresh is None:
                logger.info(
                    "update_tournament_message: турнир %s удалён "
                    "во время ожидания lock — выходим",
                    tournament.id,
                )
                return False
            if str(fresh.id) != str(tournament.id):
                logger.info(
                    "update_tournament_message: канал %s занят "
                    "турниром %s — пропуск %s",
                    tournament.channel_id, fresh.id, tournament.id,
                )
                return True
            if fresh.message_id != tournament.message_id:
                _EDIT_CACHE.pop(key, None)
                tournament.message_id = fresh.message_id
                key = (
                    f"{guild.id}:{tournament.channel_id}:"
                    f"{tournament.id}:{tournament.message_id}"
                )
            tournament = fresh

            confirmed_missing = False
            missing_message_id = 0
            from utils import perf_metrics

            async with perf_metrics.async_timing("embed_build_ms"):
                embed = await build_embed_for_phase(tournament, guild)
            async with perf_metrics.async_timing("view_build_ms"):
                # Для завершённого турнира — ссылка на журнал
                # (URL кэшируется в tournament_journal).
                journal_url = None
                if tournament.phase == TournamentPhase.COMPLETE:
                    try:
                        from services import tournament_journal
                        journal_url = (
                            await tournament_journal.journal_url_for(
                                tournament))
                    except Exception:
                        journal_url = None
                view = self.build_view_for_tournament(
                    tournament, journal_url=journal_url)
                self._register_view(view)
                if (
                    tournament.phase == TournamentPhase.DRAFT
                    and view is not None
                    and hasattr(view, "enrich_with_sr")
                ):
                    try:
                        await view.enrich_with_sr(guild.id)
                    except Exception:
                        logger.debug(
                            "draft SR enrich failed", exc_info=True)
                payload = compose(embed, view)
                sig = _message_signature(embed, payload)

            async def _reconcile_repair() -> str:
                """Разрешить persisted repair-intent через reconciliation.

                Возвращает "committed" | "released" | "busy" |
                "ambiguous". Никогда не делает blind retry.
                """
                from services import message_repair as mrep

                rep = _tstore.get_card_repair(guild.id, tournament.channel_id)
                if not rep:
                    return "released"
                if mrep.claim_is_fresh(rep):
                    return "busy"
                token = rep.get("token")
                # 1) Известный orphan (send вернул message, но commit
                # не подтверждён): проверяем, что он ещё существует.
                known_id = rep.get("known_message_id")
                if known_id:
                    try:
                        known_msg = await channel.fetch_message(
                            int(known_id))
                    except discord.NotFound:
                        # Известный message мёртв — intent можно снять.
                        try:
                            _tstore.release_card_repair(
                                guild.id, tournament.channel_id, token)
                        except Exception:
                            pass
                        return "released"
                    except discord.HTTPException:
                        return "ambiguous"
                    # P2: существование ≠ владение — проверяем
                    # author/guild/channel + attempt marker/payload
                    # hash. Непроверяемая identity → ambiguous,
                    # intent сохраняется (не release, не commit).
                    if not await mrep.verify_known_receipt(
                            known_msg, bot_user=self.user,
                            guild_id=guild.id,
                            channel_id=int(channel.id),
                            marker=str(rep.get("token") or "")
                            or None,
                            payload_sig=str(
                                rep.get("payload_sig") or "") or None):
                        return "ambiguous"
                    try:
                        ok = _tstore.commit_card_repair(
                            guild.id, tournament.channel_id,
                            token, int(known_id))
                    except Exception as exc:
                        logger.warning(
                            "card_repair adopt(commit) failed: %s", exc)
                        return "ambiguous"
                    if ok:
                        return "committed"
                    # CAS false — НЕ доказательство успеха: перечитываем
                    # authoritative binding и различаем исходы.
                    return await _reconcile_cas_outcome(
                        guild.id, tournament.channel_id, int(known_id))
                # 2) History-scan: R1 marker (attempt token)
                # — первичная identity; payload hash вторичен.
                status, msg = await mrep.find_replacement_message(
                    channel,
                    after_id=int(rep.get("expected_message_id") or 0),
                    expected_hash=str(rep.get("payload_sig") or ""),
                    bot_user=self.user,
                    exclude_ids={int(tournament.message_id or 0)},
                    guild_id=guild.id,
                    expected_marker=str(rep.get("token") or ""),
                )
                if status == "found" and msg is not None:
                    try:
                        ok = _tstore.commit_card_repair(
                            guild.id, tournament.channel_id,
                            token, msg.id)
                    except Exception as exc:
                        logger.warning(
                            "card_repair adopt(scan) failed: %s", exc)
                        return "ambiguous"
                    if ok:
                        return "committed"
                    return await _reconcile_cas_outcome(
                        guild.id, tournament.channel_id, msg.id)
                if status == "absent":
                    # Recovery-gate: доказанное отсутствие НЕ
                    # авторизует повторный send — TTL не
                    # доказывает, что исходный Discord-запрос
                    # завершился. Фиксируем recovery-claim;
                    # release только через операторскую сверку
                    # (release_card_repair), не по таймеру.
                    if rep.get("recovery"):
                        return "busy"
                    try:
                        _tstore.mark_card_repair_unknown(
                            guild.id, tournament.channel_id,
                            token, recovery=True)
                    except Exception:
                        pass
                    return "busy"
                return "ambiguous"

            async def _reconcile_cas_outcome(
                gid: int, cid: int, candidate_id: int,
            ) -> str:
                """Исход после проигранного CAS commit.

                Различает: наш candidate реально привязан / другой
                валидный binding / binding указывает на мёртвое
                сообщение / состояние недоступно. Никогда не
                считает CAS false доказательством успеха.
                """
                try:
                    fresh = _tstore.get(gid, cid)
                except Exception:
                    return "ambiguous"
                if fresh is None:
                    # Турнир удалён — repair не актуален.
                    return "released"
                bound = int(getattr(fresh, "message_id", 0) or 0)
                if bound == int(candidate_id):
                    return "committed"
                if bound:
                    # Binding указывает на другое сообщение —
                    # доказываем, что оно существует и авторитетно.
                    try:
                        await channel.fetch_message(bound)
                        return "committed"
                    except discord.NotFound:
                        return "ambiguous"
                    except discord.HTTPException:
                        return "ambiguous"
                return "ambiguous"

            async def _repair_main_card() -> bool:
                """Заменить подтверждённо удалённую основную карточку.

                P0.2: repair-intent резервируется в authoritative
                store ДО Discord send; исход send фиксируется явно;
                неизвестная доставка разрешается reconciliation'ом,
                а не blind retry. Timeout/5xx/Forbidden не создают
                новых сообщений.
                """
                nonlocal key
                from services import message_repair as mrep

                # Существующий intent? — reconcile или пропуск.
                rep = _tstore.get_card_repair(
                    guild.id, tournament.channel_id)
                if rep:
                    if mrep.claim_is_fresh(rep):
                        logger.info(
                            "card_repair %s: свежий claim — "
                            "пропуск", tournament.id)
                        return False
                    outcome = await _reconcile_repair()
                    if outcome == "committed":
                        fresh2 = _tstore.get(
                            guild.id, tournament.channel_id)
                        if fresh2 is not None:
                            _EDIT_CACHE.pop(key, None)
                            tournament.message_id = fresh2.message_id
                            key = (
                                f"{guild.id}:{tournament.channel_id}:"
                                f"{tournament.id}:"
                                f"{tournament.message_id}"
                            )
                        return True
                    if outcome in ("busy", "ambiguous"):
                        return False
                    # "released" — intent снят, продолжаем новый claim.

                # 1) Claim ДО send — один authoritative владелец.
                # R1: уникальный attempt-token одновременно
                # durable intent identity и marker, отрендеренный
                # в само сообщение — reconciliation доказывает
                # владение по marker'у, hash лишь вторичен.
                token = uuid.uuid4().hex
                mrep.append_repair_marker(payload, token)
                try:
                    token = _tstore.begin_card_repair(
                        guild.id, tournament.channel_id,
                        expected_message_id=missing_message_id
                        or int(tournament.message_id or 0),
                        payload_sig=mrep.dump_hash(
                            mrep.payload_text_dump(payload)),
                        token=token,
                        marker=mrep.repair_marker_line(token),
                    )
                except Exception as exc:
                    logger.warning(
                        "card_repair claim persist failed %s: %s",
                        tournament.id, exc)
                    return False
                if token is None:
                    # Binding сменился, intent занят или durable
                    # claim не доказан — send НЕ авторизован.
                    return False

                # 2) Discord send.
                try:
                    repaired = await channel.send(
                        view=payload,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                except discord.HTTPException as exc:
                    status = getattr(
                        getattr(exc, "response", None), "status", None)
                    if status is not None and 400 <= status < 500:
                        # Доказанный отказ — send не состоялся.
                        try:
                            _tstore.release_card_repair(
                                guild.id, tournament.channel_id, token)
                        except Exception:
                            pass
                    else:
                        # 5xx — исход неизвестен: фиксируем, не retry.
                        _tstore.mark_card_repair_unknown(
                            guild.id, tournament.channel_id, token)
                    logger.warning(
                        "Не удалось восстановить сообщение турнира "
                        "%s: %s", tournament.id, exc)
                    return False
                except (asyncio.TimeoutError, ConnectionError) as exc:
                    _tstore.mark_card_repair_unknown(
                        guild.id, tournament.channel_id, token)
                    logger.warning(
                        "card_repair send outcome unknown %s: %s",
                        tournament.id, exc)
                    return False

                # 3) CAS commit binding. При неоднозначном сбое
                # durable-записи НЕ удаляем replacement — binding
                # мог уже закоммититься; помечаем unbound-orphan.
                try:
                    ok = _tstore.commit_card_repair(
                        guild.id, tournament.channel_id,
                        token, repaired.id)
                except Exception as exc:
                    logger.warning(
                        "card_repair commit failed %s: %s",
                        tournament.id, exc)
                    try:
                        _tstore.mark_card_repair_unknown(
                            guild.id, tournament.channel_id, token,
                            known_message_id=repaired.id)
                    except Exception:
                        pass
                    return False
                if not ok:
                    # CAS проигран — перечитываем authoritative binding
                    # ПРЕЖДЕ чем трогать сообщение: наш commit мог
                    # фактически пройти (ambiguous write), а чужой
                    # binding может быть ещё не подтверждён.
                    try:
                        fresh = _tstore.get(
                            guild.id, tournament.channel_id)
                    except Exception:
                        fresh = None
                    bound = int(
                        getattr(fresh, "message_id", 0) or 0) \
                        if fresh is not None else 0
                    if fresh is not None and bound == repaired.id:
                        # Наш commit фактически закоммитился —
                        # принимаем binding, сообщение НЕ orphan.
                        tournament.message_id = repaired.id
                        _EDIT_CACHE.pop(key, None)
                        key = (
                            f"{guild.id}:{tournament.channel_id}:"
                            f"{tournament.id}:"
                            f"{tournament.message_id}"
                        )
                        if len(_EDIT_CACHE) >= _EDIT_CACHE_MAX:
                            _EDIT_CACHE.pop(next(iter(_EDIT_CACHE)))
                        _EDIT_CACHE[key] = {
                            "sig": sig, "message": repaired}
                        return True
                    proven_other = False
                    if fresh is None:
                        # Турнир удалён — сообщение точно orphan.
                        proven_other = True
                    elif bound and bound != repaired.id:
                        # Чужой binding — доказываем, что сообщение
                        # реально существует, прежде чем удалять.
                        try:
                            await channel.fetch_message(bound)
                            proven_other = True
                        except discord.HTTPException:
                            proven_other = False
                    if proven_other:
                        logger.warning(
                            "card_repair %s: CAS lost — orphan %s",
                            tournament.id, repaired.id)
                        try:
                            await repaired.delete()
                        except Exception as exc:
                            logger.warning(
                                "card_repair orphan delete failed "
                                "%s: %s", repaired.id, exc)
                    else:
                        # Доказать orphan-статус нельзя — сообщение
                        # может быть authoritative. Сохраняем его и
                        # фиксируем intent как unknown для review.
                        logger.warning(
                            "card_repair %s: CAS lost, ownership "
                            "не доказан — %s сохранён",
                            tournament.id, repaired.id)
                        try:
                            _tstore.mark_card_repair_unknown(
                                guild.id, tournament.channel_id,
                                token, known_message_id=repaired.id)
                        except Exception:
                            pass
                    return False

                tournament.message_id = repaired.id
                _EDIT_CACHE.pop(key, None)
                key = (
                    f"{guild.id}:{tournament.channel_id}:"
                    f"{tournament.id}:{tournament.message_id}"
                )
                if len(_EDIT_CACHE) >= _EDIT_CACHE_MAX:
                    _EDIT_CACHE.pop(next(iter(_EDIT_CACHE)))
                _EDIT_CACHE[key] = {"sig": sig, "message": repaired}
                return True

            cached = _EDIT_CACHE.get(key)
            message = cached.get("message") if cached else None

            if cached is None or cached.get("sig") != sig or message is None:
                # Контент изменился (или сообщение ещё не закэшировано)
                # — редактируем. Кэшированный Message.edit не требует
                # fetch_message: экономим один API-вызов на апдейт.
                if message is None:
                    try:
                        async with perf_metrics.async_timing(
                            "msg_fetch_ms"
                        ):
                            message = await channel.fetch_message(
                                tournament.message_id
                            )
                        perf_metrics.incr("discord_fetches")
                    except discord.NotFound:
                        logger.warning(
                            "Сообщение %s не найдено (возможно удалено)",
                            tournament.message_id,
                        )
                        _EDIT_CACHE.pop(key, None)
                        confirmed_missing = True
                        missing_message_id = int(
                            tournament.message_id or 0)
                        message = None
                    except discord.HTTPException as exc:
                        logger.warning("Не удалось получить сообщение: %s", exc)
                        message = None

                if message is None:
                    if not confirmed_missing:
                        return False
                    return await _repair_main_card()

                if message is not None:
                    try:
                        async with perf_metrics.async_timing(
                            "msg_edit_ms"
                        ):
                            await message.edit(
                                view=payload,
                                allowed_mentions=discord.AllowedMentions.none(),
                            )
                    except discord.NotFound:
                        # Подтверждённый 404 на edit — то же удаление
                        # карточки: восстанавливаем привязку сразу,
                        # не ожидая следующего fetch.
                        logger.warning(
                            "Сообщение %s удалено во время edit",
                            tournament.message_id,
                        )
                        _EDIT_CACHE.pop(key, None)
                        missing_message_id = int(
                            tournament.message_id or 0)
                        confirmed_missing = True
                        return await _repair_main_card()
                    except discord.Forbidden as exc:
                        logger.error(
                            "Нет прав на редактирование сообщения "
                            "турнира %s: %s", tournament.id, exc
                        )
                        return False
                    except discord.HTTPException as exc:
                        logger.error(
                            "Не удалось обновить сообщение: %s", exc
                        )
                        return False
                    else:
                        perf_metrics.incr("discord_edits")
                        if len(_EDIT_CACHE) >= _EDIT_CACHE_MAX:
                            _EDIT_CACHE.pop(next(iter(_EDIT_CACHE)))
                        _EDIT_CACHE[key] = {"sig": sig, "message": message}
            # else: sig совпал — контент не изменился, edit пропущен.

        # Анонс старта матчей активной фазы в канал результатов —
        # идемпотентно (is_announced), выполняется на каждый апдейт,
        # чтобы не пропустить анонс при смене фазы.
        try:
            from services.match_announcer import announce_phase_matches

            async with perf_metrics.async_timing("msg_announce_ms"):
                await announce_phase_matches(tournament, guild, self)
        except Exception as exc:
            logger.error("Match announce failed: %s", exc)

        return True

    async def betting_timer_loop(self) -> None:
        """Background task to update betting timer in tournament messages."""
        import asyncio
        # Track which tournaments we've updated after betting closed
        updated_after_close = set()

        while not self.is_closed():
            try:
                await asyncio.sleep(5)  # Update every 5 seconds

                # Get all guilds with active tournaments
                for guild in self.guilds:
                    if not guild_allowed(guild.id):
                        continue
                    # Get all tournaments for this guild
                    tournaments = store.get_by_guild(guild.id)
                    for tournament in tournaments:
                        if not tournament:
                            continue

                        tournament_key = f"{guild.id}_{tournament.betting_phase}"

                        if tournament.is_betting_open():
                            # Update message to show countdown
                            await self.update_tournament_message(
                                guild, tournament, from_timer=True
                            )
                            # Reset the updated flag since betting is open again
                            if tournament_key in updated_after_close:
                                updated_after_close.remove(tournament_key)
                        elif tournament.betting_phase_start_time is not None:
                            # Betting was open but now closed - update once to remove timer
                            if tournament_key not in updated_after_close:
                                await self.update_tournament_message(
                                    guild, tournament, from_timer=True
                                )
                                updated_after_close.add(tournament_key)
            except Exception as e:
                logger.error(f"Error in betting timer loop: {e}", exc_info=True)

    async def draft_timer_loop(self) -> None:
        """Background task to handle draft pick timer and auto-random picks."""
        import asyncio

        while not self.is_closed():
            try:
                await asyncio.sleep(5)  # Check every 5 seconds

                # Get all guilds with active tournaments
                for guild in self.guilds:
                    if not guild_allowed(guild.id):
                        continue
                    # Get all tournaments for this guild
                    tournaments = store.get_by_guild(guild.id)
                    for tournament in tournaments:
                        if not tournament:
                            continue

                        # Only process if in draft phase
                        if tournament.phase != TournamentPhase.DRAFT:
                            continue

                        # Check if current picker exists
                        picker_pos = tournament.current_picker_position()
                        if picker_pos is None:
                            continue

                        # Check if time has expired
                        remaining_time = tournament.get_draft_pick_remaining_time()
                        if remaining_time > 0:
                            # Update message to show countdown every 5 seconds
                            await self.update_tournament_message(
                                guild, tournament, from_timer=True
                            )
                        else:
                            # Time expired - make random pick
                            logger.info(f"Draft timer expired for guild {guild.id}, making random pick")
                            random_pick = tournament.pick_random_player()
                            if random_pick:
                                picker_pos, player = random_pick
                                tournament.pick_player(picker_pos, player)
                                draft_complete = tournament.advance_after_pick()
                                # store.set — синхронный файловый I/O,
                                # выносим из event loop.
                                await asyncio.to_thread(store.set, tournament)

                                # Update tournament message
                                await self.update_tournament_message(
                                    guild, tournament, from_timer=True
                                )

                                # Delete old draft message if exists
                                if tournament.draft_message_id > 0:
                                    try:
                                        channel = guild.get_channel(tournament.channel_id)
                                        if channel:
                                            old_message = await channel.fetch_message(tournament.draft_message_id)
                                            await old_message.delete()
                                    except Exception:
                                        pass

                                # Send new draft message with next captain ping if draft not complete
                                if not draft_complete:
                                    next_picker_pos = tournament.current_picker_position()
                                    if next_picker_pos is not None:
                                        next_captain_name = tournament.captains[tournament.captain_order[next_picker_pos]]
                                        next_captain_id = tournament.player_user_ids.get(next_captain_name, 0)
                                        channel = guild.get_channel(tournament.channel_id)
                                    if channel:
                                        if next_captain_id > 0:
                                            new_message = await channel.send(f"⏱️ Время вышло! Случайный выбор: {player} был выбран.\n <@{next_captain_id}> - ваша очередь выбирать!")
                                        else:
                                            new_message = await channel.send(f"⏱️ Время вышло! Случайный выбор: {player} был выбран.\n {next_captain_name} - ваша очередь выбирать!")
                                        tournament.draft_message_id = new_message.id
                                        await asyncio.to_thread(
                                            store.set, tournament
                                        )
                            else:
                                # Draft complete
                                logger.info(f"Draft completed automatically for guild {guild.id}")
            except Exception as e:
                logger.error(f"Error in draft timer loop: {e}", exc_info=True)

    async def shop_refund_sweeper_loop(self) -> None:
        """SHOP 2.0: досчёт refund_pending/rep_pending каждые 5 минут.

        Покрывает случай, когда возврат уперся в MAX_BALANCE или
        временную недоступность PostgreSQL между рестартами.
        """
        import asyncio

        while not self.is_closed():
            try:
                await asyncio.sleep(300)
                if not self.is_ready():
                    continue
                from services.shop_purchase_service import (
                    recover_sell_pending,
                    settle_refund_debts,
                )
                await settle_refund_debts()
                # Sell-ops без маркера ready ждут повторной
                # проверки Discord-роли — recover_pending
                # отрабатывает только на старте.
                await recover_sell_pending(self)
                # Robbery item_pending (краш/сбой между commit
                # денег и подтверждением изъятия): без periodic
                # sweep предмет оставался бы зарезервированным
                # до рестарта. Идемпотентно и fail-safe:
                # review-резервы не мутируются автоматически.
                try:
                    from services.robbery import (
                        recover_pending_robberies)
                    await recover_pending_robberies()
                except Exception:
                    logger.exception("robbery item-leg sweep failed")
            except Exception as e:
                logger.error(f"Error in shop refund sweeper: {e}", exc_info=True)

    async def _app_emoji_warm(self) -> None:
        """S21 P1.1: прогреть application emoji cache после ready."""
        import asyncio

        for _ in range(30):
            if self.is_ready():
                break
            await asyncio.sleep(2)
        try:
            from services.app_emoji_provider import warm
            await warm(self)
        except Exception as exc:  # noqa: BLE001
            logger.warning("app emoji warm failed: %s", exc)

    async def hof_weekly_loop(self) -> None:
        """Hall of Fame 5.0: финализация прошлой недели + prestige.

        Проверка каждый час: если наступила новая неделя (Asia/Almaty),
        для каждого guild финализируется предыдущий период
        (идемпотентно — PK результата) и выдаются временные роли.
        Покрывает downtime/restart: catch-up при любом позднем старте.
        """
        import asyncio

        while not self.is_closed():
            try:
                await asyncio.sleep(3600)
                if not self.is_ready():
                    continue
                from services.hall_of_fame import weekly as hof_weekly
                # Bounded refresh application emoji (TTL внутри).
                try:
                    from services.app_emoji_provider import (
                        maybe_refresh)
                    await maybe_refresh(self)
                except Exception:  # noqa: BLE001
                    pass

                prev = hof_weekly.previous_period_key()
                for guild in list(self.guilds):
                    try:
                        gid = int(guild.id)
                        # finalize_period идемпотентен — дёшево
                        # проверять каждый час.
                        await hof_weekly.finalize_period(gid, prev)
                        await hof_weekly.deliver_prestige(guild, prev)
                    except Exception as exc:
                        logger.warning(
                            "hof weekly finalize/deliver failed "
                            "guild=%s period=%s: %s",
                            getattr(guild, "id", "?"), prev, exc,
                        )
            except Exception as e:
                logger.error(f"Error in hof weekly loop: {e}", exc_info=True)

    async def birthday_loop(self) -> None:
        """Поздравлять с днём рождения в 00:00 по времени Астаны (UTC+5)."""
        import asyncio
        from datetime import datetime, timedelta, timezone

        self._last_birthday_day = None
        while not self.is_closed():
            try:
                await asyncio.sleep(30)
                if not self.is_ready():
                    continue

                from zoneinfo import ZoneInfo
                now_almaty = datetime.now(ZoneInfo("Asia/Almaty"))
                today = now_almaty.date()
                # Срабатываем один раз в первый час после полуночи по Астане
                if now_almaty.hour == 0 and self._last_birthday_day != today:
                    self._last_birthday_day = today
                    await self._send_birthday_greetings(today)
            except Exception as e:
                logger.error(f"Error in birthday loop: {e}", exc_info=True)

    async def _send_birthday_greetings(self, today) -> None:
        """Отправить V2-поздравления именинникам за сегодня (Asia/Almaty).

        Дедупликация через birthday_greetings в PostgreSQL — рестарт
        бота внутри первого часа суток не создаёт дублей.
        """
        from config import NOTIFICATION_CHANNEL_ID
        from storage.birthday_greet_store import birthday_greet_store
        from storage.player_stats_store import player_stats_store
        from views.birthdays_view import days_until_birthday
        from services.social.birthday_congrats import (
            build_congrats_view,
        )

        for guild in self.guilds:
            if not guild_allowed(guild.id):
                continue
            try:
                stats_list = await player_stats_store.get_all(guild.id)
                greeted = 0
                for s in stats_list:
                    birthday = getattr(s, "birthday", "") or ""
                    if days_until_birthday(birthday, today) != 0:
                        continue
                    member = guild.get_member(s.user_id)
                    if member is None:
                        try:
                            member = await guild.fetch_member(s.user_id)
                        except Exception:
                            member = None
                    if member is None or member.bot:
                        continue
                    # Атомарная пометка до отправки: при ошибке отправки
                    # поздравление считается обработанным (без дублей).
                    if not await birthday_greet_store.try_mark(
                        guild.id, member.id, today
                    ):
                        continue
                    channel = guild.get_channel(NOTIFICATION_CHANNEL_ID)
                    if channel is None:
                        logger.warning(
                            f"Birthday greetings: notification channel "
                            f"{NOTIFICATION_CHANNEL_ID} not found in guild {guild.id}"
                        )
                        break
                    try:
                        await channel.send(
                            view=build_congrats_view(member),
                            allowed_mentions=discord.AllowedMentions(
                                users=[member], everyone=False, roles=False,
                            ),
                        )
                        greeted += 1
                    except Exception as e:
                        logger.error(
                            f"Birthday greeting failed for {member.id}: {e}",
                            exc_info=True,
                        )
                if greeted:
                    logger.info(
                        f"Birthday greetings sent: {greeted} in guild {guild.id}"
                    )
            except Exception as e:
                logger.error(f"Birthday greetings error for guild {guild.id}: {e}", exc_info=True)

    def _start_br_room_sweeper(self) -> None:
        """Фоновая задача периодического BR room recovery.

        on_ready может вызываться повторно (reconnect/resume) —
        задача создаётся один раз. Интервал растёт при ошибках
        Discord API (5 мин → до часа), повторных пингов не шлёт:
        recovery принимает уже отправленные карточки.
        """
        if getattr(self, "_br_room_sweeper", None) is not None:
            return

        async def _loop() -> None:
            fails = 0
            while True:
                interval = min(300 * (2 ** min(fails, 3)), 3600)
                await asyncio.sleep(interval)
                try:
                    from services.br_rooms import reconcile_room_state
                    stats = await reconcile_room_state(self)
                    if stats.get("errors"):
                        fails += 1
                    else:
                        fails = 0
                    if any(v for k, v in stats.items()
                           if k != "errors"):
                        logger.info("BR room sweeper: %s", stats)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    fails += 1
                    logger.error("BR room sweeper failed: %s", exc)

        self._br_room_sweeper = self.loop.create_task(_loop())

    async def on_ready(self) -> None:
        import os
        commit = (
            os.getenv("RAILWAY_GIT_COMMIT_SHA")
            or os.getenv("GIT_COMMIT_SHA")
            or "unknown"
        )
        logger.info(
            "Бот запущен как %s (ID: %s), commit=%s",
            self.user, self.user.id, commit[:10],
        )

        # Sync commands with Discord
        try:
            synced = await self.tree.sync()
            logger.info(f"Синхронизировано {len(synced)} slash-команд")
        except Exception as e:
            logger.error(f"Ошибка синхронизации команд: {e}")

        # Восстановление незавершённых покупок смены ника
        try:
            from services.nickname_service import recover_pending
            resolved = await recover_pending(self)
            if resolved:
                logger.info(
                    "nickname ops recovery: %d операций разрешено", resolved
                )
        except Exception as e:
            logger.error(f"nickname ops recovery failed: {e}")

        # Восстановление незавершённых покупок магазина (SHOP 2.0)
        try:
            from services.shop_purchase_service import recover_pending
            resolved_shop = await recover_pending(self)
            if resolved_shop:
                logger.info(
                    "shop ops recovery: %d операций разрешено",
                    resolved_shop,
                )
        except Exception as e:
            logger.error(f"shop ops recovery failed: {e}")

        # SESSION 10: погасить незавершённые сессии скрытых/удалённых
        # мини-игр (возврат ставок, идемпотентно).
        # P0 migration gate: запуск ТОЛЬКО при явном разрешении
        # (migration.operations_enabled / env). Default OFF —
        # сессии остаются в БД как migration blocker'ы.
        try:
            from services.migration_gate import migration_ops_enabled
            if await migration_ops_enabled():
                from storage.minigame_store import (
                    drain_blocked_minigame_sessions,
                )
                drained = await drain_blocked_minigame_sessions()
                if drained:
                    logger.info("minigame drain: %d сессий погашено", drained)
            else:
                logger.info("minigame drain: migration gate OFF — пропуск")
        except Exception as e:
            logger.error(f"minigame drain failed: {e}")

        # BLACKJACK 3.0: восстановить активные раздачи после рестарта
        # и запустить sweeper тайм-аута (90с → авто-Stand).
        if DATABASE_URL:
            try:
                from games.blackjack import (
                    blackjack_sweeper_loop,
                    recover_active,
                )
                await recover_active(self)
                self.loop.create_task(blackjack_sweeper_loop())
            except Exception as e:
                logger.error(f"blackjack recovery failed: {e}", exc_info=True)

        # Довести отложенные публикации карточек комнат турниров
        try:
            from services.room_publisher import retry_pending_rooms
            resolved_rooms = await retry_pending_rooms(self)
            if resolved_rooms:
                logger.info(
                    "room publish recovery: %d записей", resolved_rooms
                )
        except Exception as e:
            logger.error(f"room publish recovery failed: {e}")

        # BR: довести отложенную публикацию итогов до конца (тот же
        # снимок) и синхронизировать публичные карточки — только здесь,
        # после READY, когда кэш гильдий/каналов доступен. Синхронизируются
        # только АКТИВНЫЕ турниры; архивные карточки итогов массово не
        # перерисовываются — они работают через persistent views и
        # ephemeral-обработчики Results 2.0.
        try:
            from views.br_view import restore_active_cards
            await restore_active_cards(self)
        except Exception as e:
            logger.error(f"BR card restore failed: {e}")

        # BR Room System 2.0: дочистить pending_delete карточек
        # комнат, удалить дубликаты, синхронизировать роль
        # уведомлений. Новых сообщений/пингов не создаёт.
        try:
            from services.br_rooms import reconcile_room_state
            room_stats = await reconcile_room_state(self)
            if any(room_stats.values()):
                logger.info("BR room reconcile: %s", room_stats)
        except Exception as e:
            logger.error(f"BR room reconcile failed: {e}")

        # BR Room System 2.0: периодический recovery — pending
        # удаления карточек, pending публикации, роли уведомлений.
        # Backoff при ошибках; единственный экземпляр задачи.
        try:
            self._start_br_room_sweeper()
        except Exception as e:
            logger.error(f"BR room sweeper start failed: {e}")

        # Squad Hub 2.0: восстановить persistent views публичной
        # карточки и рекрутинговых карточек команд, создать карточку
        # хаба если канал настроен и карточки ещё нет.
        try:
            from services import squad_service as squad_svc
            restored = await squad_svc.restore_hub_views(self)
            if restored:
                logger.info("Squad Hub views restored: %d", restored)
            for guild in self.guilds:
                try:
                    await squad_svc.ensure_hub_card(self, guild)
                except Exception as exc:
                    logger.warning(
                        "Squad Hub card ensure failed for %s: %s",
                        guild.id, exc)
        except Exception as e:
            logger.error(f"Squad Hub restore failed: {e}")

        # Social Experience 5.0 (SESSION 21): восстановить/создать
        # постоянные панели #мой-мир/#магазин/#роли через
        # PanelPublisher (ui_bindings CAS). Fail-closed: панели
        # работают только при включённых feature-флагах.
        try:
            from services import social_panels as social_panels_svc
            for guild in self.guilds:
                try:
                    results = await social_panels_svc.sync_all_panels(
                        guild, bot=self)
                    for line in results:
                        if "опубликовано" in line or "обновлено" in line:
                            logger.info("social panel: %s", line)
                except Exception as exc:
                    logger.warning(
                        "social panels ensure failed for %s: %s",
                        guild.id, exc)
        except Exception as e:
            logger.error(f"social panels ensure failed: {e}")

        # Централизованный журнал турниров: догнать pending-записи,
        # гарантировать карточки активных турниров и ссылки
        # итогов ↔ журнал после рестарта.
        try:
            from services import tournament_journal
            journal_stats = await tournament_journal.recover(self)
            if journal_stats.get("scheduled"):
                logger.info(
                    "tournament journal recovery: %s",
                    journal_stats,
                )
        except Exception as e:
            logger.error(f"tournament journal recovery failed: {e}")

        # Restore org role panel if it exists
        from views.org_role_view import load_state, OrgPanelView
        from utils.banner import edit_attachments as _banner_att
        state = load_state()
        if state.message_id > 0 and state.channel_id > 0 and state.guild_id > 0:
            try:
                guild = self.get_guild(state.guild_id)
                if guild:
                    channel = guild.get_channel(state.channel_id)
                    if channel:
                        try:
                            message = await channel.fetch_message(state.message_id)
                            view = OrgPanelView(guild=guild, state=state)
                            self.add_view(view, message_id=state.message_id)
                            # Пересобираем сообщение в новый CV2-вид
                            # (баннер + статусы + кнопки в одном сообщении).
                            try:
                                att = _banner_att(message)
                                edit_kwargs = {}
                                if att is not None:
                                    edit_kwargs["attachments"] = att
                                await message.edit(
                                    view=view,
                                    allowed_mentions=(
                                        discord.AllowedMentions.none()
                                    ),
                                    **edit_kwargs,
                                )
                            except Exception as exc:
                                logger.warning(
                                    "Org panel re-render failed: %s", exc
                                )
                            logger.info("Org role panel restored")
                        except discord.NotFound:
                            logger.warning("Org role message not found, will be recreated")
            except Exception as e:
                logger.error(f"Error restoring org role view: {e}")

        # Classic layout: обновить карточки анонсов матчей и MM-матчей
        # (убраны блок «ИНФОРМАЦИЯ» и кнопки «Правила»). Одноразово
        # при старте, идемпотентно, результаты не затрагиваются.
        async def _refresh_match_cards() -> None:
            try:
                from services.match_announcer import refresh_announced_cards
                await refresh_announced_cards(self)
            except Exception as exc:
                logger.warning("Match card refresh failed: %s", exc)
            try:
                from views.mm_match_view import refresh_mm_cards
                await refresh_mm_cards(self)
            except Exception as exc:
                logger.warning("MM card refresh failed: %s", exc)

        self.loop.create_task(_refresh_match_cards())

        # Ультиматум 2.0: восстановить активные турниры после рестарта
        # (обновить карточки регистрации/сетки в каналах).
        try:
            _ult_cog = self.get_cog("UltimatumCog")
            if _ult_cog is not None and hasattr(_ult_cog, "cog_load_resume"):
                self.loop.create_task(_ult_cog.cog_load_resume())
        except Exception as exc:
            logger.warning("Ultimatum resume hook failed: %s", exc)

        # Debug: Log all registered commands
        commands = list(self.tree.walk_commands())
        logger.info(f"Зарегистрировано {len(commands)} команд:")
        for cmd in commands:
            cmd_type = cmd.type.__name__ if hasattr(cmd, 'type') else 'Group'
            logger.info(f"  - /{cmd.name} (type: {cmd_type})")

    async def close(self) -> None:
        """Graceful shutdown: остановить фоновые метрики."""
        try:
            from services.settings_service import settings_service
            await settings_service.stop()
        except Exception:
            pass
        try:
            from utils import perf_metrics

            await perf_metrics.stop()
        except Exception:
            pass
        await super().close()

    async def on_guild_join(self, guild: discord.Guild) -> None:
        """Log when bot is added to a server; leave foreign guilds
        при заданном ALLOWED_GUILD_IDS (изоляция test/prod)."""
        from config import ALLOWED_GUILD_IDS
        from utils.logging import log_guild_join
        if ALLOWED_GUILD_IDS and guild.id not in ALLOWED_GUILD_IDS:
            logger.warning(
                "Бот добавлен в неразрешённую гильдию %s — покидаю",
                guild.id,
            )
            try:
                await guild.leave()
            except Exception as exc:
                logger.error("Не удалось покинуть гильдию %s: %s", guild.id, exc)
            return
        await log_guild_join(self, guild)

    async def on_member_join(self, member: discord.Member) -> None:
        """Welcome-сообщение Components V2 для новых участников."""
        if not guild_allowed(member.guild.id):
            return
        from services.welcome_card import send_welcome_message
        await send_welcome_message(self, member)


def main() -> None:
    """Запуск бота."""
    if not DISCORD_TOKEN:
        logger.error(
            "DISCORD_TOKEN не задан. Скопируйте .env.example в .env и укажите токен."
        )
        sys.exit(1)

    bot = TournamentBot()
    bot.run(DISCORD_TOKEN)


if __name__ == "__main__":
    main()
