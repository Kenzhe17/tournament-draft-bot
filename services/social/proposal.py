"""Social 3.0 — предложение руки и сердца: компактная карточка.

Состояния: pending / accepted / declined / expired / failed.
Кнопки активны только в pending и только для адресата.

Гонки и дубли:
- ``marriage_store.try_claim_proposal`` резервирует слот в PG до
  отправки карточки — одновременные предложения и повторные
  нажатия не создают второй брак;
- принятие перепроверяет pending-слот и ``spouse_id`` обоих
  участников непосредственно перед подтверждением;
- сам брак записывается атомарно через ``player_stats_store.try_marry``;
- уведомление дедуплицируется через ``marriage_store.record_marriage``.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

import discord

from services.social.cards import em, ui_button
from utils.design.containers import CardBuilder
from storage.marriage_store import marriage_store
from storage.player_stats_store import player_stats_store

logger = logging.getLogger(__name__)

PROPOSAL_TTL_SECONDS = 300  # как в прежней реализации
_STATE_TEXT = {
    "pending": None,  # рендерится динамически
    "accepted": "*Предложение принято.*",
    "declined": "*Предложение отклонено.*",
    "expired": "*Срок предложения истёк.*",
    "failed": "*Не удалось заключить брак.*",
}


async def _get_or_create_stats(guild_id: int, user_id: int, display_name: str):
    from views.profile_view import _default_stats
    stats = await player_stats_store.get(guild_id, user_id)
    if stats is None:
        stats = _default_stats(guild_id, user_id, display_name)
        await player_stats_store.set(stats)
    return stats


def _avatar_url(member) -> str | None:
    avatar = getattr(member, "display_avatar", None)
    url = getattr(avatar, "url", None)
    return url or None


def build_proposal_view(
    proposer,
    target,
    *,
    state: str = "pending",
    guild_id: int | None = None,
) -> "ProposalView":
    view = ProposalView(
        guild_id=guild_id or proposer.guild.id,
        proposer=proposer,
        target=target,
        state=state,
        timeout=PROPOSAL_TTL_SECONDS if state == "pending" else None,
    )
    return view


class ProposalView(discord.ui.LayoutView):
    """LayoutView предложения: компактная social-карточка + действия."""

    def __init__(
        self,
        *,
        guild_id: int,
        proposer,
        target,
        state: str = "pending",
        timeout: float | None = PROPOSAL_TTL_SECONDS,
    ) -> None:
        super().__init__(timeout=timeout)
        self.guild_id = guild_id
        self.proposer = proposer
        self.target = target
        self.state = state
        self._lock = asyncio.Lock()

        card = CardBuilder(title="Предложение руки и сердца")
        body = (
            f"**Инициатор:** {proposer.mention}\n"
            f"**Получатель:** {target.mention}\n\n"
            "Связать свои судьбы на r!z3?"
        )
        avatar = _avatar_url(target) or _avatar_url(proposer)
        if avatar:
            card.section_text(body, thumbnail=avatar)
        else:
            card.text(body)
        card.sep()
        status = _STATE_TEXT.get(state)
        if status is None:
            status = f"*Ожидаем решения {target.mention}.*"
        card.text(status)

        accept = ui_button(
            "Принять", emoji_key="ring", style="success",
            disabled=state != "pending",
        )
        decline = ui_button(
            "Отклонить", emoji_key="cross", style="secondary",
            disabled=state != "pending",
        )
        accept.callback = self._on_accept
        decline.callback = self._on_decline
        card.row(accept, decline)
        self.add_item(card.build())

    async def _release_pending(self) -> None:
        """Снять PG-резерв предложения (best-effort, не роняет flow)."""
        try:
            await marriage_store.resolve_proposal(
                self.guild_id, self.proposer.id, self.target.id
            )
        except Exception:
            logger.debug("proposal release failed", exc_info=True)

    async def _pending_valid(self) -> bool:
        """Pending-слот ещё актуален для этой пары."""
        try:
            peer_t = await marriage_store.proposal_peer(
                self.guild_id, self.target.id
            )
            peer_p = await marriage_store.proposal_peer(
                self.guild_id, self.proposer.id
            )
            return peer_t == self.proposer.id and peer_p == self.target.id
        except Exception:
            # При сбое БД не блокируем принятие: атомарный try_marry
            # остаётся финальной защитой от двойного брака.
            logger.debug("proposal peer check failed", exc_info=True)
            return True

    async def on_timeout(self) -> None:
        if self.state != "pending":
            return
        async with self._lock:
            if self.state != "pending":
                return
            self.state = "expired"
            await self._release_pending()
        await self._edit_state()

    async def _edit_state(self) -> None:
        msg = getattr(self, "message", None)
        if msg is None:
            return
        new_view = build_proposal_view(
            self.proposer, self.target, state=self.state,
            guild_id=self.guild_id)
        try:
            await msg.edit(view=new_view)
        except Exception:
            logger.debug("proposal state edit failed", exc_info=True)

    # -- обработчики кнопок (привязаны в __init__) --

    async def _check_target(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.target.id:
            await interaction.response.send_message(
                "Это предложение адресовано другому участнику.",
                ephemeral=True,
            )
            return False
        return True

    async def _already(self, interaction: discord.Interaction) -> bool:
        await interaction.response.send_message(
            "Это предложение уже обработано.", ephemeral=True)
        return True

    async def _on_accept(self, interaction: discord.Interaction) -> None:
        if not await self._check_target(interaction):
            return
        async with self._lock:
            if self.state != "pending":
                await self._already(interaction)
                return
            if not await self._pending_valid():
                self.state = "expired"
                await self._release_pending()
                await self._refresh(interaction)
                return
            self.state = "accepted"
            try:
                ok = await _accept(self)
            except Exception:
                logger.exception("marry accept failed")
                ok = False
            if not ok:
                self.state = "failed"
            await self._release_pending()
        await self._refresh(interaction)
        if self.state == "accepted":
            await _send_marriage_notice(interaction, self)

    async def _on_decline(self, interaction: discord.Interaction) -> None:
        if not await self._check_target(interaction):
            return
        async with self._lock:
            if self.state != "pending":
                await self._already(interaction)
                return
            self.state = "declined"
            await self._release_pending()
        await self._refresh(interaction)

    async def _refresh(self, interaction: discord.Interaction) -> None:
        new_view = build_proposal_view(
            self.proposer, self.target, state=self.state,
            guild_id=self.guild_id)
        try:
            await interaction.response.edit_message(view=new_view)
        except Exception:
            logger.exception("proposal refresh failed")
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "Предложение обработано.", ephemeral=True)


async def _accept(p: ProposalView) -> bool:
    """Атомарно сохранить брак + запись в marriages."""
    proposer = p.proposer
    target = p.target
    p_stats = await _get_or_create_stats(
        p.guild_id, proposer.id, proposer.display_name)
    t_stats = await _get_or_create_stats(
        p.guild_id, target.id, target.display_name)
    if p_stats.spouse_id or t_stats.spouse_id:
        return False
    if not await player_stats_store.try_marry(
        p.guild_id, proposer.id, target.id
    ):
        return False
    p_stats.spouse_id = target.id
    t_stats.spouse_id = proposer.id
    is_new, married_at = await marriage_store.record_marriage(
        p.guild_id, proposer.id, target.id)
    p._married_at = married_at
    p._marriage_is_new = is_new
    return True


async def _send_marriage_notice(
    interaction: discord.Interaction, p: ProposalView
) -> None:
    """Компактное публичное уведомление о браке (один раз на пару)."""
    if not getattr(p, "_marriage_is_new", True):
        return
    married_at = getattr(p, "_married_at", None) or datetime.now().astimezone()
    date_str = married_at.strftime("%d.%m.%Y")

    card = CardBuilder(title="Новый союз на r!z3")
    card.text(
        f"{p.proposer.mention} {em('ring')} {p.target.mention}\n"
        "Официально связали свои судьбы."
    )
    card.sep()
    card.text(f"**Дата брака:** {date_str}")
    card.text("*Пусть ваша история будет долгой и счастливой.*")
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(card.build())

    try:
        channel = interaction.channel or await interaction.client.fetch_channel(
            interaction.channel_id)
        await channel.send(
            view=view,
            allowed_mentions=discord.AllowedMentions(
                users=[p.proposer, p.target],
                everyone=False, roles=False,
            ),
        )
    except Exception:
        logger.exception("marriage notice failed")
