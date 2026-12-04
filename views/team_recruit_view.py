"""Публичная карточка команды — Squad Hub Compact UI 3.0.

Одна актуальная карточка на команду (channel_id/message_id в teams).
Кнопки — persistent DynamicItem ``squad:rec:*``. На публичной
карточке ровно три действия: «Вступить», «Управление», «Выйти».
"""

from __future__ import annotations

import logging
import re

import discord

from models.team import (
    JOIN_APPLICATIONS, JOIN_CLOSED, JOIN_OPEN, JOIN_PASSWORD,
    TEAM_MAX_MEMBERS,
)
from services import squad_service as svc
from storage import squad_store
from storage.team_store import team_store, TeamStoreError
from utils.design.emojis import emoji_component
from utils.design.layouts import DesignView

logger = logging.getLogger(__name__)

_NO_MENTIONS = discord.AllowedMentions.none()

T_JOIN = re.compile(r"^squad:rec:join:(?P<tid>[\w-]+)$")
T_VIEW = re.compile(r"^squad:rec:view:(?P<tid>[\w-]+)$")
T_LEAVE = re.compile(r"^squad:rec:leave:(?P<tid>[\w-]+)$")


async def _team_or_none(team_id: str):
    return await team_store.refresh_from_db(team_id)


async def _member_line(guild: discord.Guild | None, team,
                       uid: int) -> str:
    """Строка участника: имя и SR. Капитан помечается '♛'."""
    name = f"<@{uid}>"
    if guild is not None:
        m = guild.get_member(uid)
        if m is not None:
            name = discord.utils.escape_markdown(m.display_name)
    sr = None
    if guild is not None:
        try:
            brief = await svc.player_brief(guild.id, uid, guild)
            sr = brief.get("sr")
        except Exception:
            pass
    sr_txt = f"{sr:.1f}" if sr is not None else "—"
    crown = "♛ " if uid == team.captain_id else ""
    return f"{crown}{name} — {sr_txt} SR"


async def card_blocks(guild: discord.Guild | None, team,
                      stats: dict) -> list[str]:
    """Текстовые блоки публичной карточки команды (3.0).

    Название — заголовок DesignView. Блок 1: состав/SR, статус
    набора, способ вступления, описание (только если есть).
    Блок 2: состав с SR и свободные места. Разделители между
    блоками — нативные discord.ui.Separator (view.sep()), не
    текстовые линии."""
    head = [
        f"**Состав:** {len(team.members)}/{TEAM_MAX_MEMBERS} · "
        f"**Средний SR:** {svc.fmt_sr(stats.get('avg_sr'))}",
        "",
        f"{'Набор открыт' if team.recruiting else 'Набор закрыт'} · "
        f"Вступление: {team.join_mode_label}",
    ]
    if team.description:
        head += ["", team.description[:200]]

    # Капитан — первым в списке
    ordered = sorted(team.members,
                     key=lambda u: 0 if u == team.captain_id else 1)
    roster = [await _member_line(guild, team, uid) for uid in ordered]
    if team.free_slots():
        roster.append("Свободное место")
    return ["\n".join(head), "\n".join(roster)]


async def card_lines(guild: discord.Guild | None, team,
                     stats: dict) -> list[str]:
    """Плоский список строк карточки — compat-обёртка над
    card_blocks (без текстовых разделителей)."""
    blocks = await card_blocks(guild, team, stats)
    return [line for block in blocks for line in block.split("\n")]


def _render_card_body(view: DesignView, blocks: list[str]) -> None:
    """Тело карточки: блоки TextDisplay + нативные Separator."""
    view.text(blocks[0][:3900])
    view.sep()
    view.text(blocks[1][:3900])
    view.sep()


async def render_recruit_card(guild: discord.Guild | None, team,
                              stats: dict) -> discord.ui.LayoutView:
    """Публичная карточка команды (Squad Hub Compact UI 3.0).

    Три кнопки: «Вступить» (зелёная), «Управление» (синяя,
    только капитану), «Выйти» (красная). Кнопки всегда активны —
    режим вступления и права проверяются в обработчиках по
    актуальным данным PostgreSQL."""
    blocks = await card_blocks(guild, team, stats)
    tid = team.team_id

    view = DesignView(
        title=discord.utils.escape_markdown(team.team_name)[:80],
        timeout=None)
    _render_card_body(view, blocks)
    row = discord.ui.ActionRow()
    row.add_item(discord.ui.Button(
        style=discord.ButtonStyle.success,
        label="Вступить",
        emoji=emoji_component("check"),
        custom_id=f"squad:rec:join:{tid}"))
    row.add_item(discord.ui.Button(
        style=discord.ButtonStyle.primary,
        label="Управление",
        emoji=emoji_component("settings"),
        custom_id=f"squad:rec:view:{tid}"))
    row.add_item(discord.ui.Button(
        style=discord.ButtonStyle.danger,
        label="Выйти",
        emoji=emoji_component("cross"),
        custom_id=f"squad:rec:leave:{tid}"))
    view.row(*row.children)
    return view


async def render_team_info_view(guild: discord.Guild | None, team,
                                stats: dict) -> discord.ui.LayoutView:
    """Та же карточка без кнопок — для посторонних."""
    blocks = await card_blocks(guild, team, stats)
    view = DesignView(
        title=discord.utils.escape_markdown(team.team_name)[:80],
        timeout=None)
    _render_card_body(view, blocks)
    return view


def render_disbanded_card(team_name: str) -> discord.ui.LayoutView:
    """Публичная карточка расформированной команды — без кнопок."""
    view = DesignView(
        title=f"{discord.utils.escape_markdown(team_name)[:70]} "
              "— расформирована",
        timeout=None)
    view.text(
        f"## {discord.utils.escape_markdown(team_name)[:80]}\n\n"
        "Команда расформирована.")
    return view


# ----------------------------------------------------------------------
# Persistent DynamicItem-кнопки
# ----------------------------------------------------------------------


class RecJoinBtn(discord.ui.DynamicItem[discord.ui.Button],
                 template=T_JOIN):
    def __init__(self, custom_id: str) -> None:
        super().__init__(discord.ui.Button(
            style=discord.ButtonStyle.success,
            label="Вступить",
            emoji=emoji_component("check"),
            custom_id=custom_id))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(str(interaction.data.get("custom_id")
                       or item.custom_id))

    async def callback(self, interaction: discord.Interaction) -> None:
        await handle_recruit_join(interaction)


class RecViewBtn(discord.ui.DynamicItem[discord.ui.Button],
                 template=T_VIEW):
    def __init__(self, custom_id: str) -> None:
        super().__init__(discord.ui.Button(
            style=discord.ButtonStyle.primary,
            label="Управление",
            emoji=emoji_component("settings"),
            custom_id=custom_id))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(str(interaction.data.get("custom_id")
                       or item.custom_id))

    async def callback(self, interaction: discord.Interaction) -> None:
        await handle_recruit_view(interaction)


class RecLeaveBtn(discord.ui.DynamicItem[discord.ui.Button],
                  template=T_LEAVE):
    def __init__(self, custom_id: str) -> None:
        super().__init__(discord.ui.Button(
            style=discord.ButtonStyle.danger,
            label="Выйти",
            emoji=emoji_component("cross"),
            custom_id=custom_id))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(str(interaction.data.get("custom_id")
                       or item.custom_id))

    async def callback(self, interaction: discord.Interaction) -> None:
        await handle_recruit_leave(interaction)


class RecruitmentCardView(discord.ui.View):
    """Регистрируется один раз — dispatch по шаблонам squad:rec:*."""

    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(RecJoinBtn("squad:rec:join:0"))
        self.add_item(RecViewBtn("squad:rec:view:0"))
        self.add_item(RecLeaveBtn("squad:rec:leave:0"))


# ----------------------------------------------------------------------
# Обработчики публичных кнопок
# ----------------------------------------------------------------------


def _tid_from(interaction: discord.Interaction) -> str | None:
    cid = str(interaction.data.get("custom_id", ""))
    m = (T_JOIN.match(cid) or T_VIEW.match(cid)
         or T_LEAVE.match(cid))
    return m.group("tid") if m else None


async def handle_recruit_join(interaction: discord.Interaction) -> None:
    """«Вступить» — единая кнопка для всех режимов вступления.

    Порядок: участник → панель; полный состав / закрытый набор →
    приватное сообщение; open → вступление; applications → форма
    заявки; password → модальное окно пароля."""
    guild = interaction.guild
    if guild is None:
        return
    tid = _tid_from(interaction)
    team = await _team_or_none(tid) if tid else None
    if team is None or team.guild_id != guild.id:
        await interaction.response.send_message(
            "Команда больше не существует.", ephemeral=True)
        return
    # Запомнить публичную карточку — после вступления она
    # синхронизируется (состав изменился).
    from views.team_panel_view import _remember_panel_origin
    _remember_panel_origin(interaction, team.team_id)
    from views.squad_panels import (
        join_team_action, open_apply_modal,
        open_password_modal,
    )
    uid = interaction.user.id
    if team.is_member(uid):
        from views.team_panel_view import open_team_panel
        await open_team_panel(interaction, team.team_id)
        return
    if team.is_full():
        await interaction.response.send_message(
            "Состав команды заполнен — свободных мест нет.",
            ephemeral=True)
        return
    if svc.can_join_open(team):
        await join_team_action(interaction, team.team_id, via="open")
        return
    if svc.can_apply(team):
        await open_apply_modal(interaction, team.team_id)
        return
    if svc.needs_password(team):
        await open_password_modal(interaction, team.team_id)
        return
    await interaction.response.send_message(
        "Набор в эту команду закрыт.", ephemeral=True)


async def handle_recruit_view(interaction: discord.Interaction) -> None:
    """«Управление» — приватная панель только для капитана.

    Участникам и посторонним — отказ без раскрытия данных."""
    guild = interaction.guild
    if guild is None:
        return
    tid = _tid_from(interaction)
    team = await _team_or_none(tid) if tid else None
    if team is None or team.guild_id != guild.id:
        await interaction.response.send_message(
            "Команда больше не существует.", ephemeral=True)
        return
    if team.is_captain(interaction.user.id):
        from views.team_panel_view import open_team_panel
        await open_team_panel(interaction, team.team_id)
        return
    await interaction.response.send_message(
        "Управление командой доступно только капитану.",
        ephemeral=True)


async def handle_recruit_leave(interaction: discord.Interaction) -> None:
    """«Выйти» — приватное подтверждение выхода/расформирования.

    Одна кнопка для всех: участнику — подтверждение выхода,
    капитану — подтверждение расформирования, постороннему —
    отказ. Права и роль перепроверяются при подтверждении."""
    guild = interaction.guild
    if guild is None:
        return
    tid = _tid_from(interaction)
    team = await _team_or_none(tid) if tid else None
    if team is None or team.guild_id != guild.id:
        await interaction.response.send_message(
            "Команда больше не существует.", ephemeral=True)
        return
    if not team.is_member(interaction.user.id):
        await interaction.response.send_message(
            "Вы не состоите в этой команде.", ephemeral=True)
        return
    from views.team_panel_view import build_exit_confirm
    view = await build_exit_confirm(interaction, team)
    if view is None:
        await interaction.response.send_message(
            "Вы не состоите в этой команде.", ephemeral=True)
        return
    await interaction.response.send_message(
        view=view, ephemeral=True, allowed_mentions=_NO_MENTIONS)


# ----------------------------------------------------------------------
# Карточка приглашения (DM + fallback)
# ----------------------------------------------------------------------


async def build_invite_dm_view(guild: discord.Guild | None, team,
                               invite: squad_store.SquadInvite,
                               avg_sr: float | None) -> discord.ui.LayoutView:
    """Эфемерная карточка приглашения для ЛС (кнопки живут в рамках
    сессии; после рестарта приглашение доступно через Squad Hub)."""
    lines = [
        f"## {team.team_name} — приглашение",
        "",
        f"**Капитан:** <@{team.captain_id}>  ",
        f"**Состав:** {len(team.members)}/{TEAM_MAX_MEMBERS}  ",
        f"**Средний SR:** {svc.fmt_sr(avg_sr)}  ",
        f"**Цель:** {team.purpose_label}  ",
        f"**Вступление:** {team.join_mode_label}",
    ]
    if team.description:
        lines += ["", team.description[:300]]
    lines += ["", "-# Приглашение действует 24 часа."]

    view = DesignView(title=f"Приглашение в {team.team_name}",
                      timeout=None)
    view.text("\n".join(lines)[:3900])
    row = discord.ui.ActionRow()

    async def _accept(i):
        from views.squad_panels import accept_invite
        await accept_invite(i, invite.invite_id)

    async def _decline(i):
        from views.squad_panels import decline_invite
        await decline_invite(i, invite.invite_id)

    async def _card(i):
        from views.squad_panels import show_invite_card
        await show_invite_card(i, invite.invite_id)

    def _mkbtn(style, label, cid, cb, emoji=None):
        b = discord.ui.Button(style=style, label=label,
                              custom_id=cid, emoji=emoji)
        b.callback = cb  # type: ignore[assignment]
        return b

    row.add_item(_mkbtn(discord.ButtonStyle.success, "Принять",
                        f"squad:invdm:a:{invite.invite_id}", _accept,
                        emoji=emoji_component("check")))
    row.add_item(_mkbtn(discord.ButtonStyle.secondary, "Отклонить",
                        f"squad:invdm:d:{invite.invite_id}", _decline,
                        emoji=emoji_component("cross")))
    row.add_item(_mkbtn(discord.ButtonStyle.secondary,
                        "Посмотреть команду",
                        f"squad:invdm:v:{invite.invite_id}", _card,
                        emoji=emoji_component("group")))
    view.row(*row.children)
    return view


async def invite_card_view(guild: discord.Guild | None, team,
                            invite: squad_store.SquadInvite
                            ) -> discord.ui.LayoutView:
    """Карточка приглашения в ephemeral («Посмотреть команду»)."""
    avg = await svc.team_avg_sr(guild.id, team.members, guild) \
        if guild else None
    return await build_invite_dm_view(guild, team, invite, avg)
