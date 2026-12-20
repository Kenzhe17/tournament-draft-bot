"""Weekly Rewards: голосовая панель ⚙ и инфо для карточек рейтингов.

Владелец Voice-награды (TOP-3 прошлой недели) получает приватную
ephemeral-панель: создать персональный канал в категории
VOICE_CATEGORY_ID, переименовать, изменить лимит/битрейт,
открыть/закрыть доступ, пригласить и отозвать участников.

Messages-награда — только отображение победителей; роли выдаёт
администратор вручную, бот ролями не управляет.
"""

from __future__ import annotations

import logging

import discord

from storage.weekly_rewards_store import (
    VOICE_CATEGORY_ID, clear_channel, create_reward_channel,
    ensure_period, holder_for, update_voice_state,
)

logger = logging.getLogger(__name__)

INFO_VOICE = (
    "**Награды за активность**\n\n"
    "Участники, занявшие первые три места по голосовой активности "
    "за неделю, получают персональные голосовые каналы.\n\n"
    "- Собственный голосовой канал.\n"
    "- Возможность приглашать участников.\n"
    "- Настройка названия, лимита и битрейта.\n"
    "- Доступ сохраняется до следующего недельного распределения."
)

INFO_MSGS = (
    "**Награды за активность**\n\n"
    "Участники, занявшие первые три места по количеству сообщений "
    "за неделю, получают персональные роли.\n\n"
    "Персональные роли создаются и назначаются администрацией "
    "сервера."
)


class _NameModal(discord.ui.Modal, title="Название канала"):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.name = discord.ui.TextInput(
            label="Название", max_length=100, required=True)
        self.add_item(self.name)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ch = await self.panel._channel()
        if ch is None:
            await interaction.response.send_message(
                "Канал недоступен.", ephemeral=True)
            return
        try:
            await ch.edit(name=self.name.value.strip()[:100])
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                f"Discord отказал: {exc.status}", ephemeral=True)
            return
        await interaction.response.send_message(
            f"Название изменено на «{ch.name}».", ephemeral=True)


class _LimitModal(discord.ui.Modal, title="Лимит участников"):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.limit = discord.ui.TextInput(
            label="0 — без лимита, иначе 1–99", max_length=3, required=True)
        self.add_item(self.limit)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ch = await self.panel._channel()
        if ch is None:
            await interaction.response.send_message(
                "Канал недоступен.", ephemeral=True)
            return
        try:
            limit = int(self.limit.value.strip())
        except ValueError:
            await interaction.response.send_message(
                "Нужно число.", ephemeral=True)
            return
        if limit < 0 or limit > 99:
            await interaction.response.send_message(
                "Лимит от 0 до 99.", ephemeral=True)
            return
        try:
            await ch.edit(user_limit=limit or None)
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                f"Discord отказал: {exc.status}", ephemeral=True)
            return
        await interaction.response.send_message(
            f"Лимит: {limit or 'без ограничений'}.", ephemeral=True)


class _BitrateModal(discord.ui.Modal, title="Битрейт (kbps)"):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.bitrate = discord.ui.TextInput(
            label="8–384 для обычных серверов", max_length=3,
            required=True)
        self.add_item(self.bitrate)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ch = await self.panel._channel()
        if ch is None:
            await interaction.response.send_message(
                "Канал недоступен.", ephemeral=True)
            return
        try:
            kbps = int(self.bitrate.value.strip())
        except ValueError:
            await interaction.response.send_message(
                "Нужно число.", ephemeral=True)
            return
        try:
            await ch.edit(bitrate=kbps * 1000)
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                f"Discord отказал: {exc.status}", ephemeral=True)
            return
        await interaction.response.send_message(
            f"Битрейт: {kbps} kbps.", ephemeral=True)


class _InviteModal(discord.ui.Modal, title="Пригласить участника"):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.target = discord.ui.TextInput(
            label="Discord ID или @упоминание", max_length=30,
            required=True)
        self.add_item(self.target)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ch = await self.panel._channel()
        if ch is None:
            await interaction.response.send_message(
                "Канал недоступен.", ephemeral=True)
            return
        raw = self.target.value.strip().strip("<@!>")
        try:
            uid = int(raw)
        except ValueError:
            await interaction.response.send_message(
                "Нужен Discord ID пользователя.", ephemeral=True)
            return
        member = interaction.guild.get_member(uid)
        if member is None:
            await interaction.response.send_message(
                "Участник не найден на сервере.", ephemeral=True)
            return
        try:
            await ch.set_permissions(
                member, overwrite=discord.PermissionOverwrite(
                    view_channel=True, connect=True))
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                f"Discord отказал: {exc.status}", ephemeral=True)
            return
        invited = list(self.panel.holder.get("invited") or [])
        if uid not in invited:
            invited.append(uid)
        await update_voice_state(
            interaction.guild_id, interaction.user.id, invited=invited)
        self.panel.holder["invited"] = invited
        await interaction.response.send_message(
            f"{member.mention} получил доступ к каналу.", ephemeral=True)


class _KickSelect(discord.ui.Select):
    def __init__(self, panel):
        invited = panel.holder.get("invited") or []
        guild = panel.interaction.guild
        options = []
        for uid in invited[:25]:
            member = guild.get_member(uid) if guild else None
            label = (member.display_name if member else str(uid))[:100]
            options.append(discord.SelectOption(
                label=label, value=str(uid)))
        super().__init__(
            placeholder="Отозвать доступ у…",
            options=options or [discord.SelectOption(
                label="—", value="0", default=True)],
            min_values=1, max_values=1,
            disabled=not invited)
        self.panel = panel

    async def callback(self, interaction: discord.Interaction) -> None:
        uid = int(self.values[0])
        ch = await self.panel._channel()
        if ch is None:
            await interaction.response.send_message(
                "Канал недоступен.", ephemeral=True)
            return
        member = interaction.guild.get_member(uid)
        if member is None:
            await interaction.response.send_message(
                "Участник не найден на сервере.", ephemeral=True)
            return
        try:
            await ch.set_permissions(member, overwrite=None)
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                f"Discord отказал: {exc.status}", ephemeral=True)
            return
        invited = [x for x in (self.panel.holder.get("invited") or [])
                   if x != uid]
        await update_voice_state(
            interaction.guild_id, interaction.user.id, invited=invited)
        self.panel.holder["invited"] = invited
        await interaction.response.send_message(
            "Доступ отозван.", ephemeral=True)


class _KickView(discord.ui.View):
    """Отдельное ephemeral-сообщение с select — select не может
    делить action row с кнопками."""

    def __init__(self, panel):
        super().__init__(timeout=120)
        self.add_item(_KickSelect(panel))


class VoiceRewardPanel(discord.ui.View):
    """Ephemeral-панель управления персональным voice-каналом."""

    def __init__(self, interaction: discord.Interaction,
                 holder: dict):
        super().__init__(timeout=300)
        self.interaction = interaction
        self.holder = holder

    async def _channel(self):
        import discord
        ch_id = self.holder.get("channel_id")
        if not ch_id:
            return None
        guild = self.interaction.guild
        ch = guild.get_channel(ch_id) if guild else None
        if ch is None and guild is not None:
            try:
                ch = await guild.fetch_channel(ch_id)
            except Exception:  # noqa: BLE001
                ch = None
        if not isinstance(ch, discord.VoiceChannel):
            return None
        if ch.category_id != VOICE_CATEGORY_ID:
            return None
        # Канал должен принадлежать текущему владельцу периода —
        # чужой канал по ошибке не редактируем.
        if self.holder.get("user_id") != self.interaction.user.id:
            return None
        return ch

    def _check_owner(self) -> bool:
        return self.holder.get("user_id") == self.interaction.user.id

    async def _deny(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            "Управление доступно только владельцу канала награды.",
            ephemeral=True)

    async def _create_channel(self, interaction: discord.Interaction) -> None:
        if not self._check_owner():
            await self._deny(interaction)
            return
        try:
            ch = await create_reward_channel(interaction, self.holder)
        except RuntimeError as exc:
            await interaction.response.send_message(
                "Не удалось создать канал: "
                + ("категория не найдена." if "category" in str(exc)
                   else "ошибка Discord API."),
                ephemeral=True)
            return
        if ch is None:
            await interaction.response.send_message(
                "Канал уже существует.", ephemeral=True)
            return
        self.holder["channel_id"] = ch.id
        await interaction.response.send_message(
            f"Канал {ch.mention} создан.", ephemeral=True)
        await interaction.edit_original_response(
            view=VoiceRewardPanel(self.interaction, self.holder))

    async def _rename(self, interaction: discord.Interaction) -> None:
        if not self._check_owner():
            await self._deny(interaction)
            return
        if await self._channel() is None:
            await interaction.response.send_message(
                "Сначала создай канал.", ephemeral=True)
            return
        await interaction.response.send_modal(_NameModal(self))

    async def _limit(self, interaction: discord.Interaction) -> None:
        if not self._check_owner():
            await self._deny(interaction)
            return
        if await self._channel() is None:
            await interaction.response.send_message(
                "Сначала создай канал.", ephemeral=True)
            return
        await interaction.response.send_modal(_LimitModal(self))

    async def _bitrate(self, interaction: discord.Interaction) -> None:
        if not self._check_owner():
            await self._deny(interaction)
            return
        if await self._channel() is None:
            await interaction.response.send_message(
                "Сначала создай канал.", ephemeral=True)
            return
        await interaction.response.send_modal(_BitrateModal(self))

    async def _toggle_open(self, interaction: discord.Interaction) -> None:
        if not self._check_owner():
            await self._deny(interaction)
            return
        ch = await self._channel()
        if ch is None:
            await interaction.response.send_message(
                "Сначала создай канал.", ephemeral=True)
            return
        import discord
        new_open = not self.holder.get("is_open", False)
        try:
            await ch.set_permissions(
                ch.guild.default_role,
                overwrite=discord.PermissionOverwrite(
                    view_channel=True, connect=new_open))
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                f"Discord отказал: {exc.status}", ephemeral=True)
            return
        await update_voice_state(
            interaction.guild_id, interaction.user.id, is_open=new_open)
        self.holder["is_open"] = new_open
        await interaction.response.send_message(
            "Канал открыт для всех." if new_open
            else "Канал закрыт — доступ только у приглашённых.",
            ephemeral=True)
        await interaction.edit_original_response(
            view=VoiceRewardPanel(self.interaction, self.holder))

    async def _invite(self, interaction: discord.Interaction) -> None:
        if not self._check_owner():
            await self._deny(interaction)
            return
        if await self._channel() is None:
            await interaction.response.send_message(
                "Сначала создай канал.", ephemeral=True)
            return
        await interaction.response.send_modal(_InviteModal(self))

    def _btn(self, label, style, callback) -> discord.ui.Button:
        b = discord.ui.Button(label=label, style=style)
        b.callback = callback
        return b

    def build(self) -> discord.ui.View:
        view = VoiceRewardPanel(self.interaction, self.holder)
        has_channel = bool(self.holder.get("channel_id"))
        if not has_channel:
            view.add_item(self._btn(
                "Создать канал", discord.ButtonStyle.success,
                self._create_channel))
            return view
        view.add_item(self._btn(
            "Название", discord.ButtonStyle.secondary, self._rename))
        view.add_item(self._btn(
            "Лимит", discord.ButtonStyle.secondary, self._limit))
        view.add_item(self._btn(
            "Битрейт", discord.ButtonStyle.secondary, self._bitrate))
        view.add_item(self._btn(
            "Закрыть" if self.holder.get("is_open", False)
            else "Открыть",
            discord.ButtonStyle.secondary, self._toggle_open))
        view.add_item(self._btn(
            "Пригласить", discord.ButtonStyle.secondary,
            self._invite))
        view.add_item(self._btn(
            "Отозвать доступ", discord.ButtonStyle.danger,
            self._open_kick))
        return view

    async def _open_kick(self, interaction: discord.Interaction) -> None:
        if not self._check_owner():
            await self._deny(interaction)
            return
        invited = self.holder.get("invited") or []
        if not invited:
            await interaction.response.send_message(
                "Приглашённых пока нет.", ephemeral=True)
            return
        await interaction.response.send_message(
            "Выбери участника для отзыва доступа:",
            view=_KickView(self), ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())


async def handle_cfg(interaction: discord.Interaction, kind: str) -> None:
    """Обработчик кнопки ⚙ на карточке рейтинга (только voice)."""
    if kind != "voice":
        await interaction.response.send_message(
            "Недоступно.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message(
            "Недоступно.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return
    # Распределение периода — при первом обращении в новой неделе.
    try:
        await ensure_period(guild.id, "voice", bot=interaction.client)
    except Exception:  # noqa: BLE001
        logger.exception("weekly rewards ensure_period failed")
        await interaction.response.send_message(
            "Не удалось загрузить данные наград.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return
    holder = await holder_for(guild.id, "voice", interaction.user.id)
    if holder is None:
        await interaction.response.send_message(
            "Управление доступно только обладателям Voice-награды "
            "текущей недели.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        return
    # Канал удалён владельцем вручную или вынесен из категории —
    # сбрасываем channel_id (награда сохраняется) и предлагаем
    # создать канал заново в целевой категории.
    ch_id = holder.get("channel_id")
    if ch_id:
        ch = guild.get_channel(ch_id)
        if ch is None:
            try:
                ch = await guild.fetch_channel(ch_id)
            except Exception:  # noqa: BLE001 — NotFound и пр.
                ch = None
        if (not isinstance(ch, discord.VoiceChannel)
                or ch.category_id != VOICE_CATEGORY_ID):
            logger.info(
                "weekly reward: channel %s gone/invalid for user %s — "
                "clearing channel_id", ch_id, interaction.user.id)
            await clear_channel(guild.id, interaction.user.id)
            holder["channel_id"] = None
    panel = VoiceRewardPanel(interaction, holder)
    await interaction.response.send_message(
        "Панель управления каналом награды:",
        view=panel.build(), ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none())
