"""Cog: r!z3 AI — ИИ-собеседник по mention/reply."""

from __future__ import annotations

import logging

from discord.ext import commands

from ai_chat.chain import build_provider_chain
from ai_chat.config import AIChatConfig
from ai_chat.handler import AIChatHandler
from ai_chat.memory_engine import MemoryEngine
from ai_chat.proactive import ProactiveEngine
from ai_chat.rate_limiter import AIRateLimiter
from storage.ai_memory_store import AIMemoryStore

logger = logging.getLogger(__name__)


class AIChatCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.config = AIChatConfig.from_env()
        self.provider = build_provider_chain(self.config)
        self.limiter = AIRateLimiter(
            user_cooldown=self.config.user_cooldown,
            server_cooldown=self.config.server_cooldown,
            max_concurrent=self.config.max_concurrent,
            duplicate_window=self.config.duplicate_window,
            daily_limit=self.config.daily_limit,
        )
        memory_store = AIMemoryStore(
            self.config.memory_file or None
        )
        self.memory = MemoryEngine(
            memory_store,
            self.provider,
            enabled=self.config.memory_enabled,
            extract_every=self.config.memory_extract_every,
        )
        self.proactive = ProactiveEngine(
            memory_store,
            self.memory,
            self.provider,
            bot,
            enabled=self.config.proactive_enabled
            and self.config.memory_enabled,
            tick_interval=self.config.proactive_interval,
            chance=self.config.proactive_chance,
            quiet_start=self.config.proactive_quiet_start,
            quiet_end=self.config.proactive_quiet_end,
            tz_name=self.config.proactive_tz,
            idle_min=self.config.proactive_idle_min,
            user_idle=self.config.proactive_user_idle,
        )
        self._proactive_task = None
        self.handler = AIChatHandler(
            bot, self.config, self.provider, self.limiter,
            memory_engine=self.memory,
            proactive=self.proactive,
        )
        if not self.config.enabled:
            logger.info("AI Chat disabled (AI_ENABLED=false)")
        elif self.provider is None:
            logger.warning(
                "AI Chat enabled but provider unavailable "
                "(missing AI_API_KEY or unsupported AI_PROVIDER=%r)",
                self.config.provider,
            )
        else:
            slots = getattr(self.provider, "slots", None)
            if slots is not None:
                logger.info(
                    "AI Chat enabled chain slots=%d daily_limit=%s",
                    len(slots),
                    self.config.global_daily_limit or "inf",
                )
            else:
                logger.info(
                    "AI Chat enabled provider=%s model=%s",
                    self.config.provider,
                    self.config.model,
                )

    async def cog_load(self) -> None:
        try:
            backend = await self.memory.init()
            logger.info("AI memory backend: %s", backend)
        except Exception:
            logger.warning("AI memory init failed", exc_info=True)
        if self.proactive.enabled:
            import asyncio
            self._proactive_task = asyncio.create_task(
                self.proactive.run_loop()
            )
            logger.info(
                "AI proactive outreach enabled interval=%ss chance=%s",
                self.config.proactive_interval,
                self.config.proactive_chance,
            )

    @commands.Cog.listener()
    async def on_message(self, message) -> None:
        try:
            await self.handler.handle_message(message)
        except Exception:
            logger.exception("AI Chat on_message failed")

    async def cog_unload(self) -> None:
        if self._proactive_task is not None:
            self._proactive_task.cancel()
            self._proactive_task = None
        if self.provider is not None:
            await self.provider.close()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AIChatCog(bot))
