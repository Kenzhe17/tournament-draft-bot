"""Cog Presence: команда /status — оформление профиля в Discord.

Единственная точка входа: ephemeral Components V2 карточка с 10
утверждёнными шаблонами (5 на страницу), select menu, предпросмотром,
установкой/отключением и OAuth-привязкой аккаунта. Вся работа идёт
через внутренний API presence-сервиса (PRESENCE_SERVICE_URL +
PRESENCE_INTERNAL_TOKEN). Сервис не влияет на работу бота: все
ошибки гасятся, команда всегда отвечает.
"""

from __future__ import annotations

import logging
import os
import time
from typing import TYPE_CHECKING, Any

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

if TYPE_CHECKING:
    from bot import TournamentBot

logger = logging.getLogger(__name__)

_SERVICE_URL = os.getenv("PRESENCE_SERVICE_URL", "").rstrip("/")
_INTERNAL_TOKEN = os.getenv("PRESENCE_INTERNAL_TOKEN", "")

_PAGE_SIZE = 5
_TOTAL_PAGES = 2
_STATUS_TTL = 30  # секунд — кэш каталога/статуса
_cache: dict[str, tuple[float, Any]] = {}

_ACCENT = discord.Color.from_rgb(185, 162, 219)


async def _api(method: str, path: str, payload: dict | None = None) -> tuple[int, Any] | None:
    """Запрос к presence-сервису. None — сервис недоступен."""
    if not _SERVICE_URL or not _INTERNAL_TOKEN:
        return None
    try:
        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.request(
                method,
                f"{_SERVICE_URL}/api/internal{path}",
                json=payload,
                headers={"X-Internal-Token": _INTERNAL_TOKEN},
            ) as resp:
                return resp.status, await resp.json(content_type=None)
    except Exception:  # noqa: BLE001 — presence опционален
        logger.debug("presence api %s %s failed", method, path, exc_info=True)
        return None


async def _catalog() -> dict | None:
    key = "catalog"
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < _STATUS_TTL:
        return hit[1]
    res = await _api("GET", "/catalog")
    if res is None or res[0] != 200:
        return hit[1] if hit else None
    _cache[key] = (time.time(), res[1])
    return res[1]


async def _status(discord_id: int) -> dict | None:
    key = f"status:{discord_id}"
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < _STATUS_TTL:
        return hit[1]
    res = await _api("GET", f"/status/{discord_id}")
    if res is None or res[0] != 200:
        return hit[1] if hit else {"connected": False}
    _cache[key] = (time.time(), res[1])
    return res[1]


def _invalidate(discord_id: int) -> None:
    _cache.pop(f"status:{discord_id}", None)


def _templates(catalog: dict) -> list[dict]:
    return catalog.get("templates") or []


def _by_id(catalog: dict, template_id: str | None) -> dict | None:
    for t in _templates(catalog):
        if t["id"] == template_id:
            return t
    return _templates(catalog)[0] if _templates(catalog) else None


class StatusView(discord.ui.LayoutView):
    """Ephemeral карточка /status: шаблоны, предпросмотр, действия."""

    def __init__(
        self,
        discord_id: int,
        catalog: dict,
        user: dict | None,
        *,
        page: int = 0,
        selected: str | None = None,
        notice: str | None = None,
        connecting: bool = False,
        link_url: str | None = None,
        link_id: str | None = None,
        confirm_revoke: bool = False,
    ):
        super().__init__(timeout=None)
        self.discord_id = discord_id
        self.catalog = catalog
        self.user = user or {}
        self.page = max(0, min(page, _TOTAL_PAGES - 1))
        self.selected = selected or (self.user.get("template_id"))
        self.notice = notice
        self.connecting = connecting
        self.link_url = link_url
        self.link_id = link_id
        self.confirm_revoke = confirm_revoke
        self._render()

    # ---------- render ----------

    def _render(self) -> None:
        container = discord.ui.Container(accent_color=_ACCENT)
        container.add_item(discord.ui.TextDisplay(content="> ## Твоя активность"))
        container.add_item(
            discord.ui.TextDisplay(content="-# Выбери оформление для своего профиля.")
        )
        if self.notice:
            container.add_item(discord.ui.TextDisplay(content=f"-# {self.notice}"))

        linked = bool(self.user.get("linked"))
        kill = bool(self.catalog.get("kill_switch"))

        if not linked and not self.connecting:
            container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(
                discord.ui.TextDisplay(
                    content=(
                        "Аккаунт ещё не подключён. Авторизуй Discord один раз — "
                        "дальше оформление меняется в один клик."
                    )
                )
            )
            row = discord.ui.ActionRow()
            btn = discord.ui.Button(
                label="Подключить аккаунт",
                style=discord.ButtonStyle.primary,
                custom_id="st:auth",
            )
            btn.callback = self._auth_start
            row.add_item(btn)
            container.add_item(row)
            self.add_item(container)
            return

        if self.connecting:
            container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(
                discord.ui.TextDisplay(
                    content=(
                        "Откроется страница Discord — подтверди доступ приложению r!z3 Presence, "
                        "затем вернись сюда и нажми «Я авторизовался»."
                    )
                )
            )
            row = discord.ui.ActionRow()
            if self.link_url:
                link = discord.ui.Button(
                    label="Авторизоваться в Discord",
                    style=discord.ButtonStyle.link,
                    url=self.link_url,
                )
                row.add_item(link)
            ok = discord.ui.Button(
                label="Я авторизовался",
                style=discord.ButtonStyle.success,
                custom_id=f"st:authok:{self.link_id or ''}",
                disabled=not self.link_id,
            )
            ok.callback = self._auth_finish
            row.add_item(ok)
            retry = discord.ui.Button(
                label="Начать заново",
                style=discord.ButtonStyle.secondary,
                custom_id="st:auth",
            )
            retry.callback = self._auth_start
            row.add_item(retry)
            container.add_item(row)
            self.add_item(container)
            return

        tpl = _by_id(self.catalog, self.selected)
        if tpl is None:
            container.add_item(
                discord.ui.TextDisplay(content="-# Каталог временно недоступен.")
            )
            self.add_item(container)
            return

        # статус текущей активности
        status_line = "-# Активность не установлена."
        if linked:
            cur = _by_id(self.catalog, self.user.get("template_id"))
            cur_name = cur["display_name"] if cur else self.user.get("template_id", "—")
            state_txt = "включена" if self.user.get("enabled") else "выключена"
            status_line = f"-# Сейчас: **{cur_name}** · {state_txt}"
        container.add_item(discord.ui.TextDisplay(content=status_line))
        if kill:
            container.add_item(
                discord.ui.TextDisplay(
                    content="-# Публикация временно приостановлена (техработы)."
                )
            )

        container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))

        # предпросмотр выбранного шаблона
        container.add_item(
            discord.ui.MediaGallery(
                discord.MediaGalleryItem(media=tpl["image"])
            )
        )
        preview_lines = [f"**{tpl['display_name']}**", tpl["details"]]
        if tpl.get("state"):
            preview_lines.append(tpl["state"])
        if tpl.get("timer") == "elapsed":
            preview_lines.append("-# ⏱ таймер активности включён")
        preview_lines.append(
            f"-# Кнопка «{tpl.get('button_label') or '…'}» ведёт в сообщество r!z3"
        )
        container.add_item(discord.ui.TextDisplay(content="\n".join(preview_lines)))
        container.add_item(
            discord.ui.TextDisplay(
                content=f"Шаблон {self.page * _PAGE_SIZE + 1}–{min((self.page + 1) * _PAGE_SIZE, len(_templates(self.catalog)))} из {len(_templates(self.catalog))} · страница {self.page + 1}/{_TOTAL_PAGES}"
            )
        )

        # select: 5 шаблонов текущей страницы
        start = self.page * _PAGE_SIZE
        options = []
        for t in _templates(self.catalog)[start : start + _PAGE_SIZE]:
            opt = discord.SelectOption(
                label=t["display_name"][:100],
                value=t["id"],
                description=(t["details"] or "")[:100],
                default=(t["id"] == tpl["id"]),
            )
            options.append(opt)
        sel_row = discord.ui.ActionRow()
        select = discord.ui.Select(
            placeholder="Выбери оформление…",
            options=options,
            custom_id="st:sel",
            min_values=1,
            max_values=1,
        )
        select.callback = self._on_select
        sel_row.add_item(select)
        container.add_item(sel_row)

        # действия
        row = discord.ui.ActionRow()
        prev_btn = discord.ui.Button(
            label="◀",
            style=discord.ButtonStyle.secondary,
            custom_id=f"st:page:{self.page - 1}",
            disabled=self.page == 0,
        )
        prev_btn.callback = self._on_page
        row.add_item(prev_btn)
        next_btn = discord.ui.Button(
            label="▶",
            style=discord.ButtonStyle.secondary,
            custom_id=f"st:page:{self.page + 1}",
            disabled=self.page >= _TOTAL_PAGES - 1,
        )
        next_btn.callback = self._on_page
        row.add_item(next_btn)
        inst = discord.ui.Button(
            label="Установить",
            style=discord.ButtonStyle.success,
            custom_id=f"st:inst:{tpl['id']}",
            disabled=kill,
        )
        inst.callback = self._on_install
        row.add_item(inst)
        dis = discord.ui.Button(
            label="Отключить",
            style=discord.ButtonStyle.secondary,
            custom_id="st:dis",
        )
        dis.callback = self._on_disable
        row.add_item(dis)
        container.add_item(row)

        if self.confirm_revoke:
            crow = discord.ui.ActionRow()
            yes = discord.ui.Button(
                label="Точно отозвать доступ и удалить данные?",
                style=discord.ButtonStyle.danger,
                custom_id="st:revok",
            )
            yes.callback = self._on_revoke_confirm
            crow.add_item(yes)
            back = discord.ui.Button(
                label="Отмена",
                style=discord.ButtonStyle.secondary,
                custom_id=f"st:nav:{self.page}:{tpl['id']}",
            )
            back.callback = self._on_nav
            crow.add_item(back)
            container.add_item(crow)
        else:
            rrow = discord.ui.ActionRow()
            rev = discord.ui.Button(
                label="Отозвать доступ",
                style=discord.ButtonStyle.danger,
                custom_id="st:rev",
            )
            rev.callback = self._on_revoke
            rrow.add_item(rev)
            container.add_item(rrow)

        self.add_item(container)

    # ---------- callbacks ----------

    async def _rerender(
        self, interaction: discord.Interaction, **kwargs: Any
    ) -> None:
        _invalidate(self.discord_id)
        view = StatusView(
            self.discord_id,
            self.catalog,
            self.user,
            page=self.page,
            selected=self.selected,
            **kwargs,
        )
        if interaction.response.is_done():
            await interaction.edit_original_response(view=view)
        else:
            await interaction.response.edit_message(view=view)

    async def _on_select(self, interaction: discord.Interaction) -> None:
        values = interaction.data.get("values") or []
        if values:
            self.selected = values[0]
        await self._rerender(interaction)

    async def _on_page(self, interaction: discord.Interaction) -> None:
        try:
            self.page = int(interaction.data["custom_id"].rsplit(":", 1)[1])
        except Exception:
            return
        await self._rerender(interaction)

    async def _on_nav(self, interaction: discord.Interaction) -> None:
        parts = interaction.data["custom_id"].split(":")
        try:
            self.page = int(parts[2])
            self.selected = parts[3]
        except Exception:
            pass
        await self._rerender(interaction)

    async def _on_install(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        tpl_id = interaction.data["custom_id"].rsplit(":", 1)[1]
        res = await _api(
            "POST", "/publish", {"discord_id": str(self.discord_id), "template_id": tpl_id}
        )
        if res is None:
            await self._rerender(interaction, notice="Сервис временно недоступен — попробуй позже.")
            return
        status, data = res
        if status == 200 and data.get("ok"):
            _invalidate(self.discord_id)
            fresh = await _status(self.discord_id)
            self.user = fresh or {}
            tpl = _by_id(self.catalog, tpl_id)
            name = tpl["display_name"] if tpl else tpl_id
            await self._rerender(
                interaction,
                notice=f"Активность «{name}» установлена — появится в профиле в течение минуты.",
            )
        elif status == 409:
            await self._auth_start(interaction)
        else:
            err = (data or {}).get("detail") or (data or {}).get("error") or "error"
            err_short = str(err)[:160]
            await self._rerender(
                interaction,
                notice=f"Discord отклонил активность: {err_short}. Попробуй другой шаблон или позже.",
            )

    async def _on_disable(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        res = await _api(
            "POST", "/toggle", {"discord_id": str(self.discord_id), "enabled": False}
        )
        if res is None:
            await self._rerender(interaction, notice="Сервис временно недоступен — попробуй позже.")
            return
        _invalidate(self.discord_id)
        self.user = await _status(self.discord_id) or {}
        await self._rerender(interaction, notice="Активность отключена.")

    async def _on_revoke(self, interaction: discord.Interaction) -> None:
        await self._rerender(interaction, confirm_revoke=True)

    async def _on_revoke_confirm(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        res = await _api("POST", "/revoke", {"discord_id": str(self.discord_id)})
        _invalidate(self.discord_id)
        self.user = {"connected": False}
        if res is None or res[0] != 200:
            await self._rerender(interaction, notice="Не удалось отозвать доступ — попробуй позже.")
            return
        await self._rerender(
            interaction, notice="Доступ отозван, данные удалены. Подключить заново — кнопкой ниже."
        )

    async def _auth_start(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        res = await _api("POST", "/link/start", {"discord_id": str(self.discord_id)})
        if res is None or res[0] != 200:
            await self._rerender(interaction, notice="Сервис временно недоступен — попробуй позже.")
            return
        data = res[1]
        self.user = {"connected": False}
        await self._rerender(
            interaction,
            connecting=True,
            link_url=data.get("url"),
            link_id=data.get("link_id"),
        )

    async def _auth_finish(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        link_id = (interaction.data.get("custom_id") or "").rsplit(":", 1)[-1]
        res = await _api(
            "POST",
            "/link/finish",
            {"link_id": link_id, "discord_id": str(self.discord_id)},
        )
        if res is None:
            await self._rerender(interaction, notice="Сервис временно недоступен — попробуй позже.")
            return
        status, _data = res
        if status == 200:
            _invalidate(self.discord_id)
            self.user = await _status(self.discord_id) or {"linked": True, "connected": False}
            await self._rerender(interaction, notice="Аккаунт подключён — выбери оформление ниже.")
        elif status == 409 and (_data or {}).get("detail") == "account_mismatch":
            await self._rerender(
                interaction,
                connecting=True,
                link_url=None,
                link_id=None,
                notice="Авторизован другой Discord-аккаунт. Нажми «Начать заново» и войди под нужным.",
            )
        else:
            await self._rerender(
                interaction,
                connecting=True,
                link_url=None,
                link_id=None,
                notice="Авторизация ещё не завершена. Если страница Discord открылась — заверши вход и нажми «Я авторизовался» ещё раз.",
            )


class PresenceCog(commands.Cog):
    def __init__(self, bot: "TournamentBot"):
        self.bot = bot

    @app_commands.command(
        name="status",
        description="Оформление профиля: красивая активность в Discord",
    )
    async def status_cmd(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        catalog = await _catalog()
        if catalog is None or not _templates(catalog):
            await interaction.followup.send(
                "Сервис Presence временно недоступен — попробуй позже.",
                ephemeral=True,
            )
            return

        user = await _status(interaction.user.id) or {"connected": False}
        view = StatusView(interaction.user.id, catalog, user)
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: "TournamentBot") -> None:
    await bot.add_cog(PresenceCog(bot))
