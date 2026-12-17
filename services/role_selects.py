"""I8.8 — persistent dispatcher для селектов панели ролей.

custom_id ``rz3:roles:{guild_id}:{kind}`` — stateless, переживает
рестарт (как ratings_board.RatingPageButton). kind:
``color`` (regular), ``boost`` (booster-цвета), ``notif``
(уведомления, multi), ``gender`` (boy/girl).

Fail-closed при каждом взаимодействии:
- guild в custom_id обязан совпадать с interaction.guild;
- каноническая привязка слота ``roles`` (panel_binding_guard);
- role IDs перечитываются из discord.role_map на каждый клик;
- бустер-гейт и иерархия проверяются в services.role_catalog.
"""
from __future__ import annotations

import logging
import re

import discord

logger = logging.getLogger(__name__)

_ROLES_RE = re.compile(
    r"rz3:roles:(?P<gid>\d+):(?P<kind>color|boost|notif|gender)\Z")
# Кнопки «Очистить» категорий — тот же dispatch, отдельный тип item.
_ROLES_CLEAR_RE = re.compile(
    r"rz3:roles:(?P<gid>\d+):(?P<kind>color|boost|notif|gender):clear\Z")

# Значение-триггер очистки внутри Select Menu (первая опция).
_CLEAR_VALUE = "__clear__"

_KIND_GROUPS = {
    "color": "regular",
    "boost": "booster",
    "notif": "notification",
    "gender": None,  # GENDER_KEYS
}


def _clear_keys(kind: str) -> tuple:
    """Ключи каталога, снимаемые при очистке категории.

    Каждая категория трогает ТОЛЬКО свои роли: цвет ника — regular,
    бустеры — booster, уведомления — notification, пол — boy/girl.
    """
    from services import role_catalog as _rc
    return {
        "color": tuple(a.id for a in _rc.by_group(_rc.GROUP_REGULAR)),
        "boost": tuple(a.id for a in _rc.by_group(_rc.GROUP_BOOSTER)),
        "notif": tuple(a.id for a in _rc.by_group(_rc.GROUP_NOTIFICATION)),
        "gender": tuple(_rc.GENDER_KEYS),
    }.get(kind, ())


class RoleSelectItem(
    discord.ui.DynamicItem[discord.ui.Select], template=_ROLES_RE
):
    """Persistent StringSelect панели ролей."""

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        gid = int(match.group("gid"))
        kind = match.group("kind")
        select = discord.ui.Select(
            placeholder=item.placeholder or "…",
            custom_id=item.custom_id,
            options=[
                discord.SelectOption(label=o.label, value=o.value,
                                     description=o.description,
                                     emoji=o.emoji, default=o.default)
                for o in item.options
            ],
            min_values=item.min_values,
            max_values=item.max_values,
            disabled=item.disabled,
        )

        async def callback(inter: discord.Interaction) -> None:
            await _on_select(inter, gid, kind, list(select.values))

        select.callback = callback
        return cls(select)


async def _deny(interaction: discord.Interaction, text: str = "Недоступно."):
    try:
        await interaction.response.send_message(
            text, ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
    except Exception:  # noqa: BLE001
        pass


async def _member_for(
    interaction: discord.Interaction, gid: int
):
    """Fail-closed guard + member. Возвращает member или None
    (отказ уже отправлен ephemeral)."""
    from services import panel_binding_guard

    guild = interaction.guild
    if guild is None or guild.id != gid:
        await _deny(interaction)
        return None
    try:
        ok = await panel_binding_guard.is_current(interaction, "roles")
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        await _deny(interaction)
        return None

    member = guild.get_member(interaction.user.id)
    if member is None:
        try:
            member = await guild.fetch_member(interaction.user.id)
        except Exception:  # noqa: BLE001
            member = None
    if member is None:
        await _deny(interaction)
        return None
    return member


async def _clear_category(
    interaction: discord.Interaction, member, kind: str
) -> bool:
    """Снять роли только своей категории. True — успех."""
    from services import role_catalog as _rc
    try:
        await _rc.clear_keys(interaction.guild, member, _clear_keys(kind))
    except Exception:  # noqa: BLE001
        logger.exception("role select clear failed gid=%s kind=%s",
                         interaction.guild_id, kind)
        await _deny(interaction, "Не удалось обновить роли. Попробуй позже.")
        return False
    await interaction.response.send_message(
        "Роли обновлены.", ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none())
    return True


async def _on_select(
    interaction: discord.Interaction, gid: int, kind: str,
    values: list[str],
) -> None:
    from services import role_catalog

    member = await _member_for(interaction, gid)
    if member is None:
        return
    guild = interaction.guild

    # Отсеиваем технические/чужие значения и проверяем группу
    # каталога до обращения к назначению. «Очистить» — приоритет:
    # снимает только роли своей категории, остальные значения игнорируются.
    wants_clear = _CLEAR_VALUE in values
    values = [v for v in values if v not in ("__none__", _CLEAR_VALUE)]
    expected = _KIND_GROUPS.get(kind)

    # Пустой выбор или «Очистить» = «убрать роли этого списка».
    if wants_clear or not values:
        await _clear_category(interaction, member, kind)
        return
    for v in values:
        asset = role_catalog.get(v)
        if asset is None:
            await _deny(interaction)
            return
        if kind == "gender":
            if asset.id not in role_catalog.GENDER_KEYS:
                await _deny(interaction)
                return
        elif asset.group != expected:
            await _deny(interaction)
            return
    try:
        if kind == "color":
            if len(values) != 1:
                await _deny(interaction, "Выбери один цвет.")
                return
            await role_catalog.assign_color(guild, member, values[0])
        elif kind == "boost":
            if len(values) != 1:
                await _deny(interaction, "Выбери один цвет бустера.")
                return
            await role_catalog.assign_color(guild, member, values[0])
        elif kind == "notif":
            await role_catalog.assign_notifications(guild, member, values)
        elif kind == "gender":
            if len(values) != 1:
                await _deny(interaction, "Выбери один вариант.")
                return
            await role_catalog.assign_gender(guild, member, values[0])
        else:
            await _deny(interaction)
            return
    except role_catalog.RoleError as exc:
        await _deny(interaction, str(exc))
        return
    except Exception:  # noqa: BLE001
        logger.exception("role select failed gid=%s kind=%s", gid, kind)
        await _deny(interaction, "Не удалось обновить роли. Попробуй позже.")
        return

    await interaction.response.send_message(
        "Роли обновлены.", ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none())


class RoleClearButton(
    discord.ui.DynamicItem[discord.ui.Button], template=_ROLES_CLEAR_RE
):
    """Persistent кнопка «Очистить» категории — stateless custom_id."""

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        gid = int(match.group("gid"))
        kind = match.group("kind")
        button = discord.ui.Button(
            label=item.label or "Очистить",
            style=item.style,
            custom_id=item.custom_id,
            disabled=item.disabled,
            emoji=item.emoji,
            url=getattr(item, "url", None),
        )

        async def callback(inter: discord.Interaction) -> None:
            await _on_clear(inter, gid, kind)

        button.callback = callback
        return cls(button)


async def _on_clear(
    interaction: discord.Interaction, gid: int, kind: str
) -> None:
    member = await _member_for(interaction, gid)
    if member is None:
        return
    await _clear_category(interaction, member, kind)
