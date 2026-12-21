"""Панель организатора — единое CV2-сообщение с ролями ORG-1/2.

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
        from config import ORG_1_ROLE_ID, ORG_2_ROLE_ID
        _ORG_ROLES = [
            (ORG_1_ROLE_ID, "ORG-1"),
            (ORG_2_ROLE_ID, "ORG-2"),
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
        # Авто-освобождение: "role_id:user_id" -> epoch первой
        # зафиксированной минуты без активного турнира (инфо).
        # Реальный отсчёт — idle_observed (секунды, накопленные
        # тиками): простой бота НЕ идёт в зачёт 10 минут.
        self.idle_since: dict[str, float] = {}
        self.idle_observed: dict[str, float] = {}
        # Epoch последнего тика проверки — для оценки gap
        # между тиками (рестарт/простой).
        self.idle_last_tick: float = 0.0

    def to_dict(self) -> dict:
        return {
            "role_holders": {str(k): v for k, v in self.role_holders.items()},
            "guild_id": self.guild_id,
            "message_id": self.message_id,
            "channel_id": self.channel_id,
            "idle_since": self.idle_since,
            "idle_observed": self.idle_observed,
            "idle_last_tick": self.idle_last_tick,
        }

    @classmethod
    def from_dict(cls, data: dict) -> OrgSlotState:
        state = cls()
        state.role_holders = {int(k): v for k, v in data.get("role_holders", {}).items()}
        state.guild_id = data.get("guild_id", 0)
        state.message_id = data.get("message_id", 0)
        state.channel_id = data.get("channel_id", 0)
        state.idle_since = {
            str(k): float(v)
            for k, v in (data.get("idle_since") or {}).items()
        }
        state.idle_observed = {
            str(k): float(v)
            for k, v in (data.get("idle_observed") or {}).items()
        }
        state.idle_last_tick = float(data.get("idle_last_tick") or 0.0)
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


def clear_idle_marks(state: OrgSlotState, role_id: int,
                     user_id: int) -> None:
    """Сбросить накопленное время авто-освобождения держателя.

    Вызывается при любом ручном изменении держателей роли
    (взять/сдать/админский сброс), чтобы повторное назначение
    начинало отсчёт 10 минут заново, а не продолжало старый.
    """
    key = f"{role_id}:{user_id}"
    state.idle_since.pop(key, None)
    state.idle_observed.pop(key, None)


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

    ORG-1/2 держатели сбрасывать чужие роли не могут — для этого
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
    _audit_targets: list[int] = []

    async with _PANEL_LOCK:
        state = load_state()

        # Занята ли роль другими (state ∪ фактические Discord-роли).
        holders = set(state.get_holders(role_id))
        discord_holders = {
            m.id
            for m in getattr(guild, "members", []) or []
            if role_id
            and role_id in {r.id for r in getattr(m, "roles", [])}
        }
        foreign = (holders | discord_holders) - {uid}

        if foreign:
            # --- Роль занята другими: сдать может только администратор
            # за владельца. Сам владелец сюда не попадает (uid исключён
            # из foreign — его ветка «сдать свою» ниже).
            if not _can_reset(interaction.user, guild):
                await interaction.response.send_message(
                    "Сдать роль может только её владелец "
                    "или администратор.",
                    ephemeral=True,
                )
                return
            discord_role = guild.get_role(role_id)
            failed_releases: list[int] = []
            for target_uid in sorted(foreign):
                target = guild.get_member(target_uid)
                member_gone = False
                if target is None:
                    try:
                        target = await guild.fetch_member(target_uid)
                    except discord.NotFound:
                        member_gone = True
                    except Exception:
                        target = None
                # State чистим только когда Discord подтверждает
                # отсутствие роли: успешное remove_roles, роль уже
                # снята или удалена с сервера, либо участника нет
                # на сервере. Иначе — рассинхрон.
                confirmed = member_gone
                if target is not None:
                    member_rids = {
                        r.id for r in getattr(target, "roles", [])
                    }
                    if discord_role is None or role_id not in member_rids:
                        confirmed = True
                    else:
                        try:
                            await target.remove_roles(discord_role)
                            confirmed = True
                        except discord.Forbidden:
                            logger.warning(
                                "org release: Forbidden uid=%s role=%s",
                                target_uid, role_id,
                            )
                        except Exception:
                            logger.exception(
                                "org release: remove_roles failed"
                            )
                if confirmed:
                    while state.remove_holder(role_id, target_uid):
                        pass
                    clear_idle_marks(state, role_id, target_uid)
                    _audit_targets.append(target_uid)
                else:
                    failed_releases.append(target_uid)
            state.guild_id = guild.id
            state.channel_id = interaction.channel_id
            state.message_id = interaction.message.id
            save_state(state)
            if failed_releases:
                result_text = (
                    f"{role_name}: не удалось снять у "
                    f"{len(failed_releases)} участник(ов) — "
                    "проверьте права бота."
                )
            else:
                result_text = f"{role_name} сдана."
            _audit_action = "revoke"
        else:
            # Verify the authoritative role before any ORG slot mutation.
            from services.social_access_style import verify_org_press
            member, denied = await verify_org_press(guild, uid)
            if denied is not None:
                await interaction.response.send_message(
                    denied, ephemeral=True, allowed_mentions=_NO_MENTIONS,
                )
                return
            member_role_ids = {
                r.id for r in getattr(member, "roles", [])
            }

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
                clear_idle_marks(state, role_id, uid)
                state.guild_id = guild.id
                state.channel_id = interaction.channel_id
                state.message_id = interaction.message.id
                save_state(state)
                result_text = f"{role_name} сдана."
                _audit_action = "revoke"
                _audit_targets = [uid]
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
                # Роль «Доступ» обязательна для получения ORG-1/2 —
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
                    clear_idle_marks(state, other_id, uid)
                try:
                    await member.add_roles(discord_role)
                except discord.Forbidden:
                    await interaction.response.send_message(
                        "У бота нет прав для выдачи ролей.", ephemeral=True
                    )
                    return
                if not state.add_holder(role_id, uid):
                    # Роль оказалась занята между проверкой и записью —
                    # откатываем Discord-роль, двойного назначения нет.
                    try:
                        await member.remove_roles(discord_role)
                    except Exception:
                        pass
                    await interaction.response.send_message(
                        "Роль уже занята.", ephemeral=True
                    )
                    return
                clear_idle_marks(state, role_id, uid)
                state.guild_id = guild.id
                state.channel_id = interaction.channel_id
                state.message_id = interaction.message.id
                save_state(state)
                result_text = f"{role_name} взята."
                _audit_action = "grant"
                _audit_targets = [uid]

        new_view = OrgPanelView(guild=guild, state=state)

    if _audit_action and _audit_targets:
        try:
            from services import tournament_audit_service as audit_svc
            for target_uid in _audit_targets:
                await audit_svc.record_interaction(
                    interaction,
                    action=(
                        audit_svc.A.ORG_ROLE_REVOKE
                        if _audit_action == "revoke"
                        else audit_svc.A.ORG_ROLE_GRANT
                    ),
                    source="organizer",
                    target_user_id=target_uid,
                    after={"role": role_name},
                )
        except Exception:
            pass

    try:
        await interaction.response.edit_message(
            view=new_view,
            attachments=[],
            allowed_mentions=_NO_MENTIONS,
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


class OrgPanelView(discord.ui.LayoutView):
    """Единая CV2-панель организатора (persistent, timeout=None).

    Структура: MediaGallery(баннер) → заголовок/описание →
    статусы ORG-1/2 → ряд кнопок ролей → «Сбросить роли».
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

        container.add_item(
            discord.ui.TextDisplay(
                content="## 🪽 ) ノрайз // организаторы"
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
                    f"`{role_name}` — свободна · "
                    f"0/{MAX_ORG_ROLE_HOLDERS}"
                )
        container.add_item(
            discord.ui.TextDisplay(
                content="< Роли\n" + "\n".join(status_lines)
            )
        )
        container.add_item(_sep())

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
        allowed_mentions=_NO_MENTIONS,
    )

    # Save message info
    state.message_id = message.id
    state.channel_id = channel.id
    state.guild_id = guild.id
    save_state(state)

    # Register view for persistence
    bot.add_view(view, message_id=message.id)
