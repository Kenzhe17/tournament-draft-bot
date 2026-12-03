"""Social 3.0 — развод: явное подтверждение с повторной проверкой.

``/player divorce`` показывает ephemeral-карточку с кнопками
«Подтвердить»/«Отмена». Подтверждение выполняет
``player_stats_store.try_divorce`` — атомарный UPDATE с условием
``spouse_id=<peer>`` для обоих супругов в одной транзакции:
повторный клик, гонка или уже изменившееся состояние возвращают
False, и пользователю показывается актуальный статус, а не
ложный успех.
"""

from __future__ import annotations

import asyncio
import logging

import discord

from services.social.cards import em, ui_button
from storage import marriage_store as _ms
from storage.player_stats_store import player_stats_store
from utils.design.containers import CardBuilder

logger = logging.getLogger(__name__)

_TIMEOUT = 120


def build_divorce_view(
    user,
    spouse_id: int,
    *,
    state: str = "confirm",
    married_at=None,
    guild_id: int | None = None,
) -> "DivorceView":
    return DivorceView(
        user=user, spouse_id=spouse_id, state=state,
        married_at=married_at, guild_id=guild_id,
        timeout=_TIMEOUT if state == "confirm" else None,
    )


class DivorceView(discord.ui.LayoutView):
    def __init__(
        self, *,
        user,
        spouse_id: int,
        state: str = "confirm",
        married_at=None,
        guild_id: int | None = None,
        timeout: float | None = _TIMEOUT,
    ) -> None:
        super().__init__(timeout=timeout)
        self.user = user
        self.spouse_id = spouse_id
        self.state = state
        self.married_at = married_at
        self.guild_id = guild_id
        self._lock = asyncio.Lock()

        card = CardBuilder(title=f"{em('cross')} Развод")
        if self.state == "confirm":
            card.text(
                f"**{self.user.mention}**, ты уверен(а)?\n"
                f"Супруг(а): <@{self.spouse_id}>\n\n"
                "Брак будет расторгнут без возможности отмены."
            )
        elif self.state == "done":
            card.text(
                f"{self.user.mention} — брак с <@{self.spouse_id}> "
                "расторгнут."
            )
            card.sep()
            card.text("*Если что-то пошло не так — можно подать новое "
                      "предложение через `/marry`.*")
        elif self.state == "cancelled":
            card.text("Развод отменён. Брак сохраняется.")
        else:  # changed
            card.text(
                "Состояние брака уже изменилось — повторная проверка "
                "не подтвердила союз. Развод не выполнен."
            )

        if self.state == "confirm":
            confirm_btn = ui_button(
                "Подтвердить развод", emoji_key="cross",
                style="danger",
            )
            cancel_btn = ui_button(
                "Отмена", emoji_key="check", style="secondary",
            )
            confirm_btn.callback = self._on_confirm
            cancel_btn.callback = self._on_cancel
            card.row(confirm_btn, cancel_btn)

        self.add_item(card.build())

    async def _refresh(self, interaction: discord.Interaction) -> None:
        new_view = build_divorce_view(
            self.user, self.spouse_id, state=self.state,
            married_at=self.married_at, guild_id=self.guild_id)
        try:
            await interaction.response.edit_message(view=new_view)
        except Exception:
            logger.debug("divorce refresh failed", exc_info=True)
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "Действие обработано.", ephemeral=True)

    async def _on_confirm(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message(
                "Это подтверждение доступно только инициатору развода.",
                ephemeral=True,
            )
            return
        async with self._lock:
            if self.state != "confirm":
                await interaction.response.send_message(
                    "Это действие уже обработано.", ephemeral=True)
                return
            guild_id = interaction.guild_id
            if self.guild_id is not None and guild_id != self.guild_id:
                await interaction.response.send_message(
                    "Это действие недоступно в этом сервере.",
                    ephemeral=True,
                )
                return
            gid = guild_id if guild_id is not None else self.guild_id
            # Проверка версии союза: married_at, показанный при
            # открытии карточки. Если брак был перезаключён —
            # 'stale', устаревшее подтверждение не расторгает
            # новый союз. Без записи о браке (legacy) — старый
            # путь через try_divorce.
            if self.married_at is not None:
                try:
                    result = await _ms.marriage_store.try_divorce_versioned(
                        gid, self.user.id, self.spouse_id,
                        self.married_at)
                except Exception:
                    logger.exception("versioned divorce failed")
                    await interaction.response.send_message(
                        "Не удалось проверить состояние брака. "
                        "Попробуйте позже.", ephemeral=True)
                    return
                ok = result == "divorced"
            else:
                ok = await player_stats_store.try_divorce(
                    gid, self.user.id, self.spouse_id)
            self.state = "done" if ok else "changed"
        await self._refresh(interaction)

    async def _on_cancel(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message(
                "Это действие доступно только инициатору развода.",
                ephemeral=True,
            )
            return
        async with self._lock:
            if self.state != "confirm":
                await interaction.response.send_message(
                    "Это действие уже обработано.", ephemeral=True)
                return
            self.state = "cancelled"
        await self._refresh(interaction)
