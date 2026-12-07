"""Панель организатора — единое CV2-сообщение с ролями ORG-1/2/3.

Одна постоянная панель: баннер (MediaGallery) + статусы ролей +
динамические кнопки «Взять/Сдать» + «Сбросить роли» (с подтверждением).
Без промежуточных экранов; состояние — OrgSlotState в org_slot.json,
фактические Discord-роли перепроверяются при каждом действии.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING

import discord

from config import (
    ADMIN_USER_IDS,
    BOT_OWNER_ID,
    DATA_DIR,
    MANAGER_ROLE_ID,
)
from utils.banner import (
    MEDIA as BANNER_MEDIA,
    available as banner_available,
    banner_file,
    edit_attachments as banner_edit_attachments,
)

if TYPE_CHECKING:
    from bot import TournamentBot

logger = logging.getLogger(__name__)

# File for storing organizer slot state
DATA_DIR.mkdir(exist_ok=True)
ORG_SLOT_FILE = DATA_DIR / "org_slot.json"
MAX_ORG_ROLE_HOLDERS = 1

# Упоминания владельцев ролей — без пингов
_NO_MENTIONS = discord.AllowedMentions.none()

# Сериализация take/release/reset: файл состояния один, гонки
# двух одновременных «Взять» исключаются блокировкой в процессе.
_PANEL_LOCK = asyncio.Lock()

_ORG_ROLES = None  # lazy: (role_id, "ORG-N") из config


def _org_roles() -> list[tuple[int, str]]:
    global _ORG_ROLES
    if _ORG_ROLES is None:
        from config import ORG_1_ROLE_ID, ORG_2_ROLE_ID, ORG_3_ROLE_ID
        _ORG_ROLES = [
            (ORG_1_ROLE_ID, "ORG-1"),
            (ORG_2_ROLE_ID, "ORG-2"),
            (ORG_3_ROLE_ID, "ORG-3"),
        ]
    return _ORG_ROLES


class OrgSlotState:
    """Состояние слота организатора."""

    def __init__(self):
        # Map role_id to list of user IDs who have that role
        self.role_holders: dict[int, list[int]] = {}
        self.guild_id = 0
        self.message_id = 0
        self.channel_id = 0

    def to_dict(self) -> dict:
        return {
            "role_holders": {str(k): v for k, v in self.role_holders.items()},
            "guild_id": self.guild_id,
            "message_id": self.message_id,
            "channel_id": self.channel_id,
        }

    @classmethod
    def from_dict(cls, data: dict) -> OrgSlotState:
        state = cls()
        state.role_holders = {int(k): v for k, v in data.get("role_holders", {}).items()}
        state.guild_id = data.get("guild_id", 0)
        state.message_id = data.get("message_id", 0)
        state.channel_id = data.get("channel_id", 0)
        return state

    def get_holders(self, role_id: int) -> list[int]:
        """Get list of users who have this role."""
        return self.role_holders.get(role_id, [])

    def add_holder(self, role_id: int, user_id: int) -> bool:
        """Add user to role holders. Returns True if successful."""
        if role_id not in self.role_holders:
            self.role_holders[role_id] = []
        if len(self.role_holders[role_id]) >= MAX_ORG_ROLE_HOLDERS:
            return False
        if user_id not in self.role_holders[role_id]:
            self.role_holders[role_id].append(user_id)
        return True

    def remove_holder(self, role_id: int, user_id: int) -> bool:
        """Remove user from role holders. Returns True if successful."""
        if role_id in self.role_holders and user_id in self.role_holders[role_id]:
            self.role_holders[role_id].remove(user_id)
            return True
        return False


def load_state() -> OrgSlotState:
    """Загрузить состояние из файла."""
    if ORG_SLOT_FILE.exists():
        try:
            with open(ORG_SLOT_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                state = OrgSlotState.from_dict(data)
                # Migrate old format (organizers list) to new format (role_holders dict)
                if hasattr(state, 'organizers') and state.organizers:
                    from config import ORG_1_ROLE_ID
                    state.role_holders = {ORG_1_ROLE_ID: state.organizers}
                    delattr(state, 'organizers')
                return state
        except Exception:
            pass
    return OrgSlotState()


def save_state(state: OrgSlotState) -> None:
    """Сохранить состояние в файл."""
    try:
        with open(ORG_SLOT_FILE, "w", encoding="utf-8") as f:
            json.dump(state.to_dict(), f, indent=2)
    except Exception:
        pass


def _sep(*, large: bool = False) -> discord.ui.Separator:
    spacing = (
        discord.SeparatorSpacing.large
        if large
        else discord.SeparatorSpacing.small
    )
    return discord.ui.Separator(spacing=spacing)


def _holders_map(
    guild: discord.Guild | None, state: OrgSlotState
) -> dict[int, set[int]]:
    """Эффективные держатели ролей: state ∪ фактические Discord-роли.

    Скан guild.members — один проход на все ORG-роли; расхождения
    state/Discord показываются объединением (self-heal при действии).
    """
    roles = _org_roles()
    holders: dict[int, set[int]] = {
        rid: set(state.get_holders(rid)) for rid, _ in roles
    }
    if guild is not None:
        wanted = {rid for rid, _ in roles if rid}
        for member in getattr(guild, "members", []) or []:
            member_rids = {r.id for r in getattr(member, "roles", [])}
            hit = member_rids & wanted
            if not hit:
                continue
            for rid in hit:
                holders[rid].add(member.id)
    return holders


def _display_name(guild: discord.Guild | None, user_id: int) -> str:
    """Короткое имя держателя для статуса — без Discord-упоминаний."""
    if guild is not None:
        member = guild.get_member(user_id)
        if member is not None:
            return f"@{getattr(member, 'display_name', None) or member.name}"
    return f"@{user_id}"


def has_access_role(member) -> bool:
    """Роль «Доступ»: точный ID, без обхода при пустой конфигурации."""
    from services.social_access_style import has_access_role as strict_access
    return strict_access(member)


def _can_reset(user, guild: discord.Guild | None) -> bool:
    """Права на «Сбросить роли»: владелец/админы/менеджер-сервер.

    ORG-1/2/3 держатели сбрасывать чужие роли не могут — для этого
    есть кнопка «Сдать» у владельца роли.
    """
    uid = getattr(user, "id", 0)
    if uid and (uid == BOT_OWNER_ID or uid in ADMIN_USER_IDS):
        return True
    perms = getattr(user, "guild_permissions", None)
    if perms is not None and getattr(perms, "administrator", False):
        return True
    if guild is not None and MANAGER_ROLE_ID:
        user_rids = {r.id for r in getattr(user, "roles", [])}
        if MANAGER_ROLE_ID in user_rids:
            return True
    return False


async def _refresh_public_panel(
    interaction: discord.Interaction,
    guild: discord.Guild,
    state: OrgSlotState,
    new_view: "OrgPanelView",
) -> None:
    """Обновить публичное сообщение панели после изменения слотов."""
    try:
        channel_id = state.channel_id or interaction.channel_id
        channel = guild.get_channel(channel_id) or interaction.channel
        if channel is not None and state.message_id:
            message = await channel.fetch_message(state.message_id)
            att = banner_edit_attachments(message)
            edit_kwargs = {}
            if att is not None:
                edit_kwargs["attachments"] = att
            await message.edit(
                view=new_view,
                allowed_mentions=_NO_MENTIONS,
                **edit_kwargs,
            )
    except Exception:
        logger.exception("org panel refresh failed")


async def _fresh_member(guild: discord.Guild, user) -> object:
    """Свежий Member с актуальными ролями (fallback — interaction.user)."""
    fetch = getattr(guild, "fetch_member", None)
    if fetch is not None:
        try:
            return await fetch(user.id)
        except Exception:
            pass
    return guild.get_member(user.id) or user


async def _handle_role_button(
    interaction: discord.Interaction, slot: int
) -> None:
    """Единый callback кнопок ролей: взять свободную / сдать свою."""
    roles = _org_roles()
    if slot < 0 or slot >= len(roles):
        await interaction.response.send_message(
            "Неизвестная роль.", ephemeral=True
        )
        return
    role_id, role_name = roles[slot]
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message(
            "Панель работает только на сервере.", ephemeral=True
        )
        return
    uid = interaction.user.id
    result_text = ""
    _audit_action = None

    async with _PANEL_LOCK:
        # Verify the authoritative role before any ORG slot mutation.
        from services.social_access_style import verify_org_press
        member, denied = await verify_org_press(guild, uid)
        if denied is not None:
            await interaction.response.send_message(
                denied, ephemeral=True, allowed_mentions=_NO_MENTIONS,
            )
            return
        state = load_state()
        member_role_ids = {
            r.id for r in getattr(member, "roles", [])
        }
        holders = set(state.get_holders(role_id))
        # Фактические Discord-держатели этой роли (перепроверка)
        discord_holders = {
            m.id
            for m in getattr(guild, "members", []) or []
            if role_id
            and role_id in {r.id for r in getattr(m, "roles", [])}
        }
        occupied_by = (holders | discord_holders) - {uid}

        is_own = uid in holders or uid in discord_holders or (
            bool(role_id) and role_id in member_role_ids
        )

        if is_own:
            # --- Сдать свою роль ---
            if not role_id:
                await interaction.response.send_message(
                    "Роль организатора не настроена.", ephemeral=True
                )
                return
            discord_role = guild.get_role(role_id)
            if (
                discord_role is not None
                and role_id in member_role_ids
            ):
                try:
                    await member.remove_roles(discord_role)
                except discord.Forbidden:
                    await interaction.response.send_message(
                        "У бота нет прав для снятия ролей.",
                        ephemeral=True,
                    )
                    return
            while state.remove_holder(role_id, uid):
                pass
            state.guild_id = guild.id
            state.channel_id = interaction.channel_id
            state.message_id = interaction.message.id
            save_state(state)
            result_text = f"{role_name} сдана."
            _audit_action = "revoke"
        elif occupied_by:
            await interaction.response.send_message(
                "Роль уже занята.", ephemeral=True
            )
            return
        else:
            # --- Взять свободную роль ---
            if not role_id:
                await interaction.response.send_message(
                    "Роль организатора не настроена.", ephemeral=True
                )
                return
            discord_role = guild.get_role(role_id)
            if discord_role is None:
                await interaction.response.send_message(
                    f"Роль {role_name} не найдена на сервере.",
                    ephemeral=True,
                )
                return
            # Роль «Доступ» обязательна для получения ORG-1/2/3 —
            # даже при прямом вызове кнопки по ссылке на сообщение.
            if not has_access_role(member):
                await interaction.response.send_message(
                    "Сначала получите роль «Доступ» — заявки принимаются "
                    "в канале ротации доступа.",
                    ephemeral=True,
                )
                return
            # Если у пользователя уже есть другая ORG-роль —
            # сначала снимаем её, затем выдаём новую.
            for other_id, other_name in roles:
                if not other_id or other_id == role_id:
                    continue
                had_state = uid in state.get_holders(other_id)
                had_discord = other_id in member_role_ids
                if not (had_state or had_discord):
                    continue
                other_role = guild.get_role(other_id)
                if other_role is not None and other_id in member_role_ids:
                    try:
                        await member.remove_roles(other_role)
                    except discord.Forbidden:
                        pass
                while state.remove_holder(other_id, uid):
                    pass
            try:
                await member.add_roles(discord_role)
            except discord.Forbidden:
                await interaction.response.send_message(
                    "У бота нет прав для выдачи ролей.", ephemeral=True
                )
                return
            state.add_holder(role_id, uid)
            state.guild_id = guild.id
            state.channel_id = interaction.channel_id
            state.message_id = interaction.message.id
            save_state(state)
            result_text = f"{role_name} взята."
            _audit_action = "grant"

        new_view = OrgPanelView(guild=guild, state=state)

    if _audit_action:
        try:
            from services import tournament_audit_service as audit_svc
            await audit_svc.record_interaction(
                interaction,
                action=(
                    audit_svc.A.ORG_ROLE_REVOKE
                    if _audit_action == "revoke"
                    else audit_svc.A.ORG_ROLE_GRANT
                ),
                source="organizer",
                target_user_id=uid,
                after={"role": role_name},
            )
        except Exception:
            pass

    att = banner_edit_attachments(interaction.message)
    edit_kwargs = {}
    if att is not None:
        edit_kwargs["attachments"] = att
    try:
        await interaction.response.edit_message(
            view=new_view,
            allowed_mentions=_NO_MENTIONS,
            **edit_kwargs,
        )
    except Exception:
        logger.exception("org panel edit failed")
        if not interaction.response.is_done():
            await interaction.response.send_message(
                result_text, ephemeral=True
            )
            return
    # edit_message — это и есть ответ на interaction; отдельный
    # ephemeral не нужен, но подтверждение действия полезно.
    try:
        await interaction.followup.send(result_text, ephemeral=True)
    except Exception:
        pass


class _RoleSlotButton(discord.ui.Button):
    """Кнопка слота ORG-N. Label/style задаются при сборке панели."""

    def __init__(self, slot: int, *, label: str, occupied: bool):
        super().__init__(
            label=label,
            style=(
                discord.ButtonStyle.secondary
                if occupied
                else discord.ButtonStyle.primary
            ),
            custom_id=f"org_panel_role_{slot}",
            disabled=not _org_roles()[slot][0],
        )
        self.slot = slot

    async def callback(self, interaction: discord.Interaction) -> None:
        await _handle_role_button(interaction, self.slot)


class _ResetRolesButton(discord.ui.Button):
    def __init__(self) -> None:
        super().__init__(
            label="Сбросить роли",
            style=discord.ButtonStyle.danger,
            custom_id="org_panel_reset",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if not _can_reset(interaction.user, interaction.guild):
            await interaction.response.send_message(
                "Сброс доступен только владельцу, администратору "
                "или менеджеру сервера.",
                ephemeral=True,
            )
            return
        confirm = discord.ui.View(timeout=60)
        confirm.add_item(_ResetConfirmButton())
        confirm.add_item(_ResetCancelButton())
        await interaction.response.send_message(
            "Сбросить все организаторские роли (ORG-1/2/3) "
            "у всех пользователей?",
            view=confirm,
            ephemeral=True,
        )


class _ResetConfirmButton(discord.ui.Button):
    def __init__(self) -> None:
        super().__init__(
            label="Подтвердить",
            style=discord.ButtonStyle.danger,
            custom_id="org_panel_reset_yes",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if not _can_reset(interaction.user, interaction.guild):
            await interaction.response.send_message(
                "Нет прав на сброс.", ephemeral=True
            )
            return
        guild = interaction.guild
        async with _PANEL_LOCK:
            state = load_state()
            role_ids = [rid for rid, _ in _org_roles() if rid]
            discord_roles = {
                rid: guild.get_role(rid) for rid in role_ids
            }
            for member in getattr(guild, "members", []) or []:
                member_rids = {
                    r.id for r in getattr(member, "roles", [])
                }
                for rid, role in discord_roles.items():
                    if role is not None and rid in member_rids:
                        try:
                            await member.remove_roles(role)
                        except discord.Forbidden:
                            pass
                        except Exception:
                            logger.exception(
                                "org reset: remove_roles failed"
                            )
            state.role_holders = {}
            state.guild_id = guild.id
            save_state(state)
            new_view = OrgPanelView(guild=guild, state=state)

        try:
            from services import tournament_audit_service as audit_svc
            await audit_svc.record_interaction(
                interaction,
                action=audit_svc.A.ORG_RESET,
                source="organizer",
                after={"roles": [n for _, n in _org_roles()]},
            )
        except Exception:
            pass

        # Обновить публичную панель (не ephemeral-карточку подтверждения)
        await _refresh_public_panel(interaction, guild, state, new_view)

        await interaction.response.send_message(
            "Все организаторские роли сброшены.", ephemeral=True
        )


class _ResetCancelButton(discord.ui.Button):
    def __init__(self) -> None:
        super().__init__(
            label="Отмена",
            style=discord.ButtonStyle.secondary,
            custom_id="org_panel_reset_no",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            "Сброс отменён.", ephemeral=True
        )


# ---------------------------------------------------------------------------
# Административная сдача ORG-роли за другого участника
# ---------------------------------------------------------------------------


def _held_org_roles(
    guild: discord.Guild | None,
    state: OrgSlotState,
    member,
) -> list[tuple[int, str]]:
    """ORG-роли, которые реально держит участник (state ∪ Discord)."""
    member_role_ids = {
        r.id for r in getattr(member, "roles", [])
    }
    discord_holders: dict[int, set[int]] = {}
    if guild is not None:
        wanted = {rid for rid, _ in _org_roles() if rid}
        for m in getattr(guild, "members", []) or []:
            hit = {r.id for r in getattr(m, "roles", [])} & wanted
            for rid in hit:
                discord_holders.setdefault(rid, set()).add(m.id)
    uid = getattr(member, "id", 0)
    held = []
    for rid, name in _org_roles():
        if not rid:
            continue
        if uid in state.get_holders(rid) or (
            rid in member_role_ids
        ) or uid in discord_holders.get(rid, set()):
            held.append((rid, name))
    return held


class _AdminReleaseRoleButton(discord.ui.Button):
    """Кнопка «Сдать роль участника» — только для администраторов.

    Права проверяются на сервере при каждом нажатии; кнопка
    видна всем, но не-админам отдаёт ephemeral-отказ.
    """

    def __init__(self) -> None:
        super().__init__(
            label="Сдать роль участника",
            style=discord.ButtonStyle.secondary,
            custom_id="org_panel_admin_release",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if not _can_reset(interaction.user, interaction.guild):
            await interaction.response.send_message(
                "Действие доступно только владельцу, администратору "
                "или менеджеру сервера.",
                ephemeral=True,
            )
            return
        view = _AdminPickUserView()
        await interaction.response.send_message(
            "Выберите участника, у которого нужно снять ORG-роль:",
            view=view,
            ephemeral=True,
        )


class _AdminPickUserView(discord.ui.View):
    """UserSelect организатора для админской сдачи роли."""

    def __init__(self) -> None:
        super().__init__(timeout=120)
        select = discord.ui.UserSelect(
            placeholder="Найдите участника",
            min_values=1,
            max_values=1,
            custom_id="org_admin_pick_user",
        )

        async def _cb(interaction: discord.Interaction, _s=select):
            await self._on_pick(interaction, _s)

        select.callback = _cb
        self.add_item(select)

    @staticmethod
    def _selected_id(select) -> int:
        values = list(getattr(select, "values", None) or [])
        if not values:
            return 0
        selected = values[0]
        uid = getattr(selected, "id", None)
        if uid is None:
            try:
                uid = int(selected)
            except (TypeError, ValueError):
                uid = 0
        try:
            return int(uid)
        except (TypeError, ValueError):
            return 0

    async def _on_pick(
        self, interaction: discord.Interaction,
        select: discord.ui.UserSelect,
    ) -> None:
        # Права перепроверяются на сервере при каждом действии.
        if not _can_reset(interaction.user, interaction.guild):
            await interaction.response.send_message(
                "Действие доступно только владельцу, администратору "
                "или менеджеру сервера.",
                ephemeral=True,
            )
            return
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "Панель работает только на сервере.", ephemeral=True
            )
            return
        user_id = self._selected_id(select)
        if user_id <= 0:
            await interaction.response.edit_message(
                content="Некорректный выбор пользователя.",
                view=None,
            )
            return

        state = load_state()
        member = guild.get_member(user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user_id)
            except Exception:
                member = None
        if member is None:
            await interaction.response.edit_message(
                content="Участник не найден на сервере.", view=None
            )
            return

        held = _held_org_roles(guild, state, member)
        display = getattr(member, "display_name", None) or member.name
        if not held:
            await interaction.response.edit_message(
                content=(
                    f"**{display}** не имеет ORG-роли — "
                    "снимать нечего."
                ),
                view=None,
            )
            return

        role_names = ", ".join(name for _, name in held)
        confirm = _AdminReleaseConfirmView(
            user_id=user_id,
            display_name=display,
            role_ids=[rid for rid, _ in held],
        )
        await interaction.response.edit_message(
            content=(
                f"**{display}** сейчас держит: {role_names}.\n"
                "Снять роль?"
            ),
            view=confirm,
        )


class _AdminReleaseConfirmView(discord.ui.View):
    """Подтверждение админской сдачи ORG-роли."""

    def __init__(
        self, *, user_id: int, display_name: str,
        role_ids: list[int],
    ) -> None:
        super().__init__(timeout=120)
        self.user_id = user_id
        self.display_name = display_name
        self.role_ids = role_ids

        yes = discord.ui.Button(
            label="Сдать роль",
            style=discord.ButtonStyle.danger,
            custom_id=f"org_admin_release_yes:{user_id}",
        )
        yes.callback = self._on_release
        self.add_item(yes)

        no = discord.ui.Button(
            label="Отмена",
            style=discord.ButtonStyle.secondary,
            custom_id=f"org_admin_release_no:{user_id}",
        )
        no.callback = self._on_cancel
        self.add_item(no)

    async def _on_cancel(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            content="Действие отменено.", view=None
        )

    async def _on_release(self, interaction: discord.Interaction) -> None:
        # Права и состояние перепроверяются на сервере
        # непосредственно перед снятием роли.
        if not _can_reset(interaction.user, interaction.guild):
            await interaction.response.send_message(
                "Действие доступно только владельцу, администратору "
                "или менеджеру сервера.",
                ephemeral=True,
            )
            return
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "Панель работает только на сервере.", ephemeral=True
            )
            return

        roles = _org_roles()
        name_by_id = {rid: name for rid, name in roles}
        released: list[str] = []
        new_view = None
        state = None

        async with _PANEL_LOCK:
            state = load_state()
            member = guild.get_member(self.user_id)
            if member is None:
                try:
                    member = await guild.fetch_member(self.user_id)
                except Exception:
                    member = None
            if member is not None:
                member_role_ids = {
                    r.id for r in getattr(member, "roles", [])
                }
                for rid in self.role_ids:
                    role_name = name_by_id.get(rid, f"ORG-{rid}")
                    # member свежий (fetch) — member_role_ids актуален;
                    # state мог отставать, поэтому проверяем оба.
                    still_held = (
                        self.user_id in state.get_holders(rid)
                        or rid in member_role_ids
                    )
                    if not still_held:
                        continue
                    discord_role = guild.get_role(rid)
                    if (
                        discord_role is not None
                        and rid in member_role_ids
                    ):
                        try:
                            await member.remove_roles(discord_role)
                        except discord.Forbidden:
                            await interaction.response.send_message(
                                "У бота нет прав для снятия ролей.",
                                ephemeral=True,
                            )
                            return
                        except Exception:
                            logger.exception(
                                "admin release: remove_roles failed"
                            )
                    while state.remove_holder(rid, self.user_id):
                        pass
                    released.append(role_name)
            # message_id/channel_id публичной панели НЕ трогаем —
            # interaction здесь ephemeral-карточка, её id не является
            # id сообщения панели.
            state.guild_id = guild.id
            save_state(state)
            new_view = OrgPanelView(guild=guild, state=state)

        if not released:
            await interaction.response.edit_message(
                content=(
                    f"**{self.display_name}** больше не держит "
                    "ORG-роль (уже освобождена)."
                ),
                view=None,
            )
            return

        try:
            from services import tournament_audit_service as audit_svc
            await audit_svc.record_interaction(
                interaction,
                action=audit_svc.A.ORG_ROLE_REVOKE,
                source="organizer",
                target_user_id=self.user_id,
                after={
                    "role": ", ".join(released),
                    "admin_forced": True,
                },
            )
        except Exception:
            pass

        await _refresh_public_panel(
            interaction, guild, state, new_view
        )
        await interaction.response.edit_message(
            content=(
                f"ORG-роль ({', '.join(released)}) снята "
                f"с **{self.display_name}**."
            ),
            view=None,
        )


class OrgPanelView(discord.ui.LayoutView):
    """Единая CV2-панель организатора (persistent, timeout=None).

    Структура: MediaGallery(баннер) → заголовок/описание →
    статусы ORG-1/2/3 → ряд кнопок ролей → «Сбросить роли».
    """

    def __init__(
        self,
        guild: discord.Guild | None = None,
        state: OrgSlotState | None = None,
        *,
        timeout: float | None = None,
    ) -> None:
        super().__init__(timeout=timeout)
        state = state if state is not None else load_state()
        roles = _org_roles()
        holders = _holders_map(guild, state)

        container = discord.ui.Container()

        if banner_available():
            container.add_item(
                discord.ui.MediaGallery(
                    discord.MediaGalleryItem(media=BANNER_MEDIA)
                )
            )
            container.add_item(_sep(large=True))

        container.add_item(
            discord.ui.TextDisplay(
                content=(
                    "**ПАНЕЛЬ ОРГАНИЗАТОРА**\n"
                    "Управление организаторскими ролями сервера."
                )
            )
        )
        container.add_item(_sep())

        status_lines = []
        for role_id, role_name in roles:
            role_holders = sorted(holders.get(role_id, ()))
            if role_holders:
                names = ", ".join(
                    _display_name(guild, uid) for uid in role_holders
                )
                status_lines.append(
                    f"`{role_name}` — {names} · "
                    f"{len(role_holders)}/{MAX_ORG_ROLE_HOLDERS}"
                )
            else:
                status_lines.append(
                    f"`{role_name}` — Свободна · "
                    f"0/{MAX_ORG_ROLE_HOLDERS}"
                )
        container.add_item(
            discord.ui.TextDisplay(
                content="**ОРГАНИЗАТОРСКИЕ РОЛИ**\n"
                + "\n".join(status_lines)
            )
        )
        container.add_item(_sep())
        container.add_item(
            discord.ui.TextDisplay(
                content=(
                    "Выберите свободную роль. "
                    "После завершения работы сдайте её."
                )
            )
        )

        row = discord.ui.ActionRow()
        for slot, (role_id, role_name) in enumerate(roles):
            occupied = bool(holders.get(role_id))
            row.add_item(
                _RoleSlotButton(
                    slot,
                    label=(
                        f"Сдать {role_name}"
                        if occupied
                        else f"Взять {role_name}"
                    ),
                    occupied=occupied,
                )
            )
        container.add_item(row)

        row2 = discord.ui.ActionRow()
        row2.add_item(_AdminReleaseRoleButton())
        row2.add_item(_ResetRolesButton())
        container.add_item(row2)

        self.add_item(container)
        self._guild = guild
        self._state = state


async def setup_org_role_message(
    bot: TournamentBot,
    guild: discord.Guild,
    channel: discord.TextChannel
) -> None:
    """Создать/обновить постоянную панель организатора."""
    state = load_state()

    view = OrgPanelView(guild=guild, state=state)

    message = await channel.send(
        view=view,
        file=banner_file(),
        allowed_mentions=_NO_MENTIONS,
    )

    # Save message info
    state.message_id = message.id
    state.channel_id = channel.id
    state.guild_id = guild.id
    save_state(state)

    # Register view for persistence
    bot.add_view(view, message_id=message.id)
