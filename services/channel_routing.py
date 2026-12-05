"""SESSION 21 — channel routing matrix + configured destinations.

Единая таблица публичных назначений каналов. Каждое назначение
резолвится: settings (``discord.*_channel_id`` через discord_cfg)
→ config/env fallback → поиск канала по имени. Отсутствие
назначения — fail closed: ``resolve_route`` возвращает None,
вызывающий код обязан НЕ постить в произвольный канал.

Матрица (owner-approved SESSION 21):

- ``info``        — #начало: Information Hub + welcome-контент.
- ``social``      — #общение: whoami, браки, дни рождения,
                    спонтанные события (Quiz Time — отдельно).
- ``games``       — #команды-бота: blackjack, обычные игры,
                    переводы, подарки, результаты ограблений.
- ``recruitment`` — #рекрутинг: анонсы вербовки команд.
- ``profile``     — #профиль: карточки Player Profile / Economy /
                    Social.
- ``shop``        — #магазин: карточки Shop / Collection.
- ``roles``       — #роли: Role Selection.
- ``squad``       — #команды: Squad Hub.

Покупки, продажи, результаты кейсов и личные меню остаются
ephemeral — публичных назначений у них нет по контракту.
Голосовые комнаты не затрагиваются.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import discord

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RouteSpec:
    key: str
    setting: str          # discord.*_channel_id
    env_fallback: int     # config fallback (0 = нет)
    names: tuple[str, ...]
    purpose: str


ROUTES: dict[str, RouteSpec] = {
    "info": RouteSpec(
        key="info", setting="discord.info_channel_id",
        env_fallback=0, names=("начало", "info", "rules", "start"),
        purpose="Information Hub + welcome"),
    "social": RouteSpec(
        key="social", setting="discord.chat_channel_id",
        env_fallback=0, names=("общение", "chat", "social", "talk"),
        purpose="whoami / браки / ДР / спонтанные ивенты"),
    "games": RouteSpec(
        key="games", setting="discord.games_channel_id",
        env_fallback=0, names=("команды-бота", "games", "bot-commands",
                               "commands"),
        purpose="blackjack / игры / переводы / подарки / ограбления"),
    "recruitment": RouteSpec(
        key="recruitment", setting="discord.recruitment_channel_id",
        env_fallback=0, names=("рекрутинг", "recruitment", "recruit"),
        purpose="анонсы вербовки команд"),
    "profile": RouteSpec(
        key="profile", setting="discord.profile_channel_id",
        env_fallback=0, names=("профиль", "profile", "my-profile"),
        purpose="Player Profile / Economy / Social panels"),
    "shop": RouteSpec(
        key="shop", setting="discord.shop_channel_id",
        env_fallback=0, names=("магазин", "shop", "store"),
        purpose="Shop / Collection panels"),
    "roles": RouteSpec(
        key="roles", setting="discord.roles_channel_id",
        env_fallback=0, names=("роли", "roles", "role-selection"),
        purpose="Role Selection panel"),
    "squad": RouteSpec(
        key="squad", setting="discord.squad_hub_channel_id",
        env_fallback=0, names=("команды", "squad", "teams"),
        purpose="Squad Hub"),
}


def route_spec(key: str) -> RouteSpec | None:
    return ROUTES.get(key)


def route_matrix() -> list[dict[str, str]]:
    """Документированная матрица назначений (для отчётов/аудита)."""
    return [
        {"key": s.key, "setting": s.setting,
         "purpose": s.purpose, "channel_names": ", ".join(s.names)}
        for s in ROUTES.values()
    ]


async def resolve_route(
    guild: discord.Guild, key: str
) -> discord.TextChannel | None:
    """Канал публичного назначения или None (fail closed).

    Порядок: configured channel_id (settings → env fallback)
    → существование в guild → поиск по имени. Ничего не найдено
    → None: вызывающий код НЕ должен постить в произвольный
    канал и обязан обработать отсутствие назначения.
    """
    spec = ROUTES.get(key)
    if spec is None or guild is None:
        return None

    from services import discord_cfg

    cid = discord_cfg.channel_id(
        int(guild.id), spec.setting, int(spec.env_fallback or 0))
    # Information Hub имеет собственный авторитетный источник
    # (info_store) — учитываем его, чтобы routing-матрица и
    # реальный резолвер не расходились.
    if not cid and spec.key == "info":
        try:
            from storage.info_store import info_store
            cid = int(await info_store.get_channel_id(
                int(guild.id)) or 0)
        except Exception:  # noqa: BLE001
            cid = 0
    if cid:
        ch = guild.get_channel(int(cid))
        if ch is None:
            try:
                ch = await guild.fetch_channel(int(cid))
            except Exception:  # noqa: BLE001
                ch = None
        if isinstance(ch, discord.TextChannel):
            return ch
        # Сконфигурированный ID указывает на не-TextChannel или
        # несуществующий канал — НЕ падаем на name-search: явная
        # конфигурация ошибочна, лучше fail closed.
        if int(cid) > 0:
            logger.warning(
                "route %s: configured channel %s unusable guild=%s",
                key, cid, guild.id)
            return None

    wanted = {n.lower() for n in spec.names}
    for ch in guild.text_channels:
        if ch.name.lower() in wanted:
            return ch
    return None
