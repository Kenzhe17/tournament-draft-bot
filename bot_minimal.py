"""r!z3 MINIMAL — минимальная утверждённая версия бота.

Запуск: python bot_minimal.py  (или SERVICE_ROLE=bot → bot.py → этот класс)

Активный набор:
- Community Cards: Info, Role, Status (#статусы), Welcome
- Tournament: /tournament create + управление, комнаты, победитель,
  история (существующая система)
- /randomizer — случайное распределение
- VAC, Voice Control
- AI Chat (mention/reply к боту, внешний AI provider)
- Рейтинги: Voice Activity + Chat Activity
- ORG-1 / ORG-2

Удалено: экономика, REP, магазин, игры, BR/CashCup/Ultimatum/MM,
тикеты, соц-панели, лишние команды и фоновые задачи.
"""

from __future__ import annotations

import logging

import discord

# Минимальное ядро — bot_core.CoreBot: только нужные компоненты
# (tournament store/views, update карточки, draft timer, recovery).
# Полный классический TournamentBot из bot.py НЕ импортируется —
# его legacy-системы не попадают в граф minimal runtime.
from bot_core import CoreBot
from storage.json_store import store

logger = logging.getLogger(__name__)

from config import DATABASE_URL, GUILD_ID, guild_allowed


class MinimalBot(CoreBot):
    """CoreBot с минимальным набором cogs и фоновых задач."""

    async def setup_hook(self) -> None:
        # Perf-метрики (опционально).
        try:
            from utils import perf_metrics
            perf_metrics.start(self)
        except Exception as exc:
            logger.warning("perf_metrics init failed: %s", exc)

        # Фоновые задачи: только draft timer (авто-выбор драфта).
        self.loop.create_task(self.draft_timer_loop())

        # PostgreSQL: только нужные сторы. init_minimal_db создаёт
        # ТОЛЬКО player_stats (minimal-схема — legacy-совместимость;
        # статистика игроков runtime'ом не используется). Экономика/
        # ставки НЕ включаются: legacy-таблицы (economy/bets/shop/
        # pets/quiz/mm/rep/…) и economy_ledger не импортируются
        # и не создаются.
        if DATABASE_URL:
            try:
                from storage.db import init_minimal_db
                from storage.player_stats_store import player_stats_store
                await init_minimal_db()
                player_stats_store.enable_db()
                logger.info("Database initialized (minimal mode)")
                # Разовый сброс Weekly ELO (V3): идемпотентная
                # миграция, применяется один раз на старте.
                from storage.weekly_elo_store import reset_all_elo
                if await reset_all_elo():
                    logger.warning("Weekly ELO reset applied")
            except Exception as e:
                logger.error("Failed to initialize database: %s", e)

        # Control Center settings engine — нужен для feature-флагов
        # и канальных роутов (info/roles/ratings/status).
        try:
            from services.settings_service import settings_service
            await settings_service.init()
            if settings_service.available:
                await settings_service.start_sync()
                logger.info("Control Center settings engine active")
        except Exception as exc:
            logger.warning("settings service init failed: %s", exc)

        # Журнал аудита турниров.
        try:
            from services import tournament_audit_service as audit_svc
            audit_svc.bind_bot(self)
            if DATABASE_URL:
                self.loop.create_task(audit_svc.flush_pending())
                self.loop.create_task(audit_svc.republish_unpublished())
        except Exception as exc:
            logger.warning("audit service init failed: %s", exc)

        # --- Активные extensions (минимальный набор) ---
        for ext in (
            "cogs.riz3",          # /create, /tournament, /randomizer
            "cogs.vac",           # /vac /unvac /vacs
            "cogs.voice_control", # /voice, голосовые комнаты
            "cogs.presence",      # карточка #статусы
            "cogs.d8_panels",     # /d8panel info|roles|org|ratings_*
            "cogs.ktoya",         # /ктоя — случайная фраза (CV2)
            "cogs.ai_chat",       # r!z3 AI: mention/reply собеседник
        ):
            try:
                await self.load_extension(ext)
            except Exception as exc:
                logger.error("Failed to load %s: %s", ext, exc,
                             exc_info=True)

        # Components V2 design-meta (аватар/автор в командах).
        try:
            from utils.design import meta as _design_meta
            _design_meta.install()
            _design_meta.wrap_all_commands(self.tree)
        except Exception as e:
            logger.warning("Не удалось установить design-meta: %s", e)

        # Voice Activity rating: только сканер секунд в голосовых
        # (banner_voice_daily). Daily banner НЕ запускается.
        try:
            from cogs.banner import BannerCog
            self._voice_activity = BannerCog(self)
            self._voice_activity.voice_scan_loop.start()
        except Exception as exc:
            logger.warning("voice activity scanner failed: %s", exc)

        # Teams/squad store НЕ загружается: MM/squad исключены из
        # minimal runtime, потребителей team_store нет — таблицы
        # teams/squad_* не создаются.

        # Startup-диагностика окружения (без секретов).
        try:
            import os as _os
            from config import app_git_sha
            commit = app_git_sha()
            env_name = (
                _os.getenv("RAILWAY_ENVIRONMENT_NAME")
                or _os.getenv("APP_ENV") or "local/unknown")
            logger.info("Startup(minimal): env=%s commit=%s",
                        env_name, commit[:10])
        except Exception as exc:
            logger.warning("Startup diagnostics failed: %s", exc)

        # Sync commands globally.
        try:
            synced = await self.tree.sync()
            logger.info("Slash-команды синхронизированы глобально: %s",
                        [c.name for c in synced])
        except Exception as e:
            logger.error("Ошибка синхронизации команд: %s", e)

        # Guild sync для основного сервера и известных guilds.
        guild_ids = []
        if GUILD_ID and guild_allowed(GUILD_ID):
            guild_ids.append(GUILD_ID)
        if DATABASE_URL:
            try:
                from storage.db import get_pool
                pool = await get_pool()
                async with pool.acquire() as conn:
                    rows = await conn.fetch(
                        "SELECT DISTINCT guild_id FROM player_stats")
                    guild_ids += [r[0] for r in rows
                                  if guild_allowed(r[0])]
            except Exception as e:
                logger.error("Ошибка получения серверов из БД: %s", e)
        for gid in dict.fromkeys(guild_ids):
            try:
                gs = await self.tree.sync(guild=discord.Object(id=gid))
                logger.info("Синхронизировано %s команд для сервера %s",
                            len(gs), gid)
            except Exception as e:
                logger.error("Ошибка синхронизации для сервера %s: %s",
                             gid, e)

        from models.tournament import set_bot_instance
        set_bot_instance(self)

        try:
            if not store.is_healthy():
                from config import DATA_FILE
                logger.critical(
                    "tournaments.json повреждён: %s", DATA_FILE)
        except Exception as exc:
            logger.warning("JSON store health check failed: %s", exc)

        # Восстановление persistent views активных турниров
        # (кнопки драфта/матчей/финала/admin-панели после рестарта).
        for tournament in store.all():
            view = self.build_view_for_tournament(tournament)
            self._register_view(view)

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

        self.tree.on_error = self.on_app_command_error


def main() -> None:
    import sys
    from config import DISCORD_TOKEN
    if not DISCORD_TOKEN:
        logger.error("DISCORD_TOKEN не задан.")
        sys.exit(1)
    bot = MinimalBot()
    bot.run(DISCORD_TOKEN)


if __name__ == "__main__":
    main()
