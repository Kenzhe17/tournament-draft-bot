"""Цветовые токены r!z3 Social Experience 5.0.

Approved palette: Soft Dark Social Gaming — спокойные пастельные
оттенки на нативном фоне Discord. Фиолетовый Signature — фирменный
акцент, а не основной цвет каждого элемента.

Длинная цветная полоса слева (accent_color Container) намеренно не
задаётся общими карточками — акцент выражается через kind, заголовок,
thumbnail и семантический текст. См. containers.py/layouts.py.
"""

# --- Утверждённая палитра Social Experience 5.0 ---
SIGNATURE = 0xB9A2DB  # фирменный акцент (#B9A2DB)
PEARL = 0xE1D9EC      # светлый текст/акценты для тёмных asset'ов
BLUSH = 0xD6B2C8      # social/welcome/marriage
MIST = 0xA8B8D0       # нейтральный info/secondary
SAGE = 0xAAC6B3       # success/positive
CHAMPAGNE = 0xD4C19F  # reward/economy/achievement
ROSE = 0xCF9EA8       # error/danger
AMBER = 0xCEAF8C      # warning/cooldown/intermediate
NIGHT = 0x292630      # глубокий нейтральный фон для asset'ов/ролей

# --- Семейства карточек ---
# Social — атмосферные compact cards; Utility — функциональные;
# Competitive — турниры/BR/Ultimatum; System — ошибки/статусы/admin.
SOCIAL = BLUSH
UTILITY = MIST
COMPETITIVE = SIGNATURE
SYSTEM = MIST

FAMILY_ACCENTS = {
    "social": SOCIAL,
    "utility": UTILITY,
    "competitive": COMPETITIVE,
    "system": SYSTEM,
}

# --- Обратная совместимость: старые имена -> новые токены ---
BG = NIGHT
PANEL = NIGHT
BRAND = SIGNATURE
TEXT = PEARL
TEXT_SECONDARY = MIST
TEXT_MUTED = MIST
DIVIDER = NIGHT

SUCCESS = SAGE
ERROR = ROSE
WARNING = AMBER
INFO = SIGNATURE
ECONOMY = CHAMPAGNE
NEUTRAL = MIST

PRIMARY = INFO
SECONDARY = NEUTRAL
DANGER = ERROR
ACCENT = BRAND

# Семантические алиасы для существующих интерфейсов.
TOURNAMENT = SIGNATURE
DRAFT = MIST
MATCH = AMBER
PROFILE = BLUSH
RATING = CHAMPAGNE
GAME = BLUSH
MODERATION = ROSE
FREEFIRE = AMBER
PET = CHAMPAGNE
CASE = CHAMPAGNE

COLOR_TOKENS = {
    "SIGNATURE": SIGNATURE,
    "PEARL": PEARL,
    "BLUSH": BLUSH,
    "MIST": MIST,
    "SAGE": SAGE,
    "CHAMPAGNE": CHAMPAGNE,
    "ROSE": ROSE,
    "AMBER": AMBER,
    "NIGHT": NIGHT,
}


def accent_hex(value: int) -> str:
    """Форматировать accent-цвет для логов/отладки."""
    return f"#{value:06X}"
