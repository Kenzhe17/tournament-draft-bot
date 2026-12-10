"""Views for organizer management."""

import logging
from pathlib import Path

import discord
from utils.design import compose, smart_view

from discord.ui import Modal, TextInput, View, Button, button, Select

from config import BOT_OWNER_ID, MANAGER_ROLE_ID, replace_emojis, get_emoji, TOURNAMENT_CHANNELS, ORG_ROLE_MAP
from storage.organizer_store import organizer_store
from storage.json_store import store

logger = logging.getLogger(__name__)

ORGANIZER_ART_FILENAME = "gojo_organizer_mock.jpg"
ORGANIZER_ART_PATH = (
    Path(__file__).resolve().parent.parent
    / "assets" / "organizer" / ORGANIZER_ART_FILENAME
)


def organizer_art_url() -> str:
    """Use the embedded Gojo composition mock from the approved preview."""
    if ORGANIZER_ART_PATH.is_file():
        return f"attachment://{ORGANIZER_ART_FILENAME}"
    from config import WELCOME_BANNER_URL
    return WELCOME_BANNER_URL or ""


def organizer_art_file() -> discord.File:
    """Return the approved organizer image as a Discord attachment."""
    if not ORGANIZER_ART_PATH.is_file():
        raise FileNotFoundError(ORGANIZER_ART_PATH)
    return discord.File(str(ORGANIZER_ART_PATH), filename=ORGANIZER_ART_FILENAME)


def organizer_art_edit_attachments(message) -> list | None:
    """Preserve existing message attachments while adding the approved art."""
    attachments = list(getattr(message, "attachments", None) or [])
    if any(
        getattr(item, "filename", None) == ORGANIZER_ART_FILENAME
        for item in attachments
    ):
        return None
    attachments.append(organizer_art_file())
    return attachments


def build_multi_channel_embed(guild: discord.Guild) -> discord.Embed:
    """Построить embed с информацией о всех каналах турниров."""
    description = f" **УПРАВЛЕНИЕ ОРГАНИЗАТОРАМИ ТУРНИРОВ**\n\n"

    for i, channel_id in enumerate(TOURNAMENT_CHANNELS, 1):
        channel = guild.get_channel(channel_id)
        if not channel:
            description += f" **Канал {i}:** *Канал не найден*\n\n"
            continue

        # Получить турнир в канале
        tournament = store.get(guild.id, channel_id)

        # Информация о турнире
        if tournament:
            tournament_info = (
                f"  **Канал:** {channel.mention}\n"
                f"  **Турнир ID:** `{tournament.id}`\n"
                f"  **Фаза:** {tournament.phase.value}\n"
            )

            # Получить организаторов канала только если есть турнир
            channel_orgs = organizer_store.get(guild.id, channel_id)

            # Организаторы
            organizers_list = []
            if channel_orgs:
                all_orgs = channel_orgs.all_organizers()
                if channel_orgs.organizer_id:
                    main_member = guild.get_member(channel_orgs.organizer_id)
                    main_name = main_member.display_name if main_member else f"<@{channel_orgs.organizer_id}>"
                    organizers_list.append(f" {main_name} (основной)")

                for org_id in channel_orgs.additional_organizers:
                    member = guild.get_member(org_id)
                    name = member.display_name if member else f"<@{org_id}>"
                    organizers_list.append(f" {name}")

            if not organizers_list:
                organizers_text = "*Нет организаторов*"
            else:
                organizers_text = "\n".join(organizers_list)

            description += (
                f" **КАНАЛ {i}:**\n"
                f"{tournament_info}\n"
                f"  **Организаторы:**\n"
                f"{organizers_text}\n\n"
            )
        else:
            # Нет турнира - не показываем организаторов
            description += (
                f" **КАНАЛ {i}:**\n"
                f"  **Канал:** {channel.mention}\n"
                f"  **Турнир:** *Нет активного турнира*\n\n"
            )

    embed = discord.Embed(
        title=f"r1z3 | УПРАВЛЕНИЕ ОРГАНИЗАТОРАМИ",
        description=description,
        color=discord.Color.from_rgb(69, 69, 69)
    )

    art_url = organizer_art_url()
    if art_url:
        embed.set_image(url=art_url)

    return embed


class ChannelSelect(Select):
    """Select menu to choose tournament channel."""

    def __init__(self, guild_id: int, guild: discord.Guild):
        super().__init__(
            placeholder="Выберите канал турнира",
            custom_id="org_channel_select"
        )
        self.guild_id = guild_id
        self.guild = guild

        # Add options only for channels with active tournaments
        from storage.json_store import store
        has_tournaments = False
        for channel_id in TOURNAMENT_CHANNELS:
            tournament = store.get(guild_id, channel_id)
            if tournament:
                channel = guild.get_channel(channel_id)
                if channel:
                    has_tournaments = True
                    self.add_option(
                        label=channel.name,
                        value=str(channel_id)
                    )

        # If no tournaments, disable the select
        if not has_tournaments:
            self.disabled = True
            self.placeholder = "Нет активных турниров"

    async def callback(self, interaction: discord.Interaction) -> None:
        channel_id = int(self.values[0])
        view = OrganizerMenuView(self.guild_id, channel_id)
        await interaction.response.edit_message(view=smart_view(interaction.message, view))


class ChannelSelectView(View):
    """View to select which tournament channel to manage."""

    def __init__(self, guild_id: int, guild: discord.Guild):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.guild = guild

        # Add select menu for channel selection
        self.add_item(ChannelSelect(guild_id, guild))


class OrganizerManagementButton(Button):
    """Button to open organizer management menu."""

    def __init__(self, guild_id: int, channel_id: int, guild: discord.Guild):
        super().__init__(
            style=discord.ButtonStyle.primary,
            label="Управление организаторами",
            custom_id=f"org_manage:{guild_id}:{channel_id}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.guild = guild

    async def callback(self, interaction: discord.Interaction) -> None:
        # Check if user has MANAGER_ROLE_ID, is admin, or any ORG role
        has_access = False
        user_channel_id = None

        # Check if admin
        if interaction.user.guild_permissions.administrator:
            has_access = True

        # Check MANAGER_ROLE_ID
        role = interaction.guild.get_role(MANAGER_ROLE_ID)
        if role and role in interaction.user.roles:
            has_access = True

        # Check which ORG role the user has
        if not has_access:
            for channel_id, role_id in ORG_ROLE_MAP.items():
                org_role = interaction.guild.get_role(role_id)
                if org_role and org_role in interaction.user.roles:
                    has_access = True
                    user_channel_id = channel_id
                    break

        if not has_access:
            await interaction.response.send_message(
                f"У вас нет роли для управления организаторами.",
                ephemeral=True
            )
            return

        # If user has specific ORG role, check if their channel has tournament
        if user_channel_id:
            tournament = store.get(self.guild_id, user_channel_id)
            if not tournament:
                await interaction.response.send_message(
                    f"В вашем канале нет активного турнира.",
                    ephemeral=True
                )
                return
            # Open directly to their channel
            view = OrganizerMenuView(self.guild_id, user_channel_id)
            await interaction.response.defer(
                ephemeral=True, thinking=True)
            await interaction.followup.send("Сообщение для управления ролью организатора создано", ephemeral=True)
            await interaction.followup.send(view=compose(view=view), ephemeral=True)
        else:
            # Open channel selection view for MANAGER_ROLE or admin
            view = ChannelSelectView(self.guild_id, self.guild)
            await interaction.response.defer(
                ephemeral=True, thinking=True)
            await interaction.followup.send("Сообщение для управления ролью организатора создано", ephemeral=True)
            await interaction.followup.send(view=compose(view=view), ephemeral=True)


class OrganizerMenuView(View):
    """Main menu for organizer management."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.channel_id = channel_id

        # Add notification button
        self.add_item(NotificationButton(guild_id, channel_id))

        # Add button to add organizer
        self.add_item(AddOrganizerButton(guild_id, channel_id))

        # Add button to transfer organizer
        self.add_item(TransferOrganizerButton(guild_id, channel_id))

        # Add buttons to remove each organizer
        channel_orgs = organizer_store.get(guild_id, channel_id)
        if channel_orgs:
            all_orgs = channel_orgs.all_organizers()
            for org_id in all_orgs:
                self.add_item(RemoveOrganizerButton(guild_id, channel_id, org_id))


class NotificationButton(Button):
    """Button to open notification menu."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            style=discord.ButtonStyle.primary,
            label="Уведомить",
            custom_id=f"org_notify:{guild_id}:{channel_id}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        view = NotificationMenuView(self.guild_id, self.channel_id)
        await interaction.response.send_message(view=compose(view=view), ephemeral=True)


class NotificationMenuView(View):
    """Menu for tournament notifications."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self.channel_id = channel_id

        self.add_item(NotifyOpenButton(guild_id, channel_id))
        self.add_item(NotifyCustomButton(guild_id, channel_id))


class NotifyOpenButton(Button):
    """Button to notify about tournament opening."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            style=discord.ButtonStyle.success,
            label="Уведомить об открытии",
            custom_id=f"org_notify_open:{guild_id}:{channel_id}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        tournament = store.get(self.guild_id, self.channel_id)
        if not tournament:
            await interaction.response.send_message(
                "В этом канале нет активного турнира.",
                ephemeral=True
            )
            return

        channel = interaction.guild.get_channel(self.channel_id)
        if not channel:
            await interaction.response.send_message(
                "Канал не найден.",
                ephemeral=True
            )
            return

        try:
            await channel.send(
                f"@everyone  **ТУРНИР ОТКРЫТ!** \n\n"
                f" **Регистрация на турнир началась!**\n"
                f" Переходите в канал: {channel.mention}\n"
                f" Используйте `/tournament join` для участия\n\n"
                f" Удачи всем участникам! "
            )
            await interaction.response.send_message(
                "Уведомление об открытии отправлено!",
                ephemeral=True
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "У бота нет прав для отправки сообщений в этот канал.",
                ephemeral=True
            )
        except Exception as e:
            await interaction.response.send_message(
                f"Ошибка: {str(e)}",
                ephemeral=True
            )


class NotifyCustomButton(Button):
    """Button to send custom notification."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            style=discord.ButtonStyle.secondary,
            label="Свой шаблон",
            custom_id=f"org_notify_custom:{guild_id}:{channel_id}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        modal = CustomNotificationModal(self.guild_id, self.channel_id)
        await interaction.response.send_modal(modal)


class CustomNotificationModal(Modal, title="Свой шаблон уведомления"):
    """Modal for custom notification text."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__()
        self.guild_id = guild_id
        self.channel_id = channel_id

        self.notification_text = TextInput(
            label="Текст уведомления",
            style=discord.TextStyle.paragraph,
            placeholder="Введите текст уведомления...",
            required=True,
            max_length=2000
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        text = self.notification_text.value

        channel = interaction.guild.get_channel(self.channel_id)
        if not channel:
            await interaction.response.send_message(
                "Канал не найден.",
                ephemeral=True
            )
            return

        try:
            await channel.send(
                f"@everyone  **УВЕДОМЛЕНИЕ ОТ ОРГАНИЗАТОРА** \n\n"
                f"{text}"
            )
            await interaction.response.send_message(
                "Уведомление отправлено!",
                ephemeral=True
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "У бота нет прав для отправки сообщений в этот канал.",
                ephemeral=True
            )
        except Exception as e:
            await interaction.response.send_message(
                f"Ошибка: {str(e)}",
                ephemeral=True
            )


class AddOrganizerButton(Button):
    """Button to add an organizer."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            style=discord.ButtonStyle.success,
            label="Добавить организатора",
            custom_id=f"org_add:{guild_id}:{channel_id}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        channel_orgs = organizer_store.get(self.guild_id, self.channel_id)
        if not channel_orgs:
            await interaction.response.send_message(
                "Конфигурация организаторов не найдена.",
                ephemeral=True
            )
            return

        # Check permissions
        if not self._can_manage(interaction, channel_orgs):
            await interaction.response.send_message(
                "Только организатор канала или владелец бота может добавлять организаторов.",
                ephemeral=True
            )
            return

        # Check limit
        if len(channel_orgs.all_organizers()) >= 3:
            await interaction.response.send_message(
                "Достигнут лимит организаторов (максимум 3).",
                ephemeral=True
            )
            return

        # Create select menu with MANAGER_ROLE_ID members
        role = interaction.guild.get_role(MANAGER_ROLE_ID)
        if not role:
            await interaction.response.send_message(
                "Роль менеджера не найдена.",
                ephemeral=True
            )
            return

        options = []
        for member in role.members:
            if member.id not in channel_orgs.all_organizers():
                options.append(
                    discord.SelectOption(
                        label=member.display_name,
                        value=str(member.id)
                    )
                )

        if not options:
            await interaction.response.send_message(
                "Нет доступных пользователей с ролью менеджера.",
                ephemeral=True
            )
            return

        select = AddOrganizerSelect(self.guild_id, self.channel_id, options)
        view = View()
        view.add_item(select)

        await interaction.response.send_message(
            view=compose(text="Выберите пользователя для добавления:", view=view),
            ephemeral=True
        )

    def _can_manage(self, interaction: discord.Interaction, channel_orgs) -> bool:
        """Check if user can manage organizers."""
        # Bot owner can always manage
        if interaction.user.id == BOT_OWNER_ID:
            return True

        # Main organizer of this channel can manage
        if interaction.user.id == channel_orgs.organizer_id:
            return True

        # Additional organizers of this channel can manage
        if interaction.user.id in channel_orgs.additional_organizers:
            return True

        # Users with MANAGER_ROLE_ID can manage if they are an organizer in any tournament channel
        role = interaction.guild.get_role(MANAGER_ROLE_ID)
        if role and role in interaction.user.roles:
            for channel_id in TOURNAMENT_CHANNELS:
                orgs = organizer_store.get(self.guild_id, channel_id)
                if orgs and interaction.user.id in orgs.all_organizers():
                    return True

        return False


class AddOrganizerSelect(Select):
    """Select menu to choose organizer to add."""

    def __init__(self, guild_id: int, channel_id: int, options: list):
        super().__init__(
            placeholder="Выберите организатора",
            options=options,
            custom_id=f"org_add_select:{guild_id}:{channel_id}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        user_id = int(self.values[0])

        channel_orgs = organizer_store.get(self.guild_id, self.channel_id)
        if not channel_orgs:
            await interaction.response.send_message(
                "Конфигурация организаторов не найдена.",
                ephemeral=True
            )
            return

        if not channel_orgs.add_organizer(user_id):
            await interaction.response.send_message(
                "Не удалось добавить организатора (лимит или уже существует).",
                ephemeral=True
            )
            return

        organizer_store.set(self.guild_id, self.channel_id, channel_orgs)

        try:
            from services import tournament_audit_service as audit_svc
            await audit_svc.record_interaction(
                interaction,
                channel_id=self.channel_id,
                tournament_id=channel_orgs.tournament_id or None,
                target_user_id=user_id,
                action=audit_svc.A.ORG_ASSIGN,
                source="organizer",
                after={"role": "additional"},
            )
        except Exception:
            pass

        # Update the original message
        await self._update_message(interaction)

        await interaction.response.send_message(
            f"Организатор добавлен.",
            ephemeral=True
        )

    async def _update_message(self, interaction: discord.Interaction) -> None:
        """Update the organizer management message."""
        # Find which channel has the message ID
        from config import TOURNAMENT_CHANNELS
        from storage.organizer_store import organizer_store

        message_id = None
        update_channel_id = None

        for channel_id in TOURNAMENT_CHANNELS:
            channel_orgs = organizer_store.get(self.guild_id, channel_id)
            if channel_orgs and channel_orgs.message_id:
                message_id = channel_orgs.message_id
                update_channel_id = channel_id
                break

        if not message_id or not update_channel_id:
            return

        try:
            channel = interaction.guild.get_channel(update_channel_id)
            if not channel:
                return

            message = await channel.fetch_message(message_id)

            # Rebuild embed using multi-channel embed
            embed = build_multi_channel_embed(interaction.guild)

            # Rebuild view
            view = OrganizerManagementView(self.guild_id, interaction.guild)

            await message.edit(view=compose(embed, view))
        except Exception as e:
            logger.error("Error updating organizer message: %s", e)


class RemoveOrganizerButton(Button):
    """Button to remove an organizer."""

    def __init__(self, guild_id: int, channel_id: int, organizer_id: int):
        member = None
        # Try to get member from guild if available
        # We'll get the name in the callback
        super().__init__(
            style=discord.ButtonStyle.danger,
            label=f"Удалить @{organizer_id}",
            custom_id=f"org_remove:{guild_id}:{channel_id}:{organizer_id}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.organizer_id = organizer_id

    async def callback(self, interaction: discord.Interaction) -> None:
        channel_orgs = organizer_store.get(self.guild_id, self.channel_id)
        if not channel_orgs:
            await interaction.response.send_message(
                "Конфигурация организаторов не найдена.",
                ephemeral=True
            )
            return

        # Check permissions
        if not self._can_manage(interaction, channel_orgs):
            await interaction.response.send_message(
                "Только организатор канала или владелец бота может удалять организаторов.",
                ephemeral=True
            )
            return

        if not channel_orgs.remove_organizer(self.organizer_id):
            await interaction.response.send_message(
                "Организатор не найден.",
                ephemeral=True
            )
            return

        organizer_store.set(self.guild_id, self.channel_id, channel_orgs)

        try:
            from services import tournament_audit_service as audit_svc
            await audit_svc.record_interaction(
                interaction,
                channel_id=self.channel_id,
                tournament_id=channel_orgs.tournament_id or None,
                target_user_id=self.organizer_id,
                action=audit_svc.A.ORG_REMOVE,
                source="organizer",
            )
        except Exception:
            pass

        # Update the original message
        await self._update_message(interaction)

        await interaction.response.send_message(
            "Организатор удален.",
            ephemeral=True
        )

    def _can_manage(self, interaction: discord.Interaction, channel_orgs) -> bool:
        """Check if user can manage organizers."""
        # Bot owner can always manage
        if interaction.user.id == BOT_OWNER_ID:
            return True

        # Main organizer of this channel can manage
        if interaction.user.id == channel_orgs.organizer_id:
            return True

        # Additional organizers of this channel can manage
        if interaction.user.id in channel_orgs.additional_organizers:
            return True

        # Users with MANAGER_ROLE_ID can manage if they are an organizer in any tournament channel
        role = interaction.guild.get_role(MANAGER_ROLE_ID)
        if role and role in interaction.user.roles:
            for channel_id in TOURNAMENT_CHANNELS:
                orgs = organizer_store.get(self.guild_id, channel_id)
                if orgs and interaction.user.id in orgs.all_organizers():
                    return True

        return False

    async def _update_message(self, interaction: discord.Interaction) -> None:
        """Update the organizer management message."""
        # Find which channel has the message ID
        from config import TOURNAMENT_CHANNELS
        from storage.organizer_store import organizer_store

        message_id = None
        update_channel_id = None

        for channel_id in TOURNAMENT_CHANNELS:
            channel_orgs = organizer_store.get(self.guild_id, channel_id)
            if channel_orgs and channel_orgs.message_id:
                message_id = channel_orgs.message_id
                update_channel_id = channel_id
                break

        if not message_id or not update_channel_id:
            return

        try:
            channel = interaction.guild.get_channel(update_channel_id)
            if not channel:
                return

            message = await channel.fetch_message(message_id)

            # Rebuild embed using multi-channel embed
            embed = build_multi_channel_embed(interaction.guild)

            # Rebuild view
            view = OrganizerManagementView(self.guild_id, interaction.guild)

            await message.edit(view=compose(embed, view))
        except Exception as e:
            logger.error("Error updating organizer message: %s", e)


class TransferOrganizerButton(Button):
    """Button to transfer main organizer role."""

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__(
            style=discord.ButtonStyle.secondary,
            label="Передать права основного организатора",
            custom_id=f"org_transfer:{guild_id}:{channel_id}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        channel_orgs = organizer_store.get(self.guild_id, self.channel_id)
        if not channel_orgs:
            await interaction.response.send_message(
                "Конфигурация организаторов не найдена.",
                ephemeral=True
            )
            return

        # Check permissions
        if not self._can_manage(interaction, channel_orgs):
            await interaction.response.send_message(
                "Только организатор канала или владелец бота может передавать права.",
                ephemeral=True
            )
            return

        # Get all users with MANAGER_ROLE_ID
        manager_role = interaction.guild.get_role(MANAGER_ROLE_ID)
        if not manager_role:
            await interaction.response.send_message(
                "MANAGER_ROLE_ID не настроен.",
                ephemeral=True
            )
            return

        # Get all users who are organizers in any tournament channel
        all_tournament_organizers = set()
        for channel_id in TOURNAMENT_CHANNELS:
            orgs = organizer_store.get(self.guild_id, channel_id)
            if orgs:
                all_tournament_organizers.update(orgs.all_organizers())

        # Create options for users with MANAGER_ROLE_ID who are NOT tournament organizers
        options = []
        for member in manager_role.members:
            if member.id not in all_tournament_organizers:
                options.append(
                    discord.SelectOption(
                        label=member.display_name,
                        value=str(member.id)
                    )
                )

        if not options:
            await interaction.response.send_message(
                "Нет свободных организаторов (все с MANAGER_ROLE_ID уже организаторы в турнирах).",
                ephemeral=True
            )
            return

        select = TransferOrganizerSelect(self.guild_id, self.channel_id, options)
        view = View()
        view.add_item(select)

        await interaction.response.send_message(
            view=compose(text="Выберите нового основного организатора:", view=view),
            ephemeral=True
        )

    def _can_manage(self, interaction: discord.Interaction, channel_orgs) -> bool:
        """Check if user can manage organizers."""
        # Bot owner can always manage
        if interaction.user.id == BOT_OWNER_ID:
            return True

        # Main organizer of this channel can manage
        if interaction.user.id == channel_orgs.organizer_id:
            return True

        # Additional organizers of this channel can manage
        if interaction.user.id in channel_orgs.additional_organizers:
            return True

        # Users with MANAGER_ROLE_ID can manage if they are an organizer in any tournament channel
        role = interaction.guild.get_role(MANAGER_ROLE_ID)
        if role and role in interaction.user.roles:
            for channel_id in TOURNAMENT_CHANNELS:
                orgs = organizer_store.get(self.guild_id, channel_id)
                if orgs and interaction.user.id in orgs.all_organizers():
                    return True

        return False


class TransferOrganizerSelect(Select):
    """Select menu to choose new main organizer."""

    def __init__(self, guild_id: int, channel_id: int, options: list):
        super().__init__(
            placeholder="Выберите нового организатора",
            options=options,
            custom_id=f"org_transfer_select:{guild_id}:{channel_id}"
        )
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def callback(self, interaction: discord.Interaction) -> None:
        new_org_id = int(self.values[0])

        channel_orgs = organizer_store.get(self.guild_id, self.channel_id)
        if not channel_orgs:
            await interaction.response.send_message(
                "Конфигурация организаторов не найдена.",
                ephemeral=True
            )
            return

        if not channel_orgs.transfer_organizer(new_org_id):
            await interaction.response.send_message(
                "Не удалось передать права.",
                ephemeral=True
            )
            return

        organizer_store.set(self.guild_id, self.channel_id, channel_orgs)

        try:
            from services import tournament_audit_service as audit_svc
            await audit_svc.record_interaction(
                interaction,
                channel_id=self.channel_id,
                tournament_id=channel_orgs.tournament_id or None,
                target_user_id=new_org_id,
                action=audit_svc.A.ORG_TRANSFER,
                source="organizer",
                after={"role": "main"},
            )
        except Exception:
            pass

        # Update the original message
        await self._update_message(interaction)

        await interaction.response.send_message(
            "Права основного организатора переданы.",
            ephemeral=True
        )

    async def _update_message(self, interaction: discord.Interaction) -> None:
        """Update the organizer management message."""
        # Find which channel has the message ID
        from config import TOURNAMENT_CHANNELS
        from storage.organizer_store import organizer_store

        message_id = None
        update_channel_id = None

        for channel_id in TOURNAMENT_CHANNELS:
            channel_orgs = organizer_store.get(self.guild_id, channel_id)
            if channel_orgs and channel_orgs.message_id:
                message_id = channel_orgs.message_id
                update_channel_id = channel_id
                break

        if not message_id or not update_channel_id:
            return

        try:
            channel = interaction.guild.get_channel(update_channel_id)
            if not channel:
                return

            message = await channel.fetch_message(message_id)

            # Rebuild embed using multi-channel embed
            embed = build_multi_channel_embed(interaction.guild)

            # Rebuild view
            view = OrganizerManagementView(self.guild_id, interaction.guild)

            await message.edit(view=compose(embed, view))
        except Exception as e:
            logger.error("Error updating organizer message: %s", e)
