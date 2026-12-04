"""Squad Hub 2.0 — сервисный слой: защита активных турниров,
публичная карточка Squad Hub, рекрутинговые карточки, сводная
статистика игроков (SR/ELO).
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from datetime import datetime, timezone
from typing import Any

import discord

from models.team import (
    JOIN_APPLICATIONS, JOIN_CLOSED, JOIN_MODE_LABELS, JOIN_OPEN,
    JOIN_PASSWORD, PURPOSE_LABELS, TEAM_MAX_MEMBERS, Team,
)
from storage import squad_store
from storage.team_store import team_store, TeamStoreError

logger = logging.getLogger(__name__)

_NO_MENTIONS = discord.AllowedMentions.none()

# Debounce/coalescing обновления публичных карточек:
# guild_id -> asyncio.Task активного worker'а
_HUB_TASKS: dict[int, asyncio.Task] = {}
_HUB_GUILDS: dict[int, discord.Guild] = {}
_HUB_COALESCE_SECONDS = 1.5

# Подтверждение передачи капитанства: (guild_id, team_id) -> deadline
_PENDING_TRANSFERS: dict[tuple[int, str], tuple[int, float]] = {}
_TRANSFER_TTL = 300.0  # 5 минут на подтверждение


# ----------------------------------------------------------------------
# Защита активных турниров (BR + Cash Cup)
# ----------------------------------------------------------------------

async def is_team_in_active_tournament(guild_id: int,
                                       team_id: str) -> bool:
    """True — команда зафиксирована в активном BR или Cash Cup.

    BR: team_id в registered_teams не-завершённого и не-тестового
    турнира. Cash Cup: br_team_id совпадает с командой в статусе
    registration/running.
    """
    try:
        from models.br_tournament import BRTournamentPhase
        from storage.br_store import br_store
        for brt in br_store.all():
            if (brt and not getattr(brt, "is_test", False)
                    and int(getattr(brt, "guild_id", 0)) == int(guild_id)
                    and team_id in (brt.registered_teams or [])
                    and brt.phase not in (
                        BRTournamentPhase.COMPLETE,
                        BRTournamentPhase.CANCELLED)):
                return True
    except Exception as exc:
        logger.warning("BR protection check failed: %s", exc)

    try:
        from services.cashcup_store import cashcup_store
        state = await cashcup_store.active(guild_id)
        if state:
            for t in state.get("teams") or []:
                if t.get("br_team_id") == team_id:
                    return True
    except Exception as exc:
        logger.warning("CashCup protection check failed: %s", exc)

    return False


async def active_tournament_reason(guild_id: int, team_id: str) -> str | None:
    """Текст причины блокировки или None, если команда свободна."""
    if not await is_team_in_active_tournament(guild_id, team_id):
        return None
    return (
        "Команда зарегистрирована в активном турнире — состав, "
        "капитанство и расформирование временно заблокированы. "
        "После завершения турнира управление снова станет доступным."
    )


# ----------------------------------------------------------------------
# Статистика игроков (SR/ELO) — из существующих систем
# ----------------------------------------------------------------------

async def player_brief(guild_id: int, user_id: int,
                       guild: discord.Guild | None = None) -> dict[str, Any]:
    """Сводка по игроку: имя, SR, ELO. Нет данных — 'Не указан'."""
    name = f"<@{user_id}>"
    if guild is not None:
        m = guild.get_member(user_id)
        if m is not None:
            name = m.display_name
    sr = None
    elo = None
    try:
        from storage.player_stats_store import player_stats_store
        stats = await player_stats_store.get(guild_id, user_id)
        if stats is not None:
            sr = stats.skill_rating
            elo = stats.elo
            if stats.name:
                name = stats.name
    except Exception as exc:
        logger.debug("player_brief stats failed: %s", exc)
    return {"user_id": user_id, "name": name, "sr": sr, "elo": elo}


async def team_avg_sr(guild_id: int, members: list[int],
                      guild: discord.Guild | None = None) -> float | None:
    """Средний SR состава. None — нет данных ни у кого."""
    vals = []
    for uid in members:
        try:
            from storage.player_stats_store import player_stats_store
            stats = await player_stats_store.get(guild_id, uid)
            if stats is not None and stats.games > 0:
                vals.append(stats.skill_rating)
        except Exception:
            continue
    if not vals:
        return None
    return round(sum(vals) / len(vals), 1)


def fmt_sr(sr: float | None) -> str:
    return f"{sr:.1f}" if sr is not None else "Не указан"


def fmt_elo(elo: int | None) -> str:
    return str(elo) if elo is not None else "—"


# ----------------------------------------------------------------------
# Передача капитанства (подтверждение новым капитаном)
# ----------------------------------------------------------------------


def request_captain_transfer(guild_id: int, team_id: str,
                             new_captain_id: int) -> None:
    _PENDING_TRANSFERS[(int(guild_id), team_id)] = (
        int(new_captain_id), datetime.now(timezone.utc).timestamp()
        + _TRANSFER_TTL)


def pending_transfer_for(guild_id: int, team_id: str,
                         user_id: int) -> bool:
    """True — для этого пользователя есть ожидающее подтверждение."""
    item = _PENDING_TRANSFERS.get((int(guild_id), team_id))
    if item is None:
        return False
    cid, deadline = item
    if datetime.now(timezone.utc).timestamp() > deadline:
        _PENDING_TRANSFERS.pop((int(guild_id), team_id), None)
        return False
    return cid == int(user_id)


def consume_transfer_request(guild_id: int, team_id: str,
                             user_id: int) -> bool:
    """Атомарно забрать запрос на передачу (подтверждение)."""
    item = _PENDING_TRANSFERS.get((int(guild_id), team_id))
    if item is None:
        return False
    cid, deadline = item
    if datetime.now(timezone.utc).timestamp() > deadline or cid != int(user_id):
        return False
    _PENDING_TRANSFERS.pop((int(guild_id), team_id), None)
    return True


def cancel_transfer_request(guild_id: int, team_id: str) -> None:
    _PENDING_TRANSFERS.pop((int(guild_id), team_id), None)


# ----------------------------------------------------------------------
# Публичная карточка Squad Hub
# ----------------------------------------------------------------------
#
# Авторитетная привязка карточки — ui_bindings_store (kind
# ``squad_hub``) по контракту publish/repair из
# docs/experience4/renderer_handoff.md §2.6: intent-first
# (message_id=0 + nonce), одна попытка send, CAS-serialized
# публикация, reconcile «unknown» доставки вместо blind retry.
# Таблица squad_hub_state — legacy: используется только для
# одноразового усыновления уже опубликованной карточки.

HUB_KIND = "squad_hub"
_HUB_INTENT_TTL = 120.0  # свежий pending-intent = публикация идёт
_HUB_LOCKS: dict[int, asyncio.Lock] = {}


def _hub_lock(guild_id: int) -> asyncio.Lock:
    lock = _HUB_LOCKS.get(guild_id)
    if lock is None:
        lock = _HUB_LOCKS[guild_id] = asyncio.Lock()
    return lock


def hub_channel_id(guild_id: int | None) -> int:
    """Настроенный канал Squad Hub (Control Center / settings)."""
    try:
        from services.discord_cfg import channel_id as _cid
        return int(_cid(guild_id, "discord.squad_hub_channel_id", 0) or 0)
    except Exception:
        return 0


def recruitment_channel_id(guild_id: int | None) -> int:
    try:
        from services.discord_cfg import channel_id as _cid
        return int(_cid(guild_id, "discord.recruitment_channel_id", 0) or 0)
    except Exception:
        return 0


async def _hub_stats(guild_id: int) -> dict[str, int]:
    return await squad_store.squad_hub_stats(guild_id)


def render_hub_card(stats: dict[str, int],
                    nonce: str = "") -> discord.ui.LayoutView:
    """Публичная карточка Squad Hub (Components V2).

    ``nonce`` — маркер доставки: попадает в скрытый футер и
    позволяет repair-процедуре доказать владение сообщением,
    отправленным до разрыва соединения (state="unknown")."""
    from utils.design import colors
    lines = [
        "## r!z3 | SQUAD HUB",
        "",
        "Найди команду. Собери состав. Играй вместе.",
        "",
        f"**Всего команд:** {stats.get('teams', 0)}  ",
        f"**Ведут набор:** {stats.get('recruiting', 0)}  ",
        f"**Ищут команду:** {stats.get('lfg', 0)}",
    ]
    if nonce:
        lines += ["", f"-# squad-hub:{nonce}"]
    view = discord.ui.LayoutView(timeout=None)
    container = discord.ui.Container(accent_colour=discord.Colour(
        colors.BRAND))
    container.add_item(discord.ui.TextDisplay(content="\n".join(lines)))
    row = discord.ui.ActionRow()
    for label, cid, style in (
        ("Найти команду", "squad:find", discord.ButtonStyle.primary),
        ("Создать команду", "squad:create", discord.ButtonStyle.success),
        ("Ищу команду", "squad:lfg", discord.ButtonStyle.secondary),
        ("Моя команда", "squad:mine", discord.ButtonStyle.secondary),
        ("Приглашения", "squad:invites", discord.ButtonStyle.secondary),
    ):
        row.add_item(discord.ui.Button(
            style=style, label=label, custom_id=cid))
    container.add_item(row)
    view.add_item(container)
    return view


# ----------------------------------------------------------------------
# Publish / repair протокол (ui_bindings, renderer_handoff §2.6)
# ----------------------------------------------------------------------


def _binding_items(items: list[dict]) -> tuple[dict | None, dict | None]:
    """Разделить bindings вида squad_hub на (published, intent).

    published — свежайшая запись с message_id > 0;
    intent — запись intent-слота message_id == 0."""
    published = intent = None
    for it in items:
        mid = int(it.get("message_id") or 0)
        if mid > 0 and published is None:
            payload = it.get("payload") or {}
            if payload.get("state", "published") == "published":
                published = it
        elif mid == 0 and intent is None:
            intent = it
    return published, intent


async def _fetch_hub_message(guild: discord.Guild,
                             binding: dict) -> discord.Message | None:
    ch = guild.get_channel(int(binding["channel_id"]))
    if ch is None:
        return None
    try:
        return await ch.fetch_message(int(binding["message_id"]))
    except (discord.NotFound, discord.Forbidden):
        return None


async def _message_texts(msg: discord.Message) -> str:
    """Собрать весь текст сообщения (content + components V2)."""
    parts = [getattr(msg, "content", "") or ""]

    def _walk(item) -> None:
        for attr in ("content", "text", "label"):
            v = getattr(item, attr, None)
            if isinstance(v, str) and v:
                parts.append(v)
        for attr in ("children", "components"):
            for sub in getattr(item, attr, None) or []:
                _walk(sub)

    for comp in getattr(msg, "components", None) or []:
        _walk(comp)
    return "\n".join(parts)


async def _reconcile_intent(guild: discord.Guild,
                            intent: dict) -> discord.Message | None:
    """Разобрать незавершённый intent (pending-stale / unknown).

    Ищет в последних сообщениях канала карточку с nonce из
    payload intent'а — доказанное владение → published binding;
    не найдено → intent помечается failed и слот очищается.
    Возвращает найденное сообщение или None."""
    from storage.ui_bindings_store import ui_bindings_store
    gid = int(guild.id)
    payload = intent.get("payload") or {}
    nonce = str(payload.get("nonce") or "")
    ch = guild.get_channel(int(intent["channel_id"]))
    found: discord.Message | None = None
    if ch is not None and nonce:
        marker = f"squad-hub:{nonce}"
        try:
            async for m in ch.history(limit=50):
                try:
                    if marker in await _message_texts(m):
                        found = m
                        break
                except Exception:
                    continue
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.info("hub intent scan failed: %s", exc)
    if found is not None:
        await ui_bindings_store.upsert(
            gid, HUB_KIND, int(intent["channel_id"]),
            int(found.id),
            payload={"state": "published", "nonce": nonce,
                     "reconciled": True})
        await ui_bindings_store.remove(
            gid, HUB_KIND, int(intent["channel_id"]), 0)
        return found
    # Доказанного сообщения нет — intent не может быть
    # «unknown»: слот очищаем, публикация будет повторена
    # обычным путём (это не blind retry — состояние доказано).
    await ui_bindings_store.remove(gid, HUB_KIND,
                                   int(intent["channel_id"]), 0)
    return None


async def _adopt_legacy_hub_state(guild: discord.Guild) -> discord.Message | None:
    """Одноразовое усыновление карточки из squad_hub_state
    (legacy-хранилище до перехода на ui_bindings). Данные legacy-
    таблицы не удаляются — только читаются."""
    from storage import squad_store
    from storage.ui_bindings_store import ui_bindings_store
    state = await squad_store.get_hub_state(guild.id)
    if not state:
        return None
    ch = guild.get_channel(state["channel_id"])
    if ch is None:
        return None
    try:
        msg = await ch.fetch_message(state["message_id"])
    except (discord.NotFound, discord.Forbidden):
        return None
    try:
        await ui_bindings_store.upsert(
            guild.id, HUB_KIND, state["channel_id"],
            state["message_id"],
            payload={"state": "published", "adopted": "legacy"})
    except Exception as exc:
        logger.warning("hub legacy adopt failed: %s", exc)
        return msg
    return msg


async def _publish_hub_card(guild: discord.Guild,
                            channel) -> discord.Message | None:
    """Intent-first публикация карточки (одна попытка send).

    CAS на версии kind'а сериализует конкурентных издателей даже
    между процессами: второй писатель с устаревшим
    expected_version получает BindingsConflictError и не
    отправляет дубликат. Сбой send → intent в state="unknown"
    до reconcile — blind retry запрещён."""
    from storage.ui_bindings_store import (
        ui_bindings_store, BindingsConflictError)
    gid = int(guild.id)
    stats = await _hub_stats(gid)
    nonce = secrets.token_hex(6)
    try:
        version = await ui_bindings_store.current_version(gid, HUB_KIND)
        await ui_bindings_store.upsert(
            gid, HUB_KIND, int(channel.id), 0,
            payload={"state": "pending", "nonce": nonce,
                     "ts": time.time()},
            expected_version=version)
    except BindingsConflictError:
        return None  # параллельный издатель уже владеет слотом
    except Exception as exc:
        logger.warning("hub intent upsert failed: %s", exc)
        return None
    try:
        msg = await channel.send(
            view=render_hub_card(stats, nonce=nonce),
            allowed_mentions=_NO_MENTIONS)
    except Exception as exc:
        logger.warning("hub card send failed: %s", exc)
        try:
            await ui_bindings_store.upsert(
                gid, HUB_KIND, int(channel.id), 0,
                payload={"state": "unknown", "nonce": nonce,
                         "ts": time.time()})
        except Exception:
            pass
        return None
    try:
        await ui_bindings_store.upsert(
            gid, HUB_KIND, int(channel.id), int(msg.id),
            payload={"state": "published", "nonce": nonce})
        await ui_bindings_store.remove(gid, HUB_KIND,
                                       int(channel.id), 0)
    except Exception as exc:
        # Сообщение отправлено, но binding не подтверждён —
        # оставляем intent-слот для reconcile (не дублируем).
        logger.warning("hub binding confirm failed: %s", exc)
    return msg


async def ensure_hub_card(bot: discord.Client,
                          guild: discord.Guild) -> discord.Message | None:
    """Гарантировать ровно одну авторитетную карточку Squad Hub.

    Порядок: bindings (published → живая карточка; intent →
    reconcile; отсутствует → legacy-adopt или intent-first
    publish). Per-guild asyncio.Lock убирает гонки внутри
    процесса; CAS на ui_bindings — между процессами. Канал
    берётся из настроек; канал не создаётся автоматически."""
    async with _hub_lock(int(guild.id)):
        return await _ensure_hub_card_locked(guild)


async def _ensure_hub_card_locked(
        guild: discord.Guild) -> discord.Message | None:
    from storage.ui_bindings_store import ui_bindings_store
    gid = int(guild.id)
    try:
        items = await ui_bindings_store.get(gid, HUB_KIND)
    except Exception as exc:
        # Corrupt/unavailable bindings — fail closed: не публикуем
        # карточку вслепую (возможен дубликат).
        logger.warning("hub bindings read failed: %s", exc)
        return None
    published, intent = _binding_items(items)

    if intent is not None:
        payload = intent.get("payload") or {}
        state = str(payload.get("state") or "pending")
        ts = float(payload.get("ts") or 0)
        if state == "pending" and time.time() - ts < _HUB_INTENT_TTL:
            return None  # публикация другого издателя в процессе
        found = await _reconcile_intent(guild, intent)
        if found is not None:
            return found
        # intent очищен — перечитываем состояние
        items = await ui_bindings_store.get(gid, HUB_KIND)
        published, intent = _binding_items(items)

    if published is not None:
        msg = await _fetch_hub_message(guild, published)
        if msg is not None:
            return msg
        # Привязанное сообщение удалено — привязку снимаем и
        # публикуем заново (сирота не считается рабочей карточкой).
        try:
            await ui_bindings_store.remove(
                gid, HUB_KIND, int(published["channel_id"]),
                int(published["message_id"]))
        except Exception as exc:
            logger.warning("hub stale binding remove failed: %s", exc)

    if published is None and intent is None:
        # Ни bindings, ни живого intent — проверить legacy-состояние.
        adopted = await _adopt_legacy_hub_state(guild)
        if adopted is not None:
            return adopted

    channel_id = hub_channel_id(gid)
    if not channel_id:
        return None
    channel = guild.get_channel(channel_id)
    if channel is None:
        return None
    return await _publish_hub_card(guild, channel)


async def refresh_hub_card(guild: discord.Guild) -> None:
    """Обновить счётчики карточки (debounced через schedule)."""
    schedule_hub_refresh(guild)


def schedule_hub_refresh(guild: discord.Guild) -> None:
    """Отложенное обновление карточки: несколько изменений подряд
    схлопываются в одну правку сообщения (coalescing window)."""
    gid = int(guild.id)
    _HUB_GUILDS[gid] = guild
    task = _HUB_TASKS.get(gid)
    if task is not None and not task.done():
        return  # worker уже запланирован — он перечитает состояние
    _HUB_TASKS[gid] = asyncio.get_event_loop().create_task(
        _hub_refresh_worker(gid))


async def _hub_refresh_worker(gid: int) -> None:
    try:
        await asyncio.sleep(_HUB_COALESCE_SECONDS)
        guild = _HUB_GUILDS.get(gid)
        if guild is None:
            return
        await _do_hub_refresh(guild)
    except Exception as exc:
        logger.warning("hub refresh failed: %s", exc)
    finally:
        _HUB_TASKS.pop(gid, None)


async def _do_hub_refresh(guild: discord.Guild) -> None:
    """Обновить счётчики привязанной карточки (ui_bindings).

    Редактируется только сообщение, реально привязанное к
    kind=squad_hub — stale/orphan bindings не трогаем."""
    from storage.ui_bindings_store import ui_bindings_store
    gid = int(guild.id)
    try:
        items = await ui_bindings_store.get(gid, HUB_KIND)
    except Exception as exc:
        logger.warning("hub bindings read (refresh) failed: %s", exc)
        return
    published, _intent = _binding_items(items)
    if published is None:
        return
    msg = await _fetch_hub_message(guild, published)
    if msg is None:
        # Сообщение удалено — снимаем привязку; следующая
        # ensure_hub_card опубликует новую карточку.
        try:
            await ui_bindings_store.remove(
                gid, HUB_KIND, int(published["channel_id"]),
                int(published["message_id"]))
        except Exception:
            pass
        return
    stats = await _hub_stats(gid)
    nonce = str((published.get("payload") or {}).get("nonce") or "")
    try:
        await msg.edit(
            view=render_hub_card(stats, nonce=nonce),
            allowed_mentions=_NO_MENTIONS)
    except (discord.NotFound, discord.Forbidden) as exc:
        logger.info("hub card edit skipped: %s", exc)


async def restore_hub_views(bot: discord.Client) -> int:
    """Восстановить persistent views карточек Squad Hub после рестарта.

    Авторитетный источник — ui_bindings (kind=squad_hub):
    регистрируем view только для реально привязанных и живых
    сообщений. Legacy squad_hub_state читается ensure_hub_card
    (adopt-path), здесь не используется. Возвращает число
    восстановленных сообщений."""
    from storage.ui_bindings_store import ui_bindings_store
    from views.squad_hub_view import SquadHubView
    restored = 0
    for guild in bot.guilds:
        gid = int(guild.id)
        try:
            items = await ui_bindings_store.get(gid, HUB_KIND)
        except Exception as exc:
            logger.warning("hub bindings read (restore) failed: %s",
                           exc)
            items = []
        published, _intent = _binding_items(items)
        if published is not None:
            msg = await _fetch_hub_message(guild, published)
            if msg is not None:
                try:
                    bot.add_view(SquadHubView(),
                                 message_id=int(msg.id))
                    restored += 1
                except Exception as exc:
                    logger.info("hub view restore failed: %s", exc)
        # Рекрутинговые карточки: dispatch кнопок squad:rec:* уже
        # зарегистрирован глобально через DynamicItem (setup),
        # привязка к сообщению не требуется — только проверяем,
        # что сохранённые сообщения ещё живы.
        for team in team_store.get_by_guild(guild.id):
            if team.recruitment_message_id and team.recruitment_channel_id:
                ch = guild.get_channel(team.recruitment_channel_id)
                if ch is not None:
                    try:
                        await ch.fetch_message(team.recruitment_message_id)
                        restored += 1
                    except (discord.NotFound, discord.Forbidden):
                        pass
    return restored


# ----------------------------------------------------------------------
# Рекрутинговая карточка команды
# ----------------------------------------------------------------------

async def _card_view(guild: discord.Guild, team: Team):
    from views.team_recruit_view import render_recruit_card
    stats = await _recruit_stats(guild, team)
    return await render_recruit_card(guild, team, stats)


async def _edit_bound_card(guild: discord.Guild,
                           team: Team) -> discord.Message | None:
    """Отредактировать привязанную карточку на месте.

    Никогда не переносит и не удаляет объявление — используется
    для синхронизации состава и обычного обновления."""
    if not (team.recruitment_channel_id
            and team.recruitment_message_id):
        return None
    ch = guild.get_channel(team.recruitment_channel_id)
    if ch is None:
        return None
    try:
        msg = await ch.fetch_message(team.recruitment_message_id)
    except (discord.NotFound, discord.Forbidden):
        return None
    view = await _card_view(guild, team)
    await msg.edit(view=view, allowed_mentions=_NO_MENTIONS)
    return msg


async def post_public_card(guild: discord.Guild,
                           team: Team,
                           channel: discord.abc.Messageable
                           ) -> discord.Message | None:
    """Публичный просмотр карточки (/team status, /team create).

    Показывает карточку в ``channel`` для всех. Привязанное
    объявление о наборе НЕ удаляется и НЕ переносится:

    - привязанная карточка в этом же канале → редактируется;
    - привязанная карточка в другом канале → публикуется копия
      просмотра без смены привязки;
    - карточки нет → сообщение публикуется и становится
      привязанной (создание привязки best-effort).
    """
    fresh = await team_store.refresh_from_db(team.team_id) or team
    view = await _card_view(guild, fresh)

    bound_ch = fresh.recruitment_channel_id
    bound_msg = fresh.recruitment_message_id
    has_bound = bool(bound_ch and bound_msg)

    if has_bound and bound_ch == channel.id:
        try:
            msg = await channel.fetch_message(bound_msg)
            await msg.edit(view=view, allowed_mentions=_NO_MENTIONS)
            return msg
        except (discord.NotFound, discord.Forbidden):
            pass

    msg = await channel.send(view=view, allowed_mentions=_NO_MENTIONS)
    if not has_bound:
        try:
            await team_store.set_recruit_card(
                fresh.team_id, channel.id, msg.id)
        except Exception as exc:
            # Предыдущей привязки не было — рабочую карточку
            # удалять не нужно; сообщение остаётся непривязанной
            # (но функциональной) копией.
            logger.info("recruit card bind failed: %s", exc)
    return msg


async def publish_recruitment_card(bot: discord.Client,
                                   guild: discord.Guild,
                                   team: Team,
                                   *,
                                   create_if_missing: bool = True,
                                   fallback_channel: discord.abc.Messageable
                                   | None = None
                                   ) -> discord.Message | None:
    """Опубликовать/перенести объявление о наборе (только капитан).

    Целевой канал: настроенный ``discord.recruitment_channel_id``;
    если он не задан — ``fallback_channel`` (канал, откуда вызвано
    действие). Существующая привязанная карточка редактируется на
    месте; перенос происходит только при явной публикации: новая
    привязка сохраняется ПЕРЕД удалением старого сообщения — при
    ошибке сохранения прежняя рабочая карточка сохраняется.
    ``create_if_missing=False`` — только обновить уже привязанную
    карточку (синхронизация состава).
    """
    fresh = await team_store.refresh_from_db(team.team_id) or team
    has_card = bool(fresh.recruitment_channel_id
                    and fresh.recruitment_message_id)
    if not has_card and not create_if_missing:
        return None

    # Целевой канал: настроенный канал рекрутинга имеет ПРИОРИТЕТ
    # над каналом вызова — даже если карточка уже привязана в
    # другом канале, явная публикация переносит объявление туда.
    channel_id = recruitment_channel_id(guild.id)
    channel = guild.get_channel(channel_id) if channel_id else None
    if channel is None:
        channel = fallback_channel

    if has_card:
        # Редактируем на месте только если карточка уже в целевом
        # канале (или целевой канал неизвестен — тогда просто
        # обновляем, где она есть).
        bound_ch = fresh.recruitment_channel_id
        if channel is None or bound_ch == channel.id:
            edited = await _edit_bound_card(guild, fresh)
            if edited is not None:
                return edited
        # Иначе — привязанная карточка в другом канале: идём на
        # переопубликацию/перенос ниже.
        if channel is None:
            return None

    if channel is None:
        return None

    view = await _card_view(guild, fresh)
    old_ch_id = fresh.recruitment_channel_id
    old_msg_id = fresh.recruitment_message_id

    msg = await channel.send(view=view, allowed_mentions=_NO_MENTIONS)
    try:
        ok = await team_store.set_recruit_card(
            fresh.team_id, channel.id, msg.id)
    except Exception as exc:
        logger.warning("recruit card bind failed: %s", exc)
        ok = False
    if not ok:
        # Новая привязка не сохранена — старое объявление (если
        # было) остаётся рабочим; сироту убираем.
        try:
            await msg.delete()
        except (discord.NotFound, discord.Forbidden,
                discord.HTTPException):
            pass
        return None

    # Привязка сохранена — теперь можно убрать старое сообщение.
    if old_ch_id and old_msg_id and not (
            old_ch_id == channel.id and old_msg_id == msg.id):
        old_ch = guild.get_channel(old_ch_id)
        if old_ch is not None:
            try:
                old = await old_ch.fetch_message(old_msg_id)
                await old.delete()
            except (discord.NotFound, discord.Forbidden,
                    discord.HTTPException):
                pass
    fresh.recruitment_channel_id = channel.id
    fresh.recruitment_message_id = msg.id
    return msg


async def _recruit_stats(guild: discord.Guild,
                         team: Team) -> dict[str, Any]:
    avg_sr = await team_avg_sr(guild.id, team.members, guild)
    captain = guild.get_member(team.captain_id)
    return {
        "avg_sr": avg_sr,
        "captain_name": (captain.display_name if captain else
                         f"<@{team.captain_id}>"),
    }


async def sync_recruit_card(bot: discord.Client,
                            guild: discord.Guild,
                            team_id: str) -> None:
    """Обновить привязанную карточку после изменения состава —
    только если карточка уже опубликована. Карточка правится
    на месте, без переноса и удаления."""
    try:
        team = await team_store.refresh_from_db(team_id)
        if team is not None and (team.recruitment_channel_id
                                 or team.recruitment_message_id):
            await _edit_bound_card(guild, team)
    except Exception as exc:
        logger.info("recruit card sync failed: %s", exc)


async def close_recruitment_card(bot: discord.Client,
                                 guild: discord.Guild,
                                 team: Team) -> None:
    """Обновить карточку после заполнения/закрытия набора."""
    try:
        await publish_recruitment_card(bot, guild, team)
    except Exception as exc:
        logger.info("recruit card refresh failed: %s", exc)


async def archive_recruitment_card(bot: discord.Client,
                                   guild: discord.Guild,
                                   team_name: str) -> None:
    """Пометить карточку расформированной команды."""
    # Карточка удаляется из teams каскадом — ищем по сохранённым id
    # невозможно после delete; вызыется ДО disband с team объектом.
    pass  # реализовано в потоке расформирования


# ----------------------------------------------------------------------
# Утилиты для видов
# ----------------------------------------------------------------------


async def member_line(guild: discord.Guild, team: Team,
                      index: int) -> str:
    """Строка участника для карточки команды."""
    uid = team.members[index]
    m = guild.get_member(uid)
    name = m.display_name if m else f"<@{uid}>"
    brief = await player_brief(guild.id, uid, guild)
    role = "Капитан" if uid == team.captain_id else "Участник"
    return f"{index + 1:02d}. {name} — {role} · SR {fmt_sr(brief['sr'])}"


def join_mode_allows_view(team: Team) -> bool:
    return True


def can_apply(team: Team) -> bool:
    return (team.recruiting and not team.is_full()
            and team.join_mode == JOIN_APPLICATIONS)


def can_join_open(team: Team) -> bool:
    return (team.recruiting and not team.is_full()
            and team.join_mode == JOIN_OPEN)


def needs_password(team: Team) -> bool:
    """Вход по паролю доступен при свободном месте — флаг
    ``recruiting`` (публичный набор) не требуется: пароль сам по
    себе согласие капитана, иначе legacy password-команды потеряли
    бы возможность пополнения состава."""
    return (not team.is_full()
            and team.join_mode == JOIN_PASSWORD)
