"""Initialize mini-games in the database.

Refactoring 5.0: каталог сокращён до реально существующих игр.
coin_flip/dice_roll удалены; guess_number/high_low/roulette/
math_quiz скрыты (is_active=FALSE) — реализация сохранена в
cogs/, повторное включение через Control Center.
"""

from storage.db import get_pool


# (id, command_name, name, description, category, difficulty,
#  min_bet, max_bet, multiplier, is_pvp, is_pve, is_active)
GAMES = [
    ("blackjack", "blackjack", "Блэкджек",
     "Blackjack 3.0 против дилера. Ставки 10–10 000, выплата 2×, или бесплатно.",
     "casino", "medium", 10, 10000, 2.0, False, True, True),
    # Скрытые игры (Refactoring 5.0): cog не загружается,
    # is_active=FALSE — не видны и не запускаются.
    ("guess_number", "guess_number", "Угадай число",
     "Угадайте число от 1 до 100 за 7 попыток.",
     "luck", "easy", 20, 500, 5.0, False, True, False),
    ("high_low", "high_low", "High-Low",
     "Угадайте, будет следующая карта выше или ниже.",
     "casino", "easy", 20, 500, 2.0, False, True, False),
    ("roulette", "roulette", "Рулетка",
     "Классическая рулетка. Ставьте на цвет, чёт/нечёт или число.",
     "casino", "medium", 50, 2000, 35.0, False, True, False),
    ("math_quiz", "math_quiz", "Математическая викторина",
     "Решите математический пример за 30 секунд.",
     "quiz", "medium", 25, 500, 2.0, False, True, False),
]


async def initialize_minigames() -> None:
    """Initialize all mini-games in the database."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        for g in GAMES:
            await conn.execute(
                """
                INSERT INTO minigames (id, command_name, name, description, category, difficulty, min_bet, max_bet, multiplier, is_pvp, is_pve, is_active)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                -- Control Center: существующие строки НЕ перезаписываем —
                -- каталог редактируется через панель (is_active,
                -- ставки, множители). Сидим только отсутствующие id.
                ON CONFLICT (id) DO NOTHING
                """,
                *g,
            )
