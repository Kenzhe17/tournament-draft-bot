"""Social 3.0 — /birthdays: компактный список именинников.

Без баннеров и года рождения: только день/месяц и сколько дней
осталось. Участник, покинувший сервер, не показывается
(фильтрация — в views.birthdays_view.collect_entries).
"""

from __future__ import annotations

from discord.utils import escape_mentions

from services.social.cards import em
from utils.design.containers import CardBuilder

_MONTHS = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)

_TODAY_LIMIT = 5
_UPCOMING_LIMIT = 5


def _display_name(entry: dict) -> str:
    """@mention для участника сервера, безопасное имя для вышедших."""
    if entry.get("mention"):
        return entry["mention"]
    return escape_mentions(str(entry.get("name") or "Игрок"))


def _days_left(days: int) -> str:
    if days == 0:
        return "сегодня"
    if days == 1:
        return "завтра"
    return f"{days} дн."


def _birthday_label(birthday: str, days: int) -> str:
    """'09.11.2001' + days -> '9 ноября · 5 дн.' (без года)."""
    try:
        d, m = (int(x) for x in birthday.split(".")[:2])
        return f"{d} {_MONTHS[m - 1]} · {_days_left(days)}"
    except (ValueError, IndexError):
        return birthday


def build_birthdays_view(entries: list[dict]):
    """Собрать V2-view списка дней рождения.

    entries — результат collect_entries() (отсортирован по days).
    """
    import discord

    card = CardBuilder(title=f"{em('cake')} Дни рождения")
    card.text("Ближайшие праздники сообщества r!z3.")
    card.sep()

    if not entries:
        card.text("Пока нет сохранённых дней рождения.")
        card.sep()
        card.text("*Установить дату можно через `/player set birthday`.*")
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(card.build())
        return view

    today_entries = [e for e in entries if e["days"] == 0][:_TODAY_LIMIT]
    upcoming = [e for e in entries if e["days"] > 0][:_UPCOMING_LIMIT]

    if today_entries:
        card.text("**Сегодня**")
        for e in today_entries:
            card.text(
                f"{_display_name(e)} — {_birthday_label(e['birthday'], e['days'])}"
            )
        card.sep()

    if upcoming:
        card.text("**Ближайшие**")
        for e in upcoming:
            card.text(
                f"{_display_name(e)} — {_birthday_label(e['birthday'], e['days'])}"
            )
        card.sep()

    card.text("*Не забудь поздравить именинников!*")
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(card.build())
    return view
