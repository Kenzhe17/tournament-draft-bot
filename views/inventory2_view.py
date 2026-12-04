"""Collection 4.0 — CV2-инвентарь `/inventory` (little things ♡).

Экраны: сводка коллекции → разделы (все / экипированные /
категории реального каталога / кейсы) → карточка предмета
(экипировка, подарок, продажа — через единый collection service).

Показываются только policy-allowed предметы: удалённые категории
(records в инвентаре сохраняются, но не отображаются и не
участвуют в действиях).
"""

from __future__ import annotations

import discord

from models.shop_item import ShopItem
from storage.shop_store import inventory_store, shop_store
from storage.user_balance_store import user_balance_store
from services.response_renderer import (
    UiError,
    error_result,
    respond,
)
from utils.design import colors
from utils.design.layouts import DesignView, edit_card

PAGE_SIZE = 25


def _money(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def _esc(s: str) -> str:
    return str(s).replace("*", "\\*").replace("_", "\\_").replace("`", "\\`")


def _kind_of(item: ShopItem) -> str:
    if item.bundle:
        return "bundle"
    if item.item_type == "service":
        return "service"
    if item.item_type == "role":
        return "role"
    return item.cosmetic_type.value


def _section_of(item: ShopItem) -> str:
    """Раздел коллекции: категория каталога (icons/tags/roles/…)."""
    from services.collection_ui import category_key_of
    return category_key_of(item)


def _owned_items(guild_id: int, user_id: int) -> list[tuple[object, ShopItem]]:
    """(PlayerCosmetic, ShopItem) только для существующих товаров."""
    from services.collection_policy import item_allowed
    out = []
    for cos in inventory_store.get_player_inventory(guild_id, user_id):
        item = shop_store.get_item(cos.item_id)
        if (
            item is not None
            and item.item_type != "service"
            and item_allowed(item)
        ):
            out.append((cos, item))
    return out


def _sections(guild_id: int, user_id: int) -> list[tuple[str, str]]:
    """Доступные разделы из реально принадлежащих предметов."""
    from services.collection_ui import category_label

    owned = _owned_items(guild_id, user_id)
    present = {_section_of(item) for _, item in owned}
    sections = [("all", "ВСЕ"), ("equipped", "ЭКИПИРОВАННЫЕ")]
    order = ["icons", "tags", "bundles", "roles"]
    keys = [k for k in order if k in present]
    keys += sorted(k for k in present if k not in order)
    for key in keys:
        label, _ = category_label(key)
        sections.append((key, label))
    return sections


def _equipped_lines(guild_id: int, user_id: int) -> list[str]:
    from services.collection_ui import rarity_badge

    lines = []
    for cos, item in _owned_items(guild_id, user_id):
        if not cos.equipped:
            continue
        kind = _kind_of(item)
        badge = rarity_badge(item)
        if kind == "tag":
            lines.append(
                f"Тег: **{item.value}** — {_esc(item.name)} · {badge}"
            )
        elif kind == "icon":
            try:
                from config import get_emoji
                icon = get_emoji(item.value) or ""
            except Exception:
                icon = ""
            lines.append(
                f"Значок: {icon} {_esc(item.name)} · {badge}"
            )
        elif kind == "role":
            lines.append(f"Роль: {_esc(item.name)} · {badge}")
        else:
            lines.append(f"{_esc(item.name)} · {badge}")
    return lines or ["Ничего не экипировано"]


async def build_inventory_view(guild_id: int, user_id: int) -> DesignView:
    from storage.rep_balance_store import rep_balance_store

    balance = await user_balance_store.get_balance(guild_id, user_id)
    rep_bal = 0
    try:
        rep_bal = await rep_balance_store.get_balance(guild_id, user_id)
    except Exception:
        rep_bal = 0
    owned = _owned_items(guild_id, user_id)
    equipped_count = sum(1 for c, _ in owned if c.equipped)

    view = DesignView(title=None, accent=colors.CASE)
    view.text(
        "**little things ♡ · ИНВЕНТАРЬ**\n"
        f"Монеты: **{_money(balance)}** · REP (доступно): **{rep_bal}**\n"
        f"Предметов: {len(owned)} · Экипировано: {equipped_count}"
    )
    view.sep()
    view.text("**ЭКИПИРОВАНО**\n" + "\n".join(_equipped_lines(guild_id, user_id)))
    view.sep()
    view.text("**РАЗДЕЛЫ**")

    row = discord.ui.ActionRow()
    for key, label in [
        ("collection", "КОЛЛЕКЦИЯ"),
        ("cases", "КЕЙСЫ"),
        ("favorites", "ИЗБРАННОЕ"),
        ("history", "ИСТОРИЯ"),
        ("shop", "В МАГАЗИН"),
    ]:
        if len(row.children) >= 5:
            break
        btn = discord.ui.Button(
            label=label, style=discord.ButtonStyle.secondary
        )

        async def _cb(interaction, _key=key):
            if _key == "collection":
                await edit_card(interaction, await build_collection_view(
                    guild_id, user_id
                ))
            elif _key == "cases":
                from views.shop2_view import build_cases_view
                await edit_card(interaction, await build_cases_view(
                    guild_id, user_id
                ))
            elif _key == "favorites":
                from views.shop2_view import build_favorites_view
                await edit_card(interaction, await build_favorites_view(
                    guild_id, user_id
                ))
            elif _key == "history":
                from views.shop2_view import build_purchases_view
                await edit_card(interaction, await build_purchases_view(
                    guild_id, user_id
                ))
            elif _key == "shop":
                from views.shop2_view import build_main_view
                await edit_card(interaction, await build_main_view(
                    guild_id, user_id
                ))
        btn.callback = _cb
        row.add_item(btn)
    view.container.add_item(row)
    return view


async def build_collection_view(
    guild_id: int,
    user_id: int,
    section: str = "all",
    page: int = 0,
) -> DesignView:
    """Раздел коллекции: all/equipped/<category> + пагинация.

    ``section`` — ключ из _sections(); неизвестный → all.
    Совместимость: старые вызовы с type_filter по kind
    (tag/icon/frame/color/role/bundle) отображаются на разделы.
    """
    _LEGACY_MAP = {
        "tag": "tags", "icon": "icons", "frame": "icons",
        "color": "icons", "role": "roles", "bundle": "bundles",
    }
    section = _LEGACY_MAP.get(section, section)
    valid = {key for key, _ in _sections(guild_id, user_id)} | {"all"}
    if section not in valid:
        section = "all"

    def _match(cos, item) -> bool:
        if section == "all":
            return True
        if section == "equipped":
            return cos.equipped
        return _section_of(item) == section

    owned = [
        (cos, item) for cos, item in _owned_items(guild_id, user_id)
        if _match(cos, item)
    ]
    # Стабильная сортировка: экипированные первыми, затем по имени
    owned.sort(key=lambda p: (not p[0].equipped, p[1].name.lower()))

    total_pages = max(1, (len(owned) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(0, page), total_pages - 1)
    chunk = owned[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]

    filt_label = dict(_sections(guild_id, user_id)).get(section, section)
    view = DesignView(title="КОЛЛЕКЦИЯ", accent=colors.CASE)
    view.text(
        f"**КОЛЛЕКЦИЯ** · {filt_label}\n"
        f"Предметов: {len(owned)} · Страница {page + 1}/{total_pages}"
    )
    view.sep()

    if chunk:
        sel = discord.ui.Select(
            placeholder="Выберите предмет", min_values=1, max_values=1,
            options=[
                discord.SelectOption(
                    label=("✓ " if cos.equipped else "") + item.name[:97],
                    value=item.id,
                    description=(
                        f"{_kind_of(item)} · "
                        f"{'экипирован' if cos.equipped else 'в коллекции'}"
                    )[:100],
                ) for cos, item in chunk
            ],
        )

        async def _sel_cb(interaction):
            # Re-auth: действие только для владельца инвентаря.
            if interaction.user.id != user_id or interaction.guild_id != guild_id:
                await respond(
                    interaction,
                    error_result(
                        UiError(
                            code="inv_forbidden",
                            text="Этот инвентарь доступен только владельцу.",
                            severity="warning",
                        ),
                        ephemeral=True,
                    ),
                )
                return
            item = shop_store.get_item(sel.values[0])
            if item is None:
                await respond(
                    interaction,
                    error_result(
                        UiError(
                            code="item_not_found",
                            text="Предмет не найден — возможно, он был удалён из каталога.",
                            severity="warning",
                        ),
                        ephemeral=True,
                    ),
                )
                return
            from views.shop2_view import build_item_card_view
            await edit_card(interaction, await build_item_card_view(
                guild_id, user_id, item,
                back=("invcol", section, page),
                avatar_url=None,
            ))
        sel.callback = _sel_cb
        row = discord.ui.ActionRow()
        row.add_item(sel)
        view.container.add_item(row)
    else:
        view.text("В этом разделе пусто.")

    nav = discord.ui.ActionRow()
    if page > 0:
        b = discord.ui.Button(label="◀", style=discord.ButtonStyle.secondary)

        async def _prev(i):
            await edit_card(i, await build_collection_view(
                guild_id, user_id, section, page - 1
            ))
        b.callback = _prev
        nav.add_item(b)
    if page < total_pages - 1:
        b2 = discord.ui.Button(label="▶", style=discord.ButtonStyle.secondary)

        async def _next(i):
            await edit_card(i, await build_collection_view(
                guild_id, user_id, section, page + 1
            ))
        b2.callback = _next
        nav.add_item(b2)
    # Пустой ActionRow запрещён Discord (50035) — добавляем только
    # когда есть хотя бы одна кнопка навигации.
    if nav.children:
        view.container.add_item(nav)

    sections = _sections(guild_id, user_id)
    frow = discord.ui.ActionRow()
    fsel = discord.ui.Select(
        placeholder="Раздел коллекции", min_values=1, max_values=1,
        options=[
            discord.SelectOption(label=label, value=key)
            for key, label in sections
        ],
    )

    async def _fsel_cb(interaction):
        await edit_card(interaction, await build_collection_view(
            guild_id, user_id, fsel.values[0], 0
        ))
    fsel.callback = _fsel_cb
    frow.add_item(fsel)
    view.container.add_item(frow)

    nav2 = discord.ui.ActionRow()
    back = discord.ui.Button(label="В инвентарь",
                             style=discord.ButtonStyle.secondary)

    async def _back(i):
        await edit_card(i, await build_inventory_view(guild_id, user_id))
    back.callback = _back
    nav2.add_item(back)
    view.container.add_item(nav2)
    return view
