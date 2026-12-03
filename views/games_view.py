"""Entertainment Hub 3.0 — меню развлечений + legacy category views.

Главный экран (/games list) — плоский hub: Blackjack, Whoami 2.0,
внезапные события. Category/GameSelect views сохранены для
совместимости карточек игр (blackjack game card, denial для
скрытых/удалённых игр).
"""
from config import GAMES_CHANNEL_ID, replace_emojis

import discord
from utils.design import compose, colors, rz_em, emoji_component
from discord.ui import Button, View, Select
from typing import Optional

from storage.games_config import (
    CATEGORIES,
    get_game_by_id,
    get_games_by_category,
    get_all_games,
)
from storage.user_balance_store import user_balance_store


def _launchable(game) -> bool:
    """True только для запускаемых игр.

    SESSION 10: скрытые игры (status='dev') полностью убраны из
    player-facing UI — не показываются даже как «Скоро».
    """
    return game.status in ("ready", "available")


def _visible_games(category: str) -> list:
    return [g for g in get_games_by_category(category) if _launchable(g)]


# ------------------------------------------------------------------
# Entertainment Hub 3.0 — плоское меню: Blackjack, Whoami, события.
# Скрытые/удалённые мини-игры в навигацию не возвращаются; их
# legacy-вызовы отклоняются ephemeral-сообщением (GameSelect ниже
# и _launchable-фильтр категорий).
# ------------------------------------------------------------------

def entertainment_items() -> list[tuple[str, str, str]]:
    """Публичные разделы Entertainment Hub: (key, title, desc)."""
    return [
        ("blackjack", "Blackjack 3.0",
         "Карточная игра против дилера. Ставки на монеты или "
         "бесплатно, победа и блэкджек — выплата 2×."),
        ("whoami", "Whoami 2.0",
         "Узнай, кто ты на самом деле: 2500 ответов, 6 редкостей, "
         "анти-повтор. Команда `/whoami`, кулдаун 3 часа."),
        ("events", "Внезапные события",
         "Случайные события появляются в чате: быстрые клики, "
         "загадки, кубики, розыгрыши и вопросы. Призы — монеты, "
         "опыт, репутация и предметы."),
    ]


def main_embed(user, balance: int) -> discord.Embed:
    """Главная карточка Entertainment Hub."""
    lines = [f" {user.mention}\n"]
    for _key, title, desc in entertainment_items():
        lines.append(f"**{title}** — {desc}")
        lines.append("")
    lines.append(
        f"Ваш баланс: **{balance:,}** {rz_em('coin')}\n"
        "-# Выберите раздел ниже. Скрытые и удалённые мини-игры "
        "недоступны.")
    embed = discord.Embed(
        title="РАЗВЛЕЧЕНИЯ | Главное меню",
        description="\n".join(lines),
        color=discord.Color(colors.NEUTRAL),
    )
    embed.set_thumbnail(url=user.display_avatar.url)
    return embed


def events_info_embed() -> discord.Embed:
    """Доступная информация о спонтанных событиях (без секретов)."""
    from services.event_games import GAME_DEFS

    titles = " · ".join(d["title"] for d in GAME_DEFS.values())
    embed = discord.Embed(
        title="Внезапные события",
        description=(
            "В чате периодически появляются **внезапные события** — "
            "ограниченные по времени испытания с призами.\n\n"
            "**Как это работает:**\n"
            "• Событие приходит само — следите за сообщениями в чате.\n"
            "• Участвуйте кнопками, модалками или ответами в чат — "
            "правила указаны в карточке события.\n"
            "• Во время чат-событий может включаться slowmode "
            "5 секунд.\n"
            "• Число попыток не ограничено там, где это указано.\n"
            "• Победитель и награда объявляются отдельным "
            "сообщением.\n\n"
            f"**Типы событий ({len(GAME_DEFS)}):** {titles}\n\n"
            "Призы: монеты, опыт, репутация и предметы — размеры "
            "указаны в карточке каждого события."),
        color=discord.Color(colors.SOCIAL),
    )
    return embed


async def _hub_ephemeral(interaction: discord.Interaction,
                         **kwargs) -> None:
    kwargs.setdefault("ephemeral", True)
    kwargs.setdefault("allowed_mentions", discord.AllowedMentions.none())
    await interaction.response.send_message(**kwargs)


async def _deny_wrong_guild(interaction: discord.Interaction) -> None:
    """Ephemeral-отказ, если interaction пришёл из другого guild."""
    await _hub_ephemeral(
        interaction,
        content="Это меню недоступно на этом сервере.")


class _HubButton(discord.ui.Button):
    """Кнопка Entertainment Hub с проверкой владельца меню."""

    def __init__(self, label: str, style, custom_id: str,
                 user_id: int, guild_id: int, emoji: str | None = None):
        super().__init__(label=label, style=style, custom_id=custom_id,
                         emoji=emoji_component(emoji) if emoji else None)
        self.user_id = user_id
        self.guild_id = guild_id

    async def interaction_check(self, interaction):
        if interaction.guild_id != self.guild_id:
            await _deny_wrong_guild(interaction)
            return False
        if interaction.user.id != self.user_id:
            await _hub_ephemeral(
                interaction,
                content=replace_emojis(
                    "• Это меню вызвал другой игрок. Введите `/games` "
                    "для открытия своего меню!"))
            return False
        return True


class HubBlackjackButton(_HubButton):
    def __init__(self, user_id: int, guild_id: int):
        super().__init__("Blackjack 3.0", discord.ButtonStyle.primary,
                         "hub_blackjack", user_id, guild_id,
                         emoji="rz_controller")

    async def callback(self, interaction: discord.Interaction) -> None:
        from games.blackjack import start_blackjack
        await start_blackjack(interaction)


class HubWhoamiButton(_HubButton):
    def __init__(self, user_id: int, guild_id: int):
        super().__init__("Whoami 2.0", discord.ButtonStyle.success,
                         "hub_whoami", user_id, guild_id,
                         emoji="rz_profile")

    async def callback(self, interaction: discord.Interaction) -> None:
        # Тот же flow, что и /whoami: публичная CV2-карточка,
        # кулдаун и anti-repeat — в services.whoami.
        from services.whoami import run_whoami
        await run_whoami(interaction)


class HubEventsButton(_HubButton):
    def __init__(self, user_id: int, guild_id: int):
        super().__init__("Внезапные события", discord.ButtonStyle.secondary,
                         "hub_events", user_id, guild_id,
                         emoji="rz_bell")

    async def callback(self, interaction: discord.Interaction) -> None:
        await _hub_ephemeral(interaction, embed=events_info_embed())


class GamesMainView(View):
    """Главное меню Entertainment Hub: Blackjack, Whoami, события."""

    def __init__(self, user_id: int, guild_id: int):
        super().__init__(timeout=180)  # 3 минуты
        self.user_id = user_id
        self.guild_id = guild_id
        self.add_item(HubBlackjackButton(user_id, guild_id))
        self.add_item(HubWhoamiButton(user_id, guild_id))
        self.add_item(HubEventsButton(user_id, guild_id))

    async def get_balance(self) -> int:
        """Получить баланс пользователя."""
        return await user_balance_store.get_balance(self.guild_id, self.user_id)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """Проверка: только пользователь который вызвал /games может нажимать."""
        if interaction.guild_id != self.guild_id:
            await _deny_wrong_guild(interaction)
            return False
        if interaction.user.id != self.user_id:
            await _hub_ephemeral(
                interaction,
                content=replace_emojis(
                    "• Это меню вызвал другой игрок. Введите `/games` "
                    "для открытия своего меню!"))
            return False
        return True


class GameCategorySelect(Select):
    """Выпадающее меню выбора категории игр."""

    def __init__(self, user_id: int, guild_id: int):
        self.user_id = user_id
        self.guild_id = guild_id
        
        options = []
        for cat_id, cat_info in CATEGORIES.items():
            games = _visible_games(cat_id)
            if not games:
                continue
            # Используем кастомные эмодзи
            emoji_map = {"luck": "dice", "quiz": "star", "casino": "game"}
            emoji = replace_emojis(emoji_map.get(cat_id, "game"))
            options.append(
                discord.SelectOption(
                    label=f"{cat_info['name']}",
                    value=cat_id
                )
            )
        
        super().__init__(
            placeholder="Выберите категорию игр...",
            min_values=1,
            max_values=1,
            options=options
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        """Обработать выбор категории."""
        category = self.values[0]
        category_info = CATEGORIES[category]
        games = _visible_games(category)

        # Пагинация: 4 игры на страницу
        per_page = 4
        total_pages = (len(games) + per_page - 1) // per_page
        page = 1

        # Получить игры для текущей страницы
        start_idx = (page - 1) * per_page
        end_idx = start_idx + per_page
        page_games = games[start_idx:end_idx]

        # Создать список игр
        games_list = []
        for game in page_games:
            status = "Открыта"
            games_list.append(f" {status} **{game.name}**")
            games_list.append(f" {game.short_description}")
            games_list.append("")  # Пустая строка между играми

        games_text = "\n".join(games_list)

        embed = discord.Embed(
            title=f" {category_info['name'].upper()} | Страница {page} из {total_pages}",
            description=f" {category_info['description']}\n\n **Информация о категории:**\nСтраница: {page} из {total_pages}\n Игр в категории: {len(games)}\n\n**Игры на странице:**\n{games_text}\n\nВыберите игру в меню ниже или используйте кнопки пагинации",
            color=discord.Color(colors.NEUTRAL)
        )
        embed.set_thumbnail(url=interaction.user.display_avatar.url)

        view = GamesCategoryView(self.user_id, self.guild_id, category, page)
        view.add_item(GameSelect(page_games, self.user_id, self.guild_id, category, page))

        # Кнопки навигации (всегда показываем 3 кнопки) - добавляем напрямую без ActionRow
        view.add_item(BackToMainMenuButton(self.user_id, self.guild_id))
        view.add_item(BackButton(self.user_id, self.guild_id, category, page, total_pages))
        view.add_item(ForwardButton(self.user_id, self.guild_id, category, page, total_pages))

        await interaction.response.edit_message( view=compose(embed, view))


class GamesCategoryView(View):
    """View для экрана категории с пагинацией."""

    def __init__(self, user_id: int, guild_id: int, category: str, page: int = 1):
        super().__init__(timeout=180)
        self.user_id = user_id
        self.guild_id = guild_id
        self.category = category
        self.page = page
        self.per_page = 4

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """Проверка: только пользователь который вызвал /games может нажимать."""
        if interaction.guild_id != self.guild_id:
            await _deny_wrong_guild(interaction)
            return False
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                replace_emojis("• Это меню вызвал другой игрок. Введите `/games` для открытия своего меню!"),
                ephemeral=True
            )
            return False
        return True


class GameSelect(Select):
    """Выпадающее меню для выбора игры."""

    def __init__(self, games, user_id: int, guild_id: int, category: str, page: int):
        self.user_id = user_id
        self.guild_id = guild_id
        self.category = category
        self.page = page
        
        options = []
        for game in games:
            options.append(
                discord.SelectOption(
                    label=game.name,
                    value=game.id
                )
            )

        super().__init__(
            placeholder="Выберите игру для просмотра...",
            min_values=1,
            max_values=1,
            options=options
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        """Показать карточку игры."""
        game_id = self.values[0]
        game = get_game_by_id(game_id)

        if game is not None and not _launchable(game):
            await interaction.response.send_message(
                replace_emojis("• Эта игра временно недоступна"),
                ephemeral=True
            )
            return

        if not game:
            await interaction.response.send_message(
                replace_emojis("• Игра не найдена"),
                ephemeral=True
            )
            return

        # Создать карточку игры
        category_info = CATEGORIES.get(game.category, {"color": discord.Color.blue(), "emoji": "", "name": "Категория"})

        # Статус игры
        if game.status in ("ready", "available"):
            status_text = "Доступно"
        else:
            status_text = "Недоступно"

        if game.id == "blackjack":
            game_details = (
                f" Канал: <#{GAMES_CHANNEL_ID}>\n"
                f" Команда: `/games blackjack`\n"
                f" Режим: ставки {game.min_bet:,}–{game.max_bet:,} или бесплатно\n"
                f" Категория: {category_info['name']}\n"
                f" Выплата: победа/блэкджек 2×, ничья у дилера, оба BJ — возврат\n"
                f" Мин. ставка: {game.min_bet} {rz_em('coin')}\n"
                f" Макс. ставка: {game.max_bet:,} {rz_em('coin')}\n"
            )
        else:
            game_details = (
                f" Канал: <#{GAMES_CHANNEL_ID}>\n"
                f" Команда: `/{game.command} bet:100`\n"
                f" Категория: {category_info['name']}\n"
                f" Множитель: {game.multiplier}x\n"
                f" Мин. ставка: {game.min_bet} {rz_em('coin')}\n"
                f" Макс. ставка: {game.max_bet:,} {rz_em('coin')}\n"
            )

        embed = discord.Embed(
            title=f" {game.name.upper()} | Игровой режим",
            description=f" {game.short_description}\n\n**Информация об игре:**\n{game_details} Статус: {status_text}\n\n**Правила и особенности:**\n {game.how_to_play}\n\nНажмите кнопку ниже для запуска игры или вернитесь в меню",
            color=discord.Color(colors.NEUTRAL)
        )
        embed.set_thumbnail(url=interaction.user.display_avatar.url)

        view = GameCardView(self.user_id, self.guild_id, game, game.category, self.page)
        await interaction.response.edit_message( view=compose(embed, view))


class GameCardView(View):
    """View с кнопками для карточки игры."""

    def __init__(self, user_id: int, guild_id: int, game, category: str, page: int = 1):
        super().__init__(timeout=180)
        self.user_id = user_id
        self.guild_id = guild_id
        self.game = game
        self.category = category
        self.page = page
        
        # Кнопка запуска (disabled если игра в разработке)
        self.add_item(PlayButton(game, user_id, guild_id))
        
        self.add_item(BackToCategoryButton(user_id, guild_id, category, page))
        self.add_item(BackToMainMenuButton(user_id, guild_id))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """Проверка: только пользователь который вызвал /games может нажимать."""
        if interaction.guild_id != self.guild_id:
            await _deny_wrong_guild(interaction)
            return False
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                replace_emojis("• Это меню вызвал другой игрок. Введите `/games` для открытия своего меню!"),
                ephemeral=True
            )
            return False
        return True


class PlayButton(Button):
    """Кнопка запуска игры."""

    def __init__(self, game, user_id: int, guild_id: int):
        is_ready = game.status in ("ready", "available")
        super().__init__(
            label="Сыграть",
            style=discord.ButtonStyle.primary,
            custom_id=f"play_{game.id}",
            disabled=not is_ready
        )
        self.game = game
        self.user_id = user_id
        self.guild_id = guild_id

    async def callback(self, interaction: discord.Interaction) -> None:
        """Показать гайд как играть."""
        if self.game.id == "blackjack":
            from games.blackjack import start_blackjack

            await start_blackjack(interaction)
            return

        # Build guide message with parameter attributes
        if self.game.category == "economy":
            # Special guide for economy commands
            if self.game.id == "rob":
                guide_text = f"**Команда:** `/rob @пользователь`\n\n**Описание:** Одиночное ограбление с 50% шансом успеха.\n\n**Условия:**\n• 3 часа cooldown\n• Кап кражи: до 100% вашего баланса\n• При успехе: кража монет или предмета (40% шанс)\n• При провале: штраф до 70% от баланса\n\n**Защита:** Наличные уязвимы, деньги в сейфе защищены!"
            elif self.game.id == "robgroup":
                guide_text = f"**Команда:** `/robgroup @пользователь`\n\n**Описание:** Групповое ограбление от 2 до 6 игроков.\n\n**Условия:**\n• Шанс успеха: 50% (2 игр) до 80% (6 игр)\n• Входной барьер: минимум 30% от баланса лидера\n• Куш делится поровну\n• Круговая порука при провале\n\n**Защита:** Наличные уязвимы, деньги в сейфе защищены!"
            elif self.game.id == "bank":
                guide_text = f"**Команды:**\n• `/bank status` - статус сейфа\n• `/bank deposit [сумма/all]` - пополнить (комиссия 5%)\n• `/bank withdraw [сумма/all]` - снять (без комиссии)\n\n**Лимит сейфа:** 3000 + ((уровень-1)//10)*2000\n\n**Защита:** Деньги в сейфе 100% защищены от ограбления!"
            else:
                guide_text = "Информация недоступна"

            embed = discord.Embed(
                title=f"{self.game.name}",
                description=guide_text,
                color=discord.Color(colors.CHAMPAGNE)
            )
        else:
            command = f"/{self.game.command} bet:100"

            embed = discord.Embed(
                title=f"Как начать игру {self.game.name}",
                description=f"Играйте на канале <#{GAMES_CHANNEL_ID}>\n\n**Команда:** `{command}`\n\nСкопируйте команду, замените значение ставки и отправьте её в чат.",
                color=discord.Color(colors.NEUTRAL)
            )

        await interaction.response.send_message( view=compose(embed), ephemeral=True)


class BackToCategoryButton(Button):
    """Кнопка возврата к списку игр в категории."""

    def __init__(self, user_id: int, guild_id: int, category: str, page: int = 1):
        super().__init__(
            label="К категории",
            style=discord.ButtonStyle.secondary,
            custom_id=f"back_to_category_{category}"
        )
        self.user_id = user_id
        self.guild_id = guild_id
        self.category = category
        self.page = page

    async def callback(self, interaction: discord.Interaction) -> None:
        """Вернуться к списку игр в категории."""
        category_info = CATEGORIES[self.category]
        games = _visible_games(self.category)

        # Пагинация: 4 игры на страницу
        per_page = 4
        total_pages = (len(games) + per_page - 1) // per_page
        page = self.page  # Сохраняем текущую страницу

        # Получить игры для текущей страницы
        start_idx = (page - 1) * per_page
        end_idx = start_idx + per_page
        page_games = games[start_idx:end_idx]

        # Создать список игр
        games_list = []
        for game in page_games:
            status = "Открыта"
            games_list.append(f" {status} **{game.name}**")
            games_list.append(f" {game.short_description}")
            games_list.append("")  # Пустая строка между играми

        games_text = "\n".join(games_list)

        embed = discord.Embed(
            title=f" {category_info['name'].upper()} | Страница {page} из {total_pages}",
            description=f" {category_info['description']}\n\n **Информация о категории:**\nСтраница: {page} из {total_pages}\nИгр в категории: {len(games)}\n\n **Игры на странице:**\n{games_text}\n\nВыберите игру в меню ниже или используйте кнопки пагинации",
            color=discord.Color(colors.NEUTRAL)
        )
        embed.set_thumbnail(url=interaction.user.display_avatar.url)

        view = GamesCategoryView(self.user_id, self.guild_id, self.category, page)
        view.add_item(GameSelect(page_games, self.user_id, self.guild_id, self.category, page))
        
        # Кнопки навигации (всегда показываем 3 кнопки) - добавляем напрямую без ActionRow
        view.add_item(BackToMainMenuButton(self.user_id, self.guild_id))
        view.add_item(BackButton(self.user_id, self.guild_id, self.category, page, total_pages))
        view.add_item(ForwardButton(self.user_id, self.guild_id, self.category, page, total_pages))
        
        await interaction.response.edit_message( view=compose(embed, view))


class BackToMainMenuButton(Button):
    """Кнопка возврата в главное меню."""

    def __init__(self, user_id: int, guild_id: int):
        super().__init__(
            label="В главное меню",
            style=discord.ButtonStyle.secondary,
            custom_id="back_to_main"
        )
        self.user_id = user_id
        self.guild_id = guild_id

    async def callback(self, interaction: discord.Interaction) -> None:
        """Вернуться в главное меню Entertainment Hub."""
        from storage.user_balance_store import user_balance_store
        balance = await user_balance_store.get_balance(
            self.guild_id, self.user_id)
        await interaction.response.edit_message(
            embed=main_embed(interaction.user, balance),
            view=GamesMainView(self.user_id, self.guild_id))


class BackButton(Button):
    """Кнопка назад для пагинации."""

    def __init__(self, user_id: int, guild_id: int, category: str, page: int, total_pages: int):
        super().__init__(
            label="Назад",
            style=discord.ButtonStyle.primary,
            custom_id=f"back_page_{category}_{page}",
            disabled=page == 1
        )
        self.user_id = user_id
        self.guild_id = guild_id
        self.category = category
        self.page = page
        self.total_pages = total_pages

    async def callback(self, interaction: discord.Interaction) -> None:
        """Перейти на предыдущую страницу."""
        if self.page > 1:
            new_page = self.page - 1
            category_info = CATEGORIES[self.category]
            games = _visible_games(self.category)

            per_page = 4
            start_idx = (new_page - 1) * per_page
            end_idx = start_idx + per_page
            page_games = games[start_idx:end_idx]

            games_list = []
            for game in page_games:
                mode = "PvP/PvE" if game.is_pvp and game.is_pve else ("PvP" if game.is_pvp else "PvE")
                status = "Открыта"
                games_list.append(f" {status} **{game.name}** • `[{mode}]`")
                games_list.append(f" {game.short_description}")
                games_list.append("")  # Пустая строка между играми

            games_text = "\n".join(games_list)

            embed = discord.Embed(
                title=f" {category_info['name'].upper()} | Страница {new_page} из {self.total_pages}",
                description=f" {category_info['description']}\n\n **Информация о категории:**\nСтраница: {new_page} из {self.total_pages}\n Игр в категории: {len(games)}\n\n**Игры на странице:**\n{games_text}\n\nВыберите игру в меню ниже или используйте кнопки пагинации",
                color=discord.Color(colors.NEUTRAL)
            )
            embed.set_thumbnail(url=interaction.user.display_avatar.url)

            view = GamesCategoryView(self.user_id, self.guild_id, self.category, new_page)
            view.add_item(GameSelect(page_games, self.user_id, self.guild_id, self.category, new_page))

            # Кнопки навигации - добавляем напрямую без ActionRow
            view.add_item(BackToMainMenuButton(self.user_id, self.guild_id))
            view.add_item(BackButton(self.user_id, self.guild_id, self.category, new_page, self.total_pages))
            view.add_item(ForwardButton(self.user_id, self.guild_id, self.category, new_page, self.total_pages))

            await interaction.response.edit_message( view=compose(embed, view))


class ForwardButton(Button):
    """Кнопка вперёд для пагинации."""

    def __init__(self, user_id: int, guild_id: int, category: str, page: int, total_pages: int):
        super().__init__(
            label="Вперёд",
            style=discord.ButtonStyle.primary,
            custom_id=f"forward_page_{category}_{page}",
            disabled=page == total_pages
        )
        self.user_id = user_id
        self.guild_id = guild_id
        self.category = category
        self.page = page
        self.total_pages = total_pages

    async def callback(self, interaction: discord.Interaction) -> None:
        """Перейти на следующую страницу."""
        if self.page < self.total_pages:
            new_page = self.page + 1
            category_info = CATEGORIES[self.category]
            games = _visible_games(self.category)

            per_page = 4
            start_idx = (new_page - 1) * per_page
            end_idx = start_idx + per_page
            page_games = games[start_idx:end_idx]

            games_list = []
            for game in page_games:
                mode = "PvP/PvE" if game.is_pvp and game.is_pve else ("PvP" if game.is_pvp else "PvE")
                status = "Открыта"
                games_list.append(f" {status} **{game.name}** • `[{mode}]`")
                games_list.append(f" {game.short_description}")
                games_list.append("")  # Пустая строка между играми

            games_text = "\n".join(games_list)

            embed = discord.Embed(
                title=f" {category_info['name'].upper()} | Страница {new_page} из {self.total_pages}",
                description=f" {category_info['description']}\n\n **Информация о категории:**\nСтраница: {new_page} из {self.total_pages}\n Игр в категории: {len(games)}\n\n**Игры на странице:**\n{games_text}\n\nВыберите игру в меню ниже или используйте кнопки пагинации",
                color=discord.Color(colors.NEUTRAL)
            )
            embed.set_thumbnail(url=interaction.user.display_avatar.url)

            view = GamesCategoryView(self.user_id, self.guild_id, self.category, new_page)
            view.add_item(GameSelect(page_games, self.user_id, self.guild_id, self.category, new_page))

            # Кнопки навигации - добавляем напрямую без ActionRow
            view.add_item(BackToMainMenuButton(self.user_id, self.guild_id))
            view.add_item(BackButton(self.user_id, self.guild_id, self.category, new_page, self.total_pages))
            view.add_item(ForwardButton(self.user_id, self.guild_id, self.category, new_page, self.total_pages))

            await interaction.response.edit_message( view=compose(embed, view))
