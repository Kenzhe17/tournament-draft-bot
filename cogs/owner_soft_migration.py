"""Explicit owner-only migration command. Never apply on bot startup."""
from __future__ import annotations

import json
import logging
import math
import os

import discord
from discord import app_commands
from discord.ext import commands

from config import BOT_OWNER_ID
from services import owner_soft_install as install
from services.settings_service import settings_service
from storage.db import get_pool

log = logging.getLogger(__name__)


class OwnerSoftMigration(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_ready(self):
        # Read only: restore persisted emoji map after restart, never provision.
        if self.bot.get_guild(install.GUILD_ID) is None:
            return
        try:
            mapping = await settings_service.get(install.GUILD_ID, "discord.asset_emoji_map")
            install.apply_emoji_map(mapping)
            from services.owner_ui_audit import compare_paths, process_paths
            audit = compare_paths(process_paths(self.bot, self.bot.get_guild(install.GUILD_ID)))
            log.info("Soft command audit missing_required=%s additional_paths=%s",
                     audit["missing_required"], audit["additional_paths"])
        except Exception:
            log.exception("Soft emoji binding restore failed")

    @app_commands.command(name="softinstall", description="Миграция Soft — только владелец бота")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.choices(phase=[
        app_commands.Choice(name="Статус", value="status"),
        app_commands.Choice(name="Аудит всех функций", value="audit"),
        app_commands.Choice(name="Резервная копия", value="backup"),
        app_commands.Choice(name="Категории и каналы", value="layout"),
        app_commands.Choice(name="Проверка карточек", value="verify"),
        app_commands.Choice(name="Все безопасные этапы", value="all"),
        app_commands.Choice(name="Эмодзи", value="emojis"),
        app_commands.Choice(name="Роли", value="roles"),
        app_commands.Choice(name="Новые каналы и настройки", value="channels"),
        app_commands.Choice(name="Публикация карточек", value="cards"),
        app_commands.Choice(name="Финальное оформление", value="polish"),
        app_commands.Choice(name="Приветствие", value="welcome"),
        app_commands.Choice(name="Обновление дизайна карточек", value="ui"),
        app_commands.Choice(name="Переиздание карточек (новые ID)", value="reissue"),
    ])
    @app_commands.describe(social_channel="Готовый канал социальное (только этап каналов)",
                           bot_channel="Готовый канал боты (только этап каналов)",
                           rules_channel="Существующий канал правил (этап карточек)",
                           ticket_category="Категория тикетов",
                           ticket_log="Закрытый архив тикетов",
                           ticket_staff="Роль поддержки тикетов")
    async def softinstall(self, interaction: discord.Interaction, phase: str,
                          confirmation: str = "",
                          social_channel: discord.TextChannel | None = None,
                          bot_channel: discord.TextChannel | None = None,
                          rules_channel: discord.TextChannel | None = None,
                          ticket_category: discord.CategoryChannel | None = None,
                          ticket_log: discord.TextChannel | None = None,
                          ticket_staff: discord.Role | None = None):
        if (not BOT_OWNER_ID or interaction.user.id != BOT_OWNER_ID
                or interaction.guild_id != install.GUILD_ID):
            await interaction.response.send_message("Недоступно.", ephemeral=True)
            return
        if phase not in ("status", "verify", "audit") and os.getenv("SOFT_INSTALL_ENABLED", "") != "1":
            await interaction.response.send_message("Миграция закрыта релизным гейтом.", ephemeral=True)
            return
        if phase not in ("status", "verify", "audit") and confirmation != "SOFT-20261207":
            await interaction.response.send_message(
                "Для явного запуска укажи SOFT-20261207. Удаление не выполняется.",
                ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            install.require_guild(interaction.guild)
            if social_channel is not None or bot_channel is not None:
                if phase != "channels":
                    raise install.InstallBlocked("Указывай каналы только на этапе Новые каналы и настройки.")
                install.validate_manual_channel_ids(
                    social_channel.id if social_channel else None,
                    bot_channel.id if bot_channel else None)
            if any(x is not None for x in (rules_channel, ticket_category, ticket_log, ticket_staff)) and phase != "cards":
                raise install.InstallBlocked("Настройки правил и тикетов указываются только на этапе карточек.")
            if phase == "audit":
                import io
                from services.owner_ui_audit import build_report
                report = await build_report(self.bot, interaction.guild)
                data = json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8")
                missing = report["process"]["missing_required"]
                log.info("Soft function audit required_missing=%s panels=%s",
                         missing, {k: v["status"] for k, v in report["panels"].items()})
                await interaction.followup.send(
                    f"Проверено путей исходного реестра : {report['reference_paths']}. "
                    f"Не найдено обязательных путей в процессе : {len(missing)}. "
                    "Подробный отчёт — во вложении. Проверка не изменяет данные.",
                    file=discord.File(io.BytesIO(data), filename="riz3-function-audit.json"),
                    ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                return
            if phase not in ("status", "verify", "audit") and {g.id for g in self.bot.guilds} != {install.GUILD_ID}:
                if os.getenv("SOFT_INSTALL_ALLOW_SHARED_SETTINGS", "") != "1":
                    raise install.InstallBlocked("Общие настройки бота: требуется явное разрешение владельца.")
                log.warning("Soft install owner opted into shared settings; Discord writes restricted to guild=%s", install.GUILD_ID)
            if phase in ("all", "roles", "layout", "channels", "cards", "polish", "ui", "reissue"):
                await install.require_no_active_tournaments(interaction.guild)
            pool = await get_pool()
            async with pool.acquire() as conn:
                if phase == "status":
                    journal = install.Journal(conn, install.GUILD_ID)
                    await journal.install()
                    rows = await journal.status()
                    done = sum(r["state"] == "done" for r in rows)
                    pending = [r["step"] for r in rows if r["state"] != "done"]
                    summary = (f"Подтверждено операций: {done}. "
                               f"Не завершены: {', '.join(pending) or 'нет'}.")
                    for row in rows:
                        value = row["result"]
                        if isinstance(value, str):
                            value = json.loads(value)
                        if row["state"] == "intent" and isinstance(value, dict):
                            until = value.get("_not_sent_until")
                            if isinstance(until, (int, float)) and math.isfinite(until) and 0 < until < 253402300800:
                                summary += f"\n{row['step']}: <t:{math.ceil(until)}:F> (<t:{math.ceil(until)}:R>)."
                    await interaction.followup.send(summary[:1900], ephemeral=True,
                        allowed_mentions=discord.AllowedMentions.none())
                    return
                # Dedicated session lock across journal and Discord operations.
                locked = await conn.fetchval("SELECT pg_try_advisory_lock($1::bigint)", install.GUILD_ID)
                if not locked:
                    raise install.InstallBlocked("Другой этап миграции уже выполняется.")
                try:
                    journal = install.Journal(conn, install.GUILD_ID)
                    await journal.install()
                    if phase not in ("status", "verify", "backup", "all") and not await journal.completed("backup:metadata"):
                        raise install.InstallBlocked("Сначала обязательная резервная копия.")
                    if phase == "status":
                        rows = await journal.status()
                        summary = "\n".join(f"{r['step']}: {r['state']}" for r in rows) or "Нет выполненных этапов."
                    elif phase == "backup":
                        summary = str(await install.backup_metadata(interaction.guild, journal))
                    elif phase == "layout":
                        summary = str(await install.apply_layout(interaction.guild, journal))
                    elif phase == "verify":
                        summary = str(await install.verify_all_cards(self.bot, interaction.guild, journal))
                    elif phase == "all":
                        guild = interaction.guild
                        actor = interaction.user.id
                        await install.backup_metadata(guild, journal)
                        emojis = await install.upload_emojis(guild, journal)
                        roles = await install.install_roles(guild, journal, actor)
                        await install.require_no_active_tournaments(guild)
                        layout = await install.apply_layout(guild, journal)
                        await install.prepare_channels(guild, journal, actor)
                        cards = await install.publish_cards(self.bot, guild, journal)
                        await install.verify_all_cards(self.bot, guild, journal)
                        summary = (f"Эмодзи: {len(emojis)}; роли: {len(roles)}; "
                                   f"карточки: {len(cards)}. Пропущенные ID: {layout['skipped_ids']}. "
                                   "Удаление и E2E остаются отдельным гейтом.")
                    elif phase == "emojis":
                        mapping = await install.upload_emojis(interaction.guild, journal)
                        summary = f"Подтверждено эмодзи: {len(mapping)}"
                    elif phase == "roles":
                        mapping = await install.install_roles(interaction.guild, journal, interaction.user.id)
                        summary = f"Подтверждено ролей: {len(mapping)}. Старые административные роли не изменены."
                    elif phase == "channels":
                        ids = await install.prepare_channels(
                            interaction.guild, journal, interaction.user.id,
                            social_channel_id=social_channel.id if social_channel else None,
                            bot_channel_id=bot_channel.id if bot_channel else None)
                        summary = "\n".join(f"{k}: <#{v}>" for k, v in ids.items())
                    elif phase == "ui":
                        summary = str(await install.refresh_soft_ui(
                            self.bot, interaction.guild, journal, interaction.user.id))
                    elif phase == "reissue":
                        summary = str(await install.reissue_panels(
                            self.bot, interaction.guild, journal))
                    elif phase == "welcome":
                        summary = str(await install.configure_soft_welcome(
                            interaction.guild, interaction.user.id))
                    elif phase == "polish":
                        summary = str(await install.final_polish(
                            self.bot, interaction.guild, journal, interaction.user.id))
                    elif phase == "cards":
                        await install.configure_card_inputs(
                            self.bot, interaction.guild, interaction.user.id,
                            rules_channel=rules_channel, ticket_category=ticket_category,
                            ticket_log=ticket_log, ticket_staff=ticket_staff)
                        result = await install.publish_cards(self.bot, interaction.guild, journal)
                        summary = "\n".join(f"{k}: {v['id']}" for k, v in result.items())
                    else:
                        raise install.InstallBlocked("Неизвестный этап.")
                finally:
                    await conn.execute("SELECT pg_advisory_unlock($1::bigint)", install.GUILD_ID)
            log.info("Soft install phase %s completed: %s", phase, summary)
            if not interaction.is_expired():
                await interaction.followup.send(summary[:1900], ephemeral=True,
                                               allowed_mentions=discord.AllowedMentions.none())
        except install.InstallBlocked as exc:
            log.warning("Soft install phase %s blocked: %s", phase, exc)
            if not interaction.is_expired():
                await interaction.followup.send(str(exc)[:1900], ephemeral=True,
                                               allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            log.exception("Soft install phase failed: %s", phase)
            if not interaction.is_expired():
                await interaction.followup.send(
                    "Этап остановлен. Проверь журнал и логи; не повторяй неопределённые операции.",
                    ephemeral=True)


async def setup(bot):
    await bot.add_cog(OwnerSoftMigration(bot))
