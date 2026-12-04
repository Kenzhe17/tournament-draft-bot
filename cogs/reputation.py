"""Cog Reputation System 2.0: команды аналитики + отслеживание
приглашений и бустов.

- /reputation profile|history|stats — аналитика REP (Components V2).
- /invites — статистика приглашений пользователя.
- /rep — реализован в cogs/tournament.py через services.reputation.
- on_member_join — атрибуция приглашения и кандидат на +5 REP.
- on_member_update — обнаружение старта/остановки буста.
- Фоновый sweep подтверждает награды (72ч / 7 дней).
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from config import REP_INVITE_AMOUNT
from cogs.groups import bind_commands, reputation_group, tag_group
from services import reputation as rep_svc
from services import rep_log
from storage.player_stats_store import player_stats_store
from storage.reputation_store import (
    SRC_ADMIN,
    SRC_BOOST,
    SRC_INVITE,
    SRC_MANUAL,
    SRC_SERVER_TAG,
    reputation_store,
)
from utils.design import colors
from utils.design.layouts import DesignView
from services.social.cards import (
    cooldown_card, em, ecomp, error_card, status_card, system_card,
    utility_card,
)
from utils.permissions import is_bot_owner

if TYPE_CHECKING:
    from bot import TournamentBot

logger = logging.getLogger(__name__)

_SWEEP_INTERVAL = 60  # секунд
# P8: кэш инвайтов обновляется не на каждом sweep, а раз в
# _INVITE_REFRESH_EVERY проходов. Обоснование: invite.uses и
# vanity.uses меняются ТОЛЬКО при входе участника, а
# record_member_join сам обновляет кэш после обработки входа
# (и инвайт create/delete тоже обновляют его через события).
# Периодический рефреш — лишь страховка от неудачного обновления
# кэша после join. Увеличение окна до 5 минут не влияет на
# задержку выдачи REP (process_due_invites идёт каждый sweep),
# а худший случай — «ambiguous» атрибуция → reject, а не
# неверное начисление.
_INVITE_REFRESH_EVERY = int(
    os.getenv("REP_INVITE_REFRESH_SWEEPS", "5") or 5
)  # раз в N sweep'ов (default 5 минут)

_SOURCE_TITLES = {
    SRC_MANUAL: "через /rep",
    SRC_INVITE: "приглашение",
    SRC_BOOST: "буст сервера",
    SRC_SERVER_TAG: "серверный тег",
    SRC_ADMIN: "корректировка (админ)",
}


_ACCENT_TONE = {
    colors.ERROR: "error",
    colors.SUCCESS: "success",
    colors.WARNING: "warning",
    colors.INFO: "info",
}


def _card(title: str, lines: list[str], accent: int = colors.NEUTRAL):
    """System-family карточка для служебных/админ-ответов."""
    return system_card(
        title=title,
        body="\n".join(lines),
        tone=_ACCENT_TONE.get(accent, "info"),
    )


def _invite_link_text(url: str) -> str:
    return (
        f"{em('invite')} **Твоя пригласительная ссылка**\n"
        f"{url}\n\n"
        "Приглашай друзей в r!z3 и получай +5 REP за каждого "
        "подтверждённого участника.\n"
        "Проверка приглашения: 72 часа.\n"
        "Ссылка постоянная и не меняется при повторном нажатии."
    )


async def _send_invite_link(interaction: discord.Interaction, url: str) -> None:
    await interaction.followup.send(
        view=utility_card(
            title="Пригласительная ссылка", body=_invite_link_text(url),
        ),
        ephemeral=True,
    )


async def _verify_invite_alive(client, guild_id: int, code: str):
    """Проверить, что инвайт ещё существует и принадлежит guild."""
    try:
        inv = await client.fetch_invite(f"https://discord.gg/{code}")
    except discord.NotFound:
        return None
    except Exception as exc:
        logger.warning("invite verify failed for %s: %s", code, exc)
        return None
    g = getattr(inv, "guild", None)
    if g is None or int(getattr(g, "id", 0)) != int(guild_id):
        return None
    return inv


async def _on_my_invite_click(interaction: discord.Interaction) -> None:
    """«Моя ссылка» — единственная постоянная персональная ссылка.

    rep_user_invites: PK (guild_id, user_id) — одна ссылка на игрока.
    claim_user_invite резервирует слот в PG до вызова Discord API —
    конкурентные нажатия/процессы не создадут дубликаты.
    """
    await interaction.response.defer(ephemeral=True)
    guild_id = interaction.guild_id
    user_id = interaction.user.id
    channel = interaction.channel

    async def _reply_existing(code: str) -> bool:
        inv = await _verify_invite_alive(interaction.client, guild_id, code)
        if inv is None:
            return False
        await _send_invite_link(interaction, inv.url)
        return True

    # 1. Действующая ссылка?
    row = await reputation_store.get_user_invite(guild_id, user_id)
    code = (row or {}).get("invite_code") or ""
    if code and await _reply_existing(code):
        return

    # 2. Ссылка удалена/истекла или её нет — нужна замена/создание
    channel_id = channel.id if channel is not None else 0
    if code:
        # Заменяем только если код не успели поменять другие
        new_invite = await _create_personal_invite(interaction, channel)
        if new_invite is None:
            return
        ok = await reputation_store.replace_user_invite_code(
            guild_id, user_id, code, new_invite.code, channel_id
        )
        if not ok:
            # Другой процесс уже заменил — отдаём его ссылку
            fresh = await reputation_store.get_user_invite(guild_id, user_id)
            fcode = (fresh or {}).get("invite_code") or ""
            if fcode and await _reply_existing(fcode):
                return
            await interaction.followup.send(
                view=error_card(
                    "Ссылка создаётся",
                    "Ссылка создаётся другим запросом — попробуйте через пару секунд.",
                ),
                ephemeral=True,
            )
            return
        await reputation_store.set_invite_owner(
            guild_id, new_invite.code, user_id, channel_id
        )
        await _send_invite_link(interaction, new_invite.url)
        return

    # 3. Первое создание — резервируем слот в PG
    claimed = await reputation_store.claim_user_invite(
        guild_id, user_id, channel_id
    )
    if not claimed:
        # Слот занят: либо ссылка уже есть, либо её создаёт другой
        # процесс — ждём до ~6 сек появления кода
        for _ in range(12):
            await asyncio.sleep(0.5)
            fresh = await reputation_store.get_user_invite(guild_id, user_id)
            fcode = (fresh or {}).get("invite_code") or ""
            if fcode and await _reply_existing(fcode):
                return
        await interaction.followup.send(
            view=cooldown_card(
                "Ссылка уже создаётся — попробуйте через несколько секунд.",
                title="Подожди немного",
            ),
            ephemeral=True,
        )
        return

    new_invite = await _create_personal_invite(interaction, channel)
    if new_invite is None:
        # Освобождаем слот, чтобы следующая попытка прошла
        try:
            await reputation_store.set_user_invite(
                guild_id, user_id, "", channel_id
            )
        except Exception:
            pass
        return
    await reputation_store.set_user_invite(
        guild_id, user_id, new_invite.code, channel_id
    )
    await reputation_store.set_invite_owner(
        guild_id, new_invite.code, user_id, channel_id
    )
    await _send_invite_link(interaction, new_invite.url)


async def _create_personal_invite(interaction, channel):
    """Создать Discord-инвайт или вернуть None с уже отправленной ошибкой."""
    if channel is None or not isinstance(channel, discord.TextChannel):
        await interaction.followup.send(
            view=error_card(
                "Недоступно здесь",
                "Персональную ссылку можно создать только в текстовом канале.",
            ),
            ephemeral=True,
        )
        return None
    try:
        return await channel.create_invite(
            max_age=0, max_uses=0, unique=True, temporary=False,
            reason=f"Personal invite link for {interaction.user}",
        )
    except discord.Forbidden:
        await interaction.followup.send(
            view=error_card(
                "Нет прав",
                "У бота нет права создавать приглашения в этом канале.",
            ),
            ephemeral=True,
        )
        return None
    except Exception as exc:
        logger.warning("create_invite failed: %s", exc)
        await interaction.followup.send(
            view=error_card(
                "Не удалось создать ссылку", "Попробуйте позже.",
            ),
            ephemeral=True,
        )
        return None


def _invite_link_button(owner_id: int) -> discord.ui.Button:
    btn = discord.ui.Button(
        label="Моя ссылка",
        style=discord.ButtonStyle.primary,
        custom_id=f"rep_my_invite_link:{owner_id}",
        emoji=ecomp("invite"),
    )

    async def _cb(interaction: discord.Interaction) -> None:
        if interaction.user.id != owner_id:
            await interaction.response.send_message(
                "Эта кнопка показывает ссылку только владельцу статистики.",
                ephemeral=True,
            )
            return
        await _on_my_invite_click(interaction)

    btn.callback = _cb
    return btn


class ReputationCog(commands.Cog):
    def __init__(self, bot: "TournamentBot"):
        self.bot = bot
        self._sweep_task: asyncio.Task | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def cog_load(self) -> None:
        bind_commands(
            reputation_group, self,
            ["profile", "history", "stats", "adjust", "invites_debug"],
        )
        bind_commands(tag_group, self, ["claim"])
        # Кэш инвайтов: guild_id -> {code: Invite}
        if not hasattr(self.bot, "_rep_invite_cache"):
            self.bot._rep_invite_cache = {}
        if not hasattr(self.bot, "_rep_vanity_uses"):
            self.bot._rep_vanity_uses = {}
        # Блокировки join-обработки — защита от гонок при
        # одновременных входах (общий before-кэш)
        self._join_locks: dict[int, asyncio.Lock] = {}
        for guild in self.bot.guilds:
            await self._refresh_invite_cache(guild)
        self._sweep_task = asyncio.create_task(self._reward_sweeper())
        # Канал публичных логов: создать/проверить один раз при старте
        self._log_channel_task = asyncio.create_task(
            self._ensure_log_channels()
        )

    async def _ensure_log_channels(self) -> None:
        for guild in self.bot.guilds:
            try:
                await rep_log.ensure_log_channel(self.bot, guild)
            except Exception as exc:
                logger.warning(
                    "Rep log channel setup failed for guild %s: %s",
                    guild.id, exc,
                )

    def cog_unload(self) -> None:
        if self._sweep_task is not None:
            self._sweep_task.cancel()
        task = getattr(self, "_log_channel_task", None)
        if task is not None:
            task.cancel()

    async def _refresh_invite_cache(self, guild: discord.Guild) -> None:
        try:
            invites = await guild.invites()
            self.bot._rep_invite_cache[guild.id] = {i.code: i for i in invites}
        except Exception as exc:
            logger.warning("Invite cache refresh failed for guild %s: %s", guild.id, exc)
        try:
            vanity = await guild.vanity_invite()
            uses = getattr(vanity, "uses", None)
            if uses is not None:
                self.bot._rep_vanity_uses[guild.id] = int(uses)
        except Exception:
            pass  # vanity может быть недоступен — не критично

    async def _reward_sweeper(self) -> None:
        """Периодически подтверждать награды за приглашения и бусты."""
        sweep_count = 0
        while True:
            try:
                await asyncio.sleep(_SWEEP_INTERVAL)
                sweep_count += 1
                # Поддерживаем кэш инвайтов свежим — не чаще, чем
                # раз в _INVITE_REFRESH_EVERY sweep'ов (см. P8).
                if sweep_count % _INVITE_REFRESH_EVERY == 1:
                    for guild in self.bot.guilds:
                        await self._refresh_invite_cache(guild)
                await rep_svc.process_due_invites(self.bot)
                await rep_svc.process_due_boosts(self.bot)
                # Публикация ожидающих событий в канал логов репутации
                await rep_log.publish_pending(self.bot)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("Reputation sweeper error: %s", exc)

    # ------------------------------------------------------------------
    # События Discord
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        cache = getattr(self.bot, "_rep_invite_cache", {})
        vanity_cache = getattr(self.bot, "_rep_vanity_uses", {})
        guild_id = member.guild.id
        # Сериализуем join-обработку внутри guild — иначе два
        # одновременных входа могут увидеть один и тот же before-снимок
        lock = self._join_locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            before = dict(cache.get(guild_id, {}))
            before_vanity = vanity_cache.get(guild_id)
            try:
                await rep_svc.record_member_join(
                    self.bot, member, before,
                    before_vanity=before_vanity,
                )
            except Exception as exc:
                logger.error("Invite tracking failed for %s: %s", member.id, exc)
        # Серверный тег: при входе с активным тегом r!z3
        try:
            await self._maybe_award_tag(member)
        except Exception as exc:
            logger.error("Tag reward check failed for %s: %s", member.id, exc)

    @commands.Cog.listener()
    async def on_user_update(
        self, before: discord.User, after: discord.User
    ) -> None:
        """primary_guild приезжает в payload user update — ловим установку тега."""
        try:
            gid, enabled, _tag = rep_svc.primary_guild_info(after)
            if not gid or not enabled:
                return
            guild = self.bot.get_guild(gid)
            if guild is None:
                return
            member = guild.get_member(after.id)
            if member is None:
                try:
                    member = await guild.fetch_member(after.id)
                except Exception:
                    return
            await self._maybe_award_tag(member)
        except Exception as exc:
            logger.error("Tag reward on_user_update failed: %s", exc)

    async def _maybe_award_tag(self, member: discord.Member) -> None:
        result = await rep_svc.award_server_tag(member)
        if result and result.get("status") == "ok":
            logger.info(
                "SERVER_TAG REP +%d to %s (guild %s)",
                rep_svc.REP_SERVER_TAG_AMOUNT, member.id, member.guild.id,
            )

    @commands.Cog.listener()
    async def on_member_update(
        self, before: discord.Member, after: discord.Member
    ) -> None:
        try:
            await self._handle_boost_change(before, after)
        except Exception as exc:
            logger.error("Boost tracking failed for %s: %s", after.id, exc)

    async def _handle_boost_change(
        self, before: discord.Member, after: discord.Member
    ) -> None:
        """premium_since: None -> ts = старт буста; ts -> None/новый = стоп."""
        b = getattr(before, "premium_since", None)
        a = getattr(after, "premium_since", None)
        if a is not None and b is None:
            # Новый буст — создаём ожидающий период проверки
            await rep_svc.record_boost_start(after, a)
            logger.info("Boost started for %s in guild %s", after.id, after.guild.id)
        elif a is None and b is not None:
            # Буст остановлен — сбрасываем pending-период
            await rep_svc.record_boost_end(after.guild.id, after.id)
        elif a is not None and b is not None and a != b:
            # premium_since изменился (перезапуск буста) — новый период
            await rep_svc.record_boost_start(after, a)

    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild) -> None:
        await self._refresh_invite_cache(guild)

    @commands.Cog.listener()
    async def on_invite_create(self, invite: discord.Invite) -> None:
        """Новый инвайт — обновляем кэш, чтобы join-diff его видел."""
        guild = invite.guild
        if guild is None:
            return
        await self._refresh_invite_cache(guild)

    @commands.Cog.listener()
    async def on_invite_delete(self, invite: discord.Invite) -> None:
        """Инвайт удалён — убираем из кэша (revoked uses не считаем)."""
        guild = invite.guild
        if guild is None:
            return
        await self._refresh_invite_cache(guild)

    # ------------------------------------------------------------------
    # Команды аналитики
    # ------------------------------------------------------------------

    @reputation_group.command(name="profile", description="Твоя репутация")
    async def rep_profile(self, interaction: discord.Interaction) -> None:
        """Профиль репутации — только свой, как /invites."""
        guild_id = interaction.guild_id
        user = interaction.user
        stats = await player_stats_store.get(guild_id, user.id)
        total = int(getattr(stats, "reputation", 0) or 0) if stats else 0

        breakdown = await reputation_store.get_source_breakdown(guild_id, user.id)
        invite_stats = await reputation_store.get_user_invite_stats(guild_id, user.id)
        given = await reputation_store.count_manual_given(guild_id, user.id)

        # Расходуемый REP-баланс (SHOP 2.0) и история трат
        rep_info = {"balance": 0, "earned_total": 0, "spent_total": 0}
        spend_history: list = []
        try:
            from storage.rep_balance_store import rep_balance_store
            rep_info = await rep_balance_store.get_info(guild_id, user.id)
            spend_history = await rep_balance_store.get_spend_history(
                guild_id, user.id, limit=5
            )
        except Exception:
            pass

        tracked = sum(breakdown.values())
        legacy = max(0, total - tracked)

        # Актуальный cooldown выдачи /rep (read-only, та же формула)
        try:
            avail = await rep_svc.manual_rep_availability(guild_id, user.id)
        except Exception:
            avail = {"on_cooldown": False, "cooldown_seconds": 0,
                     "next_available_at": None}
        if avail.get("on_cooldown"):
            ts = int(avail["next_available_at"].timestamp()) if avail.get("next_available_at") else 0
            give_line = (
                f"Выдача `/rep` другому: cooldown до <t:{ts}:R> "
                f"({rep_svc.format_cooldown(avail['cooldown_seconds'])})"
            )
        else:
            give_line = "Выдача `/rep` другому: доступна"

        # Недавние собственные операции (фактический журнал)
        recent: list = []
        try:
            recent = await reputation_store.get_transactions(
                guild_id, user.id, limit=8
            )
        except Exception:
            pass

        lines = [
            f"**{user.display_name}**",
            f"Всего репутации: **{total}**",
            f"Доступно REP: **{rep_info['balance']}** "
            f"(потрачено: {rep_info['spent_total']})",
        ]
        if breakdown.get(SRC_INVITE):
            lines.append(f"За приглашения: {breakdown[SRC_INVITE]}")
        if breakdown.get(SRC_MANUAL):
            lines.append(f"Через /rep: {breakdown[SRC_MANUAL]}")
        if breakdown.get(SRC_BOOST):
            lines.append(f"За буст: {breakdown[SRC_BOOST]}")
        for src, val in breakdown.items():
            if src not in (SRC_INVITE, SRC_MANUAL, SRC_BOOST) and val:
                lines.append(f"{_SOURCE_TITLES.get(src, src)}: {val}")
        if legacy:
            lines.append(f"Репутация до обновления: {legacy}")
        lines.append(f"Подтверждённых приглашений: {invite_stats['rewarded']}")
        lines.append(f"Выдано репутации другим: {given}")
        lines.append("")
        lines.append(give_line)
        lines.append("`/invites` — статистика приглашений · `/tag claim` — награда за тег")

        if spend_history:
            lines.append("")
            lines.append("**Расходы REP (магазин):**")
            for sp in spend_history:
                ts = sp.get("created_at") or 0
                date_str = ""
                if isinstance(ts, (int, float)) and ts > 0:
                    date_str = f" <t:{int(ts)}:d>"
                elif hasattr(ts, "timestamp"):
                    date_str = f" <t:{int(ts.timestamp())}:d>"
                status = "↩" if sp.get("status") == "refunded" else ""
                lines.append(
                    f"-{sp['rep']} REP · {sp.get('item_id')} "
                    f"({sp.get('price')} монет){status}{date_str}"
                )

        if recent:
            lines.append("")
            lines.append("**Последние операции:**")
            for tx in recent:
                src = _SOURCE_TITLES.get(tx["source"], tx["source"].lower())
                when = tx.get("created_at")
                ts = int(when.timestamp()) if isinstance(when, datetime) else 0
                date_str = f" <t:{ts}:d>" if ts else ""
                actor = tx.get("actor_user_id") or 0
                extra = ""
                if tx["source"] == SRC_MANUAL and actor and actor != user.id:
                    extra = f" от <@{actor}>"
                sign = "+" if tx["amount"] >= 0 else ""
                lines.append(f"{sign}{tx['amount']} REP — {src}{extra}{date_str}")
            lines.append("-# Полная история операций — у администратора (`/reputation history`).")
        else:
            lines.append("")
            lines.append("-# Операций в журнале пока нет — репутация начисляется за /rep, приглашения, буст и тег.")

        await interaction.response.send_message(
            view=utility_card(
                title=f"{em('rep')} Твоя репутация",
                body=lines,
                footer=f"{user.display_name} · r!z3",
            ),
            allowed_mentions=discord.AllowedMentions.none(),
            ephemeral=False,
        )

    @reputation_group.command(name="history", description="История начислений репутации (админ)")
    @app_commands.describe(user="Участник сервера")
    @is_bot_owner()
    async def rep_history(
        self, interaction: discord.Interaction, user: discord.Member
    ) -> None:
        guild_id = interaction.guild_id
        txs = await reputation_store.get_transactions(guild_id, user.id, limit=10)
        if not txs:
            await interaction.response.send_message(
                view=_card(
                    f"{em('rep')} История репутации",
                    [f"{user.display_name}: операций пока нет."],
                ),
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        lines = []
        for tx in txs:
            src = _SOURCE_TITLES.get(tx["source"], tx["source"].lower())
            actor = tx.get("actor_user_id") or 0
            when = tx.get("created_at")
            if isinstance(when, datetime):
                ts = int(when.timestamp())
            else:
                ts = 0
            date_str = f"<t:{ts}:d>" if ts else "—"
            extra = ""
            if tx["source"] == SRC_MANUAL and actor and actor != user.id:
                extra = f" — от <@{actor}>"
            sign = "+" if tx["amount"] >= 0 else ""
            lines.append(
                f"{sign}{tx['amount']} REP — {src}{extra} · {date_str}"
            )
        await interaction.response.send_message(
            view=_card(f"{em('rep')} История репутации", [f"{user.display_name}:"] + lines),
            ephemeral=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @reputation_group.command(name="stats", description="Общая статистика репутации сервера")
    async def rep_stats(self, interaction: discord.Interaction) -> None:
        guild_id = interaction.guild_id
        data = await reputation_store.get_guild_rep_stats(guild_id)

        lines = [f"Участников с репутацией: {data['users_with_rep']}"]
        by_src = data["by_source"]
        if by_src:
            for src in (SRC_MANUAL, SRC_INVITE, SRC_BOOST):
                item = by_src.get(src)
                if item:
                    title = _SOURCE_TITLES.get(src, src)
                    lines.append(
                        f"{title}: {item['total']} REP ({item['ops']} опр.)"
                    )
            for src, item in by_src.items():
                if src not in (SRC_MANUAL, SRC_INVITE, SRC_BOOST):
                    lines.append(f"{src}: {item['total']} REP ({item['ops']} опр.)")
        else:
            lines.append("Операций в журнале пока нет.")
        if data["legacy_rep"]:
            lines.append(f"Репутация до обновления (без истории): {data['legacy_rep']}")

        await interaction.response.send_message(
            view=_card(f"{em('rep')} Статистика репутации", lines, colors.INFO),
            ephemeral=False,
        )

    @reputation_group.command(
        name="adjust", description="Изменить репутацию участника (админ)"
    )
    @app_commands.describe(
        user="Участник сервера",
        amount="Изменение REP (может быть отрицательным)",
        reason="Причина корректировки (не публикуется публично)",
    )
    @is_bot_owner()
    async def rep_adjust(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        amount: int,
        reason: str = "",
    ) -> None:
        if user.bot:
            await interaction.response.send_message(
                view=error_card("Недоступно", "Нельзя изменить репутацию боту."),
                ephemeral=True,
            )
            return
        if amount == 0:
            await interaction.response.send_message(
                view=error_card("Недоступно", "Изменение не может быть равным 0."),
                ephemeral=True,
            )
            return
        if abs(amount) > 1000:
            await interaction.response.send_message(
                view=error_card("Слишком большое изменение", "Максимум ±1000 REP."),
                ephemeral=True,
            )
            return

        result = await rep_svc.admin_adjust_rep(
            guild_id=interaction.guild_id,
            admin_id=interaction.user.id,
            target_id=user.id,
            amount=amount,
            target_name=user.display_name,
            reason=reason,
        )
        if result is None:
            await interaction.response.send_message(
                view=error_card("Не удалось изменить репутацию", "Попробуйте позже."),
                ephemeral=True,
            )
            return

        sign = "+" if amount > 0 else ""
        await interaction.response.send_message(
            view=_card(
                f"{em('rep')} Репутация изменена",
                [
                    f"Участник: {user.mention}",
                    f"Изменение: {sign}{amount} REP",
                    f"Текущая репутация: {result['rep_after']}",
                ],
                colors.WARNING if amount < 0 else colors.INFO,
            ),
            ephemeral=False,
        )
        logger.info(
            "Admin %s adjusted rep of %s by %+d (guild %s, reason: %s)",
            interaction.user.id, user.id, amount,
            interaction.guild_id, reason or "-",
        )

    @tag_group.command(name="claim", description="Получить +5 REP за тег сервера")
    async def tag_claim(self, interaction: discord.Interaction) -> None:
        """Проверить серверный тег по актуальным данным Discord и начислить награду."""
        member = interaction.user
        # Свежие данные: кэш interaction.user может быть устаревшим
        try:
            fresh = await interaction.guild.fetch_member(member.id)
            if fresh is not None:
                member = fresh
        except Exception:
            pass

        result = await rep_svc.award_server_tag(member)

        if result is None:
            await interaction.response.send_message(
                view=error_card("Недоступно", "Команда доступна только участникам сервера."),
                ephemeral=True,
            )
            return
        status = result.get("status")
        if status == "ok":
            # Применённый тег — из актуальных данных Discord
            tag_line = ""
            _gid, _en, tag = rep_svc.primary_guild_info(member)
            if tag:
                tag_line = f"Тег сервера: **{tag}**\n"
            await interaction.response.send_message(
                view=status_card(
                    title=f"{em('check')} Награда получена",
                    body=(
                        "Установлен тег сервера.\n"
                        f"{tag_line}"
                        f"Начислено: **+{rep_svc.REP_SERVER_TAG_AMOUNT} REP**\n"
                        f"Текущая репутация: {result['rep_after']}\n"
                        "Награда доступна только один раз."
                    ),
                    tone="success",
                ),
                ephemeral=True,
            )
        elif status == "already":
            await interaction.response.send_message(
                view=status_card(
                    title="Награда уже получена",
                    body=(
                        f"Вы уже получали +{rep_svc.REP_SERVER_TAG_AMOUNT} REP "
                        "за установку тега сервера.\n"
                        "Эта награда доступна только один раз."
                    ),
                    tone="info",
                ),
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                view=status_card(
                    title="Тег не найден",
                    body=(
                        "Требование: установленный и подтверждённый тег "
                        "этого сервера в настройках Discord.\n"
                        "Установите тег, затем повторите `/tag claim`."
                    ),
                    tone="warning",
                ),
                ephemeral=True,
            )

    @app_commands.command(name="invites", description="Статистика твоих приглашений")
    async def invites(self, interaction: discord.Interaction) -> None:
        """Статистика приглашений — только своя, без параметров."""
        guild_id = interaction.guild_id
        user = interaction.user
        stats = await reputation_store.get_user_invite_stats(guild_id, user.id)

        if stats["invited"] == 0:
            head = "Приглашённых пока нет — поделись своей ссылкой."
        elif stats["rewarded"] == 0:
            head = (
                f"Приглашено: {stats['invited']}, но подтверждённых "
                "пока нет — проверка занимает 72 часа."
            )
        else:
            head = (
                f"Подтверждено: {stats['rewarded']} из {stats['invited']} "
                "приглашённых."
            )
        lines = [
            head,
            f"Всего приглашено: {stats['invited']}",
            f"Подтверждено: {stats['rewarded']}",
            f"Ожидают проверки: {stats['pending']}",
            f"Отклонено: {stats['rejected'] + stats.get('cancelled', 0)}",
            f"REP за приглашения: {stats['rewarded'] * REP_INVITE_AMOUNT}",
        ]
        view = DesignView(
            title=f"{em('invite')} Приглашения", timeout=None
        )
        view.text(f"**{user.display_name}**\n" + "\n".join(lines))
        view.row(_invite_link_button(user.id))
        await interaction.response.send_message(
            view=view,
            allowed_mentions=discord.AllowedMentions.none(),
            ephemeral=False,
        )

    @reputation_group.command(
        name="invites_debug",
        description="Диагностика атрибуции приглашений (админ)",
    )
    @is_bot_owner()
    async def invites_debug(self, interaction: discord.Interaction) -> None:
        data = await reputation_store.get_invite_debug(interaction.guild_id)
        lines = ["**По attribution / статусу:**"]
        if data["counts"]:
            for c in data["counts"]:
                lines.append(
                    f"{c['attribution'] or '—'}/{c['reward_status']}: "
                    f"{c['cnt']}"
                )
        else:
            lines.append("Записей нет.")
        lines.append("\n**Последние входы:**")
        for r in data["recent"][:10]:
            inviter = r["inviter_id"] or "—"
            lines.append(
                f"invitee={r['invitee_id']} inviter={inviter} "
                f"{r['attribution']}/{r['reward_status']} "
                f"code={r['invite_code'] or '—'} "
                f"reason={r['reject_reason'] or '—'}"
            )
        await interaction.response.send_message(
            view=_card(f"{em('search')} Диагностика приглашений", lines, colors.INFO),
            ephemeral=True,
        )


async def setup(bot: "TournamentBot") -> None:
    await bot.add_cog(ReputationCog(bot))
