"""Авто-освобождение ORG-ролей при отсутствии активного турнира.

Держатель ORG-роли «занят» каналом из ORG_ROLE_MAP. Если в этом
канале нет активного турнира (store.get → None или phase=COMPLETE)
дольше IDLE_TIMEOUT_SECONDS — роль снимается автоматически:
Discord-роль удаляется, держатель убирается из OrgSlotState,
карточка орг-панели обновляется.

Гарантии:
- метки idle_since хранятся в org_slot.json — переживают рестарт;
- один периодический тик check_org_idle обходит все пары
  (канал, роль) — отдельных таймеров на организатора нет;
- вся проверка+снятие под _PANEL_LOCK, состояние перечитывается
  и перепроверяется перед remove_roles — гонок с ручным
  «Взять/Сдать» нет;
- при недоступности канала, ошибке store.get или Discord API
  ничего не освобождается — проверка повторится на следующем
  тике; неудачное снятие оставляет метку (ретрай каждый тик).
"""

from __future__ import annotations

import logging
import time

import discord

logger = logging.getLogger(__name__)

IDLE_TIMEOUT_SECONDS = 600  # 10 минут без активного турнира


def _role_channel_pairs() -> list[tuple[int, int]]:
    """(role_id, channel_id) для ORG-ролей панели, у которых есть
    привязанный турнирный канал в ORG_ROLE_MAP."""
    from config import ORG_ROLE_MAP
    from views.org_role_view import _org_roles

    panel_roles = {rid for rid, _ in _org_roles() if rid}
    return [
        (role_id, channel_id)
        for channel_id, role_id in ORG_ROLE_MAP.items()
        if role_id in panel_roles
    ]


def _active_tournament(guild_id: int, channel_id: int):
    """Активный турнир канала или None. COMPLETE не считается
    активным (остаётся в store до архивации при следующем create).
    При ошибке хранилища возвращает sentinel _UNKNOWN, чтобы
    вызывающий код НЕ освобождал организатора."""
    from models.tournament import TournamentPhase
    from storage.json_store import store

    try:
        tournament = store.get(guild_id, channel_id)
    except Exception:  # noqa: BLE001 — StoreUnavailableError и пр.
        logger.exception(
            "org idle: tournament lookup failed guild=%s ch=%s",
            guild_id, channel_id)
        return _UNKNOWN
    if tournament is None:
        return None
    if getattr(tournament, "phase", None) == TournamentPhase.COMPLETE:
        return None
    return tournament


class _UnknownState:
    pass


_UNKNOWN = _UnknownState()


def _holders_for(guild, state, role_id: int) -> set[int]:
    """Держатели ORG-роли: state ∪ фактические Discord-роли
    (та же логика, что _holders_map в org_role_view)."""
    from views.org_role_view import _holders_map

    return set(_holders_map(guild, state).get(role_id, ()))


async def _release_holder(
    guild, state, role_id: int, user_id: int, channel_id: int
) -> bool:
    """Снять ORG-роль у держателя. True — освобождён.

    Повторно проверяет: турнир всё ещё отсутствует, состояние
    держателя актуально, Discord-роль снимается успешно (или её
    уже нет / участник вышел — это подтверждённое отсутствие).
    """
    from views.org_role_view import _org_roles

    # Повторная проверка перед снятием: турнир мог начаться
    # между тиками, роль — быть сдана/взята вручную.
    tournament = _active_tournament(guild.id, channel_id)
    if tournament is _UNKNOWN:
        return False
    if tournament is not None:
        return False

    holders = _holders_for(guild, state, role_id)
    if user_id not in holders:
        # Уже свободен — просто чистим возможный мусорный маркер.
        state.idle_since.pop(f"{role_id}:{user_id}", None)
        return False

    # Подтверждённое отсутствие Discord-роли:
    # - участник не найден (вышел с сервера) — Discord сам снял роль;
    # - роль удалена с сервера;
    # - роли нет в member.roles.
    # fetch_member с ошибкой сети/прав — неопределённость → False.
    member = guild.get_member(user_id)
    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except discord.NotFound:
            member = None
        except Exception:  # noqa: BLE001
            logger.exception(
                "org idle: fetch_member failed uid=%s", user_id)
            return False

    role_name = next(
        (name for rid, name in _org_roles() if rid == role_id),
        f"role {role_id}")
    discord_role = guild.get_role(role_id)
    confirmed = member is None or discord_role is None
    if not confirmed:
        member_rids = {r.id for r in getattr(member, "roles", [])}
        if role_id not in member_rids:
            confirmed = True
        else:
            try:
                await member.remove_roles(discord_role)
                confirmed = True
            except discord.Forbidden:
                logger.warning(
                    "org idle: Forbidden removing %s uid=%s",
                    role_name, user_id)
            except Exception:  # noqa: BLE001
                logger.exception(
                    "org idle: remove_roles failed uid=%s", user_id)
    if not confirmed:
        return False

    while state.remove_holder(role_id, user_id):
        pass
    state.idle_since.pop(f"{role_id}:{user_id}", None)

    try:
        from services import tournament_audit_service as audit_svc
        await audit_svc.record(
            guild_id=guild.id,
            channel_id=channel_id,
            actor_user_id=None,
            target_user_id=user_id,
            action=audit_svc.A.ORG_ROLE_REVOKE,
            source="organizer",
            after={"role": role_name, "reason": "idle_timeout"},
        )
    except Exception:  # noqa: BLE001
        pass
    logger.info(
        "org idle: released %s uid=%s guild=%s (no active tournament "
        ">= %ss)", role_name, user_id, guild.id, IDLE_TIMEOUT_SECONDS)
    return True


async def _refresh_org_panel(guild, state) -> None:
    """Обновить существующую карточку орг-меню после освобождения."""
    if not state.channel_id or not state.message_id:
        return
    channel = guild.get_channel(state.channel_id)
    if channel is None:
        return
    try:
        from utils.banner import edit_attachments as _banner_att
        from views.org_role_view import OrgPanelView

        message = await channel.fetch_message(state.message_id)
        view = OrgPanelView(guild=guild, state=state)
        kwargs = {}
        att = _banner_att(message)
        if att is not None:
            kwargs["attachments"] = att
        await message.edit(
            view=view,
            allowed_mentions=discord.AllowedMentions.none(),
            **kwargs,
        )
    except Exception:  # noqa: BLE001
        logger.warning(
            "org idle: panel refresh failed guild=%s", guild.id,
            exc_info=True)


async def check_org_idle(bot, *, now: float | None = None) -> dict:
    """Один тик проверки: метки безтурнирного времени + освобождение.

    Возвращает статистику тика. Безопасен при пустом/отсутствующем
    состоянии панели и повторном запуске.
    """
    from views.org_role_view import _PANEL_LOCK, load_state, save_state

    stats = {"released": [], "markers": 0, "skipped": 0}
    now = time.time() if now is None else now

    async with _PANEL_LOCK:
        state = load_state()
        guild = (
            bot.get_guild(state.guild_id)
            if state.guild_id else None
        )
        if guild is None:
            return stats

        changed = False
        pairs = _role_channel_pairs()
        for role_id, channel_id in pairs:
            channel = guild.get_channel(channel_id)
            if channel is None:
                # Канал недоступен — состояние неопределённо:
                # ни меток, ни освобождения.
                stats["skipped"] += 1
                continue
            tournament = _active_tournament(guild.id, channel_id)
            if tournament is _UNKNOWN:
                stats["skipped"] += 1
                continue
            holders = _holders_for(guild, state, role_id)
            prefix = f"{role_id}:"
            if tournament is not None:
                # Активный турнир — сбрасываем отсчёт у всех
                # держателей этой роли (и чистим осиротевшие метки).
                for key in [k for k in state.idle_since
                            if k.startswith(prefix)]:
                    del state.idle_since[key]
                    changed = True
                continue
            for uid in sorted(holders):
                key = f"{role_id}:{uid}"
                since = state.idle_since.get(key)
                if since is None:
                    state.idle_since[key] = now
                    stats["markers"] += 1
                    changed = True
                    continue
                if now - since < IDLE_TIMEOUT_SECONDS:
                    continue
                # Истёк таймаут — внутри _release_holder состояние
                # и турнир перепроверяются ещё раз.
                if await _release_holder(
                        guild, state, role_id, uid, channel_id):
                    stats["released"].append(
                        {"role_id": role_id, "user_id": uid})
                    changed = True

        if changed:
            save_state(state)
        released = stats["released"]

    if released:
        # state перечитываем после save — внутри lock уже
        # финальный; карточку обновляем вне lock.
        state = load_state()
        await _refresh_org_panel(guild, state)
    return stats
