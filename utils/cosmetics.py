"""Утилиты для форматирования имен с косметикой."""

import re
from storage.shop_store import inventory_store, shop_store
from config import replace_emojis, get_emoji


def clean_nickname(text: str) -> str:
    """Очистить никнейм от Unicode эмодзи, кастомных эмодзи Discord и форматирования.

    Args:
        text: Исходный текст

    Returns:
        Текст без эмодзи и форматирования
    """
    # Discord custom emoji pattern: <:name:id> or <a:name:id>
    custom_emoji_pattern = re.compile(r'<a?:\w+:\d+>')

    # Unicode emoji ranges
    emoji_pattern = re.compile(
        "["
        "\U0001F600-\U0001F64F"  # emoticons
        "\U0001F300-\U0001F5FF"  # symbols & pictographs
        "\U0001F680-\U0001F6FF"  # transport & map symbols
        "\U0001F1E0-\U0001F1FF"  # flags (iOS)
        "\U00002702-\U000027B0"
        "\U000024C2-\U0001F251"
        "\U0001F900-\U0001F9FF"  # supplemental symbols and pictographs
        "\U0001FA00-\U0001FA6F"  # chess symbols
        "\U0001FA70-\U0001FAFF"  # symbols and pictographs extended-A
        "\U00002600-\U000027BF"  # miscellaneous symbols
        "\U0000FE00-\U0000FE0F"  # variation selectors
        "\U0001F000-\U0001F0FF"  # mahjong tiles
        "\U0001F0A0-\U0001F0FF"  # playing cards
        "]+",
        flags=re.UNICODE
    )

    # Remove Discord formatting characters
    text = text.replace('*', '')  # bold
    text = text.replace('_', '')  # italic
    text = text.replace('~', '')  # strikethrough
    text = text.replace('||', '')  # spoiler
    text = text.replace('`', '')  # code/inline code
    text = text.replace('>', '')  # blockquote

    # Remove zero-width characters (used for invisible formatting)
    text = text.replace('\u200B', '')  # zero-width space
    text = text.replace('\u200C', '')  # zero-width non-joiner
    text = text.replace('\u200D', '')  # zero-width joiner
    text = text.replace('\uFEFF', '')  # zero-width no-break space

    # Remove zalgo text (combining diacritical marks)
    combining_pattern = re.compile(r'[\u0300-\u036F\u1AB0-\u1AFF\u20D0-\u20FF\uFE20-\uFE2F]+')
    text = combining_pattern.sub('', text)

    # Remove both types of emojis
    text = emoji_pattern.sub('', text)
    text = custom_emoji_pattern.sub('', text)

    # Remove extra whitespace
    text = ' '.join(text.split())

    return text


def clean_tournament_nickname(text: str) -> str:
    """Tournament-only visible name: strip decoration, never alter Discord nick.

    This function is deliberately applied BEFORE adding purchased r!z3
    cosmetics. Unicode/Cyrillic letters, numbers and meaningful interior
    punctuation (e.g. r!z3) are preserved. Empty results require fallback
    to another username or a user-id-based label at the call site.
    """
    import unicodedata

    text = unicodedata.normalize("NFKC", str(text or ""))
    # Avoid allowing a display name to impersonate a Discord mention.
    text = re.sub(r"<@!?\d+>|<@&\d+>|<#\d+>", "", text)
    text = re.sub(r"@(?:everyone|here)\b", "", text, flags=re.IGNORECASE)
    text = clean_nickname(text)
    text = "".join(
        ch for ch in text
        if not unicodedata.category(ch).startswith("C")
    )
    # Remove a short prefix clan tag, but not brackets inside the nickname.
    text = re.sub(r"^\s*\[[^\[\]\n]{1,12}\]\s+(?=\S)", "", text)
    text = re.sub(r"^\s*\([^()\n]{1,12}\)\s+(?=\S)", "", text)
    # '- ! — (🏆) - ! k' -> 'k'; '° albi' -> 'albi'.
    text = re.sub(r"^[^\w]+", "", text, flags=re.UNICODE)
    text = re.sub(r"[^\w]+$", "", text, flags=re.UNICODE)
    return " ".join(text.split())[:32]


def display_name_for(guild_id: int, user_id: int, fallback: str = "") -> str:
    """Актуальное отображаемое имя игрока.

    Приоритет: member.display_name из кэша бота → сохранённое
    fallback-имя → безопасный fallback по ID. Идентификация
    всегда остаётся по user_id — это только отображение.
    """
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        uid = 0
    if uid > 0:
        try:
            from models.tournament import get_bot_instance
            bot = get_bot_instance()
            guild = bot.get_guild(guild_id) if bot is not None else None
            member = guild.get_member(uid) if guild is not None else None
            if member is not None:
                name = (getattr(member, "display_name", "") or "").strip()
                if name:
                    cleaned = clean_tournament_nickname(name)
                    if cleaned:
                        return cleaned
        except Exception:
            pass
    name = (fallback or "").strip()
    # Legacy-записи могли хранить «<@id>» как имя — не показываем
    # сырое упоминание, если нет ничего лучше.
    if name.startswith("<@"):
        name = ""
    if name:
        cleaned = clean_tournament_nickname(name)
        if cleaned:
            return cleaned
    return str(uid) if uid > 0 else ""


def format_player_name(guild_id: int, user_id: int, base_name: str) -> str:
    """Форматировать имя игрока с учётом косметики.

    Формат: **[TAG]** Name ICON (жирный тег)
    """
    # Очистка только базового имени, ДО добавления купленных тегов.
    base_name = clean_tournament_nickname(base_name) or (
        f"Игрок-{int(user_id) % 10000:04d}" if int(user_id or 0) > 0
        else "Игрок"
    )
    # Получить экипированную косметику
    cosmetics = inventory_store.get_equipped_cosmetics(guild_id, user_id)

    if not cosmetics:
        return base_name

    # Сгруппировать по типам
    tag = ""
    icon = ""
    frame = ""

    for cosmetic in cosmetics:
        item = shop_store.get_item(cosmetic.item_id)
        if not item:
            continue
        from services.collection_policy import item_allowed
        if not item_allowed(item):
            continue

        if item.cosmetic_type.value == "tag":
            tag = item.value
        elif item.cosmetic_type.value == "icon":
            icon = item.value
        elif item.cosmetic_type.value == "frame":
            frame = item.value

    # Форматировать: **[TAG]** Name ICON (рамка — маркер рядом с именем)
    formatted = base_name
    if tag:
        formatted = f"**{tag}** {formatted}"
    if icon:
        # Get custom emoji for the icon
        formatted = f"{formatted} {get_emoji(icon)}"
    if frame:
        formatted = f"{frame} {formatted}"

    return formatted


def format_player_name_async(guild_id: int, user_id: int, base_name: str) -> str:
    """Асинхронная версия форматирования имени (для совместимости)."""
    return format_player_name(guild_id, user_id, base_name)
