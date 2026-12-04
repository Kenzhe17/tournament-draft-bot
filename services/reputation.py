"""Reputation System 2.0 — бизнес-логика.

- /rep: +1 REP, скользящий cooldown 24ч, пожизненный лимит на пару.
- INVITE: +5 REP за уникального приглашённого после 72ч проверки.
- BOOST: +10 REP за первый подтверждённый буст после 7 дней.

Все лимиты per-guild, персистентны в PostgreSQL. Начисление и журнал —
в одной транзакции (storage/reputation_store.py).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from config import (
    REP_BOOST_AMOUNT,
    REP_BOOST_VERIFICATION_DAYS,
    REP_INVITE_AMOUNT,
    REP_INVITE_VERIFICATION_HOURS,
    REP_MANUAL_AMOUNT,
    REP_MANUAL_COOLDOWN_HOURS,
    REP_SERVER_TAG_AMOUNT,
)
from storage.reputation_store import (
    SRC_BOOST,
    SRC_INVITE,
    SRC_SERVER_TAG,
    ManualRepResult,
    ReputationStore,
    reputation_store,
)

if TYPE_CHECKING:
    import discord

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# /rep
# ---------------------------------------------------------------------------


def _setting_int(key: str, default: int) -> int:
    """Dynamic config (Control Center) -> env default."""
    try:
        from services.settings_service import settings_service
        return int(settings_service.peek(None, key))
    except Exception:
        return default

async def give_manual_rep(
    guild_id: int,
    giver_id: int,
    target_id: int,
    target_name: str = "",
    store: ReputationStore | None = None,
) -> ManualRepResult:
    """Выдать +1 REP через /rep (атомарно в БД)."""
    store = store or reputation_store
    return await store.try_give_manual_rep(
        guild_id=guild_id,
        giver_id=giver_id,
        target_id=target_id,
        amount=_setting_int("reputation.manual_amount", REP_MANUAL_AMOUNT),
        cooldown=timedelta(hours=_setting_int("reputation.manual_cooldown_hours", REP_MANUAL_COOLDOWN_HOURS)),
        target_name=target_name,
    )


async def manual_rep_availability(
    guild_id: int,
    giver_id: int,
    store: ReputationStore | None = None,
) -> dict[str, Any]:
    """Актуальный cooldown выдачи /rep для UI (read-only).

    Формула не меняется — то же окно, что проверяет
    ``try_give_manual_rep`` (rep_giver_state.last_rep_at +
    reputation.manual_cooldown_hours).
    """
    store = store or reputation_store
    row = await store.get_giver_state(guild_id, giver_id)
    last = (row or {}).get("last_rep_at")
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    cooldown = timedelta(
        hours=_setting_int("reputation.manual_cooldown_hours", REP_MANUAL_COOLDOWN_HOURS)
    )
    available_at = (last + cooldown) if last is not None else None
    now = _now()
    on_cd = available_at is not None and now < available_at
    return {
        "on_cooldown": on_cd,
        "next_available_at": available_at,
        "cooldown_seconds": max(0, int((available_at - now).total_seconds()))
        if on_cd else 0,
    }


def format_cooldown(seconds: int) -> str:
    """Человекочитаемый остаток cooldown: '13 часов 42 минуты'."""
    seconds = max(0, int(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes = rem // 60
    if hours and minutes:
        return f"{hours} ч. {minutes} мин."
    if hours:
        return f"{hours} ч."
    if minutes:
        return f"{minutes} мин."
    return "менее минуты"


# ---------------------------------------------------------------------------
# Приглашения
# ---------------------------------------------------------------------------

def diff_invite_uses(
    before: dict[str, "discord.Invite"],
    after: dict[str, "discord.Invite"],
) -> list[tuple[str, "discord.Invite"]]:
    """Инвайты, у которых вырос счётчик использований.

    Возвращает [(code, invite_after), ...]. Пустой список — вход
    не через invite-ссылку (vanity/Widget/прямой линк).
    """
    out: list[tuple[str, Any]] = []
    for code, inv in after.items():
        prev = before.get(code)
        if prev is None:
            continue
        if inv.uses > prev.uses:
            out.append((code, inv))
    return out


def attribute_invite(
    member: "discord.Member",
    increased: list[tuple[str, "discord.Invite"]],
    owner_map: dict[str, int] | None = None,
) -> tuple[int | None, str, str]:
    """Определить пригласившего по diff инвайтов.

    Возвращает (inviter_id | None, invite_code, attribution).
    attribution: ok | ambiguous | unknown | self | bot | vanity

    owner_map — code -> owner_id для персональных ссылок
    (rep_invite_owners). Персональная ссылка приоритетнее
    invite.inviter (которым обычно является сам бот).
    Инвайты, созданные ботами, без owner_map игнорируются —
    иначе REP доставался бы боту.
    """
    if not increased:
        return None, "", "unknown"
    owner_map = owner_map or {}
    inviters: set[int] = set()
    first_code = ""
    for code, inv in increased:
        owner = owner_map.get(code)
        if owner is not None:
            inviters.add(owner)
            if not first_code:
                first_code = code
            continue
        inviter = getattr(inv, "inviter", None)
        if inviter is None:
            continue
        if getattr(inviter, "bot", False):
            continue  # инвайт создан ботом — не атрибутируем боту
        inviters.add(inviter.id)
        if not first_code:
            first_code = code
    if not inviters:
        return None, increased[0][0], "unknown"
    if len(inviters) > 1:
        return None, first_code or increased[0][0], "ambiguous"
    inviter_id = next(iter(inviters))
    code = first_code or increased[0][0]
    if inviter_id == member.id:
        return inviter_id, code, "self"
    return inviter_id, code, "ok"


async def _vanity_uses(guild) -> int | None:
    """Текущее число использований vanity-ссылки сервера (или None)."""
    try:
        vanity = await guild.vanity_invite()
    except Exception:
        return None
    uses = getattr(vanity, "uses", None)
    return int(uses) if uses is not None else None


async def record_member_join(
    bot,
    member: "discord.Member",
    before_invites: dict[str, "discord.Invite"],
    store: ReputationStore | None = None,
    before_vanity: int | None = None,
) -> None:
    """Зафиксировать кандидата на REP-награду за приглашение.

    Вызывается из on_member_join. Неоднозначная атрибуция журналируется
    и не приводит к автоматическому начислению.
    """
    store = store or reputation_store
    guild_id = member.guild.id

    if member.bot:
        await store.create_invite_candidate(
            guild_id, None, member.id, "", _now() + _verify_delta(),
            attribution="bot", reject_reason="invitee is a bot",
        )
        return

    try:
        after_invites = {i.code: i for i in await member.guild.invites()}
    except Exception as exc:
        logger.warning("Failed to fetch invites for guild %s: %s", guild_id, exc)
        return

    increased = diff_invite_uses(before_invites, after_invites)

    # Персональные ссылки: code -> owner_id
    owner_map: dict[str, int] = {}
    if increased:
        try:
            owner_map = await store.get_invite_owners(
                guild_id, [code for code, _ in increased]
            )
        except Exception as exc:
            logger.warning("Invite owner lookup failed: %s", exc)

    inviter_id, code, attribution = attribute_invite(
        member, increased, owner_map=owner_map
    )

    # Vanity URL: нет diff по инвайтам, но вырос vanity.uses
    if attribution == "unknown":
        after_vanity = await _vanity_uses(member.guild)
        if (
            before_vanity is not None
            and after_vanity is not None
            and after_vanity > before_vanity
        ):
            attribution = "vanity"
        if after_vanity is not None:
            getattr(bot, "_rep_vanity_uses", {})[guild_id] = after_vanity

    reject_reason = ""
    if attribution == "ambiguous":
        reject_reason = "ambiguous invite attribution"
        logger.info(
            "Ambiguous invite attribution in guild %s for user %s",
            guild_id, member.id,
        )
    elif attribution == "self":
        reject_reason = "self invite"
    elif attribution == "unknown":
        reject_reason = "no invite diff detected"
    elif attribution == "vanity":
        reject_reason = "vanity url invite"

    await store.create_invite_candidate(
        guild_id, inviter_id, member.id, code,
        _now() + _verify_delta(),
        attribution=attribution,
        reject_reason=reject_reason,
    )
    # Обновляем кэш инвайтов после обработки входа
    try:
        bot._rep_invite_cache[guild_id] = {
            i.code: i for i in await member.guild.invites()
        }
    except Exception:
        pass


async def process_due_invites(
    bot,
    store: ReputationStore | None = None,
) -> int:
    """Проверить и выдать REP за подтверждённые приглашения."""
    store = store or reputation_store
    rewarded = 0
    for inv in await store.get_due_invites(_now()):
        guild_id = int(inv["guild_id"])
        invitee_id = int(inv["invitee_id"])
        inviter_id = inv.get("inviter_id")
        inviter_id = int(inviter_id) if inviter_id else None

        async def _reject(reason: str) -> None:
            await store.update_invite(
                int(inv["id"]), reward_status="rejected", reject_reason=reason
            )

        if inv.get("attribution") != "ok" or inviter_id is None:
            await _reject(f"attribution={inv.get('attribution')}")
            continue

        guild = bot.get_guild(guild_id)
        if guild is None:
            try:
                guild = await bot.fetch_guild(guild_id)
            except Exception:
                await _reject("guild unavailable")
                continue

        # Приглашённый должен всё ещё быть на сервере
        try:
            member = await guild.fetch_member(invitee_id)
        except Exception:
            await store.update_invite(
                int(inv["id"]), reward_status="cancelled",
                reject_reason="invitee left before verification",
            )
            continue
        if member.bot:
            await store.update_invite(
                int(inv["id"]), reward_status="cancelled",
                reject_reason="invitee is a bot",
            )
            continue

        # Пригласивший тоже должен быть на сервере
        try:
            inviter = await guild.fetch_member(inviter_id)
        except Exception:
            await store.update_invite(
                int(inv["id"]), reward_status="cancelled",
                reject_reason="inviter left before verification",
            )
            continue

        # Уникальность: guild_id + invited_user_id (event_key)
        ok = await store.award_rep(
            guild_id=guild_id,
            user_id=inviter_id,
            source=SRC_INVITE,
            amount=_setting_int("reputation.invite_amount", REP_INVITE_AMOUNT),
            event_key=f"invite:{guild_id}:{invitee_id}",
            actor_user_id=inviter_id,
            subject_user_id=invitee_id,
            user_name=inviter.display_name,
        )
        if ok:
            await store.update_invite(int(inv["id"]), reward_status="rewarded")
            rewarded += 1
            logger.info(
                "Invite REP +%d to %s for inviting %s (guild %s)",
                _setting_int("reputation.invite_amount", REP_INVITE_AMOUNT), inviter_id, invitee_id, guild_id,
            )
        else:
            await store.update_invite(
                int(inv["id"]), reward_status="rejected",
                reject_reason="reward already granted for this invitee",
            )
    return rewarded


# ---------------------------------------------------------------------------
# Бусты
# ---------------------------------------------------------------------------

async def record_boost_start(
    member: "discord.Member",
    premium_since: datetime,
    store: ReputationStore | None = None,
) -> None:
    """Зафиксировать начало нового периода буста (ещё не подтверждён)."""
    store = store or reputation_store
    started = premium_since if premium_since.tzinfo else premium_since.replace(tzinfo=timezone.utc)
    await store.upsert_boost_pending(
        guild_id=member.guild.id,
        booster_id=member.id,
        boost_started_at=started,
        verify_until=_now() + timedelta(days=_setting_int("reputation.boost_verification_days", REP_BOOST_VERIFICATION_DAYS)),
    )


async def record_boost_end(
    guild_id: int,
    booster_id: int,
    store: ReputationStore | None = None,
) -> None:
    """Буст отменён — сбросить ожидающий период (не трогает rewarded)."""
    store = store or reputation_store
    await store.cancel_boost_pending(guild_id, booster_id)


async def process_due_boosts(
    bot,
    store: ReputationStore | None = None,
) -> int:
    """Подтвердить и выдать REP за непрерывные бусты."""
    store = store or reputation_store
    rewarded = 0
    for row in await store.get_due_boosts(_now()):
        guild_id = int(row["guild_id"])
        booster_id = int(row["booster_id"])
        boost_id_status = await store.get_boost(guild_id, booster_id)
        if boost_id_status is None or boost_id_status.get("status") != "pending":
            continue

        guild = bot.get_guild(guild_id)
        if guild is None:
            try:
                guild = await bot.fetch_guild(guild_id)
            except Exception:
                continue

        try:
            member = await guild.fetch_member(booster_id)
        except Exception:
            await store.cancel_boost_pending(guild_id, booster_id)
            continue

        premium_since = getattr(member, "premium_since", None)
        started_raw = row.get("boost_started_at")
        if started_raw is not None and started_raw.tzinfo is None:
            started_raw = started_raw.replace(tzinfo=timezone.utc)

        if premium_since is None:
            # Буст отменён до подтверждения
            await store.cancel_boost_pending(guild_id, booster_id)
            continue

        ps = premium_since if premium_since.tzinfo else premium_since.replace(tzinfo=timezone.utc)
        if started_raw is not None and ps > started_raw:
            # premium_since сдвинулся — буст перезапускался, новый период
            await record_boost_start(member, premium_since, store=store)
            continue

        # Награда один раз на пользователя (UNIQUE event_key)
        ok = await store.award_rep(
            guild_id=guild_id,
            user_id=booster_id,
            source=SRC_BOOST,
            amount=_setting_int("reputation.boost_amount", REP_BOOST_AMOUNT),
            event_key=f"boost:{guild_id}:{booster_id}",
            actor_user_id=booster_id,
            subject_user_id=booster_id,
            user_name=member.display_name,
        )
        if ok:
            await store.mark_boost_rewarded(guild_id, booster_id)
            rewarded += 1
            logger.info(
                "Boost REP +%d to %s (guild %s)",
                _setting_int("reputation.boost_amount", REP_BOOST_AMOUNT), booster_id, guild_id,
            )
        else:
            await store.mark_boost_rewarded(guild_id, booster_id)
    return rewarded


# ---------------------------------------------------------------------------
# Награда за серверный тег (SERVER_TAG, +5 REP, один раз)
# ---------------------------------------------------------------------------

def primary_guild_info(user) -> tuple[int | None, bool, str]:
    """(guild_id, identity_enabled, tag) из discord.PrimaryGuild.

    guild_id — identity_guild_id (не текст тега!), enabled —
    identity_enabled is True (None = тег не подтверждён после смены).
    """
    pg = getattr(user, "primary_guild", None)
    if pg is None:
        return None, False, ""
    gid = getattr(pg, "id", None)
    enabled = getattr(pg, "identity_enabled", None) is True
    tag = getattr(pg, "tag", None) or ""
    return gid, enabled, tag


async def award_server_tag(
    member: "discord.Member",
    store: ReputationStore | None = None,
) -> dict[str, Any] | str | None:
    """Проверить тег сервера и начислить +5 REP (один раз на пользователя).

    Возвращает:
      {"status": "ok", "rep_after": int} — награда выдана;
      {"status": "already"} — уже получал;
      {"status": "no_tag"} — тег этого сервера не установлен/не подтверждён;
      None — member.bot (молча пропускаем).
    """
    store = store or reputation_store
    if getattr(member, "bot", False):
        return None

    gid, enabled, _tag = primary_guild_info(member)
    if gid != member.guild.id or not enabled:
        return {"status": "no_tag"}

    result = await store.award_rep_logged(
        guild_id=member.guild.id,
        user_id=member.id,
        source=SRC_SERVER_TAG,
        amount=_setting_int("reputation.server_tag_amount", REP_SERVER_TAG_AMOUNT),
        event_key=f"server_tag:{member.guild.id}:{member.id}",
        actor_user_id=member.id,
        subject_user_id=member.id,
        user_name=member.display_name,
    )
    if result is None:
        return {"status": "already"}
    return {"status": "ok", "rep_after": result["rep_after"]}


# ---------------------------------------------------------------------------
# Административная корректировка
# ---------------------------------------------------------------------------

async def admin_adjust_rep(
    guild_id: int,
    admin_id: int,
    target_id: int,
    amount: int,
    target_name: str = "",
    reason: str = "",
    store: ReputationStore | None = None,
) -> dict[str, Any] | None:
    """Изменить REP администратором. Лог уходит в публичный канал через outbox."""
    if amount == 0:
        return None
    store = store or reputation_store
    return await store.admin_adjust_rep(
        guild_id=guild_id,
        admin_id=admin_id,
        target_id=target_id,
        amount=amount,
        target_name=target_name,
        reason=reason,
    )


# ---------------------------------------------------------------------------
# Утилиты
# ---------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _verify_delta() -> timedelta:
    return timedelta(hours=_setting_int("reputation.invite_verification_hours", REP_INVITE_VERIFICATION_HOURS))
