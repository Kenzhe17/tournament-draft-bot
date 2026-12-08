"""Interactive /help view matching the approved I7 navigation preview.

This is documentation and a migration map only. It never registers command
aliases or changes the live command tree.
"""
from __future__ import annotations

import discord

ROUTES = (
    ("/player profile", "/profile", "profile", "профиль участника"),
    ("/player history", "/history", "profile", "история матчей"),
    ("/player set bio", "/bio", "profile", "изменить описание"),
    ("/player set birthday", "/birthday", "social", "указать день рождения"),
    ("/браки", "/marriages", "social", "список пар"),
    ("/booyah", "/records", "profile", "зал славы"),
    ("/economy balance", "/balance", "economy", "кошелёк"),
    ("/economy pay", "/pay", "economy", "перевести средства"),
    ("/economy gift", "/gift", "shop", "подарить предмет"),
    ("/economy sell", "/sell", "shop", "продать предмет"),
    ("/crime rob", "/rob", "economy", "ограбление"),
    ("/crime robgroup", "/raid", "economy", "групповой налёт"),
    ("/games blackjack", "/blackjack", "games", "Blackjack"),
    ("/games coin_flip", "/coinflip", "games", "орёл или решка"),
    ("/games high_low", "/highlow", "games", "больше или меньше"),
    ("/games guess_number", "/guess", "games", "угадай число"),
    ("/help", "/help", "profile", "справка"),
    ("/top", "/top", "profile", "рейтинги"),
    ("/shop", "/shop", "shop", "магазин"),
    ("/inventory", "/inventory", "shop", "коллекция"),
    ("/daily", "/daily", "economy", "награда дня"),
    ("/economy bank", "/economy bank", "economy", "сейф"),
    ("/rep", "/rep", "social", "репутация"),
    ("/marry", "/marry", "social", "предложить отношения"),
    ("/birthdays", "/birthdays", "social", "дни рождения"),
    ("/whoami", "/whoami", "games", "коллекция Whoami"),
)
CATEGORY_LABELS = {
    "profile": "профиль",
    "social": "социальное",
    "shop": "магазин",
    "economy": "кошелёк",
    "games": "игры",
}
PROTECTED_COMMANDS = (
    "/tournament … ・ /vac ・ /unvac ・ /vacs ・ /voice",
    "Служебные команды и скрытые режимы остаются в текущем состоянии.",
)
PAGE_SIZE = 4
RENAMING_CANDIDATES = sum(old != new for old, new, *_ in ROUTES)


def category_routes(category: str):
    if category not in CATEGORY_LABELS:
        category = "profile"
    return tuple(route for route in ROUTES if route[2] == category)


def route_page(category: str, page: int, mode: str = "new"):
    routes = category_routes(category)
    page_count = max(1, (len(routes) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(int(page), page_count - 1))
    field = 0 if mode == "old" else 1
    rows = tuple(
        (route[field], route[3])
        for route in routes[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    )
    return rows, page, page_count


def mapping_lines(query: str = "") -> tuple[str, ...]:
    q = (query or "").strip().casefold()
    out = []
    for old, new, _category, description in ROUTES:
        searchable = f"{old} {new} {description}".casefold()
        if q and q not in searchable:
            continue
        suffix = " ・ без изменений" if old == new else f" → {new}"
        out.append(f"{old}{suffix} ・ {description}")
    return tuple(out)


def _guard_message():
    return "Эта справка доступна тому, кто вызвал /help."


async def _authorize(interaction: discord.Interaction, invoker_id: int) -> bool:
    if interaction.user.id == invoker_id:
        return True
    await interaction.response.send_message(
        _guard_message(),
        ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none(),
    )
    return False


class HelpSearchModal(discord.ui.Modal, title="Поиск команды"):
    def __init__(
        self,
        *,
        invoker_id: int,
        category: str,
        page: int,
        mode: str,
    ):
        super().__init__(timeout=180)
        self.invoker_id = invoker_id
        self.category = category
        self.page = page
        self.mode = mode
        self.query = discord.ui.TextInput(
            label="Команда или описание",
            placeholder="Например, /profile или кошелёк",
            max_length=60,
            required=False,
        )
        self.add_item(self.query)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.invoker_id:
            await interaction.response.send_message(
                _guard_message(), ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none())
            return
        view = build_help_preview_view(
            invoker_id=self.invoker_id,
            category=self.category,
            page=self.page,
            mode=self.mode,
            query=self.query.value,
        )
        await interaction.response.send_message(
            view=view,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )


def build_help_preview_view(
    *,
    invoker_id: int,
    category: str = "profile",
    page: int = 0,
    mode: str = "new",
    query: str = "",
) -> discord.ui.LayoutView:
    """Create a live, caller-private help view with the HTML's page controls."""
    if category not in CATEGORY_LABELS:
        category = "profile"
    if mode not in ("old", "new"):
        mode = "new"
    rows, page, page_count = route_page(category, page, mode)
    view = discord.ui.LayoutView(timeout=600)

    commands_card = discord.ui.Container()
    commands_card.add_item(discord.ui.TextDisplay(
        content="◜ справка\nвыбери интересующий раздел"))
    commands_card.add_item(discord.ui.Separator())
    category_select = discord.ui.Select(
        placeholder="Раздел",
        min_values=1,
        max_values=1,
        options=[
            discord.SelectOption(
                label=label, value=key, default=(key == category))
            for key, label in CATEGORY_LABELS.items()
        ],
    )

    async def on_category(interaction: discord.Interaction) -> None:
        if not await _authorize(interaction, invoker_id):
            return
        await interaction.response.edit_message(view=build_help_preview_view(
            invoker_id=invoker_id,
            category=category_select.values[0],
            page=0,
            mode=mode,
            query=query,
        ))

    category_select.callback = on_category
    row = discord.ui.ActionRow()
    row.add_item(category_select)
    commands_card.add_item(row)

    page_text = "\n".join(
        f"`{name}` ・ {description}" for name, description in rows
    ) or "В этом разделе пока нет команд."
    if query:
        page_text += f"\n-# поиск : {discord.utils.escape_markdown(query)}"
    commands_card.add_item(discord.ui.TextDisplay(content=page_text))
    commands_card.add_item(discord.ui.Separator())
    commands_card.add_item(discord.ui.TextDisplay(
        content=f"страница {page + 1}/{page_count}"))

    page_row = discord.ui.ActionRow()
    prev_btn = discord.ui.Button(
        label="◁", style=discord.ButtonStyle.secondary,
        disabled=page <= 0)
    next_btn = discord.ui.Button(
        label="▷", style=discord.ButtonStyle.secondary,
        disabled=page >= page_count - 1)

    async def on_prev(interaction: discord.Interaction) -> None:
        if not await _authorize(interaction, invoker_id):
            return
        await interaction.response.edit_message(view=build_help_preview_view(
            invoker_id=invoker_id, category=category,
            page=page - 1, mode=mode, query=query))

    async def on_next(interaction: discord.Interaction) -> None:
        if not await _authorize(interaction, invoker_id):
            return
        await interaction.response.edit_message(view=build_help_preview_view(
            invoker_id=invoker_id, category=category,
            page=page + 1, mode=mode, query=query))

    prev_btn.callback = on_prev
    next_btn.callback = on_next
    page_row.add_item(prev_btn)
    page_row.add_item(next_btn)
    commands_card.add_item(page_row)
    view.add_item(commands_card)

    access_card = discord.ui.Container()
    access_card.add_item(discord.ui.TextDisplay(
        content="◜ доступ к командам"))
    access_card.add_item(discord.ui.TextDisplay(
        content=(
            "Демонстрация: переключение показывает имена из проверенных "
            "исходников и кандидаты после проверки. Ничего не регистрирует "
            "в Discord."
        )))
    mode_row = discord.ui.ActionRow()
    old_btn = discord.ui.Button(
        label="Текущие",
        style=discord.ButtonStyle.secondary,
        disabled=(mode == "old"))
    new_btn = discord.ui.Button(
        label="Новые",
        style=discord.ButtonStyle.secondary,
        disabled=(mode == "new"))

    async def on_mode(next_mode: str, interaction: discord.Interaction) -> None:
        if not await _authorize(interaction, invoker_id):
            return
        await interaction.response.edit_message(view=build_help_preview_view(
            invoker_id=invoker_id, category=category,
            page=page, mode=next_mode, query=query))

    old_btn.callback = lambda interaction: on_mode("old", interaction)
    new_btn.callback = lambda interaction: on_mode("new", interaction)
    mode_row.add_item(old_btn)
    mode_row.add_item(new_btn)
    access_card.add_item(mode_row)
    access_card.add_item(discord.ui.TextDisplay(
        content=(
            "имена из проверенных исходников" if mode == "old"
            else "предлагаемые имена после проверки"
        )))
    view.add_item(access_card)

    protected_card = discord.ui.Container()
    protected_card.add_item(discord.ui.TextDisplay(
        content="◜ без изменений"))
    protected_card.add_item(discord.ui.TextDisplay(
        content="\n".join(PROTECTED_COMMANDS)))
    view.add_item(protected_card)

    mapping_card = discord.ui.Container()
    mapping_card.add_item(discord.ui.TextDisplay(
        content="◜ карта команд"))
    mapping_card.add_item(discord.ui.TextDisplay(
        content=(
            f"{RENAMING_CANDIDATES} кандидатов на переименование. "
            "Фактическая доступность проверяется в живом реестре."
        )))
    mapping_query = mapping_lines(query)
    mapping_text = "\n".join(mapping_query) if mapping_query else "Совпадений нет."
    if len(mapping_text) > 3900:
        mapping_text = mapping_text[:3897] + "..."
    mapping_card.add_item(discord.ui.TextDisplay(content=mapping_text))
    search_row = discord.ui.ActionRow()
    search_btn = discord.ui.Button(
        label="Поиск команды", style=discord.ButtonStyle.secondary)

    async def on_search(interaction: discord.Interaction) -> None:
        if not await _authorize(interaction, invoker_id):
            return
        await interaction.response.send_modal(HelpSearchModal(
            invoker_id=invoker_id,
            category=category,
            page=page,
            mode=mode,
        ))

    search_btn.callback = on_search
    search_row.add_item(search_btn)
    mapping_card.add_item(search_row)
    view.add_item(mapping_card)

    return view
