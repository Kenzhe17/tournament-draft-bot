"""r!z3 MINIMAL — минимальная утверждённая версия бота.

Запуск: python bot_minimal.py  (или SERVICE_ROLE=bot → bot.py → этот класс)

Активный набор:
- Community Cards: Info, Role, Status (#статусы), Welcome
- Tournament: /create draft|random + управление, комнаты, победитель,
  история (существующая система)
- /randomizer — случайное распределение
- VAC, Voice Control
- Рейтинги: Voice Activity + Chat Activity
- ORG-1 / ORG-2

Удалено: экономика, REP, магазин, игры, BR/CashCup/Ultimatum/MM,
тикеты, соц-панели, лишние команды и фоновые задачи.
"""

from __future__ import annotations

import importlib.util
import logging
import os

import discord

# bot.py нельзя импортировать как `bot` — в проекте есть пакет bot/,
# который затеняет модуль. Загружаем файл явно.
_spec = importlib.util.spec_from_file_location(
    "_riz3_bot_main", os.path.join(os.path.dirname(__file__), "bot.py"))
_bot_main = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_bot_main)

TournamentBot = _bot_main.TournamentBot
logger = _bot_main.logger
store = _bot_main.store

from config import DATABASE_URL, GUILD_ID, guild_allowed


class MinimalBot(TournamentBot):
    """TournamentBot с минимальным набором cogs и фоновых задач."""

    async def setup_hook(self) -> None:
        # Perf-метрики (опционально).
        try:
            from utils import perf_metrics
            perf_metrics.start(self)
        except Exception as exc:
            logger.warning("perf_metrics init failed: %s", exc)

        # Фоновые задачи: только draft timer (авто-выбор драфта).
        self.loop.create_task(self.draft_timer_loop())

        # PostgreSQL: только нужные сторы. player_stats — SR/косметика
        # в турнирных карточках и draft-логика; экономика/ставки НЕ
        # включаются. init_minimal_db создаёт ТОЛЬКО player_stats —
        # legacy-таблицы (economy/bets/shop/pets/quiz/mm/rep/…) и
        # economy_ledger не импортируются и не создаются.
        if DATABASE_URL:
            try:
                from storage.db import init_minimal_db
                from storage.player_stats_store import player_stats_store
                await init_minimal_db()
                player_stats_store.enable_db()
                logger.info("Database initialized (minimal mode)")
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
        ):
            try:
                await self.load_extension(ext)
            except Exception as exc:
                logger.error("Failed to load %s: %s", ext, exc,
                             exc_info=True)

        # Persistent-кнопка «ID» на карточках «КОМНАТА ОТКРЫТА»
        # в канале данных комнат (DynamicItem rcard:id:*).
        # Без регистрации interaction уходит в timeout —
        # «приложение не ответило».
        try:
            from services.room_publisher import RoomCardTemplateView
            self.add_view(RoomCardTemplateView())
        except Exception as exc:
            logger.warning("Room card view registration failed: %s", exc)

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
            commit = (
                _os.getenv("RAILWAY_GIT_COMMIT_SHA")
                or _os.getenv("GIT_COMMIT_SHA") or "unknown")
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

        self.tree.on_error = self.on_app_command_error

    async def _recover_on_ready(self) -> None:
        """Восстановление после рестарта — только активный набор:
        турнирные карточки/комнаты, журнал, панель организаторов,
        матч-карточки. BR/Ultimatum/Access/MM/economy recovery нет.
        """
        import os
        commit = (
            os.getenv("RAILWAY_GIT_COMMIT_SHA")
            or os.getenv("GIT_COMMIT_SHA") or "unknown")
        logger.info("Бот запущен (minimal) как %s (ID: %s), commit=%s",
                    self.user, self.user.id, commit[:10])

        # Довести отложенные публикации карточек комнат турниров.
        try:
            from services.room_publisher import retry_pending_rooms
            resolved = await retry_pending_rooms(self)
            if resolved:
                logger.info("room publish recovery: %d", resolved)
        except Exception as e:
            logger.error("room publish recovery failed: %s", e)

        # Журнал турниров: догнать pending, карточки, ссылки итогов.
        try:
            from services import tournament_journal
            stats = await tournament_journal.recover(self)
            if stats.get("scheduled"):
                logger.info("tournament journal recovery: %s", stats)
        except Exception as e:
            logger.error("tournament journal recovery failed: %s", e)

        # Панель организатора ORG-1/2.
        try:
            from views.org_role_view import load_state, OrgPanelView
            from utils.banner import edit_attachments as _banner_att
            state = load_state()
            if state.message_id > 0 and state.channel_id > 0 \
                    and state.guild_id > 0:
                guild = self.get_guild(state.guild_id)
                channel = guild.get_channel(state.channel_id) if guild else None
                if channel:
                    try:
                        message = await channel.fetch_message(state.message_id)
                        view = OrgPanelView(guild=guild, state=state)
                        self.add_view(view, message_id=state.message_id)
                        try:
                            att = _banner_att(message)
                            edit_kwargs = {}
                            if att is not None:
                                edit_kwargs["attachments"] = att
                            await message.edit(
                                view=view,
                                allowed_mentions=discord.AllowedMentions.none(),
                                **edit_kwargs)
                        except Exception as exc:
                            logger.warning("Org panel re-render failed: %s", exc)
                        logger.info("Org role panel restored")
                    except discord.NotFound:
                        logger.warning("Org role message not found")
        except Exception as e:
            logger.error("Error restoring org role view: %s", e)

        # Восстановление persistent views активных турниров
        # (кнопки драфта/матчей/финала/admin-панели после рестарта).
        try:
            for tournament in store.all():
                try:
                    view = self.build_view_for_tournament(tournament)
                    self.add_view(view)
                except Exception as exc:
                    logger.warning(
                        "Tournament view restore failed tid=%s: %s",
                        getattr(tournament, "id", "?"), exc)
        except Exception as exc:
            logger.warning("Tournament views restore failed: %s", exc)

        # Обновить карточки анонсов матчей (идемпотентно).
        async def _refresh_match_cards() -> None:
            try:
                from services.match_announcer import refresh_announced_cards
                await refresh_announced_cards(self)
            except Exception as exc:
                logger.warning("Match card refresh failed: %s", exc)

        self._recovery_tasks.start("match_cards", _refresh_match_cards)

        commands = list(self.tree.walk_commands())
        logger.info("Зарегистрировано %d команд (minimal)", len(commands))
        for cmd in commands:
            logger.info("  - /%s", cmd.name)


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
