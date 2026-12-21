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
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import DATABASE_URL
from services import channel_routing, d8_panels, ratings_board
from storage import ui_bindings_store

logger = logging.getLogger(__name__)

DB_ENABLED = bool(DATABASE_URL)

_FLUSH_SECONDS = 60
# Автообновление карточек рейтингов: свежие данные + сброс на 1-ю
# страницу (publish_panel пересобирает view с page=0).
_RATINGS_REFRESH_SECONDS = 600
_RATINGS_SLOTS = ("ratings_voice", "ratings_msgs", "ratings_elo")

# Иконки Files Card — кастомные эмодзи гильдии; бот дозаливает
# недостающие при старте, чтобы не делать это вручную.
_FILE_ICON_EMOJI: tuple[tuple[str, str], ...] = (
    ("file_ff", "ff.png"),
    ("file_bsc", "bs_cleaner.png"),
    ("file_msi", "msi.png"),
    ("file_win", "windows.png"),
)
_FILE_ICON_DIR = (
    Path(__file__).resolve().parent.parent
    / "assets" / "panels" / "file_icons")


class D8PanelsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # (guild_id, day) -> {user_id: count} — накопитель до flush
        self._pending: dict[tuple[int, object], dict[int, int]] = defaultdict(
            lambda: defaultdict(int))
        # guild_id -> уже проверяли эмодзи Files Card
        self._file_emoji_guilds: set[int] = set()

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
            self.bot.add_dynamic_items(ratings_board.RatingPageButton)
        except Exception:  # noqa: BLE001
            logger.warning("rating dynamic items registration failed",
                           exc_info=True)
        # I8.8 — persistent селекты панели ролей (color/boost/
        # notif/gender) + кнопки «Очистить», stateless custom_id
        # rz3:roles:{gid}:{kind}[:clear].
        try:
            from services.role_selects import RoleClearButton, RoleSelectItem
            self.bot.add_dynamic_items(RoleSelectItem, RoleClearButton)
        except Exception:  # noqa: BLE001
            logger.warning("role select dynamic items failed",
                           exc_info=True)
        # Приватные кнопки hub-панелей (rz3:hub:v2:*) — persistent
        # DynamicItem: привязка проверяется по ui_panel_bindings.
        try:
            from services.social_private_hub import HubPrivateButton
            self.bot.add_dynamic_items(HubPrivateButton)
        except Exception:  # noqa: BLE001
            logger.warning("hub private button dynamic items failed",
                           exc_info=True)
        for guild in self.bot.guilds:
            await self._register_guild_views(guild)
        if DB_ENABLED:
            self._msg_flush_loop.start()
        self._ratings_refresh_loop.start()

    async def cog_unload(self) -> None:
        self._msg_flush_loop.cancel()
        self._ratings_refresh_loop.cancel()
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
            try:
                if slot == d8_panels.ORG_SLOT:
                    view = await d8_panels.org_panel_view_for_binding(
                        guild, binding.channel_id)
                    self.bot.add_view(view)
                elif slot in ("info", "roles"):
                    view, _reason = await d8_panels.build_slot_view(
                        slot, guild, binding.channel_id)
                    if view is not None:
                        self.bot.add_view(view)
                # ratings_* — диспетчер через RatingPageButton
            except Exception:  # noqa: BLE001
                logger.warning("panel view registration failed "
                               "guild=%s slot=%s", guild.id, slot,
                               exc_info=True)

    @tasks.loop(seconds=_RATINGS_REFRESH_SECONDS)
    async def _ratings_refresh_loop(self) -> None:
        """Раз в 10 минут актуализировать карточки voice/msgs рейтингов.

        publish_panel редактирует существующее сообщение на месте
        (иллюстрации уже приложены — дополняет только недостающие),
        CAS-привязка и репаблиш при потере сообщения сохраняются.
        """
        for guild in self.bot.guilds:
            for slot in _RATINGS_SLOTS:
                try:
                    status = await d8_panels.publish_panel(
                        self.bot, guild, slot)
                    if status not in ("updated", "not_publishable",
                                      "no_channel", "unknown_slot"):
                        logger.info(
                            "ratings refresh slot=%s guild=%s -> %s",
                            slot, guild.id, status)
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "ratings refresh failed slot=%s guild=%s",
                        slot, guild.id)

    @_ratings_refresh_loop.before_loop
    async def _before_ratings_refresh(self) -> None:
        await self.bot.wait_until_ready()

    # ---------------------------------------------------------- commands

    @app_commands.command(
        name="d8panel",
        description="Опубликовать/обновить каноническую D8-панель",
    )
    @app_commands.describe(panel="Какая панель")
    @app_commands.choices(panel=[
        app_commands.Choice(name=s, value=s)
        for s in d8_panels.ALL_SLOTS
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
            status = await d8_panels.publish_panel(
                self.bot, interaction.guild, panel)
        except Exception:  # noqa: BLE001
            logger.exception("d8 panel publish failed slot=%s", panel)
            status = "error"
        await interaction.followup.send(
            f"D8 panel [{panel}]: {status}",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    # ------------------------------------- Files Card emoji ensure

    async def _ensure_file_emojis(self, guild: discord.Guild) -> None:
        """Дозаливка иконок Files Card как emoji гильдии (один раз на guild).

        Идемпотентно: существующие имена пропускаются. Без права
        manage_emojis или при лимите слотов — только warning в лог,
        карточка и так работает без иконок (fail-safe).
        """
        if guild.id in self._file_emoji_guilds:
            return
        self._file_emoji_guilds.add(guild.id)
        me = guild.me
        if me is None or not me.guild_permissions.manage_emojis:
            return
        try:
            existing = {e.name for e in guild.emojis}
        except Exception:  # noqa: BLE001
            existing = set()
        for name, fname in _FILE_ICON_EMOJI:
            if name in existing:
                continue
            path = _FILE_ICON_DIR / fname
            if not path.exists():
                continue
            try:
                await guild.create_custom_emoji(
                    name=name, image=path.read_bytes())
                logger.info("file card emoji %s uploaded (guild %s)",
                            name, guild.id)
            except discord.Forbidden:
                logger.warning(
                    "manage_emojis lost in guild %s", guild.id)
                break
            except Exception:  # noqa: BLE001
                logger.warning("file card emoji %s upload failed "
                               "(guild %s)", name, guild.id, exc_info=True)

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        for guild in self.bot.guilds:
            try:
                await self._ensure_file_emojis(guild)
            except Exception:  # noqa: BLE001
                logger.warning("file emoji ensure failed", exc_info=True)

    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild) -> None:
        try:
            await self._ensure_file_emojis(guild)
        except Exception:  # noqa: BLE001
            logger.warning("file emoji ensure failed", exc_info=True)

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
