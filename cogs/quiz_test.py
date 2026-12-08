"""``/quiztest`` — owner/admin-only ephemeral preview вопросов.

Read-only: без сессии, резервирований, history, AutoMod, наград.
Рендер — production ``QuizTimeRenderer`` (compile + classic
embed + attachments). См. ``services/quiz_test_preview.py``.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from services import quiz_test_preview as QTP

logger = logging.getLogger(__name__)


class QuizTestCog(commands.Cog):
    quiztest = app_commands.Group(
        name="quiztest",
        description="Превью вопросов Quiz Time (только для owner/admin)")

    def __init__(self, bot: Any) -> None:
        self.bot = bot
        # key: owner user_id -> PreviewSession (in-memory, ephemeral).
        self._quiztest_sessions: dict[int, Any] = {}
        # Параллельных load_vote_pool не больше двух — тяжёлый
        # library scan не должен класться на игру.
        self._build_sem = asyncio.Semaphore(2)
        self._sweep_task: asyncio.Task | None = None

    async def cog_load(self) -> None:
        self._sweep_task = asyncio.create_task(self._sweep_loop())

    async def cog_unload(self) -> None:
        if self._sweep_task is not None:
            self._sweep_task.cancel()

    async def _sweep_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(120)
                QTP.sweep_expired_sessions(self)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("quiztest sweep failed")

    # -- plumbing ----------------------------------------------------

    # Зарегистрированное имя cog'а — get_cog ищет по __cog_name__
    # (== имени класса), а НЕ по команде "/quiz".
    _QUIZ_COG_NAME = "QuizTimeCog"

    def _quiztest_host(self) -> tuple[Any | None, str | None]:
        """(host, None) или (None, reason) — reason различает
        диагностику: ``quiz_cog_missing`` / ``v2_api_missing`` /
        ``host_init_failed`` / ``feature_disabled`` /
        ``host_unavailable``."""
        qt = self.bot.get_cog(self._QUIZ_COG_NAME)
        if qt is None:
            logger.error("qt3test: %s not registered",
                         self._QUIZ_COG_NAME)
            return None, "quiz_cog_missing"
        v2_fn = getattr(qt, "_v2", None)
        if v2_fn is None:
            logger.error("qt3test: %s has no _v2()",
                         self._QUIZ_COG_NAME)
            return None, "v2_api_missing"
        try:
            host = v2_fn()
        except Exception:
            logger.exception("qt3test host resolve failed")
            return None, "host_init_failed"
        if host is None:
            # _v2() вернул None — отличаем выключенный feature flag
            # от недоступности модулей/инициализации.
            try:
                from config import quiz_time_v2_enabled
                if not quiz_time_v2_enabled():
                    return None, "feature_disabled"
            except Exception:
                logger.debug("qt3test flag probe failed",
                             exc_info=True)
            return None, "host_unavailable"
        return host, None

    async def _resolve_pack_ids(self, interaction: discord.Interaction,
                                raw: str) -> list[int] | None:
        qt = self.bot.get_cog(self._QUIZ_COG_NAME)
        if qt is not None and hasattr(qt, "_resolve_pack_ids"):
            return await qt._resolve_pack_ids(
                int(interaction.guild_id), raw)
        return None

    # -- command -----------------------------------------------------

    @quiztest.command(name="start",
                      description="Эфемерное превью вопросов (read-only)")
    @app_commands.guild_only()
    @app_commands.describe(
        count="Сколько вопросов (1–50, по умолчанию 10)",
        category="Категория, напр. 'Аниме' или 'Мемы'",
        topic="Тема/топик, напр. 'аниме по кадру'",
        pack="Пак: 'approved', 'all' или ID через запятую",
        collection="Имя review-коллекции",
        mode="random — весь library; vote — превью poll UI; "
             "custom — фильтры выше")
    @app_commands.choices(mode=[
        app_commands.Choice(name="random", value="random"),
        app_commands.Choice(name="vote", value="vote"),
        app_commands.Choice(name="custom", value="custom"),
    ])
    async def quiztest_start(
            self, interaction: discord.Interaction,
            count: int = 10,
            category: str = "",
            topic: str = "",
            pack: str = "approved",
            collection: str = "",
            mode: str = "random") -> None:
        if not QTP._is_owner_or_admin(interaction):
            await interaction.response.send_message(
                "⛔ /quiztest доступен только владельцу и "
                "администраторам.", ephemeral=True)
            return
        host, host_err = self._quiztest_host()
        if host is None:
            msg = {
                "quiz_cog_missing":
                    "QuizTime cog не загружен — V2 host недоступен.",
                "feature_disabled":
                    "Quiz Time V2 недоступен (feature flag).",
                "host_init_failed":
                    "Quiz Time V2 host не инициализирован — "
                    "смотрите логи.",
                "v2_api_missing":
                    "QuizTimeCog не предоставляет V2 API.",
                "host_unavailable":
                    "Quiz Time V2 host недоступен — смотрите логи.",
            }.get(host_err, "Quiz Time V2 недоступен.")
            await interaction.response.send_message(msg,
                                                    ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            QTP.sweep_expired_sessions(self)
            if (len(self._quiztest_sessions)
                    >= QTP.MAX_GLOBAL_SESSIONS):
                await interaction.followup.send(
                    "Слишком много активных превью — закройте "
                    "старые (/quiztest start → Закрыть).",
                    ephemeral=True)
                return
            pack_ids = await self._resolve_pack_ids(interaction, pack)
            if pack_ids is None:
                await interaction.followup.send(
                    "Не удалось разрешить пакеты.", ephemeral=True)
                return
            if not pack_ids:
                await interaction.followup.send(
                    "Нет пакетов для превью.", ephemeral=True)
                return
            async with self._build_sem:
                state = await QTP.build_snapshot(
                    host, owner_id=int(interaction.user.id),
                    guild_id=int(interaction.guild_id),
                    channel_id=int(interaction.channel_id or 0),
                    count=count, category=category, topic=topic,
                    pack_ids=pack_ids, collection=collection,
                    mode=mode)
            if not state.items:
                desc = ", ".join(
                    x for x in (
                        f"категория: {category}" if category else "",
                        f"тема: {topic}" if topic else "",
                        f"коллекция: {collection}" if collection else "",
                    ) if x)
                await interaction.followup.send(
                    "Под фильтры"
                    + (f" ({desc})" if desc else "")
                    + " не попало ни одного доступного вопроса.",
                    ephemeral=True)
                return
            # Один активный preview на пользователя.
            self._quiztest_sessions[int(interaction.user.id)] = state
            poll_text = (QTP.vote_preview_text(state)
                         if mode == "vote" else "")
            await QTP.send_initial(
                interaction, state, host=host, poll_text=poll_text)
        except Exception:
            logger.exception("quiztest start failed")
            try:
                await interaction.followup.send(
                    "Ошибка построения превью — смотрите логи.",
                    ephemeral=True)
            except Exception:
                pass

    # -- interactions ------------------------------------------------

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction
                             ) -> None:
        """``qt3test:{owner}:{action}:{idx}`` — кнопки превью.
        Авторизация проверяется на КАЖДОЕ нажатие."""
        try:
            data = getattr(interaction, "data", None) or {}
            cid = data.get("custom_id", "") if isinstance(data, dict) \
                else ""
            cid = str(cid)
            if not cid.startswith(QTP.PREVIEW_PREFIX):
                return
            parts = cid.split(":")
            if len(parts) < 4:
                return
            owner_id = int(parts[1])
            action = parts[2]
            idx = int(parts[3]) if parts[3].isdigit() else 0
            await QTP.handle_preview_interaction(
                self, interaction, action=action,
                owner_id=owner_id, idx=idx)
        except Exception:
            logger.exception("quiztest on_interaction failed")


async def setup(bot: Any) -> None:
    await bot.add_cog(QuizTestCog(bot))
