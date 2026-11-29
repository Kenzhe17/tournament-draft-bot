"""BR Room System 2.0 — публикация реквизитов комнаты.

Одна кнопка «Данные» в админ-меню → модалка (ID, пароль, время
старта) → новое публичное сообщение с пингом роли уведомлений,
embed «Комната открыта» (пароль и время видны всем, ID — нет) и
синей кнопкой «ID», раскрывающей ID только участникам турнира.

Каждая публикация — новое сообщение; предыдущее удаляется.
Состояние живёт в ``BRTournament.room_pub`` (персистентно через
br_store), актуальность кнопки проверяется по ``publication_id``.
"""
from __future__ import annotations

import logging
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Any

import discord

from models.br_tournament import BRTournament, BRTournamentPhase
from storage.br_store import br_store

logger = logging.getLogger(__name__)

# Роль уведомлений BR. Переопределяется env BR_NOTIFY_ROLE_ID.
BR_NOTIFY_ROLE_ID = int(os.getenv("BR_NOTIFY_ROLE_ID", "1575888148955791370"))

# Фазы, в которых разрешена публикация данных комнаты: турнир уже
# стартовал (регистрация закрыта, составы сформированы).
ROOM_PUBLISH_PHASES = (
    BRTournamentPhase.DRAFT,
    BRTournamentPhase.PLAYING,
    BRTournamentPhase.COLLECT,
)

T_ROOM_ID = re.compile(
    r"^br2:id:(?P<gid>\d+):(?P<cid>\d+):(?P<pub>[0-9a-f]{8,32})$"
)

ROOM_CARD_COLOR = discord.Color.from_rgb(69, 69, 69)


# ---------------------------------------------------------------------------
# Участники и права на ID
# ---------------------------------------------------------------------------


def participant_ids(t: BRTournament) -> set[int]:
    """Фактические участники турнира (все форматы BR).

    Только подтверждённые слоты: pending-инвайты Duo, исключённые и
    не вошедшие в составы игроки сюда не попадают. Капитан Squad
    Team и обычный член отряда имеют равный доступ.
    """
    ids: set[int] = set()
    for slot in t.filled_slots():
        ids.update(t.slot_member_ids(slot))
    if not ids and t.registered_teams:
        # Legacy squad-team без слотов: участники — члены
        # зарегистрированных команд.
        try:
            from storage.team_store import team_store
            for team_id in t.registered_teams:
                team = team_store.get(team_id)
                if team:
                    ids.update(int(m) for m in team.members)
        except Exception as exc:  # pragma: no cover - защитный контур
            logger.debug("BR room participant fallback failed: %s", exc)
    return ids


def is_room_participant(t: BRTournament, user_id: int) -> bool:
    return int(user_id) in participant_ids(t)


# ---------------------------------------------------------------------------
# Сборка карточки
# ---------------------------------------------------------------------------


def _room_allowed_mentions(is_test: bool) -> discord.AllowedMentions:
    if is_test:
        return discord.AllowedMentions.none()
    return discord.AllowedMentions(
        everyone=False,
        users=False,
        roles=[discord.Object(id=BR_NOTIFY_ROLE_ID)],
        replied_user=False,
    )


def room_message_parts(
    guild_id: int,
    channel_id: int,
    publication_id: str,
    room_id: str,
    password: str,
    start_time: str,
    is_test: bool = False,
) -> tuple[str | None, discord.Embed, discord.ui.View]:
    """(content, embed, view) публичной карточки комнаты.

    ID комнаты в content/embed/custom_id не попадает — только в
    ephemeral-ответ кнопки «ID».
    """
    content = (
        None if is_test else f"<@&{BR_NOTIFY_ROLE_ID}>"
    )
    embed = discord.Embed(
        title="Комната открыта",
        description=(
            f"Пароль: `{password}`\n"
            f"Время старта: **{start_time}**"
        ),
        color=ROOM_CARD_COLOR,
    )
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(
        style=discord.ButtonStyle.primary,
        label="ID",
        custom_id=f"br2:id:{guild_id}:{channel_id}:{publication_id}",
    ))
    return content, embed, view


# ---------------------------------------------------------------------------
# Проверки перед публикацией
# ---------------------------------------------------------------------------


async def check_notify_role(guild: discord.Guild) -> tuple[bool, str]:
    """Готовность роли уведомлений к пингу. '' — всё ок."""
    role = guild.get_role(BR_NOTIFY_ROLE_ID)
    if role is None:
        try:
            role = await guild.fetch_role(BR_NOTIFY_ROLE_ID)
        except Exception:
            role = None
    if role is None:
        return False, "Роль уведомлений BR не найдена на сервере."
    me = guild.me
    if me is None:
        return False, "Не удалось определить права бота."
    if not me.guild_permissions.manage_roles:
        return False, "У бота нет права Manage Roles."
    if role.position >= me.top_role.position:
        return False, "Роль уведомлений выше роли бота в иерархии."
    if not role.mentionable:
        logger.warning(
            "BR notify role %s is not mentionable (guild %s)",
            BR_NOTIFY_ROLE_ID, guild.id)
    channel_ok = True
    return channel_ok, ""


# ---------------------------------------------------------------------------
# Публикация / удаление / очистка
# ---------------------------------------------------------------------------


async def _delete_message_safe(channel, message_id: int) -> bool:
    """True — сообщение удалено или уже отсутствует (NotFound)."""
    try:
        msg = channel.get_partial_message(message_id)
        await msg.delete()
        return True
    except discord.NotFound:
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("BR room card delete failed mid=%s: %s",
                       message_id, exc)
        return False


async def flush_pending_deletes(
    channel, t: BRTournament
) -> list[int]:
    """Удалить карточки из room_pub.pending_delete. Возвращает
    оставшиеся (неудачные) id."""
    pub = t.room_pub or {}
    pending = [int(x) for x in pub.get("pending_delete") or []]
    if not pending:
        return []
    remaining: list[int] = []
    for mid in pending:
        if not await _delete_message_safe(channel, mid):
            remaining.append(mid)
    if remaining != pending:
        pub["pending_delete"] = remaining
        try:
            br_store.set(t)
        except Exception as exc:  # noqa: BLE001
            logger.error("BR room_pub save after delete flush failed: %s",
                         exc)
    return remaining


async def publish_room_card(
    client,
    guild: discord.Guild,
    channel,
    t: BRTournament,
    room_id: str,
    password: str,
    start_time: str,
    published_by: int,
    submit_id: str = "",
) -> dict[str, Any]:
    """Опубликовать новую карточку комнаты. Вызывать под
    get_br_lock_key(guild, channel, tid).

    Возвращает {"ok": bool, "error": str, "publication_id": str,
    "duplicate": bool}.
    """
    pub_state = t.room_pub or {}
    if submit_id and pub_state.get("last_submit_id") == submit_id:
        return {"ok": True, "duplicate": True,
                "publication_id": pub_state.get("publication_id", "")}

    room_id = str(room_id).strip()
    password = str(password).strip()
    start_time = str(start_time).strip()
    if not room_id or not password or not start_time:
        return {"ok": False, "error": "Все поля обязательны."}
    if len(room_id) > 64 or len(password) > 64 or len(start_time) > 100:
        return {"ok": False, "error": "Слишком длинные значения полей."}

    is_test = bool(getattr(t, "is_test", False))
    publication_id = uuid.uuid4().hex[:16]
    content, embed, view = room_message_parts(
        t.guild_id, t.channel_id, publication_id,
        room_id, password, start_time, is_test=is_test)

    try:
        msg = await channel.send(
            content=content, embed=embed, view=view,
            allowed_mentions=_room_allowed_mentions(is_test))
    except Exception as exc:  # noqa: BLE001
        logger.warning("BR room publish send failed tid=%s: %s",
                       t.id, exc)
        return {"ok": False, "error": "Не удалось отправить сообщение."}

    prev = dict(pub_state)
    old_mid = prev.get("room_message_id")
    pending = [int(x) for x in prev.get("pending_delete") or []]
    try:
        old_mid_int = int(old_mid) if old_mid else 0
    except (TypeError, ValueError):
        old_mid_int = 0
    if old_mid_int:
        pending.append(old_mid_int)

    t.room_pub = {
        "room_id": room_id,
        "password": password,
        "start_time": start_time,
        "publication_id": publication_id,
        "room_message_id": int(msg.id),
        "published_at": datetime.now(timezone.utc).isoformat(),
        "published_by": int(published_by),
        "pending_delete": pending,
        "last_submit_id": submit_id or "",
    }
    try:
        br_store.set(t)
    except Exception as exc:  # noqa: BLE001
        # Сохранение не удалось: состояние в памяти восстанавливаем,
        # только что отправленную карточку пытаемся удалить —
        # актуальной остаётся предыдущая публикация.
        t.room_pub = prev
        try:
            await _delete_message_safe(channel, int(msg.id))
        except Exception:  # noqa: BLE001
            pass
        logger.error("BR room_pub save failed tid=%s: %s", t.id, exc)
        return {"ok": False,
                "error": "Не удалось сохранить состояние публикации."}

    # Удаляем предыдущую карточку(и хвосты прошлых сбоев). Ошибка
    # удаления не отменяет публикацию — id остаются в pending_delete.
    await flush_pending_deletes(channel, t)
    return {"ok": True, "publication_id": publication_id}


async def cleanup_room_publication(
    client, guild: discord.Guild | None, t: BRTournament
) -> None:
    """Завершение/отмена/удаление турнира: удалить актуальную
    карточку и хвосты, очистить состояние публикации.

    Ошибки Discord API не блокируют завершение — несработавшие
    удаления остаются в pending_delete для sweep при рестарте.
    """
    pub = t.room_pub or {}
    mids: list[int] = []
    for key in ("room_message_id",):
        try:
            if pub.get(key):
                mids.append(int(pub[key]))
        except (TypeError, ValueError):
            pass
    for x in pub.get("pending_delete") or []:
        try:
            mids.append(int(x))
        except (TypeError, ValueError):
            pass
    channel = None
    if guild is not None:
        channel = guild.get_channel(t.channel_id)
        if channel is None:
            try:
                channel = await guild.fetch_channel(t.channel_id)
            except Exception:  # noqa: BLE001
                channel = None
    failed: list[int] = []
    if channel is not None:
        for mid in dict.fromkeys(mids):
            if not await _delete_message_safe(channel, mid):
                failed.append(mid)
    else:
        failed = list(dict.fromkeys(mids))
    # Кнопки ID перестают работать сразу: publication_id стёрт.
    # Неудалённые карточки остаются в pending_delete — sweep при
    # рестарте/следующей публикации доведёт удаление.
    t.room_pub = {"pending_delete": failed}
    try:
        br_store.set(t)
    except Exception as exc:  # noqa: BLE001
        logger.error("BR room_pub cleanup save failed tid=%s: %s",
                     t.id, exc)


# ---------------------------------------------------------------------------
# Reconciliation после рестарта
# ---------------------------------------------------------------------------


async def reconcile_room_state(bot) -> dict[str, int]:
    """on_ready: дочистить pending_delete, удалить дубликаты
    карточек комнат и синхронизировать роль уведомлений.

    Не создаёт повторных пингов: новых сообщений не отправляет.
    """
    stats = {"deletes": 0, "roles_granted": 0, "roles_revoked": 0,
             "conflicts": 0}
    for guild in bot.guilds:
        active_ts = list(br_store.get_by_guild(guild.id))
        # --- дочистка pending_delete: активные + архивные турниры
        # (карточки могли остаться после завершения) ---
        sweep_tournaments = list(active_ts) + [
            h for h in br_store.history()
            if h.guild_id == guild.id
            and (h.room_pub or {}).get("pending_delete")]
        for t in sweep_tournaments:
            pub = t.room_pub or {}
            pending = [int(x) for x in pub.get("pending_delete") or []]
            if not pending:
                continue
            channel = guild.get_channel(t.channel_id)
            if channel is None:
                try:
                    channel = await guild.fetch_channel(t.channel_id)
                except Exception:  # noqa: BLE001
                    continue
            remaining = await flush_pending_deletes(channel, t)
            stats["deletes"] += len(pending) - len(remaining)

        # --- sweep дублей ТОЛЬКО для активных турниров: в канале
        # не должно быть второй карточки «Комната открыта»
        # (crash между send и save). Актуальную (room_message_id)
        # не трогаем; архивные турниры в этот проход не входят —
        # их карточки обрабатываются только по pending_delete. ---
        for t in active_ts:
            pub = t.room_pub or {}
            if not pub.get("publication_id") \
                    and not pub.get("room_message_id"):
                continue
            channel = guild.get_channel(t.channel_id)
            if channel is None:
                try:
                    channel = await guild.fetch_channel(t.channel_id)
                except Exception:  # noqa: BLE001
                    continue
            try:
                current_mid = int(pub.get("room_message_id") or 0)
            except (TypeError, ValueError):
                current_mid = 0
            try:
                async for m in channel.history(limit=100):
                    if m.author.id != bot.user.id or m.id == current_mid:
                        continue
                    if not m.embeds:
                        continue
                    if m.embeds[0].title != "Комната открыта":
                        continue
                    try:
                        await m.delete()
                        stats["deletes"] += 1
                    except Exception:  # noqa: BLE001
                        pass
            except Exception as exc:  # noqa: BLE001
                logger.warning("BR room sweep failed ch=%s: %s",
                               t.channel_id, exc)

        # --- роль уведомлений: только реальные активные BR ---
        role = guild.get_role(BR_NOTIFY_ROLE_ID)
        if role is None:
            try:
                role = await guild.fetch_role(BR_NOTIFY_ROLE_ID)
            except Exception:
                role = None
        desired: set[int] = set()
        for t in active_ts:
            if getattr(t, "is_test", False):
                continue
            if t.phase in (BRTournamentPhase.RESULTS,
                           BRTournamentPhase.COMPLETE,
                           BRTournamentPhase.CANCELLED):
                continue
            desired.update(participant_ids(t))
        if role is None:
            if desired:
                logger.error(
                    "BR notify role %s missing in guild %s — "
                    "roles not synced", BR_NOTIFY_ROLE_ID, guild.id)
                stats["conflicts"] += 1
            continue
        me = guild.me
        if me is None or not me.guild_permissions.manage_roles \
                or role.position >= me.top_role.position:
            if desired:
                logger.error(
                    "BR notify role sync skipped guild=%s: "
                    "insufficient permissions", guild.id)
                stats["conflicts"] += 1
            continue

        # Выдать недостающим участникам.
        for uid in desired:
            member = guild.get_member(uid)
            if member is None:
                try:
                    member = await guild.fetch_member(uid)
                except Exception:  # noqa: BLE001
                    continue
            if member is None or role in member.roles:
                continue
            try:
                await member.add_roles(role, reason="BR room notify")
                stats["roles_granted"] += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("BR notify role grant failed uid=%s: %s",
                               uid, exc)

        # Снять лишние — только у пользователей с BR-историей
        # (атрибутируемые участники). Чужие/ручные назначения роли
        # не трогаем и фиксируем конфликт один раз.
        known: set[int] = set()
        for h in br_store.history():
            if h.guild_id != guild.id:
                continue
            known.update(participant_ids(h))
        me_top = me.top_role
        for member in guild.members:
            if role not in member.roles:
                continue
            if member.id in desired:
                continue
            if member.id not in known:
                logger.warning(
                    "BR notify role held by non-BR user %s in guild %s "
                    "— leaving untouched", member.id, guild.id)
                stats["conflicts"] += 1
                continue
            if member.top_role >= me_top:
                continue
            try:
                await member.remove_roles(role, reason="BR finished")
                stats["roles_revoked"] += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("BR notify role revoke failed uid=%s: %s",
                               member.id, exc)
    return stats


# ---------------------------------------------------------------------------
# Роль при старте/финале турнира
# ---------------------------------------------------------------------------


async def sync_notify_roles_for_tournament(
    guild: discord.Guild, t: BRTournament, grant: bool
) -> dict[str, int]:
    """Точечная синхронизация роли уведомлений при старте/финале.

    is_test — всегда no-op. Снятие не выполняется, пока пользователь
    участвует в другом активном реальном BR этого guild.
    """
    stats = {"granted": 0, "revoked": 0, "skipped": 0, "errors": 0}
    if getattr(t, "is_test", False) or guild is None:
        return stats
    role = guild.get_role(BR_NOTIFY_ROLE_ID)
    if role is None:
        try:
            role = await guild.fetch_role(BR_NOTIFY_ROLE_ID)
        except Exception:
            role = None
    if role is None:
        logger.error("BR notify role missing guild=%s", guild.id)
        stats["errors"] += 1
        return stats
    me = guild.me
    can_manage = (
        me is not None
        and me.guild_permissions.manage_roles
        and role.position < me.top_role.position
    )
    if not can_manage:
        logger.error("BR notify role sync denied guild=%s", guild.id)
        stats["errors"] += 1
        return stats

    if grant:
        for uid in participant_ids(t):
            member = guild.get_member(uid)
            if member is None:
                try:
                    member = await guild.fetch_member(uid)
                except Exception:  # noqa: BLE001
                    stats["errors"] += 1
                    continue
            if member is None:
                stats["skipped"] += 1  # нет на сервере — не ошибка
                continue
            if role in member.roles:
                continue
            try:
                await member.add_roles(role, reason="BR started")
                stats["granted"] += 1
            except Exception as exc:  # noqa: BLE001
                stats["errors"] += 1
                logger.warning("BR notify grant failed uid=%s: %s",
                               uid, exc)
        return stats

    # revoke: только те, кто не участвует в других активных BR
    others: set[int] = set()
    for other in br_store.get_by_guild(guild.id):
        if other.id == t.id or getattr(other, "is_test", False):
            continue
        if other.phase in (BRTournamentPhase.RESULTS,
                           BRTournamentPhase.COMPLETE,
                           BRTournamentPhase.CANCELLED):
            continue
        others.update(participant_ids(other))
    for uid in participant_ids(t):
        if uid in others:
            stats["skipped"] += 1
            continue
        member = guild.get_member(uid)
        if member is None or role not in member.roles:
            continue
        try:
            await member.remove_roles(role, reason="BR finished")
            stats["revoked"] += 1
        except Exception as exc:  # noqa: BLE001
            stats["errors"] += 1
            logger.warning("BR notify revoke failed uid=%s: %s",
                           uid, exc)
    return stats


# ---------------------------------------------------------------------------
# Persistent dispatch кнопки «ID»
# ---------------------------------------------------------------------------


class BrRoomIdBtn(discord.ui.DynamicItem[discord.ui.Button],
                  template=T_ROOM_ID):
    """«ID» — ephemeral с ID комнаты. Проверка при каждом нажатии:
    карточка актуальна (publication_id) + пользователь — участник
    именно этого турнира."""

    def __init__(self, custom_id: str) -> None:
        super().__init__(discord.ui.Button(
            style=discord.ButtonStyle.primary,
            label="ID",
            custom_id=custom_id,
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(str(interaction.data.get("custom_id")
                       or item.custom_id))

    async def callback(self, interaction: discord.Interaction) -> None:
        custom_id = str(interaction.data.get("custom_id") or "")
        m = T_ROOM_ID.match(custom_id)
        if not m:
            await interaction.response.send_message(
                "Кнопка устарела.", ephemeral=True)
            return
        gid, cid = int(m.group("gid")), int(m.group("cid"))
        pub = m.group("pub")
        t = br_store.get(gid, cid)
        if t is None:
            await interaction.response.send_message(
                "Турнир не найден.", ephemeral=True)
            return
        state = t.room_pub or {}
        if not state.get("publication_id") \
                or state.get("publication_id") != pub:
            await interaction.response.send_message(
                "Эта карточка устарела.", ephemeral=True)
            return
        if not is_room_participant(t, interaction.user.id):
            await interaction.response.send_message(
                "Вы не являетесь участником этого турнира.",
                ephemeral=True)
            return
        room_id = str(state.get("room_id") or "")
        if not room_id:
            await interaction.response.send_message(
                "Данные комнаты недоступны.", ephemeral=True)
            return
        await interaction.response.send_message(
            f"**ID комнаты**\n`{room_id}`", ephemeral=True)


class BrRoomTemplateView(discord.ui.View):
    """Регистрируется один раз в setup_hook — dispatch по шаблону."""

    def __init__(self) -> None:
        super().__init__(timeout=None)
        self.add_item(BrRoomIdBtn("br2:id:0:0:0"))
