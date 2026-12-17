"""Randomizer — карточка регистрации и распределения.

Утилита, не турнир: без записи в tournament store, без победителя,
без истории турниров, без REP/экономики.
"""
from __future__ import annotations

import logging
import random

import discord

from storage.randomizer_store import randomizer_store
from utils.design import compose
from utils import tournament_art

logger = logging.getLogger(__name__)

_ACCENT = 0x74747D


def _mentions(guild: discord.Guild | None, user_ids: list[int]) -> str:
    if not user_ids:
        return "-# пока никого"
    out = []
    for uid in user_ids:
        member = guild.get_member(uid) if guild else None
        out.append(member.mention if member else f"<@{uid}>")
    return " ".join(out)


def _teams_text(state: dict) -> str:
    teams = state.get("teams_result") or []
    if not teams:
        return ""
    lines = ["**КОМАНДЫ**"]
    for i, members in enumerate(teams, 1):
        lines.append(f"**{i}** · {_mentions(None, members)}")
    return "\n".join(lines)


def card_embed(state: dict, guild: discord.Guild | None = None) -> discord.Embed:
    """Карточка Randomizer в стиле Minimal Manga (как турнирные)."""
    from utils.embeds import _MangaEmbed

    name = str(state.get("name") or "Randomizer")
    teams = int(state.get("teams") or 0)
    per = int(state.get("players") or 0)
    cap = int(state.get("capacity") or teams * per)
    parts = [int(u) for u in state.get("participants") or []]
    if state.get("finished"):
        status = "завершён"
    elif state.get("closed"):
        status = "регистрация закрыта"
    else:
        status = "регистрация открыта"

    embed = _MangaEmbed(title=name, color=_ACCENT)
    embed._no_quote_blocks = True

    lines = [
        f"**{teams} команд × {per} игрока** · {status}",
        f"Участники: **{len(parts)}/{cap}**",
        "",
        _mentions(guild, parts),
    ]
    if state.get("finished") and state.get("teams_result"):
        lines += ["", _teams_text(state)]
        wt = state.get("winner_team")
        if wt is not None and 0 <= int(wt) < len(state["teams_result"]):
            lines.insert(
                lines.index("**КОМАНДЫ**"),
                f"🏆 - {_teams_text(state).splitlines()[int(wt) + 1]}",
            )
    embed.description = "\n".join(lines)
    embed.set_footer(text="Randomizer — случайное распределение, не турнир.")

    if tournament_art.available(tournament_art.RANDOM):
        embed._top_media = f"attachment://{tournament_art.RANDOM}"
        embed._top_media_inside = True
    return embed


def card_file() -> discord.File | None:
    return tournament_art.art_file(tournament_art.RANDOM)


def _needs_art(message) -> bool:
    return not tournament_art.has_art(message, tournament_art.RANDOM)


def _art_kwargs(message) -> dict:
    """attachments для edit: только если иллюстрации ещё нет."""
    f = card_file()
    if f is None or message is None or not _needs_art(message):
        return {}
    return {"attachments": [f]}


def _can_manage(user: discord.Member, guild: discord.Guild, state: dict) -> bool:
    from utils.permissions import is_admin_check
    return user.id == int(state.get("organizer_id") or 0) or is_admin_check(user, guild)


class _JoinButton(discord.ui.Button):
    def __init__(self, rid: str, state: dict):
        closed = bool(state.get("closed") or state.get("finished"))
        full = len(state.get("participants") or []) >= int(state.get("capacity") or 0)
        super().__init__(
            label="Участвовать" if not closed else ("Завершён" if state.get("finished") else "Закрыто"),
            style=discord.ButtonStyle.primary,
            custom_id=f"rz3rnd:join:{rid}",
            disabled=closed or full,
        )
        self.rid = rid

    async def callback(self, interaction: discord.Interaction) -> None:
        ok, reason = await randomizer_store.join(self.rid, interaction.user.id)
        state = await randomizer_store.get(self.rid)
        if state is None:
            await interaction.response.send_message(
                "Randomizer не найден.", ephemeral=True)
            return
        if ok:
            await _edit_card(interaction, state,
                             f"Ты в списке · {len(state['participants'])}/{state['capacity']}")
        else:
            msgs = {
                "duplicate": "Ты уже в списке.",
                "closed": "Регистрация закрыта.",
                "finished": "Randomizer завершён.",
                "full_closed": "Мест нет — регистрация закрыта.",
                "not_found": "Randomizer не найден.",
            }
            await interaction.response.send_message(
                msgs.get(reason, "Не удалось записаться."), ephemeral=True)


class _LeaveButton(discord.ui.Button):
    """Участник выходит только сам и только до закрытия регистрации."""

    def __init__(self, rid: str, state: dict):
        closed = bool(state.get("closed") or state.get("finished"))
        super().__init__(
            label="Выйти", style=discord.ButtonStyle.secondary,
            custom_id=f"rz3rnd:leave:{rid}", disabled=closed)
        self.rid = rid

    async def callback(self, interaction: discord.Interaction) -> None:
        ok, reason = await randomizer_store.leave(
            self.rid, interaction.user.id)
        state = await randomizer_store.get(self.rid)
        if state is None:
            await interaction.response.send_message(
                "Randomizer не найден.", ephemeral=True)
            return
        if ok:
            await _edit_card(interaction, state,
                             f"Ты вышел · {len(state['participants'])}/{state['capacity']}")
        else:
            msgs = {
                "closed": "Регистрация закрыта — выйти нельзя.",
                "finished": "Randomizer завершён.",
                "not_participant": "Ты не в списке участников.",
                "not_found": "Randomizer не найден.",
            }
            await interaction.response.send_message(
                msgs.get(reason, "Не удалось выйти."), ephemeral=True)


class _OrgButton(discord.ui.Button):
    def __init__(self, rid: str, action: str, label: str,
                 style: discord.ButtonStyle, state: dict):
        finished = bool(state.get("finished"))
        disabled = finished or (
            action == "close" and state.get("closed"))
        super().__init__(
            label=label, style=style,
            custom_id=f"rz3rnd:{action}:{rid}", disabled=disabled)
        self.rid = rid
        self.action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        state = await randomizer_store.get(self.rid)
        if state is None:
            await interaction.response.send_message(
                "Randomizer не найден.", ephemeral=True)
            return
        if not _can_manage(interaction.user, interaction.guild, state):
            await interaction.response.send_message(
                "Только организатор или администратор.", ephemeral=True)
            return
        parts = [int(u) for u in state.get("participants") or []]
        teams_n = int(state.get("teams") or 0)

        if self.action == "close":
            state = await randomizer_store.update(
                self.rid, closed=True) or state
            await _edit_card(interaction, state, "Регистрация закрыта.")
            return

        if self.action == "shuffle" and state.get("closed") and parts:
            shuffled = _distribute(parts, teams_n, int(state.get("players") or 0))
            state = await randomizer_store.update(
                self.rid, teams_result=shuffled) or state
            await _edit_card(interaction, state, "Команды перемешаны.")
            return

        if self.action == "finish":
            if not state.get("closed"):
                # Закрываем и проверяем равномерность.
                state = await randomizer_store.update(
                    self.rid, closed=True) or state
            parts = [int(u) for u in state.get("participants") or []]
            if not parts:
                await interaction.response.send_message(
                    "Нет участников.", ephemeral=True)
                return
            uneven = len(parts) % teams_n != 0
            if uneven and not state.get("teams_result"):
                # Неполная регистрация → явное подтверждение.
                confirm = discord.ui.View(timeout=60)
                confirm.add_item(_ConfirmButton(self.rid))
                confirm.add_item(_CancelButton(self.rid))
                await interaction.response.send_message(
                    compose(text=(
                        "### Подтверждение\n"
                        f"Участников {len(parts)} — команды получатся "
                        "неравными. Распределить?"), view=confirm),
                    ephemeral=True)
                return
            if not state.get("teams_result"):
                shuffled = _distribute(
                    parts, teams_n, int(state.get("players") or 0))
                await randomizer_store.finish(
                    self.rid, teams_result=shuffled)
            else:
                await randomizer_store.finish(self.rid)
            state = await randomizer_store.get(self.rid) or state
            if not state.get("finished"):
                await interaction.response.send_message(
                    "Randomizer уже завершён.", ephemeral=True)
                return
            await _edit_card(interaction, state, "Randomizer завершён.")
            await maybe_offer_winner(interaction, state)
            return

        await interaction.response.send_message(
            "Действие недоступно.", ephemeral=True)


async def _refresh_public_card(interaction: discord.Interaction,
                               state: dict) -> bool:
    """Обновить публичную карточку по сохранённым channel_id/message_id.

    Для кнопок на ephemeral-подтверждении interaction.response.
    edit_message редактирует ephemeral, а не карточку — поэтому
    карточка всегда обновляется через channel/message из store.
    """
    try:
        channel = interaction.client.get_channel(
            int(state.get("channel_id") or 0))
        if channel is None:
            channel = await interaction.client.fetch_channel(
                int(state.get("channel_id") or 0))
        msg = await channel.fetch_message(int(state.get("message_id") or 0))
        if msg.author.id != interaction.client.user.id:
            return False
        await msg.edit(
            view=compose(card_embed(state, interaction.guild),
                         RandomizerView(state)),
            allowed_mentions=discord.AllowedMentions.none(),
            **_art_kwargs(msg))
        return True
    except Exception:
        logger.exception("randomizer public card refresh failed")
        return False


class _ConfirmButton(discord.ui.Button):
    def __init__(self, rid: str):
        super().__init__(label="Распределить", style=discord.ButtonStyle.success,
                         custom_id=f"rz3rnd:ok:{rid}")
        self.rid = rid

    async def callback(self, interaction: discord.Interaction) -> None:
        state = await randomizer_store.get(self.rid)
        if state is None or not _can_manage(
                interaction.user, interaction.guild, state):
            await interaction.response.send_message(
                "Нет прав.", ephemeral=True)
            return
        if state.get("finished"):
            # Повторное нажатие — без повторного распределения;
            # карточку всё равно актуализируем на случай рассинхрона.
            await _refresh_public_card(interaction, state)
            await interaction.response.send_message(
                "Randomizer уже завершён.", ephemeral=True)
            return
        parts = [int(u) for u in state.get("participants") or []]
        if not parts:
            await interaction.response.send_message(
                "Нет участников.", ephemeral=True)
            return
        shuffled = _distribute(parts, int(state.get("teams") or 0),
                               int(state.get("players") or 0))
        state = await randomizer_store.finish(
            self.rid, teams_result=shuffled)
        if state is None:
            # Параллельное завершение успело раньше — не перезаписываем.
            state = await randomizer_store.get(self.rid) or {}
        ok = await _refresh_public_card(interaction, state)
        note = ("Randomizer завершён." if ok
                else "Распределено, но карточку обновить не удалось — "
                     "попроси организатора переиздать /randomizer.")
        try:
            if interaction.response.is_done():
                await interaction.followup.send(note, ephemeral=True)
            else:
                await interaction.response.send_message(
                    note, ephemeral=True)
        except Exception:
            pass


class _CancelButton(discord.ui.Button):
    def __init__(self, rid: str):
        super().__init__(label="Отмена", style=discord.ButtonStyle.secondary,
                         custom_id=f"rz3rnd:no:{rid}")
        self.rid = rid

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            content="Отменено.")


def _distribute(parts: list[int], teams_n: int, per: int) -> list[list[int]]:
    """Случайное распределение на teams_n команд.
    При полной регистрации — ровно per игроков в команде;
    при неполной (подтверждённой) — команды получаются неравными."""
    shuffled = list(parts)
    random.shuffle(shuffled)
    n_teams = max(1, teams_n)
    n = len(shuffled)
    base, rem = divmod(n, n_teams)
    out: list[list[int]] = []
    idx = 0
    for i in range(n_teams):
        size = base + (1 if i < rem else 0)
        out.append(shuffled[idx:idx + size])
        idx += size
    return out


async def _edit_card(interaction: discord.Interaction,
                     state: dict, note: str = "") -> None:
    view = RandomizerView(state)
    try:
        if interaction.response.is_done():
            await interaction.edit_original_response(
                view=compose(card_embed(state, interaction.guild), view),
                allowed_mentions=discord.AllowedMentions.none(),
                **_art_kwargs(interaction.message))
        else:
            await interaction.response.edit_message(
                view=compose(card_embed(state, interaction.guild), view),
                allowed_mentions=discord.AllowedMentions.none(),
                **_art_kwargs(interaction.message))
    except Exception:
        logger.exception("randomizer card edit failed")
        if note:
            try:
                await interaction.followup.send(note, ephemeral=True)
            except Exception:
                pass
        return
    if note:
        try:
            await interaction.followup.send(note, ephemeral=True)
        except Exception:
            pass


class RandomizerView(discord.ui.View):
    """Persistent view карточки randomizer (timeout=None)."""

    def __init__(self, state: dict):
        super().__init__(timeout=None)
        rid = str(state.get("id") or "")
        # discord.ui.View раскладывает Button-children по строкам
        # сам — ActionRow как child обычного View запрещён (V2).
        self.add_item(_JoinButton(rid, state))
        self.add_item(_LeaveButton(rid, state))
        self.add_item(_OrgButton(rid, "close", "Закрыть регистрацию",
                                 discord.ButtonStyle.secondary, state))
        self.add_item(_OrgButton(rid, "shuffle", "Перемешать",
                                 discord.ButtonStyle.secondary, state))
        self.add_item(_OrgButton(rid, "finish", "Завершить",
                                 discord.ButtonStyle.success, state))


class _WinnerSelect(discord.ui.Select):
    def __init__(self, rid: str):
        super().__init__(
            placeholder="Выберите команду-победителя",
            min_values=1, max_values=1)
        self.rid = rid

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            idx = int(self.values[0])
        except (TypeError, ValueError):
            await interaction.response.send_message(
                "Некорректный выбор.", ephemeral=True)
            return
        state = await randomizer_store.set_winner(self.rid, idx)
        if state is None:
            await interaction.response.send_message(
                "Не удалось назначить победителя.", ephemeral=True)
            return
        await interaction.response.send_message(
            f"🏆 Команда **{idx + 1}** — победитель.", ephemeral=True)
        await _refresh_public_card(interaction, state)


class _WinnerView(discord.ui.View):
    def __init__(self, rid: str, state: dict):
        super().__init__(timeout=300)
        n = len(state.get("teams_result") or [])
        sel = _WinnerSelect(rid)
        for i in range(n):
            sel.add_option(
                label=f"Команда {i + 1}", value=str(i))
        self.add_item(sel)


async def maybe_offer_winner(interaction: discord.Interaction,
                             state: dict) -> None:
    """После завершения организатор может назначить команду-победителя."""
    if (state.get("finished") and state.get("teams_result")
            and state.get("winner_team") is None
            and _can_manage(interaction.user, interaction.guild, state)):
        rid = str(state.get("id") or "")
        await interaction.followup.send(
            compose(text="### 🏆 Победитель\nВыберите команду-победителя:"),
            view=_WinnerView(rid, state), ephemeral=True)
