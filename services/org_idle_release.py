"""Авто-освобождение ORG-ролей при отсутствии активного турнира.

Держатель ORG-роли «занят» каналом из ORG_ROLE_MAP. Если в этом
канале нет активного турнира (store.get → None или phase=COMPLETE)
суммарно IDLE_TIMEOUT_SECONDS *наблюдаемого* времени — роль
снимается автоматически: Discord-роль удаляется, держатель
убирается из OrgSlotState, карточка орг-панели обновляется.

Гарантии:
- отсчёт — накопленные секунды тиков (idle_observed в
  org_slot.json), а не wall-clock: простой/даунтайм бота не идёт
  в зачёт, обычный рестарт сохраняет накопленное время;
- один периодический тик check_org_idle обходит все пары
  (канал, роль) — отдельных таймеров на организатора нет;
- метки независимы per "role_id:user_id" — два держателя одной
  роли имеют собственные отсчёты;
- межпроцессная защита: lock-файл org_idle_release.lock (O_EXCL,
  stale > LOCK_STALE_SECONDS) — два экземпляра core не снимут
  роль дважды и не гоняют org_slot.json;
- внутри процесса — _PANEL_LOCK; перед remove_roles состояние
  и турнир перепроверяются — гонок с ручным «Взять/Сдать» нет;
- при недоступности канала, ошибке store.get или Discord API
  ничего не освобождается — проверка повторится на следующем
  тике; неудачное снятие сохраняет накопленное время (ретрай).
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import contextmanager

import discord

logger = logging.getLogger(__name__)

IDLE_TIMEOUT_SECONDS = 600  # 10 минут без активного турнира
CHECK_INTERVAL_SECONDS = 60  # тик org_idle_release_loop в bot.py
# Gap между тиками больше этого — считаем простоем/рестартом:
# время простоя в зачёт не идёт.
_MAX_TICK_GAP = CHECK_INTERVAL_SECONDS * 3
# Начисление за тик ограничено двумя интервалами — защита от
# «догоняющих» начислений после редких сбоев планировщика.
_MAX_TICK_CREDIT = CHECK_INTERVAL_SECONDS * 2
# Lock-файл живого тика старше этого считается stale (упал процесс).
_LOCK_STALE_SECONDS = 300


def _lock_path():
    from config import DATA_DIR
    return DATA_DIR / "org_idle_release.lock"


@contextmanager
def _tick_file_lock():
    """Межпроцессный lock тика: O_EXCL-файл; stale по mtime.

    Возвращает False через yield, если lock занят живым процессом —
    вызывающий код пропускает тик (другой экземпляр уже работает).

    Stale-lock снимается АТОМАРНЫМ rename в уникальное имя: два
    процесса не могут оба «убить» чужой свежий lock — rename
    выигрывает ровно один, остальные получают FileNotFoundError
    и идут на повторный O_EXCL-create.
    """
    path = _lock_path()
    _cleanup_stale_locks(path)
    for _attempt in range(2):
        try:
            fd = os.open(
                str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                stale = (
                    time.time() - path.stat().st_mtime
                    > _LOCK_STALE_SECONDS
                )
            except OSError:
                stale = False
            if stale:
                # Атомарный захват stale-lock: rename удаляет
                # файл из-под lock-имени за один syscall —
                # конкурент либо уже сделал rename (у нас
                # FileNotFoundError → идём на create), либо
                # создаст свой lock раньше нас (наш create
                # упадёт → yield False). Двойного входа нет.
                stale_name = path.with_name(
                    f"{path.name}.stale.{os.getpid()}."
                    f"{int(time.time() * 1000)}")
                try:
                    os.rename(path, stale_name)
                except OSError:
                    pass  # уже снят конкурентом
                continue
            yield False
            return
        except OSError:
            # FS без поддержки lock-файлов — работаем без него.
            yield True
            return
        try:
            os.write(fd, str(os.getpid()).encode())
        finally:
            os.close(fd)
        try:
            yield True
        finally:
            try:
                path.unlink()
            except OSError:
                pass
        return
    yield False


def _cleanup_stale_locks(path) -> None:
    """Удалить осиротевшие .stale.* файлы lock'а (best-effort)."""
    try:
        for p in path.parent.glob(f"{path.name}.stale.*"):
            try:
                if (time.time() - p.stat().st_mtime
                        > _LOCK_STALE_SECONDS):
                    p.unlink()
            except OSError:
                pass
    except OSError:
        pass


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
    """Активный турнир канала, None — нет, _UNKNOWN — состояние
    неопределённо (ошибка store): в этом случае ничего не
    освобождаем и не начисляем время."""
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
    if tournament is _UNKNOWN or tournament is not None:
        return False

    holders = _holders_for(guild, state, role_id)
    if user_id not in holders:
        # Уже свободен — чистим возможный мусорный маркер.
        _clear_idle(state, role_id, user_id)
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

    # idle_since epoch фиксируем ДО очистки меток и удаления
    # держателя — он входит в dedup_key аудита. Без метки
    # (аномалия состояния) — fallback на текущее время, чтобы
    # не схлопывать все периоды в постоянный ключ «...:0».
    _idle_epoch = state.idle_since.get(_idle_key(role_id, user_id))
    while state.remove_holder(role_id, user_id):
        pass
    _clear_idle(state, role_id, user_id)

    # dedup_key: crash между remove_roles и save_state → следующий
    # тик повторит освобождение — аудит не дублируется. idle_since
    # epoch уникален для каждого периода «занятости».
    _idle_epoch_value = (
        int(_idle_epoch) if _idle_epoch is not None
        else int(time.time())
    )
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
            dedup_key=(
                f"orgidle:{guild.id}:{role_id}:{user_id}:"
                f"{_idle_epoch_value}"),
        )
    except Exception:  # noqa: BLE001
        pass
    logger.info(
        "org idle: released %s uid=%s guild=%s (no active tournament "
        ">= %ss observed)", role_name, user_id, guild.id,
        IDLE_TIMEOUT_SECONDS)
    return True


def _idle_key(role_id: int, user_id: int) -> str:
    return f"{role_id}:{user_id}"


def _clear_idle(state, role_id: int, user_id: int) -> None:
    from views.org_role_view import clear_idle_marks
    clear_idle_marks(state, role_id, user_id)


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
    """Один тик проверки: накопление наблюдаемого времени +
    освобождение. Возвращает статистику тика.

    now — для тестов; в проде time.time(). Идемпотентен и
    безопасен при пустом состоянии и повторном запуске.
    """
    from views.org_role_view import _PANEL_LOCK, load_state, save_state

    stats = {"released": [], "markers": 0, "skipped": 0,
             "locked": False}
    now = time.time() if now is None else now

    with _tick_file_lock() as acquired:
        if not acquired:
            stats["locked"] = True
            return stats

        async with _PANEL_LOCK:
            state = load_state()
            guild = (
                bot.get_guild(state.guild_id)
                if state.guild_id else None
            )
            if guild is None:
                return stats

            # Кредит тика: реальное наблюдаемое время отсутствия
            # турнира. Gap > _MAX_TICK_GAP — простой/рестарт:
            # даунтайм в 10-минутный отсчёт не идёт.
            gap = (
                now - state.idle_last_tick
                if state.idle_last_tick else 0.0
            )
            if 0 < gap <= _MAX_TICK_GAP:
                tick_credit = min(gap, _MAX_TICK_CREDIT)
            else:
                tick_credit = 0.0

            changed = False
            pairs = _role_channel_pairs()
            for role_id, channel_id in pairs:
                channel = guild.get_channel(channel_id)
                if channel is None:
                    # Канал недоступен — состояние неопределённо:
                    # ни меток, ни освобождения, ни кредита.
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
                    # держателей этой роли (и чистим осиротевшие
                    # метки).
                    stale_uids = {
                        int(k.split(":", 1)[1])
                        for k in (
                            set(state.idle_since) |
                            set(state.idle_observed))
                        if k.startswith(prefix)
                    }
                    for uid in stale_uids:
                        _clear_idle(state, role_id, uid)
                        changed = True
                    continue
                for uid in sorted(holders):
                    key = _idle_key(role_id, uid)
                    if key not in state.idle_since:
                        state.idle_since[key] = now
                        stats["markers"] += 1
                        changed = True
                    observed = state.idle_observed.get(key, 0.0)
                    observed += tick_credit
                    state.idle_observed[key] = observed
                    changed = True
                    if observed < IDLE_TIMEOUT_SECONDS:
                        continue
                    # Наблюдаемый таймаут истёк — внутри
                    # _release_holder состояние и турнир
                    # перепроверяются ещё раз.
                    if await _release_holder(
                            guild, state, role_id, uid, channel_id):
                        stats["released"].append(
                            {"role_id": role_id, "user_id": uid})
                        changed = True

            if state.idle_last_tick != now:
                state.idle_last_tick = now
                changed = True
            if changed:
                save_state(state)
            released = stats["released"]

    if released:
        state = load_state()
        guild = bot.get_guild(state.guild_id)
        if guild is not None:
            await _refresh_org_panel(guild, state)
    return stats
