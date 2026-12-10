"""D8 постоянные панели: publisher-команды и persistent dispatcher.

Слоты — services/d8_panels.PANEL_BUILDERS. Публикация только по
явной админ-команде /d8panel; при старте — регистрация persistent
views по активным привязкам ui_panel_bindings, без авто-отправки.

Также здесь — счётчик сообщений для рейтинговой карточки
(panel_message_daily): батчинг в памяти, flush раз в минуту.
"""

from __future__ import annotations

import logging
from collections import defaultdict

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import DATABASE_URL
from services import channel_routing, d8_panels, ratings_board
from storage import ui_bindings_store

logger = logging.getLogger(__name__)

DB_ENABLED = bool(DATABASE_URL)

_FLUSH_SECONDS = 60


class D8PanelsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # Prevent duplicate persistent-view registrations on repeated READY.
        # A new binding generation/message gets a distinct registration key.
        self._registered_view_bindings: set[tuple[int, str, int, int]] = set()
        # (guild_id, day) -> {user_id: count} — накопитель до flush
        self._pending: dict[tuple[int, object], dict[int, int]] = defaultdict(
            lambda: defaultdict(int))

    # ---------------------------------------------------------- lifecycle

    async def cog_load(self) -> None:
        try:
            await ui_bindings_store.install_schema()
        except Exception:  # noqa: BLE001
            logger.warning("ui_panel_bindings schema install failed",
                           exc_info=True)
        # Persistent пагинация рейтингов — один глобальный
        # DynamicItem-шаблон на все guild/сообщения.
        try:
            self.bot.add_dynamic_items(
                ratings_board.RatingPageButton,
                ratings_board.RatingInfoButton,
            )
        except Exception:  # noqa: BLE001
            logger.warning("rating dynamic items registration failed",
                           exc_info=True)
        # I8.8 — persistent селекты панели ролей (color/boost/
        # notif/gender), stateless custom_id rz3:roles:{gid}:{kind}.
        try:
            from services.role_selects import RoleSelectItem
            self.bot.add_dynamic_items(RoleSelectItem)
        except Exception:  # noqa: BLE001
            logger.warning("role select dynamic items failed",
                           exc_info=True)
        for guild in self.bot.guilds:
            await self._register_guild_views(guild)
        if DB_ENABLED:
            self._msg_flush_loop.start()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Restore bound D8 views after the gateway has populated guilds.

        cog_load runs from setup_hook before the first READY event, when
        bot.guilds may be empty. Repeating this on reconnect is safe because
        each active binding generation/message is registered at most once.
        """
        for guild in self.bot.guilds:
            await self._register_guild_views(guild)

    async def cog_unload(self) -> None:
        self._msg_flush_loop.cancel()
        # Не терять накопленное за последнюю минуту при остановке.
        try:
            await self._flush_messages()
        except Exception:  # noqa: BLE001
            logger.warning("final message stats flush failed",
                           exc_info=True)

    async def _register_guild_views(self, guild: discord.Guild) -> None:
        """Persistent views для активных привязок слотов D8.

        Для hub/info/roles — свежий view с теми же custom_id;
        для org — OrgPanelView (state из org_slot.json); для
        ratings — ничего (пагинация через глобальный DynamicItem).
        """
        for slot in d8_panels.ALL_SLOTS:
            try:
                binding = await ui_bindings_store.get(guild.id, slot)
            except Exception:  # noqa: BLE001
                logger.warning("binding lookup failed guild=%s slot=%s",
                               guild.id, slot)
                continue
            if not (binding and binding.active):
                continue
            key = (
                int(guild.id), str(slot),
                int(getattr(binding, "generation", 0) or 0),
                int(getattr(binding, "message_id", 0) or 0),
            )
            if key in self._registered_view_bindings:
                continue
            try:
                registered = False
                if slot == d8_panels.ORG_SLOT:
                    view = await d8_panels.org_panel_view_for_binding(
                        guild, binding.channel_id)
                    self.bot.add_view(view)
                    registered = True
                elif slot in (
                    "info", "roles", "profile_hub", "shop_hub",
                    "ticket_hub",
                ):
                    view, _reason = await d8_panels.build_slot_view(
                        slot, guild, binding.channel_id)
                    if view is not None:
                        self.bot.add_view(view)
                        registered = True
                # ticket_panel — dispatcher регистрирует
                # cogs.social_tickets.ensure_service (service.register()),
                # отдельный add_view не нужен.
                # ratings_* — диспетчер через RatingPageButton
                if registered:
                    self._registered_view_bindings.add(key)
            except Exception:  # noqa: BLE001
                logger.warning("panel view registration failed "
                               "guild=%s slot=%s", guild.id, slot,
                               exc_info=True)

    # ---------------------------------------------------------- commands

    @app_commands.command(
        name="d8panel",
        description="Опубликовать/обновить каноническую D8-панель",
    )
    @app_commands.describe(panel="Какая панель")
    @app_commands.choices(panel=[
        *[
            app_commands.Choice(name=s, value=s)
            for s in d8_panels.ALL_SLOTS
        ],
        app_commands.Choice(
            name="боты · пересоздать три карточки", value="bots"),
    ])
    @app_commands.default_permissions(administrator=True)
    async def d8panel(
        self, interaction: discord.Interaction, panel: str
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Только на сервере.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if panel == "bots":
                status = await d8_panels.publish_bots_bundle(
                    self.bot, interaction.guild)
            else:
                status = await d8_panels.publish_panel(
                    self.bot, interaction.guild, panel)
        except Exception:  # noqa: BLE001
            logger.exception("d8 panel publish failed slot=%s", panel)
            status = "error"
        if panel == "ticket_panel" and status in ("published", "updated"):
            # Карточка опубликована — активируем TicketService,
            # если guild-конфигурация полная (иначе no-op).
            try:
                from cogs.social_tickets import ensure_service
                await ensure_service(self.bot, interaction.guild)
            except Exception:  # noqa: BLE001
                logger.warning("ticket service ensure failed",
                               exc_info=True)
        await interaction.followup.send(
            f"D8 panel [{panel}]: {status}",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    # ------------------------------------------------- message counter

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Реальный счётчик сообщений для рейтинга (батчится, flush/мин).

        Только обычные сообщения участников: без ботов, вебхуков,
        системных типов и слэш/префиксных команд.
        """
        if not DB_ENABLED:
            return
        if message.author.bot or message.webhook_id \
                or not message.guild:
            return
        mtype = getattr(message, "type", None)
        allowed = {discord.MessageType.default}
        reply_type = getattr(discord.MessageType, "reply", None)
        if reply_type is not None:
            allowed.add(reply_type)
        if mtype not in allowed:
            return
        if (message.content or "").startswith(("!", "/")):
            return
        from services.banner import activity as act
        day = act.today_almaty()
        key = (message.guild.id, day)
        self._pending[key][message.author.id] += 1

    @tasks.loop(seconds=_FLUSH_SECONDS)
    async def _msg_flush_loop(self) -> None:
        await self._flush_messages()

    @_msg_flush_loop.before_loop
    async def _before_flush(self) -> None:
        await self.bot.wait_until_ready()

    async def _flush_messages(self) -> None:
        pending, self._pending = self._pending, defaultdict(
            lambda: defaultdict(int))
        if not pending:
            return
        from storage.message_activity_store import message_activity_store
        for (gid, day), counts in pending.items():
            try:
                await message_activity_store.add_batch(
                    gid, day, list(counts.items()))
            except Exception:  # noqa: BLE001
                logger.exception("message stats flush failed guild=%s",
                                 gid)
                # Возвращаем счётчики в pending — следующий flush
                # повторит запись, иначе сообщения потеряются.
                target = self._pending[(gid, day)]
                for uid, c in counts.items():
                    target[uid] += c


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(D8PanelsCog(bot))
