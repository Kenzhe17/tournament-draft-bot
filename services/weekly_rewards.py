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
    ensure_period, holder_for, reward_channel_name, update_voice_state,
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
            await ch.edit(name=reward_channel_name(self.name.value))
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


class _StatusModal(discord.ui.Modal, title="Статус канала"):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel
        self.status = discord.ui.TextInput(
            label="Статус (до 500 символов, пусто — убрать)",
            max_length=500, required=False)
        self.add_item(self.status)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ch = await self.panel._channel()
        if ch is None:
            await interaction.response.send_message(
                "Канал недоступен.", ephemeral=True)
            return
        try:
            await ch.edit(status=self.status.value.strip()[:500] or None)
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                f"Discord отказал: {exc.status}", ephemeral=True)
            return
        await interaction.response.send_message(
            "Статус обновлён.", ephemeral=True)


_MEMBER_OVERWRITE = discord.PermissionOverwrite(
    view_channel=True, connect=True, speak=True,
    use_voice_activation=True)


async def _resolve_member(interaction, uid: int):
    """Member по id: кэш → fetch → None (не на сервере)."""
    guild = interaction.guild
    if guild is None:
        return None
    member = guild.get_member(uid)
    if member is not None:
        return member
    try:
        return await guild.fetch_member(uid)
    except Exception:  # noqa: BLE001 — NotFound/HTTP/timeout
        return None


class AccessPanel(discord.ui.View):
    """Ephemeral-панель «Дать доступ»: нативный User Select
    (поиск, аватары, до 25 за раз) + отзыв доступа + подтверждение.

    Управлять может только владелец активной voice-награды —
    проверяется в каждом callback.
    """

    _PAGE_SIZE = 25  # лимит options у Discord Select

    def __init__(self, interaction: discord.Interaction,
                 holder: dict, page: int = 0,
                 picked: list[int] | None = None):
        super().__init__(timeout=300)
        self.interaction = interaction
        self.holder = holder
        self._page = max(0, page)
        self._picked: list[int] = list(picked or [])
        self._build()

    def _check_owner(self) -> bool:
        return self.holder.get("user_id") == self.interaction.user.id

    async def _deny(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            "Управление доступно только владельцу канала награды.",
            ephemeral=True)

    async def _channel(self):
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
        return ch

    def _build(self) -> None:
        self.clear_items()
        invite = discord.ui.UserSelect(
            placeholder="Выбери участников сервера…",
            min_values=1, max_values=25)
        invite.callback = self._on_pick
        self.add_item(invite)

        invited = self.holder.get("invited") or []
        pages = max(1, -(-len(invited) // self._PAGE_SIZE))
        self._page = min(self._page, pages - 1)
        page_items = invited[
            self._page * self._PAGE_SIZE:
            (self._page + 1) * self._PAGE_SIZE]
        guild = self.interaction.guild
        options = []
        for uid in page_items:
            member = guild.get_member(uid) if guild else None
            label = (member.display_name if member else str(uid))[:100]
            options.append(discord.SelectOption(
                label=label, value=str(uid)))
        revoke = discord.ui.Select(
            placeholder=(
                f"Отозвать доступ ({self._page + 1}/{pages})…"
                if invited else "— нет приглашённых —"),
            options=options or [discord.SelectOption(
                label="—", value="0", default=True)],
            min_values=1, max_values=1,
            disabled=not invited)
        revoke.callback = self._on_revoke_pick
        self.add_item(revoke)

        if pages > 1:
            prev = discord.ui.Button(
                label="◀", style=discord.ButtonStyle.secondary,
                disabled=self._page == 0)
            prev.callback = self._on_page_prev
            self.add_item(prev)
            nxt = discord.ui.Button(
                label="▶", style=discord.ButtonStyle.secondary,
                disabled=self._page >= pages - 1)
            nxt.callback = self._on_page_next
            self.add_item(nxt)

        grant = discord.ui.Button(
            label="Выдать доступ", style=discord.ButtonStyle.success)
        grant.callback = self._on_confirm
        cancel = discord.ui.Button(
            label="Отмена", style=discord.ButtonStyle.secondary)
        cancel.callback = self._on_cancel
        self.add_item(grant)
        self.add_item(cancel)

    @staticmethod
    def _uids_from_data(data: dict) -> list[int]:
        """UIDs из interaction.data['values'] — user_select шлёт
        snowflake-строки, обычный select — строки значений."""
        out = []
        for item in (data or {}).get("values", []):
            raw = item.get("id") if isinstance(item, dict) else item
            try:
                out.append(int(raw))
            except (TypeError, ValueError):
                continue
        return out

    async def _on_pick(self, interaction: discord.Interaction) -> None:
        """UserSelect шлёт interaction на каждое изменение выбора —
        сохраняем picked, выдача по кнопке «Выдать доступ»."""
        if not self._check_owner():
            await self._deny(interaction)
            return
        self._picked = self._uids_from_data(interaction.data)
        await interaction.response.defer()

    async def _on_page(self, interaction: discord.Interaction,
                       delta: int) -> None:
        """Перелистывание списка приглашённых для отзыва."""
        if not self._check_owner():
            await self._deny(interaction)
            return
        new_panel = AccessPanel(
            self.interaction, self.holder,
            page=self._page + delta, picked=self._picked)
        await interaction.response.edit_message(
            view=new_panel,
            allowed_mentions=discord.AllowedMentions.none())

    async def _on_page_prev(self, interaction) -> None:
        await self._on_page(interaction, -1)

    async def _on_page_next(self, interaction) -> None:
        await self._on_page(interaction, +1)

    async def _on_confirm(self, interaction: discord.Interaction) -> None:
        if not self._check_owner():
            await self._deny(interaction)
            return
        ch = await self._channel()
        if ch is None:
            await interaction.response.send_message(
                "Канал недоступен.", ephemeral=True)
            return
        uids = self._picked
        if not uids:
            await interaction.response.send_message(
                "Сначала выбери участников в списке выше.",
                ephemeral=True)
            return
        owner_id = self.holder.get("user_id")
        invited = list(self.holder.get("invited") or [])
        granted, skipped = [], []
        for uid in uids:
            if uid == owner_id:
                skipped.append("владелец")
                continue
            if uid in invited:
                skipped.append("уже есть доступ")
                continue
            member = await _resolve_member(interaction, uid)
            if member is None:
                skipped.append("не на сервере")
                continue
            try:
                await ch.set_permissions(
                    member, overwrite=_MEMBER_OVERWRITE)
            except discord.HTTPException as exc:
                skipped.append(f"Discord {exc.status}")
                continue
            invited.append(uid)
            granted.append(member.display_name)
        if granted:
            await update_voice_state(
                interaction.guild_id, interaction.user.id,
                invited=invited)
            self.holder["invited"] = invited
        msg = ""
        if granted:
            msg += "Доступ выдан: " + ", ".join(granted) + ". "
        if skipped:
            msg += "Пропущено: " + ", ".join(skipped) + "."
        if not msg:
            msg = "Никому доступ не выдан."
        await interaction.response.edit_message(
            view=AccessPanel(
                self.interaction, self.holder, page=self._page),
            allowed_mentions=discord.AllowedMentions.none())
        await interaction.followup.send(
            msg, ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    async def _on_revoke_pick(self, interaction: discord.Interaction) -> None:
        if not self._check_owner():
            await self._deny(interaction)
            return
        ch = await self._channel()
        if ch is None:
            await interaction.response.send_message(
                "Канал недоступен.", ephemeral=True)
            return
        uids = self._uids_from_data(interaction.data)
        if not uids:
            return
        uid = uids[0]
        if uid == 0:
            return
        member = await _resolve_member(interaction, uid)
        target = member if member is not None else discord.Object(
            uid, type=discord.Member)
        try:
            await ch.set_permissions(target, overwrite=None)
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                f"Discord отказал: {exc.status}", ephemeral=True)
            return
        invited = [x for x in (self.holder.get("invited") or [])
                   if x != uid]
        await update_voice_state(
            interaction.guild_id, interaction.user.id, invited=invited)
        self.holder["invited"] = invited
        await interaction.response.edit_message(
            view=AccessPanel(
                self.interaction, self.holder, page=self._page),
            allowed_mentions=discord.AllowedMentions.none())
        await interaction.followup.send(
            "Доступ отозван.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    async def _on_cancel(self, interaction: discord.Interaction) -> None:
        if not self._check_owner():
            await self._deny(interaction)
            return
        await interaction.response.edit_message(
            content="Отменено.", view=None,
            allowed_mentions=discord.AllowedMentions.none())


def _everyone_overwrite(view: bool, connect: bool
                        ) -> "discord.PermissionOverwrite":
    """Overwrite @everyone: видимость и подключение независимы.

    speak разрешён только когда канал открыт; VAD всегда разрешён,
    чтобы не форсировать Push-to-Talk. Все четыре поля задаются
    явно — PermissionOverwrite.pair() считает только заданные,
    иначе незаданные права сбросились бы в inherit.
    """
    return discord.PermissionOverwrite(
        view_channel=view, connect=connect, speak=connect,
        use_voice_activation=True)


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
        # edit_message обновляет само сообщение с кнопками;
        # подтверждение — отдельным ephemeral followup.
        await interaction.response.edit_message(
            view=VoiceRewardPanel(self.interaction, self.holder).build(),
            allowed_mentions=discord.AllowedMentions.none())
        await interaction.followup.send(
            f"Канал {ch.mention} создан.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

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

    async def _toggle_open(self, interaction: discord.Interaction) -> None:
        if not self._check_owner():
            await self._deny(interaction)
            return
        ch = await self._channel()
        if ch is None:
            await interaction.response.send_message(
                "Сначала создай канал.", ephemeral=True)
            return
        new_open = not self.holder.get("is_open", False)
        try:
            await ch.set_permissions(
                ch.guild.default_role,
                overwrite=_everyone_overwrite(
                    view=not self.holder.get("is_hidden", False),
                    connect=new_open))
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                f"Discord отказал: {exc.status}", ephemeral=True)
            return
        await update_voice_state(
            interaction.guild_id, interaction.user.id, is_open=new_open)
        self.holder["is_open"] = new_open
        await interaction.response.edit_message(
            view=VoiceRewardPanel(self.interaction, self.holder).build(),
            allowed_mentions=discord.AllowedMentions.none())
        await interaction.followup.send(
            "Канал открыт для всех." if new_open
            else "Канал закрыт — доступ только у приглашённых.",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    async def _toggle_hide(self, interaction: discord.Interaction) -> None:
        if not self._check_owner():
            await self._deny(interaction)
            return
        ch = await self._channel()
        if ch is None:
            await interaction.response.send_message(
                "Сначала создай канал.", ephemeral=True)
            return
        new_hidden = not self.holder.get("is_hidden", False)
        try:
            await ch.set_permissions(
                ch.guild.default_role,
                overwrite=_everyone_overwrite(
                    view=not new_hidden,
                    connect=self.holder.get("is_open", False)))
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                f"Discord отказал: {exc.status}", ephemeral=True)
            return
        await update_voice_state(
            interaction.guild_id, interaction.user.id,
            is_hidden=new_hidden)
        self.holder["is_hidden"] = new_hidden
        await interaction.response.edit_message(
            view=VoiceRewardPanel(self.interaction, self.holder).build(),
            allowed_mentions=discord.AllowedMentions.none())
        await interaction.followup.send(
            "Канал скрыт от @everyone." if new_hidden
            else "Канал снова виден для @everyone.",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    async def _invite(self, interaction: discord.Interaction) -> None:
        if not self._check_owner():
            await self._deny(interaction)
            return
        if await self._channel() is None:
            await interaction.response.send_message(
                "Сначала создай канал.", ephemeral=True)
            return
        panel = AccessPanel(self.interaction, self.holder)
        await interaction.response.send_message(
            "Доступ к каналу награды:",
            view=panel, ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    async def _status(self, interaction: discord.Interaction) -> None:
        if not self._check_owner():
            await self._deny(interaction)
            return
        if await self._channel() is None:
            await interaction.response.send_message(
                "Сначала создай канал.", ephemeral=True)
            return
        await interaction.response.send_modal(_StatusModal(self))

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
        # Ровно 6 настроек: доступ, лимит, видимость, подключение,
        # название, статус. Битрейт и отзыв доступа убраны.
        view.add_item(self._btn(
            "Дать доступ", discord.ButtonStyle.secondary,
            self._invite))
        view.add_item(self._btn(
            "Лимит", discord.ButtonStyle.secondary, self._limit))
        view.add_item(self._btn(
            "Показать" if self.holder.get("is_hidden", False)
            else "Скрыть",
            discord.ButtonStyle.secondary, self._toggle_hide))
        view.add_item(self._btn(
            "Открыть" if not self.holder.get("is_open", False)
            else "Закрыть",
            discord.ButtonStyle.secondary, self._toggle_open))
        view.add_item(self._btn(
            "Название", discord.ButtonStyle.secondary, self._rename))
        view.add_item(self._btn(
            "Статус", discord.ButtonStyle.secondary, self._status))
        return view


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
