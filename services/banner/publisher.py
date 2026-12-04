"""Публикация баннера: расчёт дня → рендер → guild.edit(banner=...).

Два стиля (Session 18):
- ``community`` (default) — «r!z3 / more than a game» + один реальный
  показатель (численность), Soft Dark Social palette, заменяемый фон;
- ``classic`` — прежний баннер «участник дня» (stats + avatar).

Стиль: параметр style → env BANNER_STYLE → banner_settings.style →
"community". Идемпотентно: banner_updates фиксирует статус по
(guild_id, day); content_hash в banner_settings пропускает
guild.edit, когда содержимое не изменилось. При любой ошибке
текущий баннер не трогаем.
"""

from __future__ import annotations

import logging
import os
from datetime import date, timedelta

import discord

from services.banner import activity as act
from services.banner import community as community_banner
from services.banner.renderer import render_banner_png
from storage.banner_store import banner_store

logger = logging.getLogger(__name__)

BANNER_STYLES = ("community", "classic")


async def _fetch_avatar(member: discord.Member | discord.User | None) -> bytes | None:
    if member is None:
        return None
    try:
        avatar = member.display_avatar
        return await avatar.read()
    except Exception as e:
        logger.warning("banner: avatar fetch failed for %s: %s", member.id, e)
        return None


def _day_label(day: date) -> str:
    months = ("янв", "фев", "мар", "апр", "мая", "июн",
              "июл", "авг", "сен", "окт", "ноя", "дек")
    return f"{day.day} {months[day.month - 1]}"


async def resolve_banner_style(
    guild_id: int, style: str | None = None
) -> str:
    """style param → env BANNER_STYLE → banner_settings → community."""
    if style in BANNER_STYLES:
        return style
    env = os.environ.get("BANNER_STYLE", "").strip().lower()
    if env in BANNER_STYLES:
        return env
    try:
        stored = await banner_store.get_style(guild_id)
        if stored in BANNER_STYLES:
            return stored
    except Exception as exc:  # noqa: BLE001 — store недоступен → default
        logger.warning("banner: get_style failed: %s", exc)
    return "community"


async def _build_classic_banner(
    guild: discord.Guild, day: date, *, save_snapshot: bool = True
) -> tuple[bytes, dict]:
    entries, winner = await act.compute_day(guild.id, day, banner_store)

    member = None
    nickname = None
    avatar = None
    voice_seconds = matches = 0
    has_activity = winner is not None

    if winner is not None:
        voice_seconds = winner.voice_seconds
        matches = winner.matches
        member = guild.get_member(winner.user_id)
        if member is None:
            try:
                member = await guild.fetch_member(winner.user_id)
            except Exception:
                member = None
        nickname = member.display_name if member else f"ID {winner.user_id}"
        avatar = await _fetch_avatar(member)
    else:
        nickname = None

    png = await render_banner_png(
        nickname=nickname,
        avatar_png=avatar,
        voice_seconds=voice_seconds,
        matches=matches,
        has_activity=has_activity,
        report_day_label=f"Отчёт: {_day_label(day)}",
    )
    info = {
        "day": day.isoformat(),
        "winner_id": winner.user_id if winner else None,
        "winner_name": nickname,
        "entries": entries[:5],
        "has_activity": has_activity,
    }
    return png, info


async def build_community_banner(
    guild: discord.Guild, *, online_count: int | None = None
) -> tuple[bytes, dict]:
    """PNG community-баннера для гильдии (без публикации)."""
    member_count = getattr(guild, "member_count", None) or \
        getattr(guild, "approximate_member_count", None)
    png = await community_banner.render_community_banner_png(
        member_count=member_count,
        online_count=online_count,
    )
    info = {
        "member_count": member_count,
        "online_count": online_count,
        "has_activity": bool(member_count),
    }
    return png, info


async def build_synthetic_banner(
    *, style: str = "community", member_count: int = 128
) -> tuple[bytes, dict]:
    """Synthetic preview без guild/DB — для /banner preview."""
    if style == "classic":
        png = await render_banner_png(
            nickname="Участник Дня",
            avatar_png=None,
            voice_seconds=4 * 3600 + 27 * 60,
            matches=12,
            has_activity=True,
            report_day_label="Отчёт: preview",
        )
        return png, {"synthetic": True, "style": "classic"}
    png = await community_banner.render_synthetic_banner_png(
        member_count=member_count)
    return png, {
        "synthetic": True, "style": "community",
        "member_count": member_count,
    }


async def build_banner_for_day(
    guild: discord.Guild,
    day: date,
    *,
    style: str | None = None,
    save_snapshot: bool = True,
    online_count: int | None = None,
) -> tuple[bytes, dict]:
    """Сгенерировать PNG баннера за завершённый день.

    Возвращает (png_bytes, info). Не публикует — для /banner preview.
    """
    resolved = await resolve_banner_style(guild.id, style)
    if resolved == "community":
        png, info = await build_community_banner(
            guild, online_count=online_count)
        info["day"] = day.isoformat()
        info["style"] = "community"
        return png, info
    png, info = await _build_classic_banner(
        guild, day, save_snapshot=save_snapshot)
    info["style"] = "classic"
    return png, info


async def publish_day_banner(
    guild: discord.Guild,
    day: date,
    *,
    force: bool = False,
    style: str | None = None,
    online_count: int | None = None,
) -> dict:
    """Полный цикл обновления Server Banner за день.

    Возвращает dict со статусом. Никогда не бросает наружу —
    ошибки логируются и фиксируются в banner_updates.
    """
    resolved_style = await resolve_banner_style(guild.id, style)

    # 1. Идемпотентность: уже опубликовано?
    #    Если баннер удалили вручную в настройках сервера — считаем,
    #    что публикации нет, и обновляем повторно.
    existing = await banner_store.get_update(guild.id, day)
    if (
        not force
        and existing
        and existing.get("status") == "published"
        and guild.banner is not None
    ):
        logger.info("banner: %s day %s already published, skip", guild.id, day)
        return {"status": "already_published", "day": day.isoformat()}

    # 2. Права
    me = guild.me
    if me is None or not me.guild_permissions.manage_guild:
        await banner_store.record_update(
            guild.id, day, "failed", detail="no manage_guild permission")
        return {"status": "failed", "reason": "no_permission"}

    # 3. Генерация
    try:
        png, info = await build_banner_for_day(
            guild, day, style=resolved_style, online_count=online_count)
    except Exception as e:
        logger.exception("banner: render failed for guild %s day %s", guild.id, day)
        await banner_store.record_update(
            guild.id, day, "failed", detail=f"render: {e}")
        return {"status": "failed", "reason": f"render: {e}"}

    # 3.5 No-op: контент не изменился → Discord API не трогаем.
    #     Fingerprint считается из входов рендера (дешевле полного
    #     хэша PNG и покрывает замену background-asset'а по mtime).
    try:
        if resolved_style == "community":
            member_count = info.get("member_count")
            digest = community_banner.community_content_hash(
                member_count=member_count,
                online_count=online_count,
            )
        else:
            # classic: день и победитель входят в контент
            # (report_day_label содержит дату) — hash меняется
            # ежедневно, no-op актуален в основном для community.
            digest = (
                f"classic:{day.isoformat()}:"
                f"{info.get('winner_id')}"
            )[:16]
        stored_hash = await banner_store.get_content_hash(guild.id)
        if (
            not force
            and stored_hash == digest
            and guild.banner is not None
        ):
            await banner_store.record_update(
                guild.id, day, "published",
                winner_id=info.get("winner_id"),
                detail=f"unchanged:{digest}", published=True)
            logger.info(
                "banner: %s day %s content unchanged, skip edit",
                guild.id, day)
            return {
                "status": "unchanged", "day": day.isoformat(),
                "style": resolved_style, **info,
            }
    except Exception as exc:  # noqa: BLE001 — hash-check не должен
        logger.warning("banner: content-hash check failed: %s", exc)  # ломать publish

    # 4. Публикация
    try:
        await guild.edit(banner=png, reason="r!z3 daily activity banner")
    except discord.Forbidden:
        await banner_store.record_update(
            guild.id, day, "failed", detail="discord forbidden (banner feature/perm)")
        return {"status": "failed", "reason": "forbidden"}
    except discord.HTTPException as e:
        await banner_store.record_update(
            guild.id, day, "failed", detail=f"http {e.status}: {e.text[:200]}")
        return {"status": "failed", "reason": f"http_{e.status}"}
    except Exception as e:
        logger.exception("banner: guild.edit failed")
        await banner_store.record_update(
            guild.id, day, "failed", detail=f"edit: {e}")
        return {"status": "failed", "reason": f"edit: {e}"}

    try:
        await banner_store.set_content_hash(guild.id, digest)
    except Exception as exc:  # noqa: BLE001
        logger.warning("banner: set_content_hash failed: %s", exc)

    await banner_store.record_update(
        guild.id, day, "published",
        winner_id=info.get("winner_id"), published=True)
    logger.info(
        "banner: published for guild=%s day=%s style=%s winner=%s(%s)",
        guild.id, day, resolved_style,
        info.get("winner_name"), info.get("winner_id"))
    return {
        "status": "published", "day": day.isoformat(),
        "style": resolved_style, **info,
    }


def yesterday_almaty() -> date:
    return act.today_almaty() - timedelta(days=1)
