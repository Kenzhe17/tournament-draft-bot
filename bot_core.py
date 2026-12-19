"""bot_core — минимальное ядро Discord-бота r!z3 (clean core).

Содержит только компоненты, нужные минимальному runtime:
- инициализация commands.Bot (intents, rate-limit);
- tournament JSON store (store) и построение persistent views
  по фазе турнира (build_view_for_tournament/_register_view);
- обновление карточки турнира (update_tournament_message) с
  кэшами сигнатур и per-channel lock;
- draft_timer_loop — авто-выбор по таймеру драфта;
- on_ready → _recover_on_ready (шаг RecoveryTasks);
- on_app_command_error, on_guild_join, on_member_join, close.

НЕ содержит legacy-систем: economy/bets/shop/cases/pets/quiz/
BR/CashCup/Ultimatum/MM/REP/presence-panel loops — они остаются
только в архивном bot.py (TournamentBot), который minimal
runtime больше не импортирует.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time

import discord
from discord.ext import commands

from utils.recovery_tasks import RecoveryTasks
from utils.tournament_update_cache import (
    LiveLocks, LRU, fingerprint_hit, message_signature,
)

from config import guild_allowed
from models.tournament import Tournament, TournamentPhase
from storage.json_store import store
from utils.design import compose
from utils.embeds import build_embed_for_phase
from views.draft_view import build_draft_view
from views.final_view import FinalView
from views.matches_view import QualifiersView, SemifinalsView, TeamsView
from views.setup_view import build_setup_view

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Кэши/блокировки обновления карточки турнира (перенесено из bot.py).
# ---------------------------------------------------------------------------

_EDIT_LOCKS = LiveLocks()
# Message identity -> last successful serialized payload and Message.
_EDIT_CACHE = LRU(200)


def _clear_stale_message_id(tournament: "Tournament") -> None:
    """Снять устаревший message_id после Discord 404 и сохранить.

    Без очистки каждый следующий update снова делает
    fetch_message → повторные 404 по уже удалённому сообщению.
    """
    try:
        if getattr(tournament, "message_id", 0):
            tournament.message_id = 0
            store.set(tournament)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Не удалось сохранить message_id=0 для турнира %s: %s",
            getattr(tournament, "id", "?"), exc,
        )


def _edit_lock(key: str) -> asyncio.Lock:
    return _EDIT_LOCKS.get(key)


def _message_signature(embed, view) -> str:
    return message_signature(embed, view)


# P1.2: дешёвый «предварительный» кэш для таймерных тиков. Позволяет
# пропустить build_embed + SQL-запросы, когда отображаемое состояние
# турнира не менялось. Ключ — tournament id (не channel): у турнира
# одно главное сообщение.
_TOURNAMENT_FP_CACHE = LRU(200)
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


class CoreBot(commands.Bot):
    """Минимальный базовый бот: только турнирное ядро."""

    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        # GUILD_PRESENCES: без интента Discord не присылает presences,
        # member.status всегда offline → presence-state репорты
        # помечали всех offline и удаляли headless-сессии.
        intents.presences = True
        if hasattr(intents, "auto_moderation_execution"):
            intents.auto_moderation_execution = True
        super().__init__(
            command_prefix="!",
            intents=intents,
            max_ratelimit_timeout=30.0,
            max_ratelimit_retries=5
        )
        self._registered_view_keys: set[str] = set()
        self._recovery_tasks = RecoveryTasks()

    async def on_app_command_error(self, interaction: discord.Interaction, error: Exception) -> None:
        """Handle app command errors."""
        logger.error(f"App command error: {error}", exc_info=True)

        # Log to Discord
        if interaction.guild and interaction.user:
            from utils.logging import log_command_error
            command_name = interaction.command.name if interaction.command else "unknown"
            await log_command_error(self, interaction.guild, interaction.user, command_name, str(error))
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
        # Защита от гонки: если в канале уже другой турнир
        # (завершённый заархивирован, создан новый), запоздавшее
        # обновление СТАРОГО объекта не должно перезаписывать
        # карточку нового турнира или воскрешать старую фазу.
        try:
            from storage.json_store import store as _tstore
            _current = _tstore.get(guild.id, tournament.channel_id)
        except Exception:
            _current = None
        if (
            _current is not None
            and str(_current.id) != str(tournament.id)
        ):
            logger.info(
                "update_tournament_message: пропуск устаревшего "
                "турнира %s (в канале %s активен %s)",
                tournament.id, tournament.channel_id, _current.id,
            )
            return True

        if not tournament.message_id:
            logger.warning("Нет message_id для сервера %s", guild.id)
            return False

        message_id = tournament.message_id
        key = (f"{guild.id}:{tournament.channel_id}:"
               f"{tournament.id}:{message_id}")
        from utils import perf_metrics

        async with _edit_lock(key):
            if tournament.message_id != message_id:
                return False
            fp = (_tournament_display_fingerprint(tournament)
                  if from_timer and not force else "")
            if from_timer and not force and fingerprint_hit(
                _TOURNAMENT_FP_CACHE, key, fp, time.monotonic(), _TIMER_REBUILD_TTL
            ):
                perf_metrics.incr("tournament_render_skipped")
                # Keep the existing match-announcement cleanup on every tick.
                try:
                    from services.match_announcer import announce_phase_matches
                    await announce_phase_matches(tournament, guild, self)
                except Exception as exc:
                    logger.error("Match announce failed: %s", exc)
                return True
            # Never leave a successful fingerprint after a failed render/edit.
            _TOURNAMENT_FP_CACHE.pop(key, None)
            if force:
                _EDIT_CACHE.pop(key, None)
            channel = guild.get_channel(tournament.channel_id)
            if channel is None:
                try:
                    channel = await guild.fetch_channel(tournament.channel_id)
                except discord.HTTPException as exc:
                    logger.error("Канал не найден: %s", exc)
                    return False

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
                payload = compose(embed, view)
                sig = _message_signature(embed, payload)

            cached = _EDIT_CACHE.get(key)
            message = cached.get("message") if cached else None

            if not sig or cached is None or cached.get("sig") != sig or message is None:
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
                        _clear_stale_message_id(tournament)
                        message = None
                    except discord.HTTPException as exc:
                        logger.warning("Не удалось получить сообщение: %s", exc)
                        message = None

                if message is None:
                    return False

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
                        # Сообщение удалили между кэшем и правкой —
                        # инвалидируем кэш, следующий апдейт сделает
                        # fetch_message заново.
                        logger.warning(
                            "Сообщение %s удалено во время edit",
                            tournament.message_id,
                        )
                        _EDIT_CACHE.pop(key, None)
                        _clear_stale_message_id(tournament)
                        message = None
                        return False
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
                        _EDIT_CACHE[key] = {"sig": sig, "message": message}
            else:
                perf_metrics.incr("tournament_edit_skipped")
            # Only successful edits or verified identical payloads reach here.
            # Unknown serializers must not permit a fingerprint-only skip.
            if fp and sig and tournament.message_id == message_id:
                _TOURNAMENT_FP_CACHE[key] = {"fp": fp, "ts": time.monotonic()}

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
    async def on_ready(self) -> None:
        await self._recovery_tasks.ready(self._recover_on_ready)

    async def _recover_on_ready(self) -> None:
        """Восстановление после рестарта — только активный набор:
        турнирные карточки/комнаты, журнал, панель организаторов,
        матч-карточки. BR/Ultimatum/Access/MM/economy recovery нет.
        """
        from config import app_git_sha
        commit = app_git_sha()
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

        # Музыкальная ротация активности бота (Bot Presence
        # Listening). Отдельный сервис services/music_rotation;
        # идемпотентен — reconnect не создаёт второй цикл.
        try:
            from services import music_rotation
            music_rotation.ensure_started(self)
        except Exception as exc:
            logger.warning("music rotation start failed: %s", exc)

        commands = list(self.tree.walk_commands())
        logger.info("Зарегистрировано %d команд (minimal)", len(commands))
        for cmd in commands:
            logger.info("  - /%s", cmd.name)

    async def close(self) -> None:
        """Graceful shutdown: остановить восстановление и метрики."""
        await self._recovery_tasks.close()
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
        try:
            from services import music_rotation
            await music_rotation.stop_service(self)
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
        """Welcome: компактный текст + CV2-карточка для новых участников."""
        if not guild_allowed(member.guild.id):
            return
        from services.welcome_card import (
            send_simple_welcome_message, send_welcome_message)
        await send_simple_welcome_message(self, member)
        await send_welcome_message(self, member)

