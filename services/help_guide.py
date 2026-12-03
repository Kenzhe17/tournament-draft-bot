"""Help 5.0 — permission-aware справка r!z3 (Session 18).

Единая структура разделов, сгруппированных по назначению
(а не по cog): старт, профиль, сообщество, турниры, команды,
экономика, магазин, развлечения, ранги, правила.

Audience-модель:
- ``member`` — видно всем;
- ``staff``  — is_admin_check (admin/org/ORG-*/BOT_OWNER/ADMIN_USER_IDS);
- ``owner``  — только BOT_OWNER_ID.

Скрытые и удалённые функции не упоминаются: Ranked MM, OCR, pets,
wardrobe, удалённая модерация, legacy-игры, скрытые мини-игры,
Cash Cup как публичный режим. Доступность env-функций (Free Fire,
voice control) проверяется через capabilities.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

import discord

from config import BOT_OWNER_ID, get_emoji
from utils.permissions import is_admin_check

logger = logging.getLogger(__name__)

_DOT = get_emoji("a_dot_smaller") or "•"

_MEMBER = "member"
_STAFF = "staff"
_OWNER = "owner"


@dataclass(frozen=True)
class HelpSection:
    key: str
    label: str
    description: str
    audience: str
    build: Callable[[frozenset], str]


def _caps(guild_id: int | None) -> frozenset:
    """Capabilities для билдеров разделов.

    ``response_renderer.capabilities_for`` — async, а embed-функции
    синхронные (вызываются из persistent callbacks без await-цепочки
    до рендера). Билдеры сейчас caps не используют — когда появятся
    разделы, зависящие от env-функций, перевести вызовы на async.
    """
    return frozenset()


# ---------------------------------------------------------------------------
# Контент разделов (русский, команды реальные — без скрытых функций)
# ---------------------------------------------------------------------------

def _b_start(_caps: frozenset) -> str:
    return (
        " **С чего начать**\n\n"
        "• Информационный центр — закреплённые карточки о правилах, "
        "турнирах, экономике и FAQ.\n"
        "• `/help` — эта справка, обновляется под ваши права.\n"
        "• `/player profile` — ваша карточка игрока.\n"
        "• Каналы **информации, ролей и общения** — точка входа в "
        "сообщество.\n"
    )


def _b_profile(_caps: frozenset) -> str:
    dot = _DOT
    return (
        " **Персональный аккаунт и матчи**\n\n"
        f"{dot} `/player profile` — PNG-карточка профиля со статой\n"
        f"{dot} `/player history` — история матчей\n"
        f"{dot} `/player rank` — ранг и прогресс до следующего\n"
        f"{dot} `/player set bio|birthday` — поля профиля "
        "(кулдаун 7 дней)\n"
        f"{dot} `/whoami` — кто ты на самом деле\n"
        f"{dot} `/birthdays` — дни рождения участников сервера\n"
    )


def _b_community(_caps: frozenset) -> str:
    dot = _DOT
    return (
        " **Репутация, брак и социальные связи**\n\n"
        f"{dot} `/rep` — +1 репутация (1 раз на человека, раз в 24ч)\n"
        f"{dot} `/reputation profile|history|stats` — репутация\n"
        f"{dot} `/tag claim` — +5 REP за серверный тег\n"
        f"{dot} `/invites` — статистика приглашений\n"
        f"{dot} `/marry @user` — предложение руки и сердца\n"
        f"{dot} `/player divorce` — расторгнуть брак\n"
    )


def _b_tournaments(caps: frozenset) -> str:
    dot = _DOT
    return (
        " **Турниры, рейтинговые матчи и статистика**\n\n"
        f"{dot} `/top` — таблица лидеров (уровень / монеты / ELO / "
        "репутация)\n"
        f"{dot} `/booyah` — зал славы, рекорды и история турниров\n"
        f"{dot} `/player ulti`, `/player ulti_history` — рейтинг "
        "Ультиматума (Соло/Дуо)\n"
        f"{dot} Запись на турниры — через карточки, которые "
        "публикуют организаторы\n"
        f"{dot} `/team status` — ваша команда для командных форматов\n"
    )


def _b_teams(_caps: frozenset) -> str:
    dot = _DOT
    return (
        " **Команды для совместной игры**\n\n"
        f"{dot} `/team create` — создать команду и пригласить "
        "игроков\n"
        f"{dot} `/team status` — состав, роль и состояние команды\n"
        f"{dot} `/team delete` — расформировать команду\n"
        f"{dot} `/team admin` — управление приглашениями и заявками\n\n"
        "Карточка Squad Hub в канале команд показывает открытые "
        "команды и поиск группы.\n"
    )


def _b_economy(_caps: frozenset) -> str:
    dot = _DOT
    return (
        " **Финансы, сейф и криминал**\n\n"
        f"{dot} `/economy balance` — баланс (наличные + сейф)\n"
        f"{dot} `/daily` — ежедневный бонус\n"
        f"{dot} `/economy bank status|deposit|withdraw` — сейф "
        "(комиссия 5% на пополнение)\n"
        f"{dot} `/economy pay @user сумма` — перевод монет\n"
        f"{dot} `/economy gift @user предмет` — подарить предмет\n"
        f"{dot} `/economy sell предмет` — продать за 50% стоимости\n"
        f"{dot} `/economy bet` — статистика ставок\n"
        f"{dot} `/crime rob @user` — одиночное ограбление\n"
        f"{dot} `/crime robgroup @user` — групповой налёт до 6 "
        "человек\n\n"
        " **Защита средств:** наличные уязвимы для ограблений, "
        "сейф — нет.\n"
    )


def _b_shop(_caps: frozenset) -> str:
    dot = _DOT
    return (
        " **Покупка товаров и инвентарь**\n\n"
        f"{dot} `/shop` — магазин: роли, значки, теги и кейсы\n"
        f"{dot} `/inventory` — ваш инвентарь\n\n"
        " **Редкости предметов:** от Basic до Special.\n"
    )


def _b_games(_caps: frozenset) -> str:
    dot = _DOT
    return (
        " **Игры и активности**\n\n"
        f"{dot} `/games list` — развлечения: блэкджек, whoami, "
        "внезапные события\n"
        f"{dot} `/games blackjack` — блэкджек (ставки на монеты)\n"
        f"{dot} `/whoami` — узнай, кто ты на самом деле "
        "(кулдаун 3ч)\n"
        f"{dot} «Счастливые монеты» — спонтанные награды в общем "
        "канале\n"
        f"{dot} Дни рождения — автоматические поздравления\n"
    )


def _b_ranks(_caps: frozenset) -> str:
    from utils.ranks import RANKS, rank_tier_name

    tier_first: dict[str, tuple[str, int]] = {}
    for _rank_name, min_level_, _badge in RANKS:
        tier_ = rank_tier_name(min_level_)
        if tier_ not in tier_first:
            tier_first[tier_] = (tier_, min_level_)
    dot = _DOT
    lines = "\n".join(
        f"{dot} {tier}: `{min_level}+ lvl`"
        for tier, min_level in reversed(list(tier_first.values()))
    )
    return (
        " **Система рангов по уровням**\n\n"
        f"{lines}\n\n"
        f"{dot} `/top` — ELO-таблица лидеров\n"
        f"{dot} `/player rank` — текущий ранг и прогресс\n"
        f"{dot} `/player ulti` — рейтинг Ультиматума"
    )


def _b_rules(_caps: frozenset) -> str:
    return (
        " **Правила и регламент**\n\n"
        "Полный свод правил — в информационном центре, раздел "
        "«Правила и безопасность». Коротко:\n\n"
        "• Уважение, без рекламы и спама, без 18+ контента.\n"
        "• Турнир — обязательство играть до конца матча.\n"
        "• Нарушения наказываются системой VAC (от 3 минут до "
        "6 часов, снижается за 24ч без нарушений).\n"
        "• Спорные решения пересматривает администрация.\n"
    )


def _b_organizers(_caps: frozenset) -> str:
    dot = _DOT
    return (
        " **Турниры и команды `(орг/админ)`**\n\n"
        f"{dot} `/tournament create|delete` — турнирная сетка "
        "(8/16/32)\n"
        f"{dot} `/tournament br create|delete` — Battle Royale Cup\n"
        f"{dot} `/tournament ультиматум создать|удалить|сетка|"
        "статус|история|исправить` — Ультиматум\n"
        f"{dot} `/team create|delete|status|admin` — управление "
        "командами\n"
        f"{dot} `/vac`, `/unvac`, `/vacs` — система VAC\n"
        f"{dot} `/server role`, `/server check2fa` — настройки "
        "сервера\n"
        f"{dot} `/games stats` — статистика казино\n"
        f"{dot} `/welcometest`, `/birthdaytest` — тестовые "
        "поздравления\n"
        f"{dot} `/getemojiid` — ID эмодзи сервера\n"
    )


def _b_content(_caps: frozenset) -> str:
    dot = _DOT
    return (
        " **Информационный центр и баннер `(админ)`**\n\n"
        f"{dot} `/info publish|update|status|validate|panel` — "
        "карточки и хаб информационного центра\n"
        f"{dot} `/banner preview|update|status|leaderboard|auto` — "
        "дневной баннер сервера\n"
        f"{dot} `/cardrepair scan|repair` — проверка карточек\n\n"
        " **Экстренные и служебные `(владелец)`**\n\n"
        f"{dot} `/admin edit|fix|fix_userid|reset|resetprogress|"
        "debug_emoji` — игроки и отладка\n"
        f"{dot} `/admin isolate|forcedrop|delete_thread` — "
        "экстренные действия\n"
        f"{dot} `/admin server-audit` — аудит сервера\n"
        f"{dot} `/reputation adjust|history|invites_debug` — "
        "управление REP\n"
        f"{dot} `/server welcome`, `/server off` — гайд и "
        "выключатели функций\n"
        f"{dot} `/tournament deleteall|test`, `/tournament br "
        "test_*` — тестовые инструменты\n"
    )


HELP_SECTIONS: tuple[HelpSection, ...] = (
    HelpSection("start", "С чего начать",
                "Инфо-центр, справка и первые шаги", _MEMBER, _b_start),
    HelpSection("profile", "Мой профиль",
                "Карточка, ранг, история и поля профиля", _MEMBER,
                _b_profile),
    HelpSection("community", "Сообщество",
                "Репутация, брак, приглашения и тег", _MEMBER,
                _b_community),
    HelpSection("tournaments", "Турниры",
                "Топ, Booyah, Ультиматум и статистика", _MEMBER,
                _b_tournaments),
    HelpSection("teams", "Команды",
                "Создание и управление командами", _MEMBER, _b_teams),
    HelpSection("economy", "Экономика",
                "Баланс, сейф, переводы и криминал", _MEMBER,
                _b_economy),
    HelpSection("shop", "Магазин",
                "Покупка предметов и инвентарь", _MEMBER, _b_shop),
    HelpSection("games", "Развлечения",
                "Мини-игры и активности", _MEMBER, _b_games),
    HelpSection("ranks", "Система рангов",
                "Ранги, уровни и ELO", _MEMBER, _b_ranks),
    HelpSection("rules", "Правила сервера",
                "Свод правил и регламент", _MEMBER, _b_rules),
    HelpSection("organizers", "Организаторам",
                "Турниры, команды, VAC и настройки", _STAFF,
                _b_organizers),
    HelpSection("content", "Контент и служебное",
                "Инфо-центр, баннер и админ-инструменты", _STAFF,
                _b_content),
)


def _is_owner(user: discord.abc.User) -> bool:
    return getattr(user, "id", 0) == BOT_OWNER_ID


def _visible(section: HelpSection, user, guild) -> bool:
    if section.audience == _MEMBER:
        return True
    if guild is None:
        return False
    try:
        member = user if isinstance(user, discord.Member) else None
        if member is None:
            return False
        if section.audience == _OWNER:
            return _is_owner(member)
        return is_admin_check(member, guild)
    except Exception:  # noqa: BLE001
        return False


def section_by_key(key: str) -> HelpSection | None:
    for s in HELP_SECTIONS:
        if s.key == key:
            return s
    return None


def visible_sections(user, guild) -> list[HelpSection]:
    return [s for s in HELP_SECTIONS if _visible(s, user, guild)]


def member_sections() -> list[HelpSection]:
    """Только публичные разделы (для persistent select)."""
    return [s for s in HELP_SECTIONS if s.audience == _MEMBER]


def staff_sections(user, guild) -> list[HelpSection]:
    """Разделы для персонала, отфильтрованные по правам user."""
    return [
        s for s in HELP_SECTIONS
        if s.audience in (_STAFF, _OWNER) and _visible(s, user, guild)
    ]


def category_embed(
    key: str, user, guild
) -> discord.Embed | None:
    """Embed раздела /help с учётом прав пользователя."""
    section = section_by_key(key)
    if section is None or not _visible(section, user, guild):
        return None
    caps = _caps(getattr(guild, "id", None))
    color = (
        discord.Color.from_rgb(100, 38, 56)
        if section.audience != _MEMBER
        else discord.Color.from_rgb(69, 69, 69)
    )
    footer = ("\n\n▸  Используйте меню ниже для перехода "
              "в другие разделы")
    return discord.Embed(
        title=f"РАЗДЕЛ: {section.label.upper()}",
        description=section.build(caps) + footer,
        color=color,
    )


def main_embed(user, guild) -> discord.Embed:
    """Главная карточка /help — описывает только доступные разделы."""
    visible = visible_sections(user, guild)
    lines = "\n".join(
        f"• {s.label} — {s.description}" for s in visible
    )
    embed = discord.Embed(
        title="СПРАВКА r!z3",
        description=(
            "  **Выберите категорию в меню ниже:**\n\n"
            f"{lines}\n\n"
            "Команды показываются только те, что доступны "
            "вашим правам."
        ),
        color=discord.Color.from_rgb(69, 69, 69),
    )
    return embed
