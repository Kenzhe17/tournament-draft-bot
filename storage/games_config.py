"""Централизованный конфиг для мини-игр (I8.7/G3).

Окончательный состав платных мини-игр: Blackjack, Монетка,
High-Low, Угадай число. Коэффициенты/лимиты — из services.game_rules
(G3, read-only). Выведенные игры (dice_roll, roulette, math_quiz)
сохраняются в БД как is_active=false — история не удаляется.
"""

from dataclasses import dataclass
from typing import List, Optional


@dataclass
class GameConfig:
    """Конфигурация игры."""
    id: str  # ID игры (используется в базе данных)
    name: str  # Название
    emoji: str  # Эмодзи
    command: str  # Команда для запуска (например, "coin_flip")
    status: str  # "dev" (в разработке) или "ready" (доступна)
    short_description: str  # Краткое описание для списка
    description: str  # Подробное описание
    how_to_play: str  # Инструкция "Как играть"
    min_bet: int  # Минимальная ставка
    max_bet: int  # Максимальная ставка
    category: str  # Категория
    difficulty: str  # Сложность (easy, medium, hard)
    multiplier: float  # Множитель выигрыша (gross)
    is_pvp: bool  # PvP игра
    is_pve: bool  # PvE игра


# Категории игр
CATEGORIES = {
    "luck": {
        "emoji": "🎲",
        "name": "Игры на удачу",
        "description": "Быстрые игры на риск: монетка и угадай число.",
        "color": 0x00008B  # dark_blue
    },
    "casino": {
        "emoji": "🎰",
        "name": "Казино и ставки",
        "description": "Блэкджек и High-Low.",
        "color": 0x006400  # dark_green
    },
}

# Активные игры G3 (4): лимиты/коэффициенты — services.game_rules.
LUCK_GAMES = [
    GameConfig(
        id="guess_number",
        name="Угадай число",
        emoji="🔢",
        command="guess_number",
        status="ready",
        short_description="Угадайте число от 1 до 100 за 5 попыток (2.58x).",
        description="Угадайте число от 1 до 100 за 5 попыток с подсказками бота.",
        how_to_play="Бот подсказывает «больше» или «меньше». При победе gross-выплата 2.58x от ставки.",
        min_bet=100,
        max_bet=6000,
        category="luck",
        difficulty="medium",
        multiplier=2.58,
        is_pvp=False,
        is_pve=True
    ),
    GameConfig(
        id="coin_flip",
        name="Монетка",
        emoji="🪙",
        command="coin_flip",
        status="ready",
        short_description="Подбросьте монету и угадайте сторону (1.60x).",
        description="Подбросьте монету, выберите Орла или Решку.",
        how_to_play="Классическая игра 50/50. При угадывании gross-выплата 1.60x от ставки.",
        min_bet=100,
        max_bet=15000,
        category="luck",
        difficulty="easy",
        multiplier=1.6,
        is_pvp=False,
        is_pve=True
    ),
]

CASINO_GAMES = [
    GameConfig(
        id="blackjack",
        name="Блэкджек",
        emoji="♠️",
        command="blackjack",
        status="ready",
        short_description="Блэкджек против дилера: ставки 100–12 000, выплата 1.83×.",
        description="Классический блэкджек против дилера на виртуальные монеты (G3).",
        how_to_play="52 карты, одна колода. Дилер берёт до hard 17 и на soft 17. Победа — 1.83× ставки, равные очки — победа дилера, блэкджек у обоих — возврат. Без split/double. Тайм-аут 90 сек — авто-Stand. Бесплатный режим сохраняется.",
        min_bet=100,
        max_bet=12000,
        category="casino",
        difficulty="easy",
        multiplier=1.83,
        is_pvp=False,
        is_pve=True,
    ),
    GameConfig(
        id="high_low",
        name="High-Low",
        emoji="⬆️⬇️",
        command="high_low",
        status="ready",
        short_description="Угадайте выше/ниже 5 раз — до 3.80x (G3).",
        description="Угадайте, будет ли следующее число выше или ниже текущего. Лесенка G3: 1.30 / 1.70 / 2.20 / 2.90 / 3.80.",
        how_to_play="5 раундов, равное число — верный ответ. Выплата только после 5 побед — gross 3.80x от ставки, без досрочного вывода.",
        min_bet=100,
        max_bet=3500,
        category="casino",
        difficulty="medium",
        multiplier=3.8,
        is_pvp=False,
        is_pve=True
    ),
]

# Выведенные из эксплуатации игры (I8.7): команды удалены,
# строки в minigames деактивируются sync'ом — история хранится.
RETIRED_GAME_IDS = ("dice_roll", "roulette", "math_quiz")

# Все активные игры
ALL_GAMES = LUCK_GAMES + CASINO_GAMES


def get_game_by_id(game_id: str) -> Optional[GameConfig]:
    """Получить игру по ID."""
    for game in ALL_GAMES:
        if game.id == game_id:
            return game
    return None


def get_game_by_command(command: str) -> Optional[GameConfig]:
    """Получить игру по команде."""
    for game in ALL_GAMES:
        if game.command == command:
            return game
    return None


def get_games_by_category(category: str) -> List[GameConfig]:
    """Получить игры по категории."""
    return [game for game in ALL_GAMES if game.category == category]


def get_all_games() -> List[GameConfig]:
    """Получить все игры."""
    return ALL_GAMES


async def sync_games_to_db(guild_id: int) -> int:
    """Синхронизировать игры из конфига в базу данных.

    Args:
        guild_id: ID сервера (для логов)

    Returns:
        Количество синхронизированных игр
    """
    from storage.db import get_pool
    from services import game_rules

    synced_count = 0

    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            for game in ALL_GAMES:
                # Проверить существует ли игра
                existing = await conn.fetchrow(
                    "SELECT id FROM minigames WHERE id = $1",
                    game.id
                )

                if existing:
                    # Control Center: существующие строки НЕ
                    # перезаписываем — каталог редактируется через
                    # панель (is_active, ставки, описания).
                    continue
                else:
                    # Создать новую игру
                    await conn.execute(
                        """
                        INSERT INTO minigames
                        (id, name, description, category, difficulty, min_bet, max_bet, multiplier,
                         is_pvp, is_pve, is_active, command_name)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                        """,
                        game.id, game.name, game.description, game.category,
                        game.difficulty, game.min_bet, game.max_bet,
                        game.multiplier, game.is_pvp, game.is_pve,
                        game.status in ("ready", "available"), game.command
                    )

                synced_count += 1

            # I8.7: выведенные игры деактивируются (не удаляются —
            # история сессий/транзакций сохраняется). Обратимо:
            # is_active можно вернуть через Control Center при
            # необходимости, но команды уже не существуют.
            await conn.execute(
                """
                UPDATE minigames SET is_active = FALSE
                WHERE NOT (id = ANY($1::text[])) AND is_active = TRUE
                """,
                list(game_rules.RULES.keys()),
            )
    except Exception as e:
        print(f"Error syncing games to database: {e}")

    return synced_count
