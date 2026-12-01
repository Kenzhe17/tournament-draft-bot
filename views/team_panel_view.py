"""Приватная панель команды — Squad Hub Compact UI 3.0.

Одна ephemeral CV2-карточка, внутри которой навигация через
edit_message: панель → управление → подменю → назад. Права и
состав каждый раз перечитываются из team_store (актуальное
состояние PostgreSQL, а не объект на момент создания View).

Структура 3.0:
- капитан: «Управление · команда» — ровно 4 кнопки
  (Пригласить / Состав / Набор / Настройки);
- участник: состав + «Выйти» (+ подтверждение капитанства);
- посторонний: сводка + кнопки вступления.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from typing import Any

import discord

from models.team import (
    DEVICE_LABELS, DEVICES, JOIN_APPLICATIONS, JOIN_MODE_LABELS,
    JOIN_MODES, JOIN_PASSWORD, PLAY_ROLES, PURPOSE_LABELS,
    PURPOSES, TEAM_MAX_MEMBERS, validate_description, validate_team_name,
)
from services import squad_service as svc
from storage import squad_store
from storage.team_store import (
    TeamStoreError, membership_error_text, team_store)
from utils.design import colors
from utils.design.components import btn, option, select
from utils.design.layouts import DesignView

logger = logging.getLogger(__name__)

_NO_MENTIONS = discord.AllowedMentions.none()

# Cooldown повторной публикации рекрутинговой карточки
_PUBLISH_CD: dict[str, float] = {}
_PUBLISH_CD_SECONDS = 300

# Подтверждения выхода/расформирования:
# nonce -> {guild_id, team_id, user_id, role, coords, ts}
# nonce — уникальный идентификатор конкретного подтверждения;
# кнопки «Выйти»/«Отмена» несут его в custom_id и работают только
# со своей операцией. role — роль, показанная в подтверждении
# ('member'|'captain'); coords — (channel_id, message_id)
# публичной карточки, с которой открыто действие.
_PENDING_EXITS: dict[str, dict[str, Any]] = {}
_EXIT_TTL = 300.0

# Координаты исходной публичной карточки, откуда пользователь
# перешёл в приватное управление: (guild_id, team_id, user_id) ->
# {coords, ts}. После изменений состава/настроек эта карточка
# тоже синхронизируется (если она не является привязанной
# рекрутинговой — ту обновляет svc.sync_recruit_card).
_PANEL_ORIGIN: dict[tuple[int, str, int], dict[str, Any]] = {}
_ORIGIN_TTL = 900.0

# Фоновые post-commit задачи синхронизации интерфейса.
_BG_TASKS: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    """Запустить фоновую задачу, удерживая ссылку до завершения."""
    task = asyncio.create_task(coro)
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)


def _err(exc: Exception) -> str:
    return getattr(exc, "message", "") or str(exc) or "Ошибка"


def _b(label: str, style: str, cid: str, cb) -> discord.ui.Button:
    b = btn(label, style=style, custom_id=cid)
    b.callback = cb  # type: ignore[assignment]
    return b


# Discord требует value опции длиной 1..100 — пустое значение
# («Любое») кодируем сентинелом, в callback возвращаем "".
_ANY_VALUE = "__any__"


def _s(options: list, cid: str, placeholder: str, cb) -> discord.ui.Select:
    fixed = []
    for o in options:
        if not o.value:
            o = discord.SelectOption(
                label=o.label, value=_ANY_VALUE,
                description=o.description, emoji=o.emoji,
                default=o.default)
        fixed.append(o)
    s = select(fixed, custom_id=cid, placeholder=placeholder)

    async def _cb(i: discord.Interaction) -> None:
        vals = i.data.get("values")
        if vals:
            i.data["values"] = [
                "" if v == _ANY_VALUE else v for v in vals]
        await cb(i)

    s.callback = _cb  # type: ignore[assignment]
    return s


# ----------------------------------------------------------------------
# Отправка/обновление приватной панели
# ----------------------------------------------------------------------


async def _respond(interaction: discord.Interaction,
                   view: discord.ui.LayoutView) -> None:
    """Отправить или отредактировать приватную панель.

    Публичные сообщения никогда не перезаписываются: edit_message
    допустим только для ephemeral-сообщения, из которого пришёл
    компонент, либо для modal_submit (модалка ephemeral-панели)."""
    resp = interaction.response
    itype = getattr(interaction, "type", None)
    msg = getattr(interaction, "message", None)
    msg_flags = getattr(msg, "flags", None)
    on_ephemeral = bool(getattr(msg_flags, "ephemeral", False))
    can_update = (
        not resp.is_done()
        and itype in (discord.InteractionType.component,
                      discord.InteractionType.modal_submit)
        and (on_ephemeral
             or itype == discord.InteractionType.modal_submit)
    )
    try:
        if can_update:
            await resp.edit_message(view=view)
        elif not resp.is_done():
            await resp.send_message(
                view=view, ephemeral=True,
                allowed_mentions=_NO_MENTIONS)
        else:
            await interaction.followup.send(
                view=view, ephemeral=True,
                allowed_mentions=_NO_MENTIONS)
    except (discord.NotFound, discord.HTTPException):
        try:
            await interaction.followup.send(
                view=view, ephemeral=True,
                allowed_mentions=_NO_MENTIONS)
        except Exception:
            pass


async def _fresh_team_or_denied(interaction: discord.Interaction,
                                team_id: str):
    """Актуальная команда + проверка guild. None — уже отвечено."""
    guild = interaction.guild
    team = await team_store.refresh_from_db(team_id)
    if team is None or team.guild_id != getattr(guild, "id", 0):
        msg = "Команда не найдена или расформирована."
        if interaction.response.is_done():
            await interaction.followup.send(
                msg, ephemeral=True, allowed_mentions=_NO_MENTIONS)
        else:
            await interaction.response.send_message(
                msg, ephemeral=True, allowed_mentions=_NO_MENTIONS)
        return None
    return team


# ----------------------------------------------------------------------
# Исходная публичная карточка и post-mutation синхронизация
# ----------------------------------------------------------------------


def _public_coords(interaction: discord.Interaction
                   ) -> tuple[int, int] | None:
    """(channel_id, message_id) публичного сообщения, с которого
    пришёл компонент. None для ephemeral/ modal-взаимодействий."""
    msg = getattr(interaction, "message", None)
    msg_flags = getattr(msg, "flags", None)
    if msg is None or bool(getattr(msg_flags, "ephemeral", False)):
        return None
    ch_id = getattr(interaction, "channel_id", None) \
        or getattr(getattr(msg, "channel", None), "id", None)
    msg_id = getattr(msg, "id", None)
    if not ch_id or not msg_id:
        return None
    return int(ch_id), int(msg_id)


def _remember_panel_origin(interaction: discord.Interaction,
                           team_id: str) -> None:
    """Запомнить публичную карточку, из которой открыли панель —
    она будет синхронизироваться после изменений команды."""
    guild = interaction.guild
    if guild is None:
        return
    coords = _public_coords(interaction)
    if coords is None:
        return
    _PANEL_ORIGIN[(int(guild.id), team_id,
                   int(interaction.user.id))] = {
        "coords": coords, "ts": time.time()}


def _origin_coords(guild_id: int, team_id: str,
                   user_id: int) -> tuple[int, int] | None:
    item = _PANEL_ORIGIN.get((int(guild_id), team_id, int(user_id)))
    if item is None:
        return None
    if time.time() - item.get("ts", 0) > _ORIGIN_TTL:
        _PANEL_ORIGIN.pop((int(guild_id), team_id, int(user_id)),
                          None)
        return None
    return item.get("coords")


async def _edit_card_at(guild: discord.Guild,
                        coords: tuple[int, int], team) -> bool:
    """Отредактировать конкретное публичное сообщение карточкой
    команды. True — правка выполнена."""
    ch = guild.get_channel(coords[0])
    if ch is None:
        return False
    try:
        msg = await ch.fetch_message(coords[1])
        stats = await svc._recruit_stats(guild, team)
        from views.team_recruit_view import render_recruit_card
        await msg.edit(
            view=await render_recruit_card(guild, team, stats),
            allowed_mentions=_NO_MENTIONS)
        return True
    except (discord.NotFound, discord.Forbidden,
            discord.HTTPException) as exc:
        logger.info("public card edit at %s failed: %s", coords, exc)
        return False


async def _sync_origin_card(guild: discord.Guild, team_id: str,
                            user_id: int) -> None:
    """Синхронизировать исходную публичную карточку, если она не
    является привязанной рекрутинговой (ту обновляет
    svc.sync_recruit_card). Ошибки Discord — только лог: операция
    с составом уже выполнена и не повторяется."""
    coords = _origin_coords(guild.id, team_id, user_id)
    if coords is None:
        return
    team = await team_store.refresh_from_db(team_id)
    if team is None:
        return
    if (team.recruitment_channel_id,
            team.recruitment_message_id) == coords:
        return  # привязанная карточка — синхронизируется отдельно
    try:
        await _edit_card_at(guild, coords, team)
    except Exception as exc:
        logger.info("origin card sync failed: %s", exc)


async def _post_sync(interaction: discord.Interaction,
                     guild: discord.Guild, team_id: str) -> None:
    """Стандартная пост-мутационная синхронизация: привязанная
    рекрутинговая карточка + исходная публичная карточка + хаб."""
    svc.schedule_hub_refresh(guild)
    await svc.sync_recruit_card(interaction.client, guild, team_id)
    await _sync_origin_card(guild, team_id, interaction.user.id)


async def open_team_panel(interaction: discord.Interaction,
                          team_id: str, notice: str = "") -> None:
    """Открыть/перерисовать панель команды (из кнопки или команды)."""
    guild = interaction.guild
    if guild is None:
        await interaction.response.send_message(
            "Команды работают только на сервере.", ephemeral=True)
        return
    _remember_panel_origin(interaction, team_id)
    team = await _fresh_team_or_denied(interaction, team_id)
    if team is None:
        return
    view = await render_team_panel(guild, team, interaction.user.id,
                                   notice=notice)
    await _respond(interaction, view)


async def send_team_panel(interaction: discord.Interaction,
                          team_id: str, notice: str = "") -> None:
    """Отправить панель новым ephemeral-сообщением (после вступления)."""
    team = await team_store.refresh_from_db(team_id)
    if team is None:
        return
    guild = interaction.guild or interaction.client.get_guild(
        team.guild_id)
    if guild is None:
        await interaction.response.send_message(
            notice or "Готово.", allowed_mentions=_NO_MENTIONS)
        return
    view = await render_team_panel(guild, team, interaction.user.id,
                                   notice=notice)
    kwargs = {"ephemeral": True} if interaction.guild is not None else {}
    if interaction.response.is_done():
        await interaction.followup.send(
            view=view, allowed_mentions=_NO_MENTIONS, **kwargs)
        return
    await interaction.response.send_message(
        view=view, allowed_mentions=_NO_MENTIONS, **kwargs)


# ----------------------------------------------------------------------
# Рендеры панелей по роли
# ----------------------------------------------------------------------


async def render_team_panel(guild: discord.Guild, team,
                            user_id: int, *,
                            notice: str = "") -> discord.ui.LayoutView:
    """Приватная панель команды — маршрутизация по актуальной роли."""
    if team.is_captain(user_id):
        return await _render_manage_home(guild, team, notice=notice)
    if team.is_member(user_id):
        return await _render_member_home(guild, team, user_id,
                                         notice=notice)
    return await _render_outsider(guild, team, user_id,
                                  notice=notice)


async def _roster_lines(guild: discord.Guild, team) -> list[str]:
    lines = []
    ordered = sorted(team.members,
                     key=lambda u: 0 if u == team.captain_id else 1)
    for uid in ordered:
        brief = await svc.player_brief(guild.id, uid, guild)
        role = "капитан" if uid == team.captain_id else "участник"
        lines.append(
            f"**{brief['name']}** — {role} · "
            f"SR {svc.fmt_sr(brief['sr'])}")
    return lines


async def _render_manage_home(guild: discord.Guild, team, *,
                              notice: str = "") -> discord.ui.LayoutView:
    """Главная панель капитана — ровно 4 основные кнопки."""
    avg = await svc.team_avg_sr(guild.id, team.members, guild)
    lines = [
        f"**Состав:** {len(team.members)}/{TEAM_MAX_MEMBERS} · "
        f"**Средний SR:** {svc.fmt_sr(avg)}",
        f"**Набор:** {'открыт' if team.recruiting else 'закрыт'}",
    ]
    if notice:
        lines += ["", f"-# {notice}"]

    view = DesignView(
        title=f"Управление · "
              f"{discord.utils.escape_markdown(team.team_name)[:70]}",
        accent=colors.BRAND)
    view.text("\n".join(lines))
    tid = team.team_id

    async def _invite(i):
        await _render_invite_select(i, tid)

    async def _roster(i):
        await _render_members(i, tid)

    async def _recruit(i):
        await _render_recruit_panel(i, tid)

    async def _settings(i):
        await _render_settings(i, tid)

    view.row(
        _b("Пригласить", "primary", "tm:home:invite", _invite),
        _b("Состав", "secondary", "tm:home:roster", _roster),
        _b("Набор", "secondary", "tm:home:recruit", _recruit),
        _b("Настройки", "secondary", "tm:home:settings", _settings),
    )
    return view


async def _render_member_home(guild: discord.Guild, team, user_id: int,
                              *, notice: str = "") -> discord.ui.LayoutView:
    """Панель обычного участника: состав + выход (+ передача
    капитанства, если есть ожидающий запрос)."""
    avg = await svc.team_avg_sr(guild.id, team.members, guild)
    lines = [
        f"**Состав:** {len(team.members)}/{TEAM_MAX_MEMBERS} · "
        f"**Средний SR:** {svc.fmt_sr(avg)}  ",
        f"**Вступление:** {team.join_mode_label}",
        "",
        "**Состав**",
    ]
    lines += await _roster_lines(guild, team)
    if notice:
        lines += ["", f"-# {notice}"]

    view = DesignView(
        title=discord.utils.escape_markdown(team.team_name)[:80],
        accent=colors.BRAND)
    view.text("\n".join(lines)[:3900])
    tid = team.team_id

    pending_transfer = svc.pending_transfer_for(
        guild.id, tid, user_id)

    if pending_transfer:
        async def _capyes(i):
            await _do_confirm_captain(i, tid)

        async def _capno(i):
            svc.cancel_transfer_request(guild.id, tid)
            await open_team_panel(i, tid, notice="Передача отклонена.")

        view.row(
            _b("Принять капитанство", "success", "tm:home:capyes",
               _capyes),
            _b("Отклонить", "secondary", "tm:home:capno", _capno),
        )

    async def _leave(i):
        await _render_exit_confirm_edit(i, tid)

    view.row(_b("Выйти", "danger", "tm:home:leave", _leave))
    return view


async def _render_outsider(guild: discord.Guild, team, user_id: int,
                           *, notice: str = "") -> discord.ui.LayoutView:
    """Сводка чужой команды + кнопки вступления (без лишних действий)."""
    avg = await svc.team_avg_sr(guild.id, team.members, guild)
    lines = [
        f"**Состав:** {len(team.members)}/{TEAM_MAX_MEMBERS} · "
        f"**Средний SR:** {svc.fmt_sr(avg)}  ",
        f"**Вступление:** {team.join_mode_label} · "
        f"**Набор:** {'открыт' if team.recruiting else 'закрыт'}",
    ]
    if team.description:
        lines += ["", team.description[:200]]
    req = team.requirements or {}
    req_bits = []
    if req.get("min_sr"):
        req_bits.append(f"SR от {req['min_sr']}")
    if req.get("device"):
        req_bits.append(
            f"Устройство: {DEVICE_LABELS.get(req['device'], req['device'])}")
    if req.get("role"):
        req_bits.append(f"Роль: {req['role']}")
    if req_bits:
        lines += ["", "**Требования:** " + " · ".join(req_bits)]
    if notice:
        lines += ["", f"-# {notice}"]

    view = DesignView(
        title=discord.utils.escape_markdown(team.team_name)[:80],
        accent=colors.BRAND)
    view.text("\n".join(lines)[:3900])

    row_items = []
    if svc.can_join_open(team):
        async def _join(i, _t=team):
            from views.squad_panels import join_team_action
            await join_team_action(i, _t.team_id, via="open")
        row_items.append(_b("Вступить", "success", "tm:join", _join))
    if svc.can_apply(team):
        from views.squad_panels import open_apply_modal

        async def _apply(i, _t=team):
            await open_apply_modal(i, _t.team_id)
        row_items.append(_b("Подать заявку", "primary", "tm:apply",
                            _apply))
    if svc.needs_password(team):
        from views.squad_panels import open_password_modal

        async def _pw(i, _t=team):
            await open_password_modal(i, _t.team_id)
        row_items.append(_b("Ввести пароль", "secondary", "tm:pw",
                            _pw))
    if row_items:
        view.row(*row_items)
    return view


# ----------------------------------------------------------------------
# Приглашения (UserSelect) — из «Пригласить»
# ----------------------------------------------------------------------


async def _render_invite_select(interaction: discord.Interaction,
                                team_id: str) -> None:
    guild = interaction.guild
    team = await team_store.refresh_from_db(team_id)
    if team is None or not team.is_captain(interaction.user.id):
        await interaction.response.send_message(
            "Только капитан может приглашать.", ephemeral=True)
        return
    if team.is_full():
        await interaction.response.send_message(
            "Состав заполнен — приглашать некуда.", ephemeral=True)
        return
    view = DesignView(title="Пригласить игроков", accent=colors.BRAND)
    view.text("Выберите игроков для приглашения (до 10). "
              "Приглашение действует 24 часа.")
    us = discord.ui.UserSelect(
        placeholder="Выберите игроков…",
        custom_id="tm:invite:users",
        min_values=1, max_values=10)

    async def _cb(i):
        users = i.data.get("users") or []
        ids = [int(u["id"]) for u in users]
        await _send_invites_bulk(i, team_id, ids)

    us.callback = _cb  # type: ignore[assignment]
    view.row(us)
    view.row(_b("Назад", "secondary", "tm:back:inv",
                lambda i: open_team_panel(i, team_id)))
    await interaction.response.edit_message(view=view)


async def _send_invites_bulk(interaction: discord.Interaction,
                             team_id: str, user_ids: list[int]) -> None:
    guild = interaction.guild
    sent, failed = 0, []
    for uid in user_ids:
        try:
            # send_invite отвечает ephemeral — для bulk используем
            # внутреннюю логику без ответа
            team = await team_store.refresh_from_db(team_id)
            if team is None or not team.is_captain(
                    interaction.user.id):
                break
            target = guild.get_member(uid) if guild else None
            if target is None or target.bot or team.is_member(uid) \
                    or uid == interaction.user.id:
                failed.append(str(uid))
                continue
            try:
                other = await team_store.get_membership(guild.id, uid)
            except TeamStoreError:
                # Не удалось проверить членство цели — fail closed:
                # приглашение не создаём (join-path тоже авторитетен).
                failed.append(str(uid))
                continue
            if other is not None and other.team_id != team.team_id:
                failed.append(str(uid))
                continue
            if team.is_full():
                failed.append(str(uid))
                continue
            inv = await squad_store.create_invite(
                guild.id, team.team_id, interaction.user.id, uid)
            if inv is None:
                failed.append(str(uid))
                continue
            try:
                dm = await target.create_dm()
                from views.team_recruit_view import build_invite_dm_view
                avg = await svc.team_avg_sr(guild.id, team.members,
                                            guild)
                msg = await dm.send(
                    view=await build_invite_dm_view(guild, team, inv, avg),
                    allowed_mentions=_NO_MENTIONS)
                await squad_store.set_invite_dm(inv.invite_id, dm.id,
                                                msg.id)
            except (discord.Forbidden, discord.HTTPException):
                pass
            await squad_store.audit(
                guild.id, team.team_id, interaction.user.id,
                "invite_sent", target_id=uid,
                metadata={"invite_id": inv.invite_id})
            sent += 1
        except Exception as exc:
            logger.warning("bulk invite failed for %s: %s", uid, exc)
            failed.append(str(uid))
    view = DesignView(title="Приглашения", accent=colors.BRAND)
    view.text(f"Отправлено: **{sent}**" +
              (f" · пропущено: {len(failed)}" if failed else "") +
              "\n-# Не удалось доставить в ЛС — приглашение доступно "
              "через Squad Hub → Приглашения.")
    view.row(_b("К команде", "primary", "tm:back:inv2",
                lambda i: open_team_panel(i, team_id)))
    await interaction.response.edit_message(view=view)


# ----------------------------------------------------------------------
# Состав (капитан)
# ----------------------------------------------------------------------


async def _render_members(interaction: discord.Interaction,
                          team_id: str) -> None:
    """«Состав» — список участников + один Select для управления."""
    guild = interaction.guild
    team = await team_store.refresh_from_db(team_id)
    if team is None or not team.is_captain(interaction.user.id):
        await interaction.response.send_message(
            "Нет доступа.", ephemeral=True)
        return
    view = DesignView(title="Состав команды", accent=colors.BRAND)
    lines = []
    options = []
    for uid in team.members:
        brief = await svc.player_brief(guild.id, uid, guild)
        role = "капитан" if uid == team.captain_id else "участник"
        lines.append(f"**{brief['name']}** — {role} · "
                     f"SR {svc.fmt_sr(brief['sr'])}")
        if uid != team.captain_id:
            options.append(option(
                label=brief["name"][:100], value=str(uid),
                description=f"SR {svc.fmt_sr(brief['sr'])}"[:100]))
    view.text("\n".join(lines) or "Нет участников")

    if options:
        async def _pick(i):
            vals = i.data.get("values") or []
            if vals:
                await _render_member_card(i, team_id, int(vals[0]))
        view.row(_s(options, "tm:mem:pick", "Управление участником",
                    _pick))
    else:
        view.text(("\n".join(lines) or "Нет участников") +
                  "\n-# Других участников нет.")
    view.row(_b("Назад", "secondary", "tm:mem:back",
                lambda i: open_team_panel(i, team_id)))
    await interaction.response.edit_message(view=view)


async def _render_member_card(interaction: discord.Interaction,
                              team_id: str, target_id: int) -> None:
    guild = interaction.guild
    team = await team_store.refresh_from_db(team_id)
    if team is None or not team.is_captain(interaction.user.id):
        await interaction.response.send_message(
            "Нет доступа.", ephemeral=True)
        return
    if target_id not in team.members:
        await interaction.response.send_message(
            "Игрок не в команде.", ephemeral=True)
        return
    brief = await svc.player_brief(guild.id, target_id, guild)
    is_captain_target = target_id == team.captain_id
    view = DesignView(title=brief["name"], accent=colors.BRAND)
    view.text(
        f"**SR:** {svc.fmt_sr(brief['sr'])}  \n"
        f"**ELO:** {svc.fmt_elo(brief['elo'])}  \n"
        f"**Роль:** {'Капитан' if is_captain_target else 'Участник'}")

    row = discord.ui.ActionRow()

    async def _kick(i):
        await _render_kick_confirm(i, team_id, target_id)

    async def _transfer(i):
        await _do_request_transfer(i, team_id, target_id)

    if not is_captain_target:
        row.add_item(_b("Исключить", "danger", "tm:mem:kick", _kick))
        row.add_item(_b("Передать капитанство", "primary",
                        "tm:mem:transfer", _transfer))
    row.add_item(_b("Назад", "secondary", "tm:mem:back2",
                    lambda i: _render_members(i, team_id)))
    view.row(*row.children)
    await interaction.response.edit_message(view=view)


async def _render_kick_confirm(interaction: discord.Interaction,
                               team_id: str, target_id: int) -> None:
    guild = interaction.guild
    team = await team_store.refresh_from_db(team_id)
    if team is None or not team.is_captain(interaction.user.id):
        return
    brief = await svc.player_brief(guild.id, target_id, guild)
    view = DesignView(title="Исключение участника",
                      accent=colors.BRAND)
    reason = await svc.active_tournament_reason(guild.id, team_id)
    if reason:
        view.text(f"{brief['name']} не может быть исключён.\n{reason}")
        view.row(_b("Назад", "secondary", "tm:kick:back",
                    lambda i: _render_member_card(i, team_id, target_id)))
        await interaction.response.edit_message(view=view)
        return
    view.text(f"Исключить **{brief['name']}** из команды "
              f"**{team.team_name}**?")

    async def _yes(i):
        try:
            await team_store.remove_member(team_id, target_id,
                                           actor_id=i.user.id,
                                           guild_id=guild.id)
        except TeamStoreError as exc:
            await i.response.send_message(_err(exc), ephemeral=True)
            return
        await squad_store.audit(guild.id, team_id, i.user.id,
                                "member_kick", target_id=target_id)
        await _post_sync(i, guild, team_id)
        await i.response.edit_message(view=DesignView(
            title="Исключение", accent=colors.BRAND,
        ).text(f"{brief['name']} исключён из команды."))

    async def _no(i):
        await _render_member_card(i, team_id, target_id)

    view.row(
        _b("Исключить", "danger", "tm:kick:yes", _yes),
        _b("Отмена", "secondary", "tm:kick:no", _no))
    await interaction.response.edit_message(view=view)


# --- передача капитанства ---


async def _do_request_transfer(interaction: discord.Interaction,
                               team_id: str, target_id: int) -> None:
    """Капитан запрашивает передачу — новый капитан подтверждает."""
    guild = interaction.guild
    team = await team_store.refresh_from_db(team_id)
    if team is None or not team.is_captain(interaction.user.id):
        await interaction.response.send_message(
            "Нет доступа.", ephemeral=True)
        return
    if target_id == team.captain_id or target_id not in team.members:
        await interaction.response.send_message(
            "Игрок не может стать капитаном.", ephemeral=True)
        return
    reason = await svc.active_tournament_reason(guild.id, team_id)
    if reason:
        await interaction.response.send_message(reason, ephemeral=True)
        return
    svc.request_captain_transfer(guild.id, team_id, target_id)
    await squad_store.audit(guild.id, team_id, interaction.user.id,
                            "captain_transfer_request",
                            target_id=target_id)
    # DM новому капитану (best effort)
    try:
        target = guild.get_member(target_id)
        if target is not None:
            dm = await target.create_dm()
            view = DesignView(title="Передача капитанства",
                              timeout=None)
            view.text(
                f"**{interaction.user.display_name}** предлагает вам "
                f"стать капитаном команды **{team.team_name}**.\n"
                "-# Подтвердите в течение 5 минут.")

            async def _yes(i, _tid=team_id, _uid=target_id):
                await _do_confirm_captain(i, _tid, via_dm=True)

            async def _no(i, _tid=team_id):
                svc.cancel_transfer_request(guild.id, _tid)
                await i.response.send_message(
                    "Передача отклонена.", ephemeral=True)

            view.row(
                _b("Принять", "success", "tm:capdm:yes", _yes),
                _b("Отклонить", "secondary", "tm:capdm:no", _no))
            await dm.send(view=view, allowed_mentions=_NO_MENTIONS)
    except (discord.Forbidden, discord.HTTPException):
        pass
    # Краткий итог — в текущей панели (без нового сообщения)
    await _render_member_card(interaction, team_id, target_id)


async def _do_confirm_captain(interaction: discord.Interaction,
                              team_id: str, *, via_dm: bool = False) -> None:
    """Новый капитан подтверждает передачу (можно из ЛС)."""
    team = await team_store.refresh_from_db(team_id)
    if team is None:
        await interaction.response.send_message(
            "Команда не найдена.", ephemeral=True)
        return
    gid = int(team.guild_id)
    uid = interaction.user.id
    if not svc.pending_transfer_for(gid, team_id, uid):
        await interaction.response.send_message(
            "Нет активного запроса на передачу капитанства.",
            ephemeral=True)
        return
    if uid not in team.members or uid == team.captain_id:
        await interaction.response.send_message(
            "Вы не можете принять капитанство.", ephemeral=True)
        return
    try:
        await team_store.confirm_captain_transfer(team_id, uid)
    except TeamStoreError as exc:
        await interaction.response.send_message(_err(exc), ephemeral=True)
        return
    svc.consume_transfer_request(gid, team_id, uid)
    await squad_store.audit(gid, team_id, team.captain_id,
                            "captain_transfer", target_id=uid)
    guild = interaction.guild or interaction.client.get_guild(gid)
    if guild is not None:
        await _post_sync(interaction, guild, team_id)
    fresh = await team_store.refresh_from_db(team_id)
    notice = "Вы стали капитаном команды!"
    if via_dm or interaction.guild is None:
        await interaction.response.send_message(notice, ephemeral=True)
    elif fresh is not None:
        view = await render_team_panel(guild, fresh, uid,
                                       notice=notice)
        await _respond(interaction, view)
    # уведомить старого капитана
    if guild is not None:
        try:
            old = guild.get_member(team.captain_id)
            if old is not None:
                dm = await old.create_dm()
                await dm.send(
                    f"Капитанство команды **{team.team_name}** "
                    f"передано <@{uid}>.",
                    allowed_mentions=_NO_MENTIONS)
        except (discord.Forbidden, discord.HTTPException):
            pass


# ----------------------------------------------------------------------
# Набор (капитан): статус + заявки + приглашения + поиск
# ----------------------------------------------------------------------


async def _render_recruit_panel(interaction: discord.Interaction,
                                team_id: str, *,
                                notice: str = "") -> None:
    """«Набор» — весь рекрутинговый функционал в одной панели."""
    guild = interaction.guild
    team = await team_store.refresh_from_db(team_id)
    if team is None or not team.is_captain(interaction.user.id):
        await interaction.response.send_message(
            "Только капитан управляет набором.", ephemeral=True)
        return
    apps = await squad_store.list_pending_applications_for_team(team_id)
    invs = await squad_store.list_pending_invites_for_team(team_id)
    has_card = bool(team.recruitment_channel_id
                    and team.recruitment_message_id)

    lines = [
        f"**Статус:** {'открыт' if team.recruiting else 'закрыт'}",
        f"**Свободных мест:** {team.free_slots()}",
        f"**Заявки:** {len(apps)} · **Приглашения:** {len(invs)}",
        f"**Карточка:** {'опубликована' if has_card else 'не опубликована'}",
    ]
    if notice:
        lines += ["", f"-# {notice}"]
    else:
        lines += ["", "-# Карточка обновляется автоматически "
                      "при изменении состава."]

    view = DesignView(title=f"Набор · "
                            f"{discord.utils.escape_markdown(team.team_name)[:70]}",
                      accent=colors.BRAND)
    view.text("\n".join(lines))
    tid = team.team_id

    async def _apps(i):
        await _render_applications(i, tid)

    async def _invs(i):
        await _render_outgoing_invites(i, tid)

    async def _search(i):
        from views.squad_panels import open_player_search
        await open_player_search(i, tid)

    view.row(
        _b("Заявки", "secondary", "tm:rec2:apps", _apps),
        _b("Приглашения", "secondary", "tm:rec2:invs", _invs),
        _b("Поиск игроков", "secondary", "tm:rec2:search", _search),
    )

    async def _toggle(i):
        await _panel_toggle_recruiting(i, tid)

    async def _publish(i):
        await _panel_publish(i, tid)

    async def _back(i):
        await open_team_panel(i, tid)

    view.row(
        _b("Открыть набор" if not team.recruiting else "Закрыть набор",
           "secondary", "tm:rec2:toggle", _toggle),
        _b("Опубликовать", "primary", "tm:rec2:publish", _publish),
        _b("Назад", "secondary", "tm:rec2:back", _back),
    )
    await interaction.response.edit_message(view=view)


async def _render_outgoing_invites(interaction: discord.Interaction,
                                   team_id: str) -> None:
    """Исходящие приглашения команды — компактный список + select."""
    guild = interaction.guild
    team = await team_store.refresh_from_db(team_id)
    if team is None or not team.is_captain(interaction.user.id):
        await interaction.response.send_message(
            "Только капитан видит приглашения.", ephemeral=True)
        return
    invs = await squad_store.list_pending_invites_for_team(team_id)
    view = DesignView(title="Приглашения команды",
                      accent=colors.BRAND)
    if not invs:
        view.text("Активных приглашений нет.")
        view.row(_b("Назад", "secondary", "tm:oinv:back",
                    lambda i: _render_recruit_panel(i, team_id)))
        await interaction.response.edit_message(view=view)
        return
    lines = [f"**Приглашений:** {len(invs)} — выберите для отзыва."]
    view.text("\n".join(lines))
    options = []
    cache = {}
    for inv in invs[:25]:
        brief = await svc.player_brief(guild.id, inv.invited_user_id,
                                       guild)
        exp = (discord.utils.format_dt(inv.expires_at, style="R")
               if inv.expires_at else "—")
        options.append(option(
            label=brief["name"][:100], value=str(inv.invite_id),
            description=f"до {exp}"[:100]))
        cache[inv.invite_id] = (inv, brief)

    async def _pick(i):
        vals = i.data.get("values") or []
        if vals:
            await _render_outgoing_invite_card(
                i, int(vals[0]), cache.get(int(vals[0])))

    view.row(_s(options, "tm:oinv:pick", "Выберите приглашение", _pick))
    view.row(_b("Назад", "secondary", "tm:oinv:back2",
                lambda i: _render_recruit_panel(i, team_id)))
    await interaction.response.edit_message(view=view)


async def _render_outgoing_invite_card(interaction: discord.Interaction,
                                       invite_id: int,
                                       cached=None) -> None:
    """Карточка исходящего приглашения: данные + отзыв."""
    guild = interaction.guild
    team_failed = False
    try:
        team = await team_store.get_captain_team(
            interaction.user.id, guild_id=interaction.guild_id)
    except TeamStoreError:
        team, team_failed = None, True
    inv = await squad_store.get_invite(invite_id)
    if inv is None or not inv.is_pending or inv.is_expired:
        await interaction.response.send_message(
            "Приглашение недоступно или истекло.", ephemeral=True)
        return
    if team_failed:
        await interaction.response.send_message(
            membership_error_text(
                TeamStoreError("membership_unknown")),
            ephemeral=True)
        return
    if team is None or team.team_id != inv.team_id \
            or not team.is_captain(interaction.user.id):
        await interaction.response.send_message(
            "Только капитан команды может управлять приглашениями.",
            ephemeral=True)
        return
    if cached is None:
        brief = await svc.player_brief(guild.id, inv.invited_user_id,
                                       guild)
    else:
        _, brief = cached

    view = DesignView(title="Приглашение", accent=colors.BRAND)
    view.text(
        f"**{brief['name']}**\n"
        f"-# Отправлено <@{inv.inviter_id}> · "
        f"до {discord.utils.format_dt(inv.expires_at, style='R') if inv.expires_at else '—'}")
    tid = team.team_id

    async def _cancel(i):
        ok = await squad_store.cancel_invite_as_captain(
            invite_id, i.user.id)
        await _render_outgoing_invites(i, tid)
        if not ok:
            await i.response.send_message(
                "Не удалось отозвать приглашение.", ephemeral=True)

    async def _back(i):
        await _render_outgoing_invites(i, tid)

    view.row(
        _b("Отозвать", "danger", f"tm:oinv:no:{invite_id}", _cancel),
        _b("Назад", "secondary", f"tm:oinv:back:{invite_id}", _back))
    await interaction.response.edit_message(view=view)


async def _panel_toggle_recruiting(interaction: discord.Interaction,
                                   team_id: str) -> None:
    team = await team_store.refresh_from_db(team_id)
    if team is None or not team.is_captain(interaction.user.id):
        await interaction.response.send_message(
            "Нет доступа.", ephemeral=True)
        return
    team.recruiting = not team.recruiting
    try:
        await team_store.update_team(team, actor_id=interaction.user.id)
    except TeamStoreError as exc:
        await interaction.response.send_message(
            _err(exc), ephemeral=True)
        return
    await _post_sync(interaction, interaction.guild, team_id)
    await _render_recruit_panel(
        interaction, team_id,
        notice="Набор открыт." if team.recruiting else "Набор закрыт.")


async def _panel_publish(interaction: discord.Interaction,
                         team_id: str) -> None:
    """«Опубликовать» внутри панели — результат в той же панели."""
    guild = interaction.guild
    bot = interaction.client
    team = await team_store.refresh_from_db(team_id)
    if team is None or not team.is_captain(interaction.user.id):
        await interaction.response.send_message(
            "Только капитан публикует набор.", ephemeral=True)
        return
    now = time.time()
    last = _PUBLISH_CD.get(team_id, 0)
    if now - last < _PUBLISH_CD_SECONDS:
        wait = int(_PUBLISH_CD_SECONDS - (now - last))
        await interaction.response.send_message(
            f"Повторная публикация доступна через {wait} сек.",
            ephemeral=True)
        return
    has_card = bool(team.recruitment_channel_id
                    and team.recruitment_message_id)
    if not svc.recruitment_channel_id(guild.id) and not has_card:
        await _render_recruit_panel(
            interaction, team_id,
            notice="Канал рекрутинга не настроен — используйте "
                   "/team status для публикации.")
        return
    try:
        msg = await svc.publish_recruitment_card(
            bot, guild, team, fallback_channel=interaction.channel)
    except Exception as exc:
        logger.warning("publish recruitment failed: %s", exc)
        await interaction.response.send_message(
            "Не удалось опубликовать карточку.", ephemeral=True)
        return
    if msg is None:
        await interaction.response.send_message(
            "Канал рекрутинга недоступен.", ephemeral=True)
        return
    _PUBLISH_CD[team_id] = now
    await squad_store.audit(guild.id, team_id, interaction.user.id,
                            "recruit_publish",
                            metadata={"message_id": msg.id})
    await _render_recruit_panel(
        interaction, team_id, notice="Карточка набора опубликована.")


# ----------------------------------------------------------------------
# Заявки капитана
# ----------------------------------------------------------------------


async def _render_applications(interaction: discord.Interaction,
                               team_id: str) -> None:
    guild = interaction.guild
    team = await team_store.refresh_from_db(team_id)
    if team is None or not team.is_captain(interaction.user.id):
        await interaction.response.send_message(
            "Только капитан видит заявки.", ephemeral=True)
        return
    apps = await squad_store.list_pending_applications_for_team(team_id)
    view = DesignView(title="Заявки на вступление",
                      accent=colors.BRAND)
    if not apps:
        view.text("Активных заявок нет.")
        view.row(_b("Назад", "secondary", "tm:back:apps",
                    lambda i: _render_recruit_panel(i, team_id)))
        await interaction.response.edit_message(view=view)
        return
    lines = [f"**Заявок:** {len(apps)} — выберите для просмотра."]
    view.text("\n".join(lines))
    options = []
    briefs = {}
    for app in apps[:25]:
        brief = await svc.player_brief(guild.id, app.user_id, guild)
        lfg = await squad_store.get_lfg(guild.id, app.user_id)
        desc = ""
        if lfg and lfg.device:
            desc = DEVICE_LABELS.get(lfg.device, lfg.device)
        if lfg and lfg.play_role:
            desc += (" · " if desc else "") + lfg.play_role
        options.append(option(
            label=brief["name"][:100], value=str(app.application_id),
            description=(
                f"SR {svc.fmt_sr(brief['sr'])} · ELO {svc.fmt_elo(brief['elo'])}"
                + (f" · {desc}" if desc else ""))[:100]))
        briefs[app.application_id] = (app, brief)

    async def _pick(i):
        vals = i.data.get("values") or []
        if vals:
            await _render_application_card(
                i, int(vals[0]), briefs.get(int(vals[0])))

    view.row(_s(options, "tm:apps:pick", "Выберите заявку", _pick))
    view.row(_b("Назад", "secondary", "tm:back:apps2",
                lambda i: _render_recruit_panel(i, team_id)))
    await interaction.response.edit_message(view=view)


async def _render_application_card(interaction: discord.Interaction,
                                   app_id: int,
                                   cached=None) -> None:
    guild = interaction.guild
    team_failed = False
    try:
        team = await team_store.get_captain_team(
            interaction.user.id, guild_id=interaction.guild_id)
    except TeamStoreError:
        team, team_failed = None, True
    app = await squad_store.get_application(app_id)
    if app is None or not app.is_pending or app.is_expired:
        await interaction.response.send_message(
            "Заявка недоступна или истекла.", ephemeral=True)
        return
    if team_failed:
        await interaction.response.send_message(
            membership_error_text(TeamStoreError("membership_unknown")),
            ephemeral=True)
        return
    if team is None or team.team_id != app.team_id \
            or not team.is_captain(interaction.user.id):
        await interaction.response.send_message(
            "Только капитан команды может рассматривать заявки.",
            ephemeral=True)
        return
    if cached is None:
        brief = await svc.player_brief(guild.id, app.user_id, guild)
    else:
        _, brief = cached
    lfg = await squad_store.get_lfg(guild.id, app.user_id)

    lines = [
        f"## Заявка — {brief['name']}",
        "",
        f"**SR:** {svc.fmt_sr(brief['sr'])}  ",
        f"**ELO:** {svc.fmt_elo(brief['elo'])}  ",
        f"**Устройство:** "
        f"{DEVICE_LABELS.get(lfg.device if lfg else '', (lfg.device if lfg else '') or '—')}  ",
        f"**Роль:** {(lfg.play_role if lfg else '') or '—'}",
    ]
    if lfg and lfg.purpose:
        lines.append(f"**Цель:** {PURPOSE_LABELS.get(lfg.purpose, lfg.purpose)}")
    if app.message:
        lines += ["", f"«{app.message[:300]}»"]
    lines += ["", "-# Срок заявки: "
              f"{discord.utils.format_dt(app.expires_at, style='R') if app.expires_at else '—'}"]

    view = DesignView(title="Заявка на вступление", accent=colors.BRAND)
    view.text("\n".join(lines)[:3900])
    tid = team.team_id

    async def _accept(i):
        await _do_accept_application(i, app_id, tid)

    async def _decline(i):
        # Капитанство проверяется под FOR UPDATE в той же
        # транзакции, что и обновление заявки — бывший капитан
        # не завершит ранее открытую операцию.
        ok = await squad_store.resolve_application_as_captain(
            app_id, i.user.id, "declined")
        await i.response.send_message(
            "Заявка отклонена." if ok
            else "Заявка уже обработана или права изменились.",
            ephemeral=True)

    async def _profile(i):
        await i.response.send_message(
            view=await _player_profile_view(guild, app.user_id),
            ephemeral=True, allowed_mentions=_NO_MENTIONS)

    row = discord.ui.ActionRow()
    row.add_item(_b("Принять", "success", f"tm:appok:{app_id}", _accept))
    row.add_item(_b("Отклонить", "secondary", f"tm:appno:{app_id}",
                    _decline))
    row.add_item(_b("Профиль", "secondary", f"tm:appprof:{app_id}",
                    _profile))
    row.add_item(_b("Назад", "secondary", f"tm:appback:{app_id}",
                    lambda i: _render_applications(i, tid)))
    view.row(*row.children)
    await interaction.response.edit_message(view=view)


async def _player_profile_view(guild, user_id) -> discord.ui.LayoutView:
    brief = await svc.player_brief(guild.id, user_id, guild)
    lfg = await squad_store.get_lfg(guild.id, user_id)
    view = DesignView(title=brief["name"], accent=colors.BRAND)
    lines = [
        f"**SR:** {svc.fmt_sr(brief['sr'])}  ",
        f"**ELO:** {svc.fmt_elo(brief['elo'])}  ",
    ]
    if lfg and lfg.is_active:
        lines += [
            f"**Устройство:** {DEVICE_LABELS.get(lfg.device, lfg.device or '—')}  ",
            f"**Роль:** {lfg.play_role or '—'}  ",
            f"**Цель:** {PURPOSE_LABELS.get(lfg.purpose, lfg.purpose or '—')}",
        ]
        if lfg.description:
            lines += ["", lfg.description[:300]]
    else:
        lines.append("**LFG:** не активен")
    view.text("\n".join(lines))
    return view


async def _do_accept_application(interaction: discord.Interaction,
                                 app_id: int, team_id: str) -> None:
    """Капитан принимает заявку: атомарное вступление + закрытие заявок."""
    guild = interaction.guild
    # P0.4: актуальные права на момент клика — старый капитан
    # после передачи капитанства управлять заявками не может.
    fresh_team = await team_store.refresh_from_db(team_id)
    if fresh_team is None or not fresh_team.is_captain(
            interaction.user.id):
        await interaction.response.send_message(
            "Только капитан команды может принимать заявки.",
            ephemeral=True)
        return
    app = await squad_store.get_application(app_id)
    if app is None or not app.is_pending:
        await interaction.response.send_message(
            "Заявка уже обработана.", ephemeral=True)
        return
    if app.team_id != team_id:
        await interaction.response.send_message(
            "Заявка не этой команды.", ephemeral=True)
        return
    # Единое атомарное вступление: заявка проверяется и фиксируется
    # внутри той же транзакции (P0.3) — устаревшая кнопка не сможет
    # обойти смену режима/истечение заявки.
    from views.squad_panels import _user_sr
    sr = await _user_sr(app.guild_id, app.user_id)
    try:
        team = await team_store.join_team(
            team_id, app.user_id, app.guild_id, via="application",
            application_id=app_id, sr=sr,
            actor_id=interaction.user.id)
    except TeamStoreError as exc:
        await interaction.response.send_message(
            f"Не удалось принять: {_err(exc)}", ephemeral=True)
        return
    except Exception as exc:
        logger.warning("accept application join failed: %s", exc)
        await interaction.response.send_message(
            "Ошибка базы данных. Попробуйте позже.", ephemeral=True)
        return
    # Остальные заявки/приглашения/LFG игрока закрыты в транзакции.
    # Заявки в заполненную команду закрываем
    if team.is_full():
        await squad_store.cancel_applications_for_team(
            team_id, status="team_full")
    await _post_sync(interaction, guild, team_id)
    await squad_store.audit(guild.id, team_id, interaction.user.id,
                            "application_accept", target_id=app.user_id,
                            metadata={"application_id": app_id})
    await interaction.response.send_message(
        f"Заявка принята — игрок вступил в **{team.team_name}**.",
        ephemeral=True)
    # Уведомить игрока в ЛС (best effort)
    try:
        target = guild.get_member(app.user_id)
        if target is not None:
            dm = await target.create_dm()
            await dm.send(
                f"Ваша заявка в команду **{team.team_name}** принята — "
                "добро пожаловать!",
                allowed_mentions=_NO_MENTIONS)
    except (discord.Forbidden, discord.HTTPException):
        pass
    # Обновить панель капитана
    try:
        fresh = await team_store.refresh_from_db(team_id)
        if fresh is not None:
            view = await render_team_panel(guild, fresh,
                                           interaction.user.id,
                                           notice="Заявка принята.")
            await interaction.edit_original_response(view=view)
    except Exception:
        pass


# ----------------------------------------------------------------------
# Настройки (капитан)
# ----------------------------------------------------------------------


async def _render_settings(interaction: discord.Interaction,
                           team_id: str, *, notice: str = "") -> None:
    """«Настройки» — текущие значения + редактирование."""
    guild = interaction.guild
    team = await team_store.refresh_from_db(team_id)
    if team is None or not team.is_captain(interaction.user.id):
        await interaction.response.send_message(
            "Только капитан настраивает команду.", ephemeral=True)
        return
    view = _build_settings_view(guild, team, notice=notice)
    await interaction.response.edit_message(view=view)


async def _open_settings(interaction: discord.Interaction,
                         team_id: str, notice: str = "") -> None:
    """Открыть настройки после модалки (modal_submit)."""
    team = await _fresh_team_or_denied(interaction, team_id)
    if team is None:
        return
    guild = interaction.guild
    if guild is None:
        guild = interaction.client.get_guild(team.guild_id)
    if guild is None:
        await interaction.followup.send(
            notice or "Готово.", ephemeral=True,
            allowed_mentions=_NO_MENTIONS)
        return
    view = _build_settings_view(guild, team, notice=notice)
    await _respond(interaction, view)


def _build_settings_view(guild: discord.Guild, team, *,
                         notice: str = "") -> discord.ui.LayoutView:
    """Чистый рендер настроек (без проверок — для _open_settings)."""
    req = team.requirements or {}
    req_bits = []
    if req.get("min_sr"):
        req_bits.append(f"SR от {req['min_sr']}")
    if req.get("device"):
        req_bits.append(f"Устройство: {DEVICE_LABELS.get(req['device'], req['device'])}")
    if req.get("role"):
        req_bits.append(f"Роль: {req['role']}")
    pw_note = " (по паролю)" if team.join_mode == JOIN_PASSWORD else ""
    lines = [
        f"**Название:** {team.team_name}",
        f"**Описание:** {team.description or '—'}",
        f"**Цель:** {team.purpose_label}",
        f"**Вступление:** {team.join_mode_label}{pw_note}",
        f"**Требования:** {' · '.join(req_bits) if req_bits else '—'}",
        f"**Набор:** {'открыт' if team.recruiting else 'закрыт'}",
    ]
    if notice:
        lines += ["", f"-# {notice}"]

    view = DesignView(title=f"Настройки · "
                            f"{discord.utils.escape_markdown(team.team_name)[:70]}",
                      accent=colors.BRAND)
    view.text("\n".join(lines))
    tid = team.team_id

    async def _purpose_cb(i):
        val = (i.data.get("values") or [PURPOSES[0]])[0]
        t = await team_store.refresh_from_db(tid)
        if t is None or not t.is_captain(i.user.id):
            await i.response.send_message("Нет доступа.",
                                          ephemeral=True)
            return
        t.purpose = val
        try:
            await team_store.update_team(t, actor_id=i.user.id)
        except TeamStoreError as exc:
            await i.response.send_message(_err(exc), ephemeral=True)
            return
        await squad_store.audit(guild.id, tid, i.user.id,
                                "purpose_change",
                                metadata={"purpose": val})
        await _post_sync(i, guild, tid)
        await _render_settings(i, tid, notice="Цель обновлена.")

    view.row(_s(
        [option(label=PURPOSE_LABELS[p], value=p,
                default=p == team.purpose) for p in PURPOSES],
        "tm:set:purpose", "Цель команды", _purpose_cb))

    async def _edit(i):
        await i.response.send_modal(TeamEditModal(tid))

    async def _joinmode(i):
        await _render_joinmode_select(i, tid)

    async def _req(i):
        await _render_requirements(i, tid)

    async def _back(i):
        await open_team_panel(i, tid)

    view.row(
        _b("Редактировать", "primary", "tm:set:edit", _edit),
        _b("Вступление", "secondary", "tm:set:join", _joinmode),
        _b("Требования", "secondary", "tm:set:req", _req),
        _b("Назад", "secondary", "tm:set:back", _back),
    )
    return view


class TeamEditModal(discord.ui.Modal, title="Редактирование команды"):
    """Текстовые настройки команды: название + описание."""

    def __init__(self, team_id: str):
        super().__init__()
        self.team_id = team_id
        self.name = discord.ui.TextInput(
            label="Название", style=discord.TextStyle.short,
            required=True, min_length=2, max_length=24)
        self.desc = discord.ui.TextInput(
            label="Описание", style=discord.TextStyle.paragraph,
            required=False, max_length=150)
        self.add_item(self.name)
        self.add_item(self.desc)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        err = validate_team_name(self.name.value) \
            or validate_description(self.desc.value or "")
        if err:
            await interaction.response.send_message(err, ephemeral=True)
            return
        team = await team_store.refresh_from_db(self.team_id)
        if team is None or not team.is_captain(interaction.user.id):
            await interaction.response.send_message(
                "Нет доступа.", ephemeral=True)
            return
        team.team_name = self.name.value.strip()
        team.description = (self.desc.value or "").strip()
        try:
            await team_store.update_team(
                team, actor_id=interaction.user.id)
        except TeamStoreError as exc:
            await interaction.response.send_message(
                _err(exc), ephemeral=True)
            return
        await squad_store.audit(team.guild_id, team.team_id,
                                interaction.user.id, "settings_edit",
                                metadata={"name": team.team_name})
        if interaction.guild is not None:
            await _post_sync(interaction, interaction.guild,
                             team.team_id)
        await _open_settings(interaction, team.team_id,
                             notice="Настройки сохранены.")


# --- режим вступления и пароль ---


async def _render_joinmode_select(interaction: discord.Interaction,
                                  team_id: str) -> None:
    view = DesignView(title="Тип вступления", accent=colors.BRAND)
    view.text("Выберите, как игроки могут вступать в команду.")

    async def _cb(i):
        val = (i.data.get("values") or [JOIN_APPLICATIONS])[0]
        team = await team_store.refresh_from_db(team_id)
        if team is None or not team.is_captain(i.user.id):
            await i.response.send_message("Нет доступа.", ephemeral=True)
            return
        if val == JOIN_PASSWORD:
            await i.response.send_modal(TeamPasswordModal(team_id))
            return
        team.join_mode = val
        if val != JOIN_PASSWORD:
            team.password_hash = ""
            team.password = ""
        try:
            await team_store.update_team(
                team, actor_id=i.user.id)
        except TeamStoreError as exc:
            await i.response.send_message(_err(exc), ephemeral=True)
            return
        await _post_sync(i, i.guild, team_id)
        await _render_settings(i, team_id,
                               notice="Настройки вступления обновлены.")

    view.row(_s([option(label=JOIN_MODE_LABELS[m], value=m)
                 for m in JOIN_MODES],
                "tm:m:join:sel", "Тип вступления", _cb))
    view.row(_b("Назад", "secondary", "tm:m:back3",
                lambda i: _render_settings(i, team_id)))
    await interaction.response.edit_message(view=view)


class TeamPasswordModal(discord.ui.Modal, title="Пароль команды"):
    def __init__(self, team_id: str, *, enabling: bool = True):
        super().__init__()
        self.team_id = team_id
        self.enabling = enabling
        self.pw = discord.ui.TextInput(
            label="Пароль (2–64 символа)", style=discord.TextStyle.short,
            required=True, min_length=2, max_length=64)
        self.add_item(self.pw)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        team = await team_store.refresh_from_db(self.team_id)
        if team is None or not team.is_captain(interaction.user.id):
            await interaction.response.send_message(
                "Нет доступа.", ephemeral=True)
            return
        team.set_password(self.pw.value)
        team.join_mode = JOIN_PASSWORD
        try:
            await team_store.update_team(
                team, actor_id=interaction.user.id)
        except TeamStoreError as exc:
            await interaction.response.send_message(
                _err(exc), ephemeral=True)
            return
        if interaction.guild is not None:
            await _post_sync(interaction, interaction.guild,
                             team.team_id)
        await _open_settings(interaction, self.team_id,
                             notice="Включён вход по паролю.")


async def _render_requirements(interaction: discord.Interaction,
                               team_id: str) -> None:
    """Требования к игрокам (3 select'а)."""
    guild = interaction.guild
    team = await team_store.refresh_from_db(team_id)
    if team is None or not team.is_captain(interaction.user.id):
        await interaction.response.send_message(
            "Нет доступа.", ephemeral=True)
        return
    req = dict(team.requirements or {})
    view = DesignView(title="Требования к игрокам",
                      accent=colors.BRAND)
    view.text(
        "Обязательные условия вступления и пожелания капитана.\n"
        "-# Пустое значение — требование не установлено.\n"
        "-# Требование «подтверждённый Free Fire UID» временно "
        "скрыто: сервер не хранит верифицированные UID вне "
        "турниров — пользовательский текст не считается "
        "подтверждением.")

    async def _save(i, **kw):
        req.update(kw)
        # убрать пустые значения; ff_uid_required не поддерживается
        # (нет источника верифицированных UID) — удаляем из
        # сохранённых требований, если он там остался.
        req.pop("ff_uid_required", None)
        req2 = {k: v for k, v in req.items() if v not in ("", None, 0)}
        t = await team_store.refresh_from_db(team_id)
        if t is None or not t.is_captain(i.user.id):
            await i.response.send_message("Нет доступа.", ephemeral=True)
            return
        t.requirements = req2
        try:
            await team_store.update_team(t, actor_id=i.user.id)
        except TeamStoreError as exc:
            await i.response.send_message(_err(exc), ephemeral=True)
            return
        await _post_sync(i, i.guild, team_id)
        await _render_requirements(i, team_id)

    async def _minsr(i):
        val = (i.data.get("values") or ["0"])[0]
        await _save(i, min_sr=float(val) if float(val) > 0 else None)

    async def _dev(i):
        val = (i.data.get("values") or [""])[0]
        await _save(i, device=val or None)

    async def _role(i):
        val = (i.data.get("values") or [""])[0]
        await _save(i, role=val or None)

    cur_min = req.get("min_sr") or 0
    view.row(_s(
        [option(label="Без требований", value="0")] +
        [option(label=f"SR {v:.1f}+", value=str(v))
         for v in (5.0, 6.0, 6.5, 7.0, 7.5, 8.0, 8.5, 9.0)],
        "tm:req:sr", "Минимальный SR",
        _minsr))
    view.row(_s(
        [option(label="Любое", value="")] +
        [option(label=DEVICE_LABELS[d], value=d) for d in DEVICES],
        "tm:req:dev", "Допустимое устройство", _dev))
    view.row(_s(
        [option(label="Любая", value="")] +
        [option(label=r, value=r) for r in PLAY_ROLES],
        "tm:req:role", "Предпочтительная роль", _role))
    view.row(_b("Назад", "secondary", "tm:req:back",
                lambda i: _render_settings(i, team_id)))
    await interaction.response.edit_message(view=view)


# ----------------------------------------------------------------------
# Выход / расформирование (единая красная кнопка «Выйти»)
# ----------------------------------------------------------------------


def _get_pending(nonce: str | None) -> dict | None:
    """Свежая pending-запись по nonce (с проверкой TTL)."""
    if not nonce:
        return None
    item = _PENDING_EXITS.get(nonce)
    if item is None:
        return None
    if time.time() - item.get("ts", 0) > _EXIT_TTL:
        _PENDING_EXITS.pop(nonce, None)
        return None
    return item


async def build_exit_confirm(interaction: discord.Interaction,
                             team) -> discord.ui.LayoutView | None:
    """Карточка подтверждения выхода/расформирования.

    Каждое подтверждение получает уникальный nonce, привязанный к
    guild_id/team_id/user_id/expected_role. Кнопки работают только
    со своей операцией; повторное открытие инвалидирует предыдущее
    подтверждение той же команды. Роль перепроверяется по
    актуальному состоянию PostgreSQL при подтверждении."""
    uid = int(interaction.user.id)
    if not team.is_member(uid):
        return None
    is_cap = team.is_captain(uid)
    role = "captain" if is_cap else "member"
    gid = int(team.guild_id)

    # Координаты публичной карточки: сначала сообщение, с которого
    # пришёл компонент, иначе — запомненная исходная карточка
    # приватной панели.
    coords = _public_coords(interaction)
    if coords is None:
        coords = _origin_coords(gid, team.team_id, uid)

    # Инвалидировать предыдущие подтверждения этой же операции.
    for k, it in list(_PENDING_EXITS.items()):
        if (it.get("guild_id"), it.get("team_id"),
                it.get("user_id")) == (gid, team.team_id, uid):
            _PENDING_EXITS.pop(k, None)

    nonce = secrets.token_hex(6)
    _PENDING_EXITS[nonce] = {
        "guild_id": gid, "team_id": team.team_id, "user_id": uid,
        "role": role, "coords": coords, "ts": time.time()}

    if is_cap:
        view = DesignView(title="Расформирование команды",
                          accent=colors.BRAND)
        view.text(
            f"Вы являетесь капитаном команды **{team.team_name}**.\n"
            "При выходе команда будет расформирована, а все её "
            "участники исключены.")
    else:
        view = DesignView(title="Покинуть команду", accent=colors.BRAND)
        view.text(
            f"Вы действительно хотите выйти из команды "
            f"**{team.team_name}**?")

    async def _yes(i):
        await _confirm_exit(i, nonce)

    async def _no(i):
        _PENDING_EXITS.pop(nonce, None)
        # Вернуться в панель команды — состав не меняется.
        await open_team_panel(i, team.team_id,
                              notice="Действие отменено.")

    view.row(
        _b("Выйти", "danger", f"tm:exit:yes:{nonce}", _yes),
        _b("Отмена", "secondary", f"tm:exit:no:{nonce}", _no))
    return view


async def _render_exit_confirm_edit(interaction: discord.Interaction,
                                    team_id: str) -> None:
    """«Выйти» из приватной панели участника — edit на месте."""
    team = await _fresh_team_or_denied(interaction, team_id)
    if team is None:
        return
    if not team.is_member(interaction.user.id):
        await interaction.response.send_message(
            "Вы не состоите в этой команде.", ephemeral=True)
        return
    view = await build_exit_confirm(interaction, team)
    if view is None:
        await interaction.response.send_message(
            "Вы не состоите в этой команде.", ephemeral=True)
        return
    await interaction.response.edit_message(view=view)


async def _finish_confirm(interaction: discord.Interaction,
                          view: discord.ui.LayoutView) -> None:
    """Завершить отложенное подтверждение: обновить ephemeral-
    сообщение с результатом. При любом сбое Discord — followup;
    исключения не пробрасываются (операция уже в PostgreSQL)."""
    try:
        await interaction.edit_original_response(view=view)
        return
    except Exception as exc:
        logger.info("confirm edit_original failed: %s", exc)
    try:
        if not interaction.response.is_done():
            await interaction.response.edit_message(view=view)
            return
    except Exception as exc:
        logger.info("confirm edit_message failed: %s", exc)
    try:
        await interaction.followup.send(
            view=view, ephemeral=True,
            allowed_mentions=_NO_MENTIONS)
    except Exception as exc:
        logger.info("confirm followup failed: %s", exc)


def _status_view(title: str, text: str) -> discord.ui.LayoutView:
    return DesignView(title=title, accent=colors.BRAND).text(text)


async def _confirm_exit(interaction: discord.Interaction,
                        nonce: str | None = None) -> None:
    """Финальное подтверждение: nonce → guild/team/user/role,
    ACK interaction до длительных PG-операций, повторная проверка
    роли по PG, атомарный выход/расформирование. Post-commit
    синхронизация карт запускается НЕЗАВИСИМО от успеха ответа
    пользователю и никогда не повторяет операцию."""
    if nonce is None:
        cid = str(interaction.data.get("custom_id", ""))
        nonce = cid.rsplit(":", 1)[-1] if ":" in cid else None
    pend = _get_pending(nonce)
    gid_i = interaction.guild.id if interaction.guild else 0
    # Запись должна принадлежать именно этому пользователю и
    # серверу — чужой/устаревший nonce ничего не делает.
    if (pend is None
            or pend.get("guild_id") != gid_i
            or pend.get("user_id") != int(interaction.user.id)):
        await interaction.response.send_message(
            "Подтверждение устарело — откройте действие заново.",
            ephemeral=True)
        return
    # Атомарное одноразовое потребление: параллельное нажатие
    # получит None и завершится.
    taken = _PENDING_EXITS.pop(nonce, None)
    if taken is not pend:
        await interaction.response.send_message(
            "Подтверждение устарело — откройте действие заново.",
            ephemeral=True)
        return

    # ACK до длительных операций PostgreSQL — interaction не
    # должен висеть до Unknown Interaction. Для component это
    # deferred_message_update: результат вернётся правкой того
    # же ephemeral-сообщения через edit_original_response.
    try:
        await interaction.response.defer()
    except Exception as exc:
        logger.info("confirm defer failed: %s", exc)

    tid = pend["team_id"]
    gid = pend["guild_id"]
    uid = pend["user_id"]
    team = await team_store.refresh_from_db(tid)
    if team is None or team.guild_id != gid:
        await _finish_confirm(
            interaction, _status_view("Команда",
                                      "Команда больше не существует."))
        return
    if not team.is_member(uid):
        await _finish_confirm(
            interaction, _status_view("Покинуть команду",
                                      "Вы не состоите в этой команде."))
        return
    # Повторная проверка роли, показанной в подтверждении.
    cur_role = "captain" if team.is_captain(uid) else "member"
    if cur_role != pend.get("role"):
        await _finish_confirm(
            interaction, _status_view(
                "Подтверждение устарело",
                "Ваши права в команде изменились после открытия "
                "подтверждения — действие отменено. Откройте «Выйти» "
                "заново."))
        return

    guild = interaction.guild
    reason = await svc.active_tournament_reason(gid, tid)
    if reason:
        await _finish_confirm(
            interaction, _status_view("Действие недоступно", reason))
        return

    if cur_role == "member":
        try:
            await team_store.leave_team(tid, uid)
        except TeamStoreError as exc:
            await _finish_confirm(
                interaction, _status_view("Ошибка", _err(exc)))
            return
        except Exception as exc:
            logger.warning("leave_team failed: %s", exc)
            await _finish_confirm(
                interaction, _status_view(
                    "Ошибка", "Ошибка базы данных. Попробуйте позже."))
            return
        # Аудит post-commit: его сбой не превращает успешный
        # выход в ошибку операции.
        try:
            await squad_store.audit(gid, tid, uid, "member_leave")
        except Exception as exc:
            logger.info("member_leave audit failed: %s", exc)
        done = DesignView(title="Покинуть команду",
                          accent=colors.BRAND)
        done.text(f"Вы покинули команду **{team.team_name}**.")
        # Post-commit синхронизация запускается ДО ответа
        # пользователю — ошибка edit_message/followup не должна
        # препятствовать обновлению публичной карточки.
        _spawn(_post_leave_sync(
            interaction.client, guild, team, pend))
        await _finish_confirm(interaction, done)
        return

    # captain → расформирование (PG-транзакция внутри)
    name, err = await _disband_team(guild, team, uid)
    if err:
        await _finish_confirm(
            interaction, _status_view("Ошибка", err))
        return
    done = DesignView(title="Расформирование команды",
                      accent=colors.BRAND)
    done.text(f"Команда **{name}** расформирована.")
    # Post-commit архивация карточек — в фоне, с одним retry,
    # независимо от результата ответа пользователю.
    _spawn(_post_disband_sync(guild, team, name, pend))
    await _finish_confirm(interaction, done)


async def _post_leave_sync(client, guild, team, pend) -> None:
    """Discord-синхронизация после выхода участника. Все ошибки —
    только лог: операция уже зафиксирована в PostgreSQL."""
    try:
        svc.schedule_hub_refresh(guild)
        await svc.sync_recruit_card(client, guild, team.team_id)
        await _sync_public_card_after_leave(guild, pend, team)
        # Исходная публичная карточка приватной панели — если она
        # отличается от coords подтверждения и привязанной карты.
        oc = _origin_coords(guild.id, team.team_id,
                            pend.get("user_id"))
        if oc and oc != pend.get("coords"):
            fresh = await team_store.refresh_from_db(team.team_id)
            if fresh is not None:
                await _edit_card_at(guild, oc, fresh)
    except Exception as exc:
        logger.info("post-leave sync failed: %s", exc)


async def _post_disband_sync(guild, team, team_name: str,
                             pend) -> None:
    """Архивация публичных карточек после commit расформирования.

    Рекрутинговая карточка и исходная карточка подтверждения
    получают статус «расформирована», кнопки снимаются. Один
    повтор при временном сбое Discord; ошибки не повторяют
    операцию."""
    coords_set: set[tuple[int, int]] = set()
    if pend.get("coords"):
        coords_set.add(tuple(pend["coords"]))
    if team.recruitment_channel_id and team.recruitment_message_id:
        coords_set.add((int(team.recruitment_channel_id),
                        int(team.recruitment_message_id)))
    okey = (int(guild.id), team.team_id, pend.get("user_id"))
    oc = _PANEL_ORIGIN.pop(okey, None)
    if oc and oc.get("coords"):
        coords_set.add(tuple(oc["coords"]))
    for coords in coords_set:
        await _archive_card(guild, coords, team_name)
    try:
        svc.schedule_hub_refresh(guild)
    except Exception:
        pass


async def _archive_card(guild: discord.Guild,
                        coords: tuple[int, int],
                        team_name: str) -> None:
    """Перевести публичную карточку в статус «расформирована».
    Один retry при временном сбое Discord."""
    from views.team_recruit_view import render_disbanded_card
    for attempt in range(2):
        try:
            ch = guild.get_channel(coords[0])
            if ch is None:
                return
            msg = await ch.fetch_message(coords[1])
            await msg.edit(view=render_disbanded_card(team_name),
                           allowed_mentions=_NO_MENTIONS)
            return
        except (discord.NotFound, discord.Forbidden):
            return
        except Exception as exc:
            logger.info("disband card archive attempt %s failed: %s",
                        attempt, exc)
            if attempt == 0:
                await asyncio.sleep(2)


async def _sync_public_card_after_leave(guild, pend,
                                        team) -> None:
    """Обновить публичную карточку, с которой открыли «Выйти»:
    свежий состав без выбывшего игрока. Ошибки Discord не должны
    повторять выполненную операцию — только лог."""
    coords = pend.get("coords")
    if not coords:
        return
    try:
        fresh = await team_store.refresh_from_db(team.team_id)
        if fresh is None:
            return
        await _edit_card_at(guild, tuple(coords), fresh)
    except Exception as exc:
        logger.info("public card sync after leave failed: %s", exc)


async def _disband_team(guild: discord.Guild, team,
                        actor_id: int) -> tuple[str | None, str | None]:
    """Атомарное расформирование команды.

    Порядок: сначала team_store.disband — одна PG-транзакция с
    проверкой актуального капитана и турнирных ограничений. Только
    после commit закрываются заявки/приглашения/LFG, пишется аудит
    и обновляется Squad Hub. Отклонённая транзакция не трогает
    публичные карточки; сбой Discord после commit не повторяет
    удаление (синхронизация карт — отдельная фоновая задача)."""
    try:
        name = await team_store.disband(team.team_id, actor_id)
    except TeamStoreError as exc:
        return None, _err(exc)
    except Exception as exc:
        logger.warning("disband failed: %s", exc)
        return None, "Ошибка базы данных. Попробуйте позже."
    # Post-commit: закрыть заявки/приглашения/LFG участников.
    for uid in list(team.members):
        try:
            await squad_store.cancel_applications_for_user(
                guild.id, uid, "team_disbanded")
        except Exception as exc:
            logger.info("cancel applications failed: %s", exc)
        try:
            await squad_store.cancel_invites_for_user(
                guild.id, uid, "team_disbanded")
        except Exception as exc:
            logger.info("cancel invites failed: %s", exc)
        try:
            await squad_store.deactivate_lfg_for_user(guild.id, uid)
        except Exception as exc:
            logger.info("deactivate lfg failed: %s", exc)
    try:
        await squad_store.audit(guild.id, None, actor_id,
                                "team_disband",
                                target_id=team.captain_id,
                                metadata={"team_name": name})
    except Exception as exc:
        logger.info("disband audit failed: %s", exc)
    svc.schedule_hub_refresh(guild)
    return name, None


async def open_disband_command(interaction: discord.Interaction,
                               team_id: str) -> None:
    """/team delete — то же подтверждение, что и «Выйти» капитана."""
    guild = interaction.guild
    team = await team_store.refresh_from_db(team_id)
    if team is None:
        await interaction.followup.send(
            "Команда не найдена.", ephemeral=True)
        return
    if not team.is_captain(interaction.user.id):
        await interaction.followup.send(
            "Только капитан может расформировать команду.",
            ephemeral=True)
        return
    view = await build_exit_confirm(interaction, team)
    if view is None:
        await interaction.followup.send(
            "Вы не состоите в этой команде.", ephemeral=True)
        return
    await interaction.followup.send(
        view=view, ephemeral=True, allowed_mentions=_NO_MENTIONS)


# ----------------------------------------------------------------------
# Публикация рекрутинговой карточки (legacy-входы)
# ----------------------------------------------------------------------


async def _do_toggle_recruiting(interaction: discord.Interaction,
                                team_id: str) -> None:
    team = await team_store.refresh_from_db(team_id)
    if team is None or not team.is_captain(interaction.user.id):
        await interaction.response.send_message(
            "Нет доступа.", ephemeral=True)
        return
    team.recruiting = not team.recruiting
    try:
        await team_store.update_team(team, actor_id=interaction.user.id)
    except TeamStoreError as exc:
        await interaction.response.send_message(
            _err(exc), ephemeral=True)
        return
    await _post_sync(interaction, interaction.guild, team_id)
    await open_team_panel(interaction, team_id,
                          notice=("Набор открыт." if team.recruiting
                                  else "Набор закрыт."))


async def _do_publish(interaction: discord.Interaction,
                      team_id: str) -> None:
    guild = interaction.guild
    bot = interaction.client
    team = await team_store.refresh_from_db(team_id)
    if team is None or not team.is_captain(interaction.user.id):
        await interaction.response.send_message(
            "Только капитан публикует набор.", ephemeral=True)
        return
    now = time.time()
    last = _PUBLISH_CD.get(team_id, 0)
    if now - last < _PUBLISH_CD_SECONDS:
        wait = int(_PUBLISH_CD_SECONDS - (now - last))
        await interaction.response.send_message(
            f"Повторная публикация доступна через {wait} сек.",
            ephemeral=True)
        return
    has_card = bool(team.recruitment_channel_id
                    and team.recruitment_message_id)
    if not svc.recruitment_channel_id(guild.id) and not has_card:
        await interaction.response.send_message(
            "Канал рекрутинга не настроен и карточка ещё не "
            "опубликована — используйте /team status.", ephemeral=True)
        return
    try:
        msg = await svc.publish_recruitment_card(
            bot, guild, team, fallback_channel=interaction.channel)
    except Exception as exc:
        logger.warning("publish recruitment failed: %s", exc)
        await interaction.response.send_message(
            "Не удалось опубликовать карточку.", ephemeral=True)
        return
    if msg is None:
        await interaction.response.send_message(
            "Канал рекрутинга недоступен.", ephemeral=True)
        return
    _PUBLISH_CD[team_id] = now
    await squad_store.audit(guild.id, team_id, interaction.user.id,
                            "recruit_publish",
                            metadata={"message_id": msg.id})
    await interaction.response.send_message(
        "Карточка набора опубликована.", ephemeral=True)
