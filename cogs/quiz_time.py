# ruff: noqa: BLE001, S110, S112
"""r!z3 QUIZ TIME 1.0 — Discord cog.

Owner-only управление SIQ-пакетами и Quiz Time сессиями; публичные
команды top/stats/history. Ответы обычных игроков скрываются Discord
AutoMod (block_message + neutral custom_message), администраторы —
через on_message без публичного подтверждения.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import shutil
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

import discord
from discord import app_commands
from discord.ext import commands

from config import BOT_OWNER_ID, DATA_DIR
from services.quiz_time import automod as qm_automod
from services.quiz_time import engine as qm_engine
from services.quiz_time import fetch as qm_fetch
from services.quiz_time import restrictions as qm_restrictions
from services.quiz_time.siq import SiqImportError, import_siq_file
from storage.quiz_time_store import quiz_time_store
from storage.user_balance_store import user_balance_store

if TYPE_CHECKING:
    from bot import TournamentBot

logger = logging.getLogger(__name__)

QUIZ_MEDIA_ROOT = DATA_DIR / "quiz_media"
QUIZ_PACKS_ROOT = DATA_DIR / "quiz_packs"
QUIZ_TMP_ROOT = DATA_DIR / "quiz_imports" / "tmp"
_TMP_MAX_AGE_SECONDS = 6 * 3600


def is_bot_owner() -> Any:
    def predicate(interaction: discord.Interaction) -> bool:
        return interaction.user.id == BOT_OWNER_ID
    return app_commands.check(predicate)


def _jsonable(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    return str(value)


def _safe_filename(name: str) -> str:
    return "".join(c if c.isalnum() or c in "._-" else "_" for c in name)[:120]


def _snowflakes(ids: Any) -> list[discord.Object]:
    """Числовые ID -> Snowflake-объекты для discord.py API
    (exempt_channels/exempt_roles ожидают Sequence[Snowflake] и
    обращаются к ``obj.id`` — голые int роняют вызов)."""
    return [discord.Object(id=int(c)) for c in ids]


def _clip(text: str, limit: int = 3800) -> str:
    text = str(text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _preflight_ru(reason: str) -> str:
    """Техническая причина PreflightFailed -> компактное
    русское объяснение для игрока. Полный reason остаётся в логах;
    пользователю — только понятная причина + короткий код."""
    r = (reason or "").strip()
    head, _, tail = r.partition(":")
    head = head.strip()
    tail = tail.strip()

    def _cause() -> str:
        for part in r.split(";"):
            if "cause=" in part:
                return part.split("cause=", 1)[1] \
                    .split(":", 1)[0].strip()
        return ""

    table = {
        "empty_playable_plan": {
            "empty_topic_match":
                "По выбранным темам не нашлось вопросов в паке.",
            "empty_filter_match":
                "По выбранным категориям/коллекциям не нашлось "
                "вопросов.",
            "pack_unusable":
                "У выбранных паков нет ревизий, поддерживаемых "
                "движком.",
            "selection_blocked":
                "Все подходящие вопросы недавно были в игре или "
                "заняты другой сессией — попробуйте позже или "
                "измените фильтры.",
            "unsupported_only":
                "В паке нет вопросов, которые умеет текущий "
                "движок.",
            "filter_no_playable":
                "По фильтрам вопросы нашлись, но ни один не "
                "прошёл проверку контента.",
            "filter_supported_only":
                "По фильтрам есть только вопросы без полной "
                "поддержки движком.",
            "vote_pool_empty":
                "В выбранных пакетах нет доступных вопросов.",
            "plan_empty":
                "Не удалось собрать вопросы для игры — "
                "попробуйте другие фильтры.",
        },
        "collection_pool_empty":
            "По выбранным коллекциям нет вопросов — проверьте "
            "названия и наполненность коллекций.",
        "channel_permissions_unsafe":
            "Не удалось безопасно применить ограничения канала "
            "— запуск отменён.",
        "unknown_mode": "Неизвестный режим игры.",
        "session_not_found": "Сессия не найдена.",
        "quiz_busy": "Квиз уже запущен.",
    }
    if head == "empty_playable_plan":
        cause = _cause() or (
            "vote_pool_empty" if "vote_pool_empty" in r else "")
        msg = table[head].get(cause) or table[head]["plan_empty"]
        return f"{msg} (`{cause or head}`)"
    msg = table.get(head)
    if msg:
        return f"{msg} (`{head}`)"
    # Хвост уже может быть русским пояснением (напр. mode_random_no_filters).
    if tail and any("а" <= ch.lower() <= "я" or ch in "ёЁ" for ch in tail):
        return tail
    return f"Не удалось запустить Quiz Time V2 (`{head or 'error'}`)."


def _quiz_view(*children: discord.ui.Item,
               accent: int = 0xE91E63) -> discord.ui.LayoutView:
    """Компактная V2-карточка Quiz Time (Container + TextDisplay)."""
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*children, accent_color=accent))
    return view


def _announcement_view(question_count: int, question_seconds: int,
                       prize: int, channel_mention: str,
                       pack_names: list[str]) -> discord.ui.LayoutView:
    packs = ", ".join(pack_names[:5]) or "одобренные пакеты"
    if len(pack_names) > 5:
        packs += f" +{len(pack_names) - 5}"
    children = [
        discord.ui.TextDisplay(content="## ⚡ r!z3 QUIZ TIME"),
        discord.ui.Separator(),
        discord.ui.TextDisplay(content=(
            f"**Вопросов:** `{question_count}`\n"
            f"**Время на ответ:** `{question_seconds}` сек\n"
            f"**Призовой фонд:** `{prize}` монет\n"
            f"**Канал:** {channel_mention}\n"
            f"**Пакеты:** {packs}")),
        discord.ui.TextDisplay(content=(
            "Правила: отвечайте обычными сообщениями. Правильные ответы "
            "обычных игроков скрываются AutoMod и принятый ответ приносит "
            "очки за скорость. После верного ответа писать в игровом канале "
            "нельзя до конца вопроса. Между вопросами чат открыт.")),
        discord.ui.TextDisplay(content="-# Регистрация не нужна — просто пишите в чат."),
    ]
    return _quiz_view(*children)


def _question_view(question: dict[str, Any], seq: int, total: int,
                   duration: int, deadline_ts: float,
                   media_names: list[str],
                   media_items: list[discord.ui.Item] | None = None
                   ) -> discord.ui.LayoutView:
    theme = question.get("theme_name") or question.get("round_name") or ""
    header = f"## ⚡ Вопрос {seq}/{total}"
    if theme:
        header += f" · {theme}"
    children = [discord.ui.TextDisplay(content=header)]
    children.append(discord.ui.TextDisplay(
        content=_clip(question.get("text") or "", 3000)))
    if media_names:
        children.append(discord.ui.TextDisplay(
            content="**Медиа:** " + ", ".join(f"`{n}`" for n in media_names[:5])))
    children.extend((media_items or [])[:8])
    children.append(discord.ui.Separator())
    children.append(discord.ui.TextDisplay(content=(
        f"⏱ Закончится <t:{int(deadline_ts)}:R> · "
        f"макс. очков `{question.get('cost') or 1000}`")))
    children.append(discord.ui.TextDisplay(
        content="-# Пишите ответ обычным сообщением. Не отправляйте подсказки с ответом."))
    return _quiz_view(*children)


def _result_view(question: dict[str, Any], answers: list[dict[str, Any]]
                 ) -> discord.ui.LayoutView:
    right = ", ".join(question.get("right_answers") or []) or "—"
    children = [discord.ui.TextDisplay(content="## ✅ Вопрос завершён")]
    children.append(discord.ui.TextDisplay(content=f"**Ответ:** {_clip(right, 500)}"))
    if answers:
        lines = []
        for a in answers[:15]:
            who = f"<@{a['user_id']}>"
            if a.get("answer_source") == "admin":
                who += " 🛡"
            lines.append(f"• {who} — **+{a['score']}** ({a['elapsed_ms']}ms)")
        if len(answers) > 15:
            lines.append(f"… ещё {len(answers) - 15}")
        children.append(discord.ui.TextDisplay(content="\n".join(lines)))
    else:
        children.append(discord.ui.TextDisplay(content="Никто не угадал."))
    return _quiz_view(*children, accent=0x2ECC71)


def _leaderboard_view(title: str, rows: list[dict[str, Any]]) -> discord.ui.LayoutView:
    lines = [title]
    for i, r in enumerate(rows[:10], 1):
        medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(i, f"{i}.")
        lines.append(f"{medal} <@{r['user_id']}> — **{r['total_score']}** "
                     f"({r['correct_count']} верных)")
    return _quiz_view(discord.ui.TextDisplay(content="\n".join(lines)),
                      accent=0xF1C40F)


def _final_leaderboard_view(rows: list[dict[str, Any]], prize: int,
                            session: dict[str, Any] | None
                            ) -> discord.ui.LayoutView:
    lines = ["🏁 **QUIZ TIME — финальный рейтинг**"]
    for i, r in enumerate(rows[:10], 1):
        medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(i, f"{i}.")
        lines.append(f"{medal} <@{r['user_id']}> — **{r['total_score']}** "
                     f"({r['correct_count']} верных)")
    attempts = sum(int(r.get("correct_count") or 0) for r in rows)
    fastest = min((int(r.get("fastest_ms") or 0) for r in rows), default=0)
    children = [
        discord.ui.TextDisplay(content="\n".join(lines)),
        discord.ui.Separator(),
        discord.ui.TextDisplay(content=(
            f"Участников: `{len(rows)}` · Верных ответов: `{attempts}`\n"
            f"Быстрейший ответ: `{fastest}ms`\n"
            f"Вопросов: `{int((session or {}).get('question_count') or len(rows))}`\n"
            f"Призовой фонд: `{prize}` монет (топ-3, prize_shares из конфига)")),
    ]
    return _quiz_view(*children, accent=0xF1C40F)


@dataclass
class RuntimeRound:
    round_id: str
    seq: int
    question: dict[str, Any]
    opened_at: float
    deadline_at: float
    automod_rule_id: int | None = None
    automod_state_id: int | None = None
    question_message: discord.Message | None = None
    reminder_message: discord.Message | None = None
    result_message: discord.Message | None = None
    closed: bool = False
    chat_count: int = 0
    last_reminder_at: float = 0.0
    answer_patterns: dict[str, list[str]] = field(default_factory=dict)
    # published — карточка отправлена; db_open — state='question_open'
    # закоммичен. Ответы принимаются только при обоих True.
    published: bool = False
    db_open: bool = False
    opened_monotonic: float = 0.0
    deadline_monotonic: float = 0.0
    # Серверное время публикации карточки (msg.created_at) — нижняя
    # граница допустимого ответа.
    published_at: float = 0.0


@dataclass
class Runtime:
    session_id: str
    guild_id: int
    channel_id: int
    state: str = "created"
    task: asyncio.Task | None = None
    rounds: list[RuntimeRound] = field(default_factory=list)
    current: RuntimeRound | None = None
    pause_event: asyncio.Event = field(default_factory=asyncio.Event)
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    notify_buffer: list[str] = field(default_factory=list)
    notify_task: asyncio.Task | None = None
    announcement_msg: discord.Message | None = None
    started_monotonic: float = 0.0
    finalized: bool = False
    question_total: int = 0
    reminder_seconds: int = 10
    cleanup_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    inflight_answers: int = 0
    # Причина остановки: owner_finish|owner_cancel|safety_abort|
    # runtime_failure. Определяет, разрешены ли призовые выплаты.
    stop_reason: str | None = None
    # Текст последней ошибки runtime — для уведомления владельца.
    error: str | None = None
    # Последний подтверждённый cleanup barrier (pause/resume gate).
    cleanup_ok: bool | None = None
    # Раунд, чья карточка ещё отправляется (AutoMod-правило уже активно).
    opening: RuntimeRound | None = None
    # Буфер ответов на границе публикации: (user_id, content, source,
    # received_at). Обрабатывается после db_open.
    pending_answers: deque = field(default_factory=lambda: deque(maxlen=500))


class QuizTimeCog(commands.GroupCog, group_name="quiz",
                   group_description="r!z3 QUIZ TIME"):
    def __init__(self, bot: TournamentBot) -> None:
        self.bot = bot
        self.runtimes: dict[str, Runtime] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._watchdog_task: asyncio.Task | None = None
        self._reward_task: asyncio.Task | None = None
        # Сериализует все мутации AutoMod-правил (create/delete/edit/sweep),
        # чтобы watchdog не мог удалить правило в момент создания.
        self._automod_lock = asyncio.Lock()
        # V2 host (Agent 07 seam): создаётся лениво и только при
        # config.quiz_time_v2_enabled() — иначе None, V1 нетронут.
        self._v2_host: Any | None = None
        # Сериализует фоновые V2-миграции импортированных пакетов —
        # ffmpeg prepare тяжёлый, параллельные прогоны не нужны.
        self._v2_migrate_lock = asyncio.Lock()
        self._v2_prepare_task: asyncio.Task | None = None
        self._v2_bg_tasks: set[asyncio.Task] = set()

    def _v2(self) -> Any | None:
        """QuizTimeV2Host или None (flag off / модули не влиты)."""
        if self._v2_host is not None:
            return self._v2_host
        try:
            from config import quiz_time_v2_enabled
            if not quiz_time_v2_enabled():
                return None
            from services.quiz_time.v2.host import QuizTimeV2Host
        except Exception:
            logger.exception("qt2 v2 host unavailable")
            return None

        async def _resolve(gid: int, cid: int) -> Any:
            ch = await self._channel(gid, cid)
            if ch is None:
                raise LookupError(f"channel_unresolved:{gid}:{cid}")
            return ch

        self._v2_host = QuizTimeV2Host(resolve_channel=_resolve)
        return self._v2_host

    async def cog_load(self) -> None:
        self._watchdog_task = asyncio.create_task(self._watchdog_loop())
        self._reward_task = asyncio.create_task(self._reward_loop())
        self._v2_prepare_task = asyncio.create_task(
            self._v2_prepare_worker())
        asyncio.create_task(self._recover_on_start())
        # Agent 09 selection schema — additive DDL, startup
        # migration path only (selection runtime is env-flagged).
        asyncio.create_task(self._selection_schema_init())

    async def cog_unload(self) -> None:
        for t in (self._watchdog_task, self._reward_task,
                  self._v2_prepare_task):
            if t:
                t.cancel()
        for t in list(self._v2_bg_tasks):
            t.cancel()
        for rt in list(self.runtimes.values()):
            rt.stop_event.set()
            rt.pause_event.set()
            if rt.task:
                rt.task.cancel()
        if self._v2_host is not None:
            try:
                await self._v2_host.close()
            except Exception:
                logger.exception("qt2 v2 host close failed")

    async def _selection_schema_init(self) -> None:
        """Agent 09: explicit additive DDL at startup + stale
        reservation reconcile for non-terminal sessions. Never
        blocks cog_load; failures logged, retried next boot."""
        try:
            from services.quiz_time.v2 import selection_flow as _SF
            await _SF.ensure_selection_schema()
            await self._selection_reconcile_sweep()
            await self._sweep_stale_votes()
        except Exception:
            logger.exception("qt2 selection schema/reconcile init "
                             "failed")

    async def _sweep_stale_votes(self) -> None:
        """QT3: open-polls с истёкшим deadline без живого runtime →
        cancelled. Закрытые (committed winner) не трогаем."""
        try:
            if self._v2_host is not None:
                await self._v2_host.sweep_stale_votes()
        except Exception:
            logger.exception("qt3 stale vote sweep init failed")

    async def _selection_reconcile_sweep(self) -> None:
        """Release 'reserved' rows of terminal/missing sessions and
        report still-blocked publishing/uncertain reservations.
        Evidence-based resolution stays manual/explicit."""
        try:
            from storage.db import get_pool
            from storage.quiz_time_v2_selection_store import QuizTimeV2SelectionStore
            sel = QuizTimeV2SelectionStore()
            pool = await get_pool()
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT DISTINCT r.session_id
                    FROM quiz_v2_question_reservations r
                    LEFT JOIN quiz_sessions s ON s.id = r.session_id
                    WHERE r.state IN ('reserved','publishing',
                                      'uncertain')
                      AND (s.id IS NULL OR s.state IN
                           ('finished','cancelled','failed')
                           OR (s.state = 'created'
                               AND r.state = 'reserved'
                               AND r.lease_expires_at < now()))
                    """)
                # Durable startup recovery candidates: any session
                # with publishing/uncertain reservations — resolved
                # purely from publish-event journal evidence below.
                inflight = await conn.fetch(
                    """
                    SELECT DISTINCT session_id
                    FROM quiz_v2_question_reservations
                    WHERE state IN ('publishing','uncertain')
                    """)
            for row in rows:
                try:
                    rep = await sel.reconcile_session_reservations(
                        str(row["session_id"]))
                    if rep.released or rep.still_uncertain or \
                            rep.still_publishing:
                        logger.info(
                            "qt2 selection reconcile %s: %s",
                            row["session_id"], rep)
                except Exception:
                    logger.exception(
                        "qt2 selection reconcile failed %s",
                        row["session_id"])
            # Durable startup recovery: resolve publishing/uncertain
            # reservations of ANY session from publish-event journal
            # evidence — survives process restarts, no in-memory
            # runtime needed. Evidence-gated; ambiguous stays blocked.
            for row in inflight:
                try:
                    from services.quiz_time.v2 import selection_flow as _SF
                    rep = await _SF.recover_session_reservations(
                        str(row["session_id"]))
                    if any(rep.values()):
                        logger.info("qt2 selection recover %s: %s",
                                    row["session_id"], rep)
                except Exception:
                    logger.exception(
                        "qt2 selection startup recover failed %s",
                        row["session_id"])
        except Exception:
            logger.exception("qt2 selection reconcile sweep failed")

    # ------------------------------------------------------------ utils

    def _runtime_for_guild(self, guild_id: int) -> Runtime | None:
        for rt in self.runtimes.values():
            if rt.guild_id == guild_id and rt.state not in {
                    "finished", "cancelled", "failed"}:
                return rt
        return None

    def _lock(self, guild_id: int) -> asyncio.Lock:
        return self._locks.setdefault(guild_id, asyncio.Lock())

    # ChannelType: text=0, voice=2, news=5, forum=15, media=16. Category=4
    # и stage_voice=13 не имеют text-chat и не триггерят AutoMod.
    _MSG_CHANNEL_TYPES: ClassVar[set[int]] = {0, 2, 5, 15, 16}

    @classmethod
    def _root_channel_ids(cls, channel: discord.TextChannel) -> list[int]:
        """Корневые messaging-каналы, которые нужно exempt.

        Exempt родителя покрывает его threads/forum-posts/voice-chat, поэтому
        threads под другими каналами в список не добавляем — иначе можно
        сжечь лимит 50 exemptions.
        """
        guild = channel.guild
        channels = getattr(guild, "channels", None)
        if channels is None:
            channels = (list(getattr(guild, "text_channels", []) or [])
                        + list(getattr(guild, "voice_channels", []) or [])
                        + list(getattr(guild, "forums", []) or []))
        ids: list[int] = []
        for c in channels or []:
            if c.id == channel.id:
                continue
            t = getattr(c, "type", None)
            if t is None:
                ids.append(c.id)  # консервативно: неизвестный тип -> exempt
                continue
            v = getattr(t, "value", t)
            if v in cls._MSG_CHANNEL_TYPES:
                ids.append(c.id)
        return ids

    async def _message_channel_ids(
            self, channel: discord.TextChannel) -> list[int]:
        """Messaging-поверхности для exempt (roots + threads игрового канала).

        Threads под игровым каналом не покрываются exempt родителя (сам
        игровой канал не exempt), поэтому добавляем их ID явно — включая
        archived public/private threads, если discord.py может их перечислить.
        """
        ids = set(self._root_channel_ids(channel))
        for t in getattr(channel.guild, "threads", []) or []:
            if t.parent_id == channel.id and t.id != channel.id:
                ids.add(t.id)
        archived = getattr(channel, "archived_threads", None)
        if archived is not None:
            supports_private = isinstance(channel, discord.TextChannel)
            for private in ([False, True] if supports_private else [False]):
                try:
                    if supports_private:
                        agen = channel.archived_threads(
                            private=private, limit=None)
                    else:
                        agen = channel.archived_threads(limit=None)
                    async for t in agen:
                        if t.parent_id == channel.id and t.id != channel.id:
                            ids.add(t.id)
                except discord.Forbidden as e:
                    raise RuntimeError(
                        "automod_isolation_unconfirmed: cannot list "
                        f"{'private' if private else 'public'} archived "
                        f"threads under channel {channel.id} "
                        f"({e.status})") from e
                except Exception as e:
                    raise RuntimeError(
                        "automod_isolation_unconfirmed: archived_threads "
                        f"enumeration failed for channel {channel.id}"
                    ) from e
        ids.discard(channel.id)
        return list(ids)

    async def _channel(self, guild_id: int, channel_id: int
                       ) -> discord.TextChannel | discord.Thread | None:
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            try:
                guild = await self.bot.fetch_guild(guild_id)
            except Exception:
                return None
        ch = guild.get_channel(channel_id)
        if isinstance(ch, (discord.TextChannel, discord.Thread)):
            return ch
        try:
            ch = await guild.fetch_channel(channel_id)
        except Exception:
            return None
        return ch if isinstance(ch, (discord.TextChannel, discord.Thread)) else None

    async def _set_state(self, rt: Runtime, state: str) -> bool:
        # Терминальные состояния достижимы из любого нефинального —
        # /quiz stop и аварийная остановка не должны зависеть от
        # промежуточных переходов.
        if state in {"finished", "cancelled", "failed"} and \
                rt.state not in {"finished", "cancelled", "failed"}:
            rt.state = state
            await quiz_time_store.update_session(rt.session_id, state=state)
            return True
        # paused → любой рабочий статус разрешён: пауза/восстановление
        # могут произойти внутри чужого перехода, state machine не должен
        # блокировать аварийную очистку.
        if rt.state == "paused" and state not in {
                "paused", "cancelled", "failed", "finished"}:
            rt.state = state
            await quiz_time_store.update_session(rt.session_id, state=state)
            return True
        if not qm_engine.can_transition(rt.state, state):
            logger.warning("quiz illegal transition %s -> %s session=%s",
                           rt.state, state, rt.session_id)
            return False
        rt.state = state
        await quiz_time_store.update_session(rt.session_id, state=state)
        return True

    # ------------------------------------------------------------ import/packs

    @staticmethod
    def _sweep_tmp() -> None:
        """Удалить временные файлы импорта старше _TMP_MAX_AGE_SECONDS."""
        try:
            if not QUIZ_TMP_ROOT.is_dir():
                return
            cutoff = time.time() - _TMP_MAX_AGE_SECONDS
            for p in QUIZ_TMP_ROOT.iterdir():
                try:
                    if p.is_file() and p.stat().st_mtime < cutoff:
                        p.unlink()
                except OSError:
                    continue
        except OSError:
            pass

    @staticmethod
    def _sha256_file(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()

    async def _import_from_path(
            self, interaction: discord.Interaction, siq_path: Path,
            status_msg: discord.Message | None = None) -> None:
        """Общий путь: .siq на диске -> SiqPack -> БД -> отчёт.

        Архив и медиа уже на volume; importer пишет медиа потоково
        в ``media_dir``, оригинал перемещается в ``pack_dir``.
        """
        try:
            sha = await asyncio.to_thread(self._sha256_file, siq_path)
        except OSError as e:
            await interaction.followup.send(
                f"Не удалось прочитать файл: {e}", ephemeral=True)
            return
        pack_dir = QUIZ_PACKS_ROOT / sha[:16]
        media_dir = QUIZ_MEDIA_ROOT / sha[:16]
        media_dir_existed = media_dir.exists()
        progress = {"done": 0, "total": 0}

        def cb(_stage: str, done: int, total: int) -> None:
            progress["done"] = done
            progress["total"] = total

        async def _watch() -> None:
            if status_msg is None:
                return
            while True:
                await asyncio.sleep(3)
                total = progress["total"] or "?"
                try:
                    await status_msg.edit(content=(
                        f"Парсинг пакета: вопросов обработано "
                        f"{progress['done']}/{total}…"))
                except Exception:
                    return

        watch = asyncio.create_task(_watch())
        try:
            pack = await asyncio.to_thread(
                import_siq_file, siq_path,
                media_dir=media_dir, progress_cb=cb,
                zip_sha256=sha)
        except SiqImportError as e:
            if not media_dir_existed:
                shutil.rmtree(media_dir, ignore_errors=True)
            await interaction.followup.send(
                f"Ошибка импорта: {e}", ephemeral=True)
            return
        except Exception as e:
            logger.exception("siq import failed")
            if not media_dir_existed:
                shutil.rmtree(media_dir, ignore_errors=True)
            await interaction.followup.send(
                f"Ошибка импорта: {e}", ephemeral=True)
            return
        finally:
            watch.cancel()

        try:
            pack_dir.mkdir(parents=True, exist_ok=True)
            zip_path = pack_dir / f"{_safe_filename(pack.name)}.siq"
            shutil.move(str(siq_path), str(zip_path))
        except Exception as e:
            await interaction.followup.send(
                f"Не удалось сохранить пакет: {e}", ephemeral=True)
            return

        try:
            pack_id = await quiz_time_store.import_pack(
                pack, guild_id=interaction.guild_id,
                zip_path=str(zip_path), media_dir=str(media_dir))
        except Exception as e:
            logger.exception("quiz pack store failed")
            await interaction.followup.send(
                f"Ошибка сохранения в БД: {e}", ephemeral=True)
            return

        # V2 auto-migration: при включённом флаге canonical
        # prepare+reimport запускается в фоне (ffmpeg-тяжёлый,
        # не должен блокировать interaction). Статус — /quiz packs.
        v2_note = ""
        if self._v2() is not None:
            v2_note = ("\nV2: ревизия готовится в фоне — "
                       "статус в /quiz packs.")
            task = asyncio.create_task(self._v2_auto_migrate(
                pack_id, pack.name, int(interaction.user.id)))
            self._v2_bg_tasks.add(task)
            task.add_done_callback(self._v2_bg_tasks.discard)

        active = sum(1 for q in pack.questions if q.status == "active")
        excluded = len(pack.questions) - active
        media_count = len({
            m.relative_path for q in pack.questions for m in q.media
            if m.relative_path})
        text = (
            f"Пакет импортирован: **{pack.name}** (v{pack.version})\n"
            f"ID: `{pack_id}` · вопросов: {len(pack.questions)} "
            f"(активных {active}, исключено {excluded})\n"
            f"Медиа файлов: {media_count}\n"
            f"Статус: `imported` — одобрите через /quiz approve\n"
            f"Архив: `{zip_path}`{v2_note}")
        if status_msg is not None:
            try:
                await status_msg.edit(content=_clip(text))
                return
            except Exception:
                pass
        await interaction.followup.send(_clip(text), ephemeral=True)

    async def _v2_auto_migrate(self, pack_id: int, pack_name: str,
                               created_by: int) -> None:
        """Поставить durable V2 prepare-job для свежего пака.

        Сама подготовка выполняется ``_v2_prepare_worker`` — задача
        переживает завершение interaction и рестарт процесса (lease +
        retry в ``quiz_v2_prepare_jobs``)."""
        try:
            from storage.quiz_time_v2_store import QuizTimeV2Store
            res = await QuizTimeV2Store().enqueue_prepare_job(
                pack_id=pack_id, created_by=created_by)
            job = res.get("job") or {}
            logger.info(
                "qt2 v2 prepare enqueued pack=%s(%s) job=%s created=%s",
                pack_id, pack_name, job.get("id"), res.get("created"))
        except Exception:
            logger.exception("qt2 v2 prepare enqueue failed pack=%s(%s)",
                             pack_id, pack_name)

    async def _v2_prepare_worker(self) -> None:
        """Durable worker: claim -> prepare -> complete/fail.

        Lease heartbeat каждые 60с при lease 900с; expired running
        jobs возвращаются claim'ом после рестарта/зависания.
        """
        worker_id = f"quiz-cog-{uuid.uuid4().hex[:12]}"
        while True:
            try:
                from config import quiz_time_v2_enabled
                if not quiz_time_v2_enabled():
                    await asyncio.sleep(10)
                    continue
                job = await self._claim_v2_prepare_job(worker_id)
                if job is None:
                    await asyncio.sleep(2)
                    continue
                await self._run_v2_prepare_job(job, worker_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("qt2 v2 prepare worker failed")
                await asyncio.sleep(5)

    async def _claim_v2_prepare_job(self, worker_id: str
                                    ) -> dict[str, Any] | None:
        from storage.quiz_time_v2_store import QuizTimeV2Store
        jobs = await QuizTimeV2Store().claim_prepare_jobs(
            worker_id=worker_id, limit=1, lease_seconds=900)
        return jobs[0] if jobs else None

    async def _run_v2_prepare_job(self, job: dict[str, Any],
                                  worker_id: str) -> None:
        from services.quiz_time.v2.preparation import migrate_prepared
        from storage.quiz_time_v2_store import QuizTimeV2Store

        store = QuizTimeV2Store()
        job_id = int(job.get("id") or 0)
        pack_id = int(job.get("pack_id") or 0)
        pack_name = ""
        try:
            pack_row = await quiz_time_store.get_pack(pack_id)
            pack_name = str((pack_row or {}).get("name") or "")
        except Exception:
            logger.warning("qt2 prepare pack lookup failed pack=%s",
                           pack_id, exc_info=True)
        asset_root = str(Path(DATA_DIR) / "quiz_time_v2_media")
        lease_lost = False
        migrate_task = asyncio.create_task(migrate_prepared(
            pack_id, asset_root=asset_root,
            created_by=job.get("created_by"),
            cancel=lambda: lease_lost))
        try:
            while not migrate_task.done():
                await asyncio.wait({migrate_task}, timeout=60)
                if migrate_task.done():
                    break
                try:
                    ok = await store.heartbeat_prepare_job(
                        job_id, worker_id=worker_id, lease_seconds=900)
                except Exception:
                    logger.warning("qt2 prepare heartbeat failed job=%s",
                                   job_id, exc_info=True)
                    continue
                if not ok:
                    lease_lost = True
                    migrate_task.cancel()
                    break
            try:
                rep = await migrate_task
            except asyncio.CancelledError:
                if lease_lost:
                    logger.warning(
                        "qt2 prepare job=%s lease lost; local run aborted",
                        job_id)
                    return
                raise
        except asyncio.CancelledError:
            migrate_task.cancel()
            raise
        except BaseException as e:
            retryable = not isinstance(e, SystemExit)
            detail = getattr(e, "code", None) or str(e) or type(e).__name__
            err = f"{type(e).__name__}: {detail}"[:900]
            try:
                failed = await store.fail_prepare_job(
                    job_id, worker_id=worker_id, error=err,
                    retryable=retryable, retry_after_seconds=30)
            except Exception:
                logger.exception("qt2 prepare fail-mark failed job=%s",
                                 job_id)
                failed = None
            logger.warning(
                "qt2 prepare job=%s pack=%s failed retryable=%s err=%s",
                job_id, pack_id, retryable, err)
            if failed is not None and failed.get("status") == "failed":
                logger.error("qt2 prepare permanently failed pack=%s(%s): %s",
                             pack_id, pack_name or "?", err)
            return

        try:
            done = await store.complete_prepare_job(
                job_id, worker_id=worker_id,
                revision_id=int(rep.get("revision_id") or 0),
                result=rep)
        except Exception:
            logger.exception("qt2 prepare complete failed job=%s", job_id)
            return
        if done is None:
            logger.warning("qt2 prepare complete lost lease job=%s", job_id)
            return
        logger.info(
            "qt2 prepare ready pack=%s(%s) job=%s rev=%s/%s playable=%s/%s",
            pack_id, pack_name or "?", job_id, rep.get("revision_id"),
            rep.get("revision"),
            (rep.get("preflight") or {}).get("playable_count"),
            (rep.get("preflight") or {}).get("questions_total"))

    async def _v2_pack_annotations(self, pack_ids: list[int]
                                   ) -> tuple[dict[int, Any],
                                              dict[int, Any]]:
        """(latest_revision, latest_prepare_job) по pack_id для UX."""
        from storage.quiz_time_v2_store import QuizTimeV2Store
        store = QuizTimeV2Store()
        ids = [int(p) for p in pack_ids]
        jobs = await store.prepare_jobs_for_packs(ids)
        revs: dict[int, Any] = {}
        for pid in ids:
            revs[pid] = await store.latest_revision(pid)
        return revs, jobs

    @staticmethod
    def _v2_pack_note(rev: dict[str, Any] | None,
                      job: dict[str, Any] | None) -> str:
        rev_txt = ""
        if rev is not None:
            rev_txt = (f"rev{rev.get('revision')} "
                       f"[{rev.get('compat_status')}]")
        if job is None:
            return f"v2 {rev_txt}" if rev_txt else ""
        st = str(job.get("status") or "")
        result = job.get("result") or {}
        pf = result.get("preflight") or {}
        playable = pf.get("playable_count")
        total = pf.get("questions_total")
        count_txt = (f" ({playable}/{total} playable)"
                     if playable is not None and total is not None else "")
        if st in ("pending", "running"):
            label = "preparing"
        elif st == "retry_wait":
            label = (f"retry {job.get('attempts')}/"
                     f"{job.get('max_attempts')}")
        elif st == "cancelled":
            label = "cancelled"
        elif st == "failed":
            label = ("failed: "
                     f"{str(job.get('last_error') or 'unknown')[:100]}")
        elif st == "ready":
            pstatus = str(pf.get("status") or "")
            if pstatus == "partial":
                label = f"partial{count_txt}"
            elif pstatus == "blocked":
                label = f"blocked{count_txt}"
            elif pstatus == "pending":
                label = f"pending{count_txt}"
            else:
                label = f"ready{count_txt}"
        else:
            label = st or "unknown"
        parts = [f"v2 {label}"]
        if rev_txt:
            parts.append(rev_txt)
        return " | ".join(parts)

    @app_commands.command(
        name="import", description="Импортировать .siq пакет (файл или URL)")
    @is_bot_owner()
    @app_commands.describe(
        file="SIGame .siq файл (v4/v5)",
        url="Прямая ссылка на .siq-пакет (Google Drive поддерживается, "
            "до 500 МБ)")
    async def quiz_import(
            self, interaction: discord.Interaction,
            file: discord.Attachment | None = None,
            url: str | None = None) -> None:
        if (file is None) == (url is None):
            await interaction.response.send_message(
                "Укажите ровно один источник: `file` или `url`.",
                ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        self._sweep_tmp()
        try:
            QUIZ_TMP_ROOT.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            await interaction.followup.send(
                f"Не удалось подготовить каталог импорта: {e}",
                ephemeral=True)
            return
        tmp_path = QUIZ_TMP_ROOT / f"{uuid.uuid4().hex}.siq"
        try:
            if file is not None:
                if not (file.filename or "").lower().endswith(".siq"):
                    await interaction.followup.send(
                        "Нужен файл .siq", ephemeral=True)
                    return
                try:
                    data = await file.read()
                except Exception as e:
                    await interaction.followup.send(
                        f"Не удалось прочитать файл: {e}", ephemeral=True)
                    return
                tmp_path.write_bytes(data)
                await self._import_from_path(interaction, tmp_path)
                return

            # URL-импорт: только ручной запуск владельцем.
            url = (url or "").strip()
            if not url or len(url) > 2048:
                await interaction.followup.send(
                    "Некорректная ссылка.", ephemeral=True)
                return
            status_msg = await interaction.followup.send(
                "Скачивание пакета… 0%", ephemeral=True)
            last_edit = 0.0

            async def dl_progress(done: int, total: int | None) -> None:
                nonlocal last_edit
                now = time.monotonic()
                if now - last_edit < 2.5:
                    return
                last_edit = now
                if total:
                    pct = done * 100 // total
                    text = (f"Скачивание пакета… {pct}% "
                            f"({done / 1048576:.1f}/{total / 1048576:.1f} МБ)")
                else:
                    text = f"Скачивание пакета… {done / 1048576:.1f} МБ"
                try:
                    await status_msg.edit(content=text)
                except Exception:
                    pass

            try:
                size = await qm_fetch.download_to_file(
                    url, tmp_path, progress=dl_progress)
            except qm_fetch.FetchError as e:
                await status_msg.edit(
                    content=f"Ошибка скачивания: {e}")
                return
            except Exception:
                logger.exception("siq url download failed")
                await status_msg.edit(content="Ошибка скачивания.")
                return
            try:
                await status_msg.edit(content=(
                    f"Скачано {size / 1048576:.1f} МБ. "
                    "Парсинг пакета…"))
            except Exception:
                pass
            await self._import_from_path(
                interaction, tmp_path, status_msg=status_msg)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    @app_commands.command(name="packs", description="Список SIQ-пакетов")
    @is_bot_owner()
    async def quiz_packs(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        packs = await quiz_time_store.list_packs(
            interaction.guild_id, include_archived=True)
        if not packs:
            await interaction.followup.send("Пакетов нет. Импортируйте .siq.",
                                            ephemeral=True)
            return
        lines = []
        v2_revs: dict[int, dict[str, Any]] = {}
        v2_jobs: dict[int, dict[str, Any]] = {}
        if self._v2() is not None:
            try:
                v2_revs, v2_jobs = await self._v2_pack_annotations(
                    [int(p["id"]) for p in packs[:20]])
            except Exception:
                logger.exception("qt2 v2 packs annotation failed")
                v2_revs, v2_jobs = {}, {}
        for p in packs[:20]:
            pid = int(p["id"])
            v2note = self._v2_pack_note(
                v2_revs.get(pid), v2_jobs.get(pid))
            lines.append(
                f"`{p['id']}` **{p['name']}** v{p['version']} "
                f"[{p['status']}] вопросов: {p.get('active_questions',0)}/"
                f"{p.get('total_questions',0)}"
                + (f" | {v2note}" if v2note else ""))
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @app_commands.command(
        name="v2_prepare",
        description="Поставить/повторить V2-подготовку пакета")
    @is_bot_owner()
    @app_commands.describe(pack_id="ID пакета")
    async def quiz_v2_prepare(self, interaction: discord.Interaction,
                              pack_id: int) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        pack = await quiz_time_store.get_pack(pack_id)
        if pack is None:
            await interaction.followup.send("Пакет не найден.",
                                            ephemeral=True)
            return
        if self._v2() is None:
            await interaction.followup.send(
                "V2 недоступен (feature flag или модули).",
                ephemeral=True)
            return
        try:
            from storage.quiz_time_v2_store import QuizTimeV2Store
            res = await QuizTimeV2Store().enqueue_prepare_job(
                pack_id=pack_id, created_by=int(interaction.user.id))
        except Exception:
            logger.exception("qt2 v2_prepare enqueue failed pack=%s",
                             pack_id)
            await interaction.followup.send(
                "Не удалось поставить V2-подготовку — см. логи.",
                ephemeral=True)
            return
        job = res.get("job") or {}
        if res.get("created"):
            text = (f"V2-подготовка пакета **{pack['name']}** "
                    f"(`{pack_id}`) поставлена в очередь "
                    f"(job `{job.get('id')}`). Статус: /quiz packs.")
        else:
            text = (f"V2-подготовка пакета **{pack['name']}** "
                    f"(`{pack_id}`) уже активна "
                    f"(job `{job.get('id')}`, status `{job.get('status')}`).")
        await interaction.followup.send(text, ephemeral=True)

    @app_commands.command(name="preview", description="Просмотр пакета/вопросов")
    @is_bot_owner()
    @app_commands.describe(pack_id="ID пакета")
    async def quiz_preview(self, interaction: discord.Interaction,
                           pack_id: int) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        pack = await quiz_time_store.get_pack(pack_id)
        if not pack:
            await interaction.followup.send("Пакет не найден.", ephemeral=True)
            return
        v2 = self._v2()
        if v2 is not None:
            try:
                rev = await v2._v2store_().latest_revision(pack_id)
            except Exception:
                rev = None
            if rev is not None:
                await self._quiz_preview_v2(interaction, pack, rev)
                return
        questions = await quiz_time_store.list_questions(pack_id)
        lines = [f"**{pack['name']}** [{pack['status']}]"]
        for q in questions[:15]:
            media = len(q.get("media") or [])
            lines.append(
                f"#{q['ordinal']} [{q['status']}] {q['theme_name'] or q['round_name']} "
                f"— {str(q['text'])[:80]}{'…' if len(str(q['text']))>80 else ''} "
                f"(ответов: {len(q.get('right_answers') or [])}, медиа: {media})")
        if len(questions) > 15:
            lines.append(f"… ещё {len(questions)-15}")
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @app_commands.command(name="approve", description="Одобрить пакет для игры")
    @is_bot_owner()
    @app_commands.describe(pack_id="ID пакета")
    async def quiz_approve(self, interaction: discord.Interaction,
                           pack_id: int) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        await quiz_time_store.set_pack_status(pack_id, "approved")
        await interaction.followup.send(f"Пакет `{pack_id}` одобрен.",
                                        ephemeral=True)

    @app_commands.command(name="archive", description="Архивировать пакет")
    @is_bot_owner()
    @app_commands.describe(pack_id="ID пакета")
    async def quiz_archive(self, interaction: discord.Interaction,
                           pack_id: int) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        await quiz_time_store.set_pack_status(pack_id, "archived")
        await interaction.followup.send(f"Пакет `{pack_id}` архивирован.",
                                        ephemeral=True)

    @app_commands.command(name="question", description="Включить/выключить вопрос")
    @is_bot_owner()
    @app_commands.describe(question_id="ID вопроса", enabled="true=включить")
    async def quiz_question(self, interaction: discord.Interaction,
                            question_id: int, enabled: bool) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        await quiz_time_store.update_question(question_id, enabled=enabled)
        await interaction.followup.send(
            f"Вопрос `{question_id}` {'включён' if enabled else 'выключен'}.",
            ephemeral=True)

    # ------------------------------------------------------------ V2 seam

    async def _quiz_preview_v2(self, interaction: discord.Interaction,
                               pack: dict[str, Any],
                               rev: dict[str, Any]) -> None:
        """V2 preview: структура IR-ревизии + preflight-совместимость.
        Только публичный контент QUESTION-фазы (owner-only ephemeral)."""
        from services.quiz_time.v2 import contracts as C
        from services.quiz_time.v2 import preflight as PF
        try:
            pkg = C.ir_package_from_dict(rev.get("ir") or {})
        except Exception as e:
            await interaction.followup.send(
                f"V2 rev{rev.get('revision')}: IR не читается ({e}).",
                ephemeral=True)
            return
        manifest = [C.AssetManifestEntry.from_dict(a)
                    for a in (rev.get("asset_manifest") or [])]
        rep = PF.preflight_package(pkg, manifest,
                                   revision_id=int(rev.get("id") or 0))
        adm = PF.admission_report(pkg, manifest,
                                  revision_id=int(rev.get("id") or 0))
        verdicts = {v.question_key: v for v in adm.questions}
        lines = [
            (f"**{pack['name']}** — V2 rev{rev.get('revision')} "
             f"(id `{rev.get('id')}`) [{rev.get('compat_status')}]"),
            (f"Parser: `{rev.get('parser_version')}` | "
             f"digest `{str(rev.get('source_digest') or '')[:12]}`"),
            (f"Preflight: **{rep.status}** — playable "
             f"{rep.questions_playable}/{rep.questions_total}"),
            f"Admission (§12): **{adm.status}** — " + ", ".join(
                f"{k}={v}" for k, v in sorted(adm.counts.items())),
        ]
        reasons = rep.excluded_reasons()
        if reasons:
            lines.append("Исключено: " + ", ".join(
                f"{k}×{v}" for k, v in sorted(reasons.items())))
        adm_reasons = adm.reason_counts()
        if adm_reasons:
            lines.append("Admission reasons: " + ", ".join(
                f"`{k}`×{v}" for k, v in sorted(adm_reasons.items())))
        shown = 0
        for rnd in pkg.rounds:
            for theme in rnd.themes:
                for q in theme.questions:
                    if shown >= 12:
                        break
                    ph = q.phase(C.PhaseKind.QUESTION)
                    text = ""
                    for it in (ph.items if ph else ()):
                        if it.kind == C.ItemKind.TEXT and it.value:
                            text = str(it.value)
                            break
                    verdict = verdicts.get(q.question_key)
                    gate = next(
                        (g for g in rep.excluded
                         if g.question_key == q.question_key), None)
                    if verdict is not None and not verdict.playable:
                        mark = f" ✗{verdict.status}:{verdict.primary_reason}"
                    elif gate is not None and not gate.playable:
                        mark = f" ✗{gate.reason}"
                    else:
                        mark = ""
                    lines.append(
                        f"#{q.ordinal} [{q.status}]{mark} "
                        f"{q.theme_name or q.round_name} — "
                        f"{text[:70]}{'…' if len(text) > 70 else ''}")
                    shown += 1
        if rep.questions_total > shown:
            lines.append(f"… ещё {rep.questions_total - shown}")
        await interaction.followup.send("\n".join(lines[:40]),
                                        ephemeral=True)

    async def _quiz_start_v2(self, interaction: discord.Interaction,
                             pack_ids: list[int],
                             topic_list: list[str],
                             count: int, duration: int, pause: int,
                             prize: int,
                             channel: discord.TextChannel,
                             categories: list[str] | None = None,
                             collections: list[str] | None = None,
                             mode: str = ""
                             ) -> None:
        """V2-старт: все выбранные пакеты обязаны иметь canonical
        V2-ревизию — иначе явная ошибка (нет silent V1 fallback при
        включённом флаге)."""
        v2 = self._v2()
        if v2 is None:
            await interaction.followup.send(
                "V2 недоступен (feature flag или модули).",
                ephemeral=True)
            return
        existing = v2.runtime_for_guild(interaction.guild_id)
        if existing is not None:
            await interaction.followup.send(
                f"Quiz Time V2 уже идёт (session "
                f"`{existing.session_id[:8]}`).", ephemeral=True)
            return
        db_session = await quiz_time_store.active_session_for_guild(
            interaction.guild_id)
        if db_session is not None:
            await interaction.followup.send(
                "В БД есть незавершённая сессия — выполните "
                "/quiz emergency_unlock или /quiz stop.", ephemeral=True)
            return
        try:
            rt, report = await v2.start(
                guild_id=interaction.guild_id,
                channel_id=channel.id,
                owner_id=interaction.user.id,
                pack_ids=pack_ids, count=count, duration=duration,
                pause=pause, prize=prize, topic_filter=topic_list,
                categories=categories or [],
                collection_names=collections or [],
                mode=mode or None)
        except Exception as e:
            from storage.activity_exclusion import GuildBusyError
            if isinstance(e, GuildBusyError):
                await interaction.followup.send(
                    "Quiz Time V2 не стартовал: сейчас идёт "
                    "спонтанное событие — дождитесь его завершения.",
                    ephemeral=True)
                return
            reason = getattr(e, "reason", "") or str(e)
            logger.warning("quiz v2 start failed guild=%s reason=%s",
                           interaction.guild_id, reason)
            await interaction.followup.send(
                f"Quiz Time V2 не стартовал: {_preflight_ru(reason)}",
                ephemeral=True)
            return
        # Ждём подтверждения анонса/перехода из created (~20с).
        announced = False
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            st = v2.state_for_guild(interaction.guild_id) or ""
            if st and st != "created":
                announced = True
                break
            if rt.task is not None and rt.task.done():
                break
            await asyncio.sleep(0.5)
        pins = ", ".join(f"pack{k}→rev{v}"
                         for k, v in report["revision_pins"].items())
        if announced:
            await interaction.followup.send(
                f"Quiz Time V2 запущен: **{report['questions']} "
                f"вопросов** ({report['skipped']} пропущено), "
                f"{duration}с/вопрос, призовой фонд `{max(0, prize)}`. "
                f"Пины: {pins}. Канал: <#{channel.id}>.",
                ephemeral=True)
        elif rt.task is not None and rt.task.done():
            err = getattr(getattr(rt, "engine", None), "error", None)
            hint = ""
            if err and ("exempt" in err or "isolate" in err
                        or "isolation" in err):
                hint = (" В гильдии слишком много каналов/тредов "
                        "для AutoMod-изоляции — см. логи.")
            detail = f" Причина: `{err}`." if err else ""
            await interaction.followup.send(
                f"V2-сессия завершилась до анонса.{detail}{hint}",
                ephemeral=True)
        else:
            await interaction.followup.send(
                f"Сессия V2 создана ({report['questions']} вопросов), "
                "но анонс ещё не подтверждён — проверьте канал.",
                ephemeral=True)

    # ------------------------------------------------------------ session

    @app_commands.command(name="start", description="Запустить Quiz Time")
    @is_bot_owner()
    @app_commands.describe(
        packs="ID пакетов через запятую или 'approved'",
        topics="Темы через запятую (необязательно)",
        count="Количество вопросов (default 30)",
        duration="Время на вопрос, сек (default 30)",
        pause="Пауза между вопросами, сек (V2: 5-120, default 10)",
        prize="Призовой фонд в монетах (0 = без наград)",
        channel="Канал проведения (default — текущий)",
        categories="Категории через запятую: anime,memes,games,mobile,music,kz,kpop,doramas,movies (необязательно; несколько = сбалансированно)",
        collections="Review-коллекции через запятую (необязательно)",
        mode="Режим: auto (default), random, custom, vote — community vote mode",
    )
    async def quiz_start(self, interaction: discord.Interaction,
                         packs: str = "approved",
                         topics: str = "",
                         count: int = 30,
                         duration: int = 30,
                         pause: int = 10,
                         prize: int = 0,
                         channel: discord.TextChannel | None = None,
                         categories: str = "",
                         collections: str = "",
                         mode: str = "") -> None:
        if interaction.guild is None:
            await interaction.response.send_message("Только на сервере.",
                                                    ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self._lock(interaction.guild_id):
            ctx = await self._quiz_start_guard(
                interaction, packs=packs, topics=topics,
                categories=categories, collections=collections)
            if ctx is None:
                return
            pack_ids = ctx["pack_ids"]
            topic_list = ctx["topic_list"]
            cat_list = ctx["cat_list"]
            col_list = ctx["col_list"]

            # V2 routing (Agent 07): флаг включён -> все выбранные
            # пакеты обязаны иметь canonical V2-ревизию; иначе явная
            # ошибка, без silent fallback на V1.
            if await self._route_v2_start(
                    interaction, pack_ids=pack_ids,
                    topic_list=topic_list, count=count,
                    duration=duration, pause=pause, prize=prize,
                    channel=channel, cat_list=cat_list,
                    col_list=col_list, mode=mode):
                return

            shown = await quiz_time_store.recently_shown_question_ids(30)
            candidates = await quiz_time_store.candidate_questions(
                interaction.guild_id, pack_ids=pack_ids,
                topic_filter=topic_list, limit=5000)
            # Дедупликация fingerprint между пакетами: берём первый.
            seen_fp: set[str] = set()
            unique: list[dict[str, Any]] = []
            for q in candidates:
                fp = str(q.get("fingerprint") or "")
                if fp and fp in seen_fp:
                    continue
                if fp:
                    seen_fp.add(fp)
                unique.append(q)
            selected = qm_engine.select_questions(
                unique, min(count, 100), shown_ids=shown,
                used_fingerprints=set(), topic_filter=topic_list,
                pack_ids=pack_ids, cooldown_days=30)
            if not selected:
                await interaction.followup.send(
                    "Нет доступных вопросов (все показаны за 30 дней или "
                    "исключены).", ephemeral=True)
                return

            target_channel = channel or interaction.channel
            # Игра только в обычном текстовом канале: voice/forum/thread
            # не являются игровым каналом, а их поверхности покрываются
            # exempt-списком AutoMod.
            if not isinstance(target_channel, discord.TextChannel):
                await interaction.followup.send(
                    "Канал должен быть текстовым (не thread).", ephemeral=True)
                return
            guild = interaction.guild
            try:
                qm_automod.compute_exempt_channels(
                    await self._message_channel_ids(target_channel),
                    target_channel.id)
            except qm_automod.AutoModPolicyError as e:
                await interaction.followup.send(
                    f"AutoMod не может изолировать канал: {e}", ephemeral=True)
                return

            session_id = str(uuid.uuid4())
            cfg = qm_engine.QuizConfig(
                question_count=len(selected),
                question_seconds=duration,
                pause_seconds=max(10, min(15, pause)),
            )
            config = {
                "question_ids": [int(q["id"]) for q in selected],
                "question_seconds": duration,
                "pause_seconds": max(10, min(15, pause)),
                "max_score": cfg.max_score,
                "min_score": cfg.min_score,
                "announcement_seconds": cfg.announcement_seconds,
                "reminder_seconds": 10,
                "leaderboard_every": 5,
                # Призовой сплит 50/30/20 НЕ утверждён владельцем — вынесен в
                # конфиг как provisional default, меняется без правки кода.
                "prize_shares": [0.5, 0.3, 0.2],
            }
            try:
                await quiz_time_store.create_session(
                    session_id=session_id, guild_id=guild.id,
                    channel_id=target_channel.id,
                    owner_id=interaction.user.id,
                    config=config, pack_ids=pack_ids,
                    topic_filter=topic_list,
                    question_count=len(selected),
                    prize_pool=max(0, prize))
            except Exception as e:
                from storage.activity_exclusion import GuildBusyError
                if isinstance(e, GuildBusyError):
                    await interaction.followup.send(
                        "Quiz Time не стартовал: сейчас идёт "
                        "спонтанное событие — дождитесь его "
                        "завершения.", ephemeral=True)
                    return
                raise

            rt = Runtime(session_id=session_id, guild_id=guild.id,
                         channel_id=target_channel.id)
            rt.pause_event.set()
            rt.started_monotonic = time.monotonic()
            self.runtimes[session_id] = rt
            rt.task = asyncio.create_task(self._run_session(rt))

        # «Запущен» — только после подтверждения публикации анонса.
        # Ждём до ~20с: announcement_msg появляется после channel.send.
        announced = False
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if rt.announcement_msg is not None:
                announced = True
                break
            if rt.task.done() or rt.state in {
                    "failed", "finished", "cancelled"}:
                break
            await asyncio.sleep(0.5)

        if announced:
            await interaction.followup.send(
                f"Quiz Time запущен: **{len(selected)} вопросов**, "
                f"{duration}с/вопрос, призовой фонд `{max(0, prize)}`. "
                f"Канал: <#{target_channel.id}>. Анонс опубликован.",
                ephemeral=True)
        elif rt.error:
            await interaction.followup.send(
                f"Quiz Time не смог стартовать: {rt.error}",
                ephemeral=True)
        else:
            await interaction.followup.send(
                f"Сессия создана ({len(selected)} вопросов), но анонс "
                "ещё не подтверждён — проверьте канал и /quiz status.",
                ephemeral=True)

    async def _quiz_start_guard(
            self, interaction: discord.Interaction, *,
            packs: str, topics: str, categories: str,
            collections: str) -> dict[str, Any] | None:
        """Общие pre-start guards + pack/category resolution для
        /quiz start. Вызывается ПОД guild lock.
        None — ошибка уже отправлена ephemeral."""
        existing = self._runtime_for_guild(interaction.guild_id)
        if existing is not None:
            await interaction.followup.send(
                f"Quiz Time уже идёт (session `{existing.session_id[:8]}`).",
                ephemeral=True)
            return None
        db_session = await quiz_time_store.active_session_for_guild(
            interaction.guild_id)
        if db_session is not None:
            await interaction.followup.send(
                "В БД есть незавершённая сессия — выполните "
                "/quiz emergency_unlock или /quiz stop.", ephemeral=True)
            return None
        # Mutual exclusion: активное спонтанное событие блокирует
        # старт квиза (авторитетная проверка — в create_session_tx).
        try:
            from storage import activity_exclusion as _ax
            _busy = await _ax.guild_busy_reason(interaction.guild_id)
        except Exception:
            _busy = None
        if _busy == "event":
            await interaction.followup.send(
                "Сейчас идёт спонтанное событие — дождитесь его "
                "завершения и запустите квиз снова.",
                ephemeral=True)
            return None
        # Не запускаем новую игру при незакрытых recovery
        # obligations ЭТОЙ гильдии: restrictions, AutoMod
        # active/creating, pending slowmode restore.
        pending_restr = [
            r for r in await quiz_time_store.pending_release_restrictions()
            if int(r["guild_id"]) == interaction.guild_id]
        active_rules = await quiz_time_store.active_automod_states(
            interaction.guild_id)
        creating_rules = await quiz_time_store.creating_automod_states(
            older_than_seconds=0, guild_id=interaction.guild_id)
        slow_pending = await quiz_time_store.sessions_with_slowmode_original(
            interaction.guild_id)
        obligations = (len(pending_restr) + len(active_rules)
                       + len(creating_rules) + len(slow_pending))
        if obligations:
            await interaction.followup.send(
                "Есть незавершённые обязательства восстановления "
                f"(restrictions={len(pending_restr)}, "
                f"automod={len(active_rules) + len(creating_rules)}, "
                f"slowmode={len(slow_pending)}). Дождитесь watchdog "
                "или выполните /quiz emergency_unlock.",
                ephemeral=True)
            return None

        pack_ids = await self._resolve_pack_ids(interaction.guild_id, packs)
        if pack_ids is None:
            await interaction.followup.send(
                "Не удалось разрешить пакеты. Используйте 'approved' или ID.",
                ephemeral=True)
            return None
        if not pack_ids:
            await interaction.followup.send("Нет одобренных пакетов.",
                                            ephemeral=True)
            return None

        topic_list = [t.strip() for t in topics.split(",") if t.strip()]
        cat_list: list[str] = []
        col_list: list[str] = []
        if categories.strip() or collections.strip():
            from services.quiz_categories import resolve_categories as _resolve_cats
            cat_list = _resolve_cats(categories)
            col_list = [c.strip() for c in collections.split(",")
                        if c.strip()]
            if categories.strip() and not cat_list and not col_list:
                await interaction.followup.send(
                    f"Неизвестные категории: `{categories}`. "
                    "Доступно: anime, memes, games, mobile, music, "
                    "kz, kpop, doramas, movies.", ephemeral=True)
                return None
        return {"pack_ids": pack_ids, "topic_list": topic_list,
                "cat_list": cat_list, "col_list": col_list}

    async def _route_v2_start(
            self, interaction: discord.Interaction, *,
            pack_ids: list[int], topic_list: list[str],
            count: int, duration: int, pause: int, prize: int,
            channel: discord.TextChannel | None,
            cat_list: list[str], col_list: list[str],
            mode: str = "") -> bool:
        """V2-ветка старта (AutoMod precheck + readiness probe +
        запуск). True — обработано (запуск или ошибка уже отправлена);
        False — V2 недоступен, caller продолжает V1-путь."""
        v2 = self._v2()
        if v2 is None:
            if cat_list or col_list:
                await interaction.followup.send(
                    "Категории/коллекции поддерживаются только "
                    "движком Quiz Time V2 (включите "
                    "QUIZ_TIME_V2_ENABLED).", ephemeral=True)
                return True
            return False
        target_channel = channel or interaction.channel
        if not isinstance(target_channel, discord.TextChannel):
            await interaction.followup.send(
                "Канал должен быть текстовым (не thread).",
                ephemeral=True)
            return True
        try:
            qm_automod.compute_exempt_channels(
                await self._message_channel_ids(target_channel),
                target_channel.id)
        except qm_automod.AutoModPolicyError as e:
            await interaction.followup.send(
                f"AutoMod не может изолировать канал: {e}",
                ephemeral=True)
            return True
        preparing: list[int] = []
        failed: list[str] = []
        missing: list[int] = []
        try:
            from storage.quiz_time_v2_store import QuizTimeV2Store
            v2store = QuizTimeV2Store()
            jobs = await v2store.prepare_jobs_for_packs(pack_ids)
            for pid in pack_ids:
                pid = int(pid)
                rev = await v2store.latest_revision(pid)
                job = jobs.get(pid) or {}
                st = str(job.get("status") or "")
                if rev is not None:
                    continue
                if st in ("pending", "running", "retry_wait"):
                    preparing.append(pid)
                elif st in ("failed", "cancelled"):
                    err = str(job.get("last_error") or st)
                    failed.append(f"`{pid}` ({err[:120]})")
                else:
                    missing.append(pid)
        except Exception:
            logger.exception("qt2 v2 readiness probe failed")
            missing = [int(p) for p in pack_ids]
        if preparing or failed or missing:
            parts = []
            if preparing:
                parts.append(
                    "готовятся: "
                    + ", ".join(f"`{p}`" for p in preparing))
            if failed:
                parts.append(
                    "подготовка не удалась: " + ", ".join(failed))
            if missing:
                parts.append(
                    "нет V2-ревизии/prepare-job: "
                    + ", ".join(f"`{p}`" for p in missing))
            await interaction.followup.send(
                "Quiz Time V2 не может стартовать — "
                + "; ".join(parts)
                + ". Статус: /quiz packs; повторить: "
                  "/quiz v2_prepare <pack_id>.",
                ephemeral=True)
            return True
        await self._quiz_start_v2(
            interaction, [int(p) for p in pack_ids],
            topic_list, min(count, 100), duration, pause,
            prize, target_channel,
            categories=cat_list, collections=col_list,
            mode=mode or None)
        return True

    async def _pack_names(self, pack_ids: Any) -> list[str]:
        names: list[str] = []
        try:
            ids = [int(x) for x in (pack_ids or [])]
        except Exception:
            return names
        for pid in ids[:10]:
            pack = await quiz_time_store.get_pack(pid)
            if pack:
                names.append(str(pack.get("name") or pid))
        return names

    async def _resolve_pack_ids(self, guild_id: int, raw: str
                                ) -> list[int] | None:
        raw = (raw or "").strip()
        if raw.lower() in {"approved", "all", "*"}:
            packs = await quiz_time_store.list_packs(guild_id)
            return [int(p["id"]) for p in packs if p["status"] == "approved"]
        ids: list[int] = []
        for part in raw.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                ids.append(int(part))
            except ValueError:
                return None
        return ids or None

    async def _category_counts(self, guild_id: int
                               ) -> dict[str, int]:
        """Production-available counts per category: классификация
        всех вопросов последних V2-ревизий approved-пакетов.
        Кэш 120с — autocomplete не должен дёргать БД на каждый
        символ."""
        now = time.monotonic()
        cached = getattr(self, "_cat_counts_cache", None)
        if cached and now - cached[0] < 120:
            return cached[1]
        from services.quiz_categories import CATEGORIES as _CATS
        from services.quiz_categories import pack_tags_of as _pt
        from services.quiz_categories import question_categories as _qc
        from services.quiz_library import flatten_ir_questions as _flat
        from storage.quiz_time_v2_store import QuizTimeV2Store
        counts: dict[str, int] = {s: 0 for s in _CATS}
        total = 0
        try:
            packs = await quiz_time_store.list_packs(guild_id)
            v2s = QuizTimeV2Store()
            for p in packs:
                if p["status"] != "approved":
                    continue
                rev = await v2s.latest_revision(int(p["id"]))
                if not rev:
                    continue
                ir = rev.get("ir") or {}
                tags = _pt(ir)
                for f in _flat(ir):
                    total += 1
                    c = _qc(f, tags)
                    for s in c["cats"]:
                        counts[s] = counts.get(s, 0) + 1
        except Exception:
            logger.exception("category counts failed")
        self._cat_counts_cache = (now, counts)
        counts["_total"] = total
        return counts

    @app_commands.command(
        name="categories",
        description="Категории вопросов и доступные количества")
    @is_bot_owner()
    async def quiz_categories_cmd(
            self, interaction: discord.Interaction) -> None:
        from services.quiz_categories import CATEGORIES as _CATS
        counts = await self._category_counts(interaction.guild_id)
        lines = [(f"**Категории** (approved-паки, "
                  f"вопросов в библиотеке: {counts.get('_total', 0)}):")]
        for slug, d in _CATS.items():
            lines.append(
                f"• `{slug}` — {d['name']}: {counts.get(slug, 0)}")
        lines.append("\nЗапуск: `/quiz start categories=anime,games`")
        lines.append("(несколько категорий — сбалансированная выборка; "
                     "пусто = все вопросы). Только playable/imported "
                     "вопросы с медиа; 30-дневная история и "
                     "резервации сохраняются.")
        await interaction.response.send_message(
            "\n".join(lines), ephemeral=True)

    @quiz_start.autocomplete("categories")
    async def _categories_autocomplete(
            self, interaction: discord.Interaction,
            current: str) -> list[app_commands.Choice[str]]:
        from services.quiz_categories import CATEGORIES as _CATS
        counts = await self._category_counts(interaction.guild_id)
        cur = (current or "").casefold()
        out = []
        for slug, d in _CATS.items():
            name = d["name"]
            if cur and cur not in slug and cur not in name.casefold():
                continue
            out.append(app_commands.Choice(
                name=f"{name} — {counts.get(slug, 0)} вопросов",
                value=slug))
        out.append(app_commands.Choice(
            name="Все категории (без фильтра)", value="all"))
        return out[:25]

    def _v2_runtime(self, guild_id: int) -> Any | None:
        v2 = self._v2()
        return v2.runtime_for_guild(guild_id) if v2 is not None else None

    @app_commands.command(name="pause", description="Пауза Quiz Time")
    @is_bot_owner()
    async def quiz_pause(self, interaction: discord.Interaction) -> None:
        if self._v2_runtime(interaction.guild_id) is not None:
            v2 = self._v2()
            if v2.request_pause(interaction.guild_id):
                await interaction.response.send_message(
                    "Quiz Time V2 на паузе.", ephemeral=True)
                return
        rt = self._runtime_for_guild(interaction.guild_id)
        if rt is None:
            await interaction.response.send_message("Нет активной игры.",
                                                    ephemeral=True)
            return
        rt.pause_event.clear()
        await self._set_state(rt, "paused")
        cleanup = await self._cleanup_round(rt, publish_result=False)
        rt.cleanup_ok = bool(cleanup.get("ok"))
        if cleanup.get("ok"):
            await interaction.response.send_message(
                "Quiz Time на паузе.", ephemeral=True)
        else:
            await interaction.response.send_message(
                "Quiz Time на паузе, НО очистка неполная: "
                f"{cleanup}. Обязательства в recovery (watchdog).",
                ephemeral=True)

    @app_commands.command(name="resume", description="Продолжить Quiz Time")
    @is_bot_owner()
    async def quiz_resume(self, interaction: discord.Interaction) -> None:
        if self._v2_runtime(interaction.guild_id) is not None:
            v2 = self._v2()
            if v2.request_resume(interaction.guild_id):
                await interaction.response.send_message(
                    "Quiz Time V2 продолжается.", ephemeral=True)
                return
        rt = self._runtime_for_guild(interaction.guild_id)
        if rt is None:
            await interaction.response.send_message("Нет активной игры.",
                                                    ephemeral=True)
            return
        # Resume запрещён до подтверждённого cleanup: незакрытые
        # обязательства сначала добивает watchdog/emergency.
        if rt.cleanup_ok is False:
            await interaction.response.send_message(
                "Возобновление запрещено: предыдущая очистка не подтверждена. "
                "Выполните /quiz emergency_unlock.", ephemeral=True)
            return
        rt.pause_event.set()
        rt.cleanup_ok = None
        await self._set_state(rt, "preparing")
        await interaction.response.send_message("Quiz Time продолжается.",
                                                ephemeral=True)

    @app_commands.command(name="skip", description="Пропустить текущий вопрос")
    @is_bot_owner()
    async def quiz_skip(self, interaction: discord.Interaction) -> None:
        if self._v2_runtime(interaction.guild_id) is not None:
            v2 = self._v2()
            if v2.request_skip(interaction.guild_id):
                await interaction.response.send_message(
                    "Вопрос V2 пропускается.", ephemeral=True)
                return
        rt = self._runtime_for_guild(interaction.guild_id)
        if rt is None or rt.current is None:
            await interaction.response.send_message("Нет активного вопроса.",
                                                    ephemeral=True)
            return
        rt.current.deadline_at = time.time()  # немедленное закрытие
        await interaction.response.send_message("Вопрос пропускается.",
                                                ephemeral=True)

    @app_commands.command(name="cancel_round", description="Аннулировать текущий вопрос")
    @is_bot_owner()
    async def quiz_cancel_round(self, interaction: discord.Interaction) -> None:
        if self._v2_runtime(interaction.guild_id) is not None:
            v2 = self._v2()
            if v2.request_skip(interaction.guild_id):
                await interaction.response.send_message(
                    "Текущий вопрос V2 аннулируется (skip).",
                    ephemeral=True)
                return
        rt = self._runtime_for_guild(interaction.guild_id)
        # opening-раунд (пре-публикация) тоже аннулируем — иначе send
        # завершится и опубликует вопрос после cancel.
        rnd = rt.current if rt is not None else None
        opening = rt.opening if rt is not None else None
        if rt is None or (rnd is None and opening is None):
            await interaction.response.send_message("Нет активного вопроса.",
                                                    ephemeral=True)
            return
        target = rnd or opening
        await quiz_time_store.annul_round(target.round_id)
        target.deadline_at = time.time()
        target.closed = True
        target.published = False
        target.db_open = False
        if rt.opening is target:
            rt.opening = None
            rt.pending_answers.clear()
        if rt.current is target:
            rt.current = None
        # Закрываем admission и дожидаемся in-flight settlement.
        for _ in range(40):
            if rt.inflight_answers <= 0:
                break
            await asyncio.sleep(0.05)
        rt.pending_answers.clear()
        cleanup = await self._cleanup_round(rt, publish_result=False)
        rt.cleanup_ok = bool(cleanup.get("ok"))
        # _close_round пропустится (closed=True) — проводим state machine
        # до intermission вручную, иначе следующий вопрос не стартует.
        # При неполной очистке следующий вопрос не запускаем: сессия failed.
        if not cleanup.get("ok", False):
            await self._set_state(rt, "failed")
        else:
            for st in ("question_closing", "cleanup", "result",
                       "intermission"):
                await self._set_state(rt, st)
        await interaction.response.send_message(
            "Вопрос аннулирован, очки не начисляются."
            + ("" if cleanup.get("ok", False) else
               " ВНИМАНИЕ: очистка неполная — сессия остановлена."),
            ephemeral=True)

    @app_commands.command(name="stop", description="Завершить Quiz Time")
    @is_bot_owner()
    async def quiz_stop(self, interaction: discord.Interaction) -> None:
        if self._v2_runtime(interaction.guild_id) is not None:
            v2 = self._v2()
            if v2.request_stop(interaction.guild_id, "owner_finish"):
                await interaction.response.send_message(
                    "Quiz Time V2 завершён.", ephemeral=True)
                return
        rt = self._runtime_for_guild(interaction.guild_id)
        if rt is None:
            await interaction.response.send_message("Нет активной игры.",
                                                    ephemeral=True)
            return
        rt.stop_reason = "owner_finish"
        rt.stop_event.set()
        rt.pause_event.set()
        await self._set_state(rt, "finished")
        cleanup = await self._cleanup_round(rt, publish_result=False)
        rt.cleanup_ok = bool(cleanup.get("ok"))
        await self._finalize_session(rt, cancelled=False)
        await interaction.response.send_message(
            "Quiz Time завершён."
            + ("" if cleanup.get("ok", False) else
               " ВНИМАНИЕ: очистка неполная — обязательства в recovery."),
            ephemeral=True)

    @app_commands.command(name="emergency_unlock", description="Аварийная очистка канала")
    @is_bot_owner()
    @app_commands.describe(channel="Канал (default — текущий)")
    async def quiz_emergency_unlock(self, interaction: discord.Interaction,
                                    channel: discord.TextChannel | None = None
                                    ) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        # Сначала останавливаем игровые задачи гильдии, потом чистим —
        # иначе running session может пересоздать rule/overwrite
        # во время emergency cleanup.
        rt = self._runtime_for_guild(interaction.guild_id)
        # V2-сессия гильдии: cancel engine + guard_recovery sweep —
        # общий ledger с V1, emergency cleanup ниже покрывает оба.
        v2rt = self._v2_runtime(interaction.guild_id)
        if v2rt is not None:
            v2 = self._v2()
            v2.request_cancel(interaction.guild_id)
            if v2rt.task is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(v2rt.task), 10)
                except Exception:
                    pass
        if rt is not None:
            rt.stop_reason = "safety_abort"
            rt.stop_event.set()
            rt.pause_event.set()
            # Закрываем admission: текущий/открывающийся раунд гасим.
            for rnd in (rt.current, rt.opening):
                if rnd is not None:
                    rnd.closed = True
                    rnd.published = False
                    rnd.db_open = False
                    rnd.deadline_at = time.time()
            rt.opening = None
            rt.pending_answers.clear()
            if rt.task is not None:
                rt.task.cancel()
                try:
                    await rt.task
                except (asyncio.CancelledError, Exception):
                    pass
        target = channel or interaction.channel
        stats = await self._emergency_cleanup(interaction.guild_id,
                                              target.id if target else None)
        await interaction.followup.send(
            f"Очистка выполнена: {stats}", ephemeral=True)

    @app_commands.command(name="config", description="Текущая конфигурация Quiz Time")
    @is_bot_owner()
    async def quiz_config(self, interaction: discord.Interaction) -> None:
        rt = self._runtime_for_guild(interaction.guild_id)
        v2rt = self._v2_runtime(interaction.guild_id)
        if rt is None and v2rt is not None:
            await interaction.response.send_message(
                f"Quiz Time V2 session `{v2rt.session_id[:8]}` "
                f"state=`{self._v2().state_for_guild(interaction.guild_id)}`",
                ephemeral=True)
            return
        if rt is None:
            await interaction.response.send_message("Нет активной игры.",
                                                    ephemeral=True)
            return
        s = await quiz_time_store.get_session(rt.session_id)
        await interaction.response.send_message(
            f"Session `{rt.session_id[:8]}` state=`{rt.state}`\n"
            f"```json\n{json.dumps(_jsonable(s.get('config') if s else {}), ensure_ascii=False, indent=2)[:1500]}\n```",
            ephemeral=True)

    # ------------------------------------------------------------ public

    @app_commands.command(name="top", description="Топ игроков Quiz Time")
    async def quiz_top(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            return
        await interaction.response.defer(ephemeral=False)
        rows = await quiz_time_store.top_players(interaction.guild_id, 10)
        if not rows:
            await interaction.followup.send("Пока нет статистики Quiz Time.")
            return
        lines = []
        for i, r in enumerate(rows, 1):
            lines.append(f"{i}. <@{r['user_id']}> — **{r['total_score']}** очков "
                         f"({r['correct_count']} верных)")
        await interaction.followup.send("\n".join(lines))

    @app_commands.command(name="stats", description="Моя статистика Quiz Time")
    async def quiz_stats(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            return
        await interaction.response.defer(ephemeral=True)
        row = await quiz_time_store.player_stats(interaction.guild_id,
                                                 interaction.user.id)
        if not row:
            await interaction.followup.send("Вы ещё не играли в Quiz Time.",
                                            ephemeral=True)
            return
        await interaction.followup.send(
            f"**{interaction.user.display_name}**\n"
            f"Очков: `{row['total_score']}` · Верных: `{row['correct_count']}` · "
            f"Лучшее время: `{row.get('fastest_ms') or '—'}ms`", ephemeral=True)

    @app_commands.command(name="history", description="Последние показанные вопросы")
    async def quiz_history(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            return
        await interaction.response.defer(ephemeral=True)
        rows = await quiz_time_store.recent_history(interaction.guild_id, 10)
        if not rows:
            await interaction.followup.send("История пуста.", ephemeral=True)
            return
        lines = []
        for r in rows:
            when = r.get("shown_at")
            lines.append(f"• {when:%Y-%m-%d %H:%M} — {str(r.get('text'))[:70]}")
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    # ------------------------------------------------------------ game loop

    async def _run_session(self, rt: Runtime) -> None:
        try:
            await self._set_state(rt, "announcement")
            session = await quiz_time_store.get_session(rt.session_id)
            raw_config = (session.get("config") if session else {}) or {}
            config = dict(raw_config) if not isinstance(raw_config, str) \
                else json.loads(raw_config)
            qids = [int(x) for x in (config.get("question_ids") or [])]
            rt.question_total = len(qids)
            duration = int(config.get("question_seconds") or 30)
            pause_s = int(config.get("pause_seconds") or 15)
            rt.reminder_seconds = max(5, int(config.get("reminder_seconds") or 10))

            channel = await self._channel(rt.guild_id, rt.channel_id)
            if channel is None:
                await self._set_state(rt, "failed")
                return

            # Announcement (прерываемая паузой/остановкой).
            pack_names = await self._pack_names(session.get("pack_ids"))
            ann = await channel.send(
                view=_announcement_view(
                    len(qids), duration, int(session.get("prize_pool") or 0),
                    f"<#{channel.id}>", pack_names),
                allowed_mentions=discord.AllowedMentions.none())
            rt.announcement_msg = ann
            await quiz_time_store.update_session(
                rt.session_id, announcement_message_id=ann.id)
            ann_secs = int(config.get("announcement_seconds") or 60)
            for _ in range(ann_secs * 2):
                if rt.stop_event.is_set():
                    break
                if not rt.pause_event.is_set():
                    break
                await asyncio.sleep(0.5)
            if rt.stop_event.is_set():
                await self._set_state(rt, "finished")
                if not rt.finalized:
                    await self._finalize_session(rt, cancelled=False)
                return

            seq = 0
            for qid in qids:
                # Не запускаем следующий вопрос при failed/terminal
                # состоянии — незакрытые обязательства не «штатное»
                # завершение.
                if rt.state in {"failed", "finished", "cancelled"}:
                    break
                if rt.stop_event.is_set():
                    break
                # pause gate
                while not rt.pause_event.is_set() and not rt.stop_event.is_set():
                    await asyncio.sleep(0.5)
                if rt.stop_event.is_set():
                    break
                await self._set_state(rt, "preparing")
                seq += 1
                question = await quiz_time_store.get_question(qid)
                if not question or question.get("status") != "active":
                    continue
                # Anti-repeat: не повторять показанные за 30 дней.
                shown = await quiz_time_store.recently_shown_question_ids(30)
                if int(question["id"]) in shown:
                    continue
                try:
                    rnd = await self._open_round(rt, channel, question, seq,
                                                 duration, len(qids))
                except RuntimeError as e:
                    logger.warning("quiz round skipped session=%s q=%s: %s",
                                   rt.session_id, qid, e)
                    continue
                rt.rounds.append(rnd)
                rt.current = rnd
                # Ждём дедлайн или досрочного skip/cancel/pause.
                while time.time() < rnd.deadline_at and not rt.stop_event.is_set():
                    if not rt.pause_event.is_set():
                        break
                    await self._maybe_reminder(rt, channel, rnd)
                    await asyncio.sleep(0.25)
                if rt.stop_event.is_set():
                    rt.current = None
                    break
                if not rt.pause_event.is_set():
                    # Пауза внутри вопроса: не раскрываем ответ, очки
                    # раунда аннулируем, ограничения уже сняты pause-командой.
                    await quiz_time_store.annul_round(rnd.round_id)
                    rnd.closed = True
                    rt.current = None
                    continue
                cleanup = await self._close_round(rt, channel, rnd)
                rt.current = None
                # Cleanup barrier: «Чат открыт» и следующий вопрос — только
                # после подтверждённого восстановления канала. При ошибках
                # обязательства остаются в ledger (watchdog/emergency).
                if not cleanup.get("ok", False) \
                        or not cleanup.get("drained", True):
                    logger.error(
                        "quiz cleanup incomplete session=%s stats=%s — "
                        "stopping session, obligations kept in ledger",
                        rt.session_id, cleanup)
                    if not rt.stop_reason:
                        rt.stop_reason = "safety_abort"
                    await self._set_state(rt, "failed")
                    break
                # Intermission (тоже прерываемая паузой).
                if seq < len(qids) and not rt.stop_event.is_set():
                    await channel.send(
                        f"Чат открыт. Следующий вопрос через {pause_s} секунд.")
                    for _ in range(pause_s * 2):
                        if rt.stop_event.is_set():
                            break
                        if not rt.pause_event.is_set():
                            break
                        await asyncio.sleep(0.5)
            await self._set_state(rt, "finished")
            if not rt.finalized:
                await self._finalize_session(rt, cancelled=False)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception("quiz session failed %s", rt.session_id)
            rt.error = f"{type(e).__name__}: {e}"
            if not rt.stop_reason:
                rt.stop_reason = "runtime_failure"
            try:
                await self._set_state(rt, "failed")
                await self._cleanup_round(rt, publish_result=False)
            except Exception:
                pass
            await self._notify_owner_failure(rt, e)
        finally:
            self.runtimes.pop(rt.session_id, None)

    async def _notify_owner_failure(self, rt: Runtime,
                                    exc: BaseException) -> None:
        """DM владельцу сессии о падении игры — не молчим."""
        try:
            session = await quiz_time_store.get_session(rt.session_id)
            owner_id = int((session or {}).get("owner_id")
                           or BOT_OWNER_ID)
            user = self.bot.get_user(owner_id)
            if user is None:
                try:
                    user = await self.bot.fetch_user(owner_id)
                except Exception:
                    user = None
            if user is None:
                return
            await user.send(
                f"⚠️ Quiz Time session `{rt.session_id[:8]}` упала: "
                f"`{type(exc).__name__}: {exc}`\n"
                "Канал и ограничения будут восстановлены watchdog'ом "
                "или /quiz emergency_unlock.")
        except Exception:
            logger.debug("owner failure DM failed", exc_info=True)

    async def _open_round(self, rt: Runtime, channel: discord.TextChannel,
                          question: dict[str, Any], seq: int,
                          duration: int, total_questions: int) -> RuntimeRound:
        if rt.stop_event.is_set():
            raise RuntimeError("stopped")
        round_id = str(uuid.uuid4())
        await quiz_time_store.create_round(
            round_id=round_id, session_id=rt.session_id, seq=seq,
            question_id=int(question["id"]))
        await quiz_time_store.update_session(
            rt.session_id, current_round_id=round_id,
            question_index=seq)

        # AutoMod rule per round (unique generation = round seq).
        answers = list(question.get("right_answers") or [])
        coverage = qm_automod.build_answer_coverage(answers)
        problems = qm_automod.validate_patterns(coverage.patterns)
        if problems or coverage.rejected or not coverage.patterns:
            # Fail closed: вопрос без безопасного фильтра не публикуем.
            await quiz_time_store.update_question(
                int(question["id"]), status="excluded",
                exclude_reason=(
                    f"automod_unsafe:{';'.join(problems) or 'no_patterns'}"
                    + (f";uncovered:{len(coverage.rejected)}"
                       if coverage.rejected else "")))
            raise RuntimeError("automod_unsafe_question")
        patterns = coverage.patterns
        answer_patterns = {a: list(p) for a, p in coverage.by_answer}

        generation = seq
        exempt = qm_automod.compute_exempt_channels(
            await self._message_channel_ids(channel), channel.id)
        # Durable create intent ДО создания правила: падение между
        # create_automod_rule и записью rule_id оставляет ledger-строку
        # 'creating', по которой watchdog сможет найти правило-сироту
        # по имени. Создание/удаление правил сериализовано _automod_lock.
        async with self._automod_lock:
            state_id = await quiz_time_store.upsert_automod_state(
                session_id=rt.session_id, round_id=round_id,
                guild_id=rt.guild_id, channel_id=channel.id,
                rule_id=None, generation=generation,
                patterns=patterns, status="creating")
            try:
                rule = await channel.guild.create_automod_rule(
                    name=f"QuizTime-{rt.session_id[:8]}-Q{seq}",
                    event_type=discord.AutoModRuleEventType.message_send,
                    trigger=discord.AutoModTrigger(
                        type=discord.AutoModRuleTriggerType.keyword,
                        regex_patterns=patterns,
                    ),
                    actions=[discord.AutoModRuleAction(
                        type=discord.AutoModRuleActionType.block_message,
                        custom_message=qm_automod.CUSTOM_MESSAGE)],
                    enabled=True,
                    exempt_roles=[],
                    # API ждёт Sequence[Snowflake] — конвертируем
                    # числовые ID на границе discord.py.
                    exempt_channels=_snowflakes(exempt),
                    reason="Quiz Time answer filter",
                )
            except Exception:
                await quiz_time_store.update_automod_state(
                    state_id, status="failed")
                raise
            try:
                await quiz_time_store.update_automod_state(
                    state_id, rule_id=rule.id, status="active")
                await quiz_time_store.update_round(
                    round_id, automod_rule_id=rule.id,
                    automod_generation=generation)
            except Exception:
                # Без ledger-записи правило стало бы «сиротой» — удаляем сразу.
                try:
                    await rule.delete(reason="Quiz Time state persist failed")
                except Exception:
                    pass
                await quiz_time_store.update_automod_state(
                    state_id, status="failed")
                raise

        if rt.stop_event.is_set():
            try:
                await rule.delete(reason="Quiz Time stopped during setup")
            except Exception:
                pass
            await quiz_time_store.update_automod_state(state_id, status="failed")
            raise RuntimeError("stopped")

        # Preload media до открытия раунда: медленная загрузка не должна
        # съедать время ответа игрока.
        media_files, media_items = await self._question_media(question)
        media_names = [name for name, _ in media_files]

        if rt.stop_event.is_set():
            try:
                await rule.delete(reason="Quiz Time stopped during setup")
            except Exception:
                pass
            await quiz_time_store.update_automod_state(state_id, status="failed")
            raise RuntimeError("stopped")

        # Slowmode 0 during question. Обязательство восстановления пишем
        # в БД ДО изменения канала — иначе рестарт между edit и записью
        # оставил бы slowmode=0 навсегда.
        session = await quiz_time_store.get_session(rt.session_id)
        original_slowmode = int(getattr(channel, "slowmode_delay", 0) or 0)
        if session and session.get("slowmode_original") is None:
            await quiz_time_store.update_session(
                rt.session_id, slowmode_original=original_slowmode)
        slow_ok = await qm_restrictions.apply_slowmode_zero(channel)
        if slow_ok is None:
            await rule.delete(reason="Quiz Time slowmode failed")
            await quiz_time_store.update_automod_state(state_id, status="failed")
            raise RuntimeError("slowmode_failed")

        if rt.stop_event.is_set():
            await self._cleanup_round(rt, publish_result=False)
            raise RuntimeError("stopped")

        # RuntimeRound создаём ДО публикации: AutoMod-правило уже активно,
        # поэтому ответы, пришедшие пока channel.send() в полёте,
        # буферизуются (rt.opening) и обрабатываются после db_open.
        # Очки до фактической публикации не начисляются (published=False).
        est_opened = time.time()
        est_deadline = est_opened + duration
        est_mono = time.monotonic()
        rnd = RuntimeRound(
            round_id=round_id, seq=seq, question=question,
            opened_at=est_opened, deadline_at=est_deadline,
            automod_rule_id=rule.id, automod_state_id=state_id,
            answer_patterns=answer_patterns,
            opened_monotonic=est_mono,
            deadline_monotonic=est_mono + duration,
            last_reminder_at=est_opened)
        rt.opening = rnd
        # Pause/cancel во время подготовки: прерываем до публикации.
        if rt.stop_event.is_set() or rt.state == "paused" or rnd.closed:
            rt.opening = None
            rt.pending_answers.clear()
            await quiz_time_store.update_round(
                round_id, state="cancelled", closed_at=datetime.now(UTC))
            try:
                await rule.delete(reason="Quiz Time interrupted pre-publish")
            except Exception:
                pass
            await quiz_time_store.update_automod_state(state_id,
                                                       status="deleted")
            await self._cleanup_round(rt, publish_result=False)
            raise RuntimeError("interrupted")
        try:
            msg = await channel.send(
                view=_question_view(question, seq, total_questions,
                                    duration, est_deadline, media_names,
                                    media_items=media_items),
                files=[f for _, f in media_files] or None,
                allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            # Fail closed: вопрос не опубликован — правило и slowmode
            # снимаем, раунд аннулируем, состояние остаётся preparing.
            rt.opening = None
            rt.pending_answers.clear()
            await quiz_time_store.update_round(
                round_id, state="cancelled", closed_at=datetime.now(UTC))
            await self._cleanup_round(rt, publish_result=False)
            raise
        # Cancel/pause мог прийти пока send() был в полёте.
        if rnd.closed or rt.stop_event.is_set() or rt.state == "paused":
            rt.opening = None
            rt.pending_answers.clear()
            try:
                await msg.delete()
            except Exception:
                pass
            await quiz_time_store.update_round(
                round_id, state="cancelled", closed_at=datetime.now(UTC))
            await self._cleanup_round(rt, publish_result=False)
            raise RuntimeError("interrupted")
        # Публикация подтверждена. Синхронный блок без await: listener не
        # может вклиниться между send и установку rt.current.
        opened = time.time()
        opened_mono = time.monotonic()
        deadline = opened + duration
        rnd.opened_at = opened
        rnd.deadline_at = deadline
        rnd.opened_monotonic = opened_mono
        rnd.deadline_monotonic = opened_mono + duration
        rnd.question_message = msg
        rnd.published = True
        try:
            rnd.published_at = msg.created_at.timestamp()
        except Exception:
            rnd.published_at = opened
        rt.current = rnd
        rt.opening = None
        # Фиксируем открытие в БД — после этого record_answer принимает
        # ответы (db_open). До этого события только буферизуются.
        await quiz_time_store.update_round(
            round_id, state="question_open", opened_at=datetime.now(UTC),
            deadline_at=datetime.fromtimestamp(deadline, tz=UTC))
        rnd.db_open = True
        # Синхронизируем отображаемый дедлайн карточки с фактическим
        # (оценка est_deadline заменяется точным publish+duration).
        try:
            await msg.edit(view=_question_view(
                question, seq, total_questions, duration, deadline,
                media_names, media_items=media_items))
        except Exception:
            logger.debug("quiz deadline view sync failed round=%s",
                         round_id)
        # Публикация успешна — фиксируем показ и открываем вопрос.
        await quiz_time_store.mark_question_shown(
            int(question["id"]), rt.session_id, round_id)
        await self._set_state(rt, "question_open")
        # Drain буфера ответов, пришедших между send и db_open.
        # Админские ответы никогда не дают публичных уведомлений.
        publish_floor = 0.0
        try:
            publish_floor = msg.created_at.timestamp()
        except Exception:
            pass
        buffered = list(rt.pending_answers)
        rt.pending_answers.clear()
        for user_id, content, source, received, rmono in buffered:
            # Ответ до фактической публикации (server-side created_at
            # вопроса) не засчитываем — сообщение могло уйти в Gateway
            # до того, как Discord сохранил карточку.
            if publish_floor and received < publish_floor - 1.0:
                continue
            try:
                matched = await self._try_record_answer(
                    rt, rnd, user_id, content, source, received,
                    received_monotonic=rmono)
                if matched and source != "admin":
                    await self._queue_notification(rt, matched)
            except Exception:
                logger.exception("quiz buffered answer failed")
        return rnd

    async def _question_media(
            self, question: dict[str, Any]
    ) -> tuple[list[tuple[str, discord.File]], list[discord.ui.Item]]:
        """Load up to 3 media files; вернуть (name,file) и V2-компоненты."""
        files: list[tuple[str, discord.File]] = []
        media = question.get("media") or []
        pack_id = question.get("pack_id")
        pack = await quiz_time_store.get_pack(int(pack_id)) if pack_id else None
        media_dir = Path(pack.get("media_dir") or "") if pack else None
        if not media_dir or not media_dir.exists():
            return files, []
        for m in media[:3]:
            rel = m.get("relative_path")
            if not rel:
                continue
            path = media_dir / rel
            if not path.exists() or path.stat().st_size > 8 * 1024 * 1024:
                continue
            try:
                f = discord.File(str(path), filename=path.name)
            except Exception:
                continue
            files.append((path.name, f))
        items: list[discord.ui.Item] = []
        images = [discord.MediaGalleryItem(media=f"attachment://{name}")
                  for name, _ in files
                  if name.lower().endswith((".png", ".jpg", ".jpeg", ".gif",
                                            ".webp", ".bmp"))]
        if images:
            items.append(discord.ui.MediaGallery(*images[:10]))
        for name, _ in files:
            if not name.lower().endswith((".png", ".jpg", ".jpeg", ".gif",
                                          ".webp", ".bmp")):
                items.append(discord.ui.File(media=f"attachment://{name}"))
        return files, items[:8]

    def _format_question(self, question: dict[str, Any], seq: int,
                         total: int, duration: int, rt: Runtime) -> str:
        theme = question.get("theme_name") or question.get("round_name") or ""
        text = str(question.get("text") or "").strip()
        if len(text) > 1900:
            text = text[:1900] + "…"
        return (
            f"⚡ **Вопрос {seq}/{total}** · {theme}\n"
            f"{text}\n\n"
            f"⏱ {duration}с · Макс. очков: {question.get('cost') or 1000}"
        )

    async def _maybe_reminder(self, rt: Runtime,
                              channel: discord.TextChannel,
                              rnd: RuntimeRound) -> None:
        """Периодическое напоминание со ссылкой на активный вопрос."""
        if rnd.closed or rnd.question_message is None:
            return
        now = time.time()
        interval = max(5, int(getattr(rt, "reminder_seconds", 10) or 10))
        if now - rnd.last_reminder_at < interval:
            return
        left = max(0, int(rnd.deadline_at - now))
        total = rt.question_total or rnd.seq
        text = (f"⚡ Вопрос {rnd.seq}/{total} · Осталось {left} секунд\n"
                f"[Посмотреть вопрос]({rnd.question_message.jump_url})"
                if rnd.question_message else
                f"⚡ Вопрос {rnd.seq} · Осталось {left} секунд")
        try:
            msg = await channel.send(text,
                                     allowed_mentions=discord.AllowedMentions.none())
            if rnd.closed or time.time() > rnd.deadline_at:
                try:
                    await msg.delete()
                except Exception:
                    pass
                return
            rnd.last_reminder_at = now
            rnd.chat_count = 0
            if rnd.reminder_message:
                try:
                    await rnd.reminder_message.delete()
                except Exception:
                    pass
            rnd.reminder_message = msg
            await quiz_time_store.update_round(
                rnd.round_id, reminder_message_id=msg.id)
        except Exception:
            logger.exception("quiz reminder failed")

    async def _close_round(self, rt: Runtime, channel: discord.TextChannel,
                           rnd: RuntimeRound) -> dict[str, Any]:
        """Закрыть раунд. Всегда возвращает определённый dict, включая
        already_closed и ошибки — caller обязан проверить ``ok``."""
        try:
            if rnd.closed:
                return {"ok": True, "already_closed": True}
            rnd.closed = True
            # Сериализация с record_answer/annul_round — общий advisory
            # lock на round_id. True — переход наш; False — раунд уже не
            # question_open (annul/pause уже обработали).
            closed_by_us = await quiz_time_store.begin_round_close(
                rnd.round_id)
            if not closed_by_us:
                logger.info("quiz round %s already closed before close",
                            rnd.round_id)
            await self._set_state(rt, "question_closing")

            # Flush pending notifications.
            if rt.notify_task:
                rt.notify_task.cancel()
            await self._flush_notifications(rt, channel)

            # Drain barrier: дожидаемся завершения in-flight record_answer
            # (включая медленные Discord API в restriction apply). Advisory
            # lock в store дополнительно гарантирует консистентность snapshot.
            drained = True
            for _ in range(80):
                if rt.inflight_answers <= 0:
                    break
                await asyncio.sleep(0.05)
            drained = rt.inflight_answers <= 0
            if not drained:
                logger.error("quiz drain incomplete round=%s inflight=%s",
                             rnd.round_id, rt.inflight_answers)

            answers = await quiz_time_store.answers_for_round(rnd.round_id)
            question = rnd.question
            # Snapshot публикуем только при завершённом drain — иначе
            # результат может не отразить принятые в обработку ответы.
            if drained:
                try:
                    result_msg = await channel.send(
                        view=_result_view(question, answers),
                        allowed_mentions=discord.AllowedMentions.none())
                    rnd.result_message = result_msg
                    await quiz_time_store.update_round(
                        rnd.round_id, state="result",
                        result_message_id=result_msg.id)
                except Exception:
                    logger.exception("quiz result send failed")
            else:
                await quiz_time_store.update_round(
                    rnd.round_id, state="result")

            await self._set_state(rt, "cleanup")
            cleanup = await self._cleanup_round(rt, publish_result=False)
            cleanup["drained"] = drained
            cleanup["already_closed"] = not closed_by_us
            await self._set_state(rt, "result")

            # Leaderboard every N questions.
            session = await quiz_time_store.get_session(rt.session_id)
            cfg = dict(session.get("config") or {}) if session else {}
            every = int(cfg.get("leaderboard_every") or 5)
            if rnd.seq % every == 0:
                await self._publish_leaderboard(rt, channel)

            await self._set_state(rt, "intermission")
            return cleanup
        except Exception:
            logger.exception("quiz close_round failed %s", rnd.round_id)
            try:
                cleanup = await self._cleanup_round(rt, publish_result=False)
                cleanup["ok"] = False
                cleanup["close_error"] = True
                return cleanup
            except Exception:
                return {"ok": False, "close_error": True,
                        "cleanup_error": True}

    async def _safety_abort(self, rt: Runtime, reason: str) -> None:
        """Universal abort: закрыть admission, погасить текущий/открывающийся
        раунд, выполнить cleanup barrier, failed state, без призовых
        выплат (finalize увидит stop_reason=safety_abort)."""
        logger.error("quiz safety abort session=%s reason=%s",
                     rt.session_id, reason)
        if not rt.stop_reason:
            rt.stop_reason = "safety_abort"
        rt.stop_event.set()
        for rnd in (rt.current, rt.opening):
            if rnd is not None:
                rnd.closed = True
                rnd.published = False
                rnd.db_open = False
                rnd.deadline_at = min(rnd.deadline_at, time.time())
        rt.opening = None
        rt.pending_answers.clear()
        try:
            await self._set_state(rt, "failed")
        except Exception:
            pass
        try:
            await self._cleanup_round(rt, publish_result=False)
        except Exception:
            logger.exception("quiz safety abort cleanup failed")
        rt.cleanup_ok = False

    async def _delete_automod_rule(self, channel: discord.TextChannel | None,
                                   rule_id: int | None) -> str:
        """Удалить AutoMod-правило с подтверждением.

        Возвращает "deleted" | "notfound" | "error". ``notfound`` считается
        подтверждённым удалением (правила уже нет). Forbidden/timeout/429 и
        прочие ошибки — durable obligation, статус НЕ помечаем deleted.
        """
        if not rule_id or channel is None:
            return "error"
        try:
            rule = await channel.guild.fetch_automod_rule(int(rule_id))
        except discord.NotFound:
            return "notfound"
        except Exception:
            logger.exception("quiz automod rule fetch failed id=%s", rule_id)
            return "error"
        try:
            await rule.delete(reason="Quiz Time cleanup")
            return "deleted"
        except discord.NotFound:
            return "notfound"
        except Exception:
            logger.exception("quiz automod rule delete failed id=%s", rule_id)
            return "error"

    async def _cleanup_round(self, rt: Runtime, publish_result: bool = False
                             ) -> dict[str, Any]:
        """Cleanup barrier: restrictions + AutoMod + slowmode + reminders.

        Возвращает {"ok": bool, ...}. ``ok=False`` означает, что хотя бы одно
        обязательство по восстановлению не подтверждено — caller НЕ должен
        публиковать «Чат открыт» и запускать следующий вопрос. Обязательства
        остаются в ledger и добиваются watchdog/emergency cleanup.
        """
        async with rt.cleanup_lock:
            stats: dict[str, Any] = {"ok": True, "restrictions_failed": 0,
                                     "automod_pending": 0,
                                     "slowmode_pending": False}
            channel = await self._channel(rt.guild_id, rt.channel_id)
            if channel is None:
                stats["ok"] = False
                stats["channel_missing"] = True
                return stats
            # Restrictions: failed/conflict считаем отдельно; failed>0 —
            # восстановление не подтверждено.
            try:
                mgr = qm_restrictions.RestrictionManager(channel)
                rel = await mgr.release_all(session_id=rt.session_id)
                stats["restrictions"] = rel
                if rel.get("failed"):
                    stats["restrictions_failed"] = rel["failed"]
                    stats["ok"] = False
            except Exception:
                logger.exception("quiz restriction cleanup failed")
                stats["restrictions_failed"] = -1
                stats["ok"] = False
            # AutoMod: статус deleted ставим только после подтверждённого
            # delete или Discord NotFound. 'creating'-строки тоже чистим —
            # правило могло быть создано до падения persist.
            try:
                async with self._automod_lock:
                    states = await quiz_time_store.automod_states_for_session(
                        rt.session_id, ("active", "creating"))
                    for st in states:
                        res = await self._delete_automod_rule(
                            channel, st.get("rule_id"))
                        if res in {"deleted", "notfound"}:
                            await quiz_time_store.update_automod_state(
                                int(st["id"]), status="deleted")
                        else:
                            stats["automod_pending"] += 1
                            stats["ok"] = False
            except Exception:
                logger.exception("quiz automod cleanup failed")
                stats["automod_pending"] = -1
                stats["ok"] = False
            # Slowmode restore: очищаем сохранённое значение только после
            # подтверждённого восстановления.
            session = await quiz_time_store.get_session(rt.session_id)
            orig = session.get("slowmode_original") if session else None
            if orig is not None:
                if await qm_restrictions.restore_slowmode(channel, int(orig)):
                    await quiz_time_store.update_session(
                        rt.session_id, slowmode_original=None)
                else:
                    stats["slowmode_pending"] = True
                    stats["ok"] = False
            # Reminder cleanup — по всем раундам сессии.
            for r in rt.rounds:
                if r.reminder_message:
                    try:
                        await r.reminder_message.delete()
                    except Exception:
                        pass
                    r.reminder_message = None
            return stats

    async def _publish_leaderboard(self, rt: Runtime,
                                   channel: discord.TextChannel) -> None:
        rows = await quiz_time_store.session_scores(rt.session_id)
        if not rows:
            return
        await channel.send(view=_leaderboard_view("🏆 **Промежуточный рейтинг**", rows),
                           allowed_mentions=discord.AllowedMentions.none())

    async def _finalize_session(self, rt: Runtime, cancelled: bool) -> None:
        if rt.finalized:
            return
        rt.finalized = True
        session = await quiz_time_store.get_session(rt.session_id)
        if session is None:
            return
        # Аварийная отмена: state='failed' — терминал, успешная финализация
        # (награды/статистика/finished) запрещена. finalized_at —
        # persistent idempotency: повторная финализация невозможна.
        if session.get("state") == "failed":
            logger.warning("quiz finalize skipped: session %s failed",
                           rt.session_id)
            return
        if session.get("finalized_at") is not None:
            return
        # stop_reason определяет финализацию: только owner_finish даёт
        # штатное завершение с призовыми выплатами. safety_abort /
        # runtime_failure / owner_cancel — без выплат.
        no_payout = cancelled or rt.state == "failed" or (
            rt.stop_reason in {"owner_cancel", "safety_abort",
                               "runtime_failure"})
        if no_payout:
            await quiz_time_store.finalize_session_state(
                rt.session_id, cancelled=True)
            return
        rows = await quiz_time_store.session_scores(rt.session_id)
        channel = await self._channel(rt.guild_id, rt.channel_id)
        prize = int(session.get("prize_pool") or 0)
        if channel and rows:
            if prize > 0:
                # Prize split из конфига (provisional 50/30/20, не утверждён
                # владельцем). Shares нормализуем в веса; остаток округления
                # уходит первому месту, чтобы сумма выплат == prize_pool.
                shares = [0.5, 0.3, 0.2]
                cfg = dict(session.get("config") or {}) if session else {}
                raw = cfg.get("prize_shares")
                if isinstance(raw, (list, tuple)) and raw:
                    try:
                        shares = [max(0.0, float(x)) for x in raw][:3]
                    except Exception:
                        shares = [0.5, 0.3, 0.2]
                total_w = sum(shares)
                if total_w <= 0:
                    shares = [0.5, 0.3, 0.2]
                    total_w = 1.0
                shares = [s / total_w for s in shares]
                amounts: list[int] = []
                for i, share in enumerate(shares):
                    if i >= len(rows):
                        break
                    amounts.append(int(prize * share))
                if amounts:
                    amounts[0] += prize - sum(amounts)
                for i, amount in enumerate(amounts):
                    if amount <= 0:
                        continue
                    uid = int(rows[i]["user_id"])
                    grant_key = f"quiz:{rt.session_id}:{uid}"
                    await quiz_time_store.record_reward(
                        grant_key=grant_key, session_id=rt.session_id,
                        guild_id=rt.guild_id, user_id=uid,
                        amount=amount, rank=i + 1)
            view = _final_leaderboard_view(rows, prize, session)
            try:
                await channel.send(view=view,
                                   allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                pass
        # Player stats — атомарно для всей сессии (claim + upsert'ы в
        # одной транзакции), иначе повторная финализация задвоит счётчики.
        if rows:
            await quiz_time_store.apply_session_stats(
                rt.session_id, rt.guild_id, rows)
        # Терминальный переход + finalized_at — в одном атомарном UPDATE.
        await quiz_time_store.finalize_session_state(
            rt.session_id, cancelled=False)

    # ------------------------------------------------------------ automod/messages

    @commands.Cog.listener()
    async def on_automod_action(self, action: discord.AutoModAction) -> None:
        try:
            # V2-маршрут: QuizTimeV2-* правила обслуживает V2Engine.
            # gate.record_automod_action + submit_answer — весь
            # dispatch внутри host (порядок record->submit обязателен:
            # confirm_blocked fail-closed).
            v2 = self._v2()
            if v2 is not None and await v2.handle_automod_action(action):
                return
            rt = self._runtime_for_guild(int(action.guild_id))
            if rt is None:
                return
            rnd = rt.current or rt.opening
            if rnd is None:
                return
            if int(action.channel_id or 0) != rt.channel_id:
                return
            if int(action.rule_id or 0) != (rnd.automod_rule_id or -1):
                return
            # Only block_message actions count.
            act_type = getattr(getattr(action, "action", None), "type", None)
            if act_type != discord.AutoModRuleActionType.block_message:
                return
            if rnd.closed or time.time() > rnd.deadline_at:
                return
            content = getattr(action, "content", "") or ""
            matched = await self._try_record_answer(
                rt, rnd, int(action.user_id), content,
                source="automod", received_at=time.time(),
                received_monotonic=time.monotonic())
            if matched:
                await self._queue_notification(rt, matched)
        except Exception:
            logger.exception("quiz on_automod_action failed")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        try:
            if message.author.bot or message.guild is None:
                return
            v2 = self._v2()
            if v2 is not None:
                vrt = v2.runtime_for_guild(message.guild.id)
                if vrt is not None:
                    if message.channel.id != vrt.channel_id:
                        return
                    member = message.author
                    if not isinstance(member, discord.Member):
                        return
                    if not qm_automod.is_admin_or_guild_manager(member):
                        # Diagnostic shadow matcher: сообщение дошло —
                        # AutoMod его НЕ заблокировал. Если это верный
                        # ответ открытого вопроса — coverage miss.
                        v2.shadow_check_answer(
                            message.guild.id, member.id, message)
                        return
                    v2.submit_answer(
                        message.guild.id, member.id, message.content,
                        source="admin",
                        received_wall=time.time(),
                        received_mono=time.monotonic())
                    return
            rt = self._runtime_for_guild(message.guild.id)
            if rt is None:
                return
            rnd = rt.current or rt.opening
            if rnd is None:
                return
            if message.channel.id != rt.channel_id:
                return
            if rnd.closed or time.time() > rnd.deadline_at:
                return
            rnd.chat_count += 1
            member = message.author
            if not isinstance(member, discord.Member):
                return
            # Only admins/manage_guild bypass AutoMod — process silently.
            if not qm_automod.is_admin_or_guild_manager(member):
                return
            await self._try_record_answer(
                rt, rnd, member.id, message.content,
                source="admin", received_at=time.time(),
                received_monotonic=time.monotonic())
            # No public notification for admins.
        except Exception:
            logger.exception("quiz on_message failed")

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message,
                              after: discord.Message) -> None:
        # Edits are not new answers — explicitly ignored.
        return

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction
                             ) -> None:
        """V3 vote-mode buttons ``qt3vote:{poll}:{choice}``.

        Component interactions НЕ являются сообщениями — AutoMod
        answer-window их не затрагивает (WM-2 контракт не меняется).
        """
        try:
            data = getattr(interaction, "data", None) or {}
            cid = data.get("custom_id", "") if isinstance(data, dict) \
                else ""
            if not str(cid).startswith("qt3vote:"):
                return
            v2 = self._v2()
            if v2 is not None:
                await v2.handle_vote_interaction(interaction)
        except Exception:
            logger.exception("quiz on_interaction vote failed")

    def _is_messaging_surface(self, channel) -> bool:
        if isinstance(channel, discord.Thread):
            return True
        t = getattr(channel, "type", None)
        if t is None:
            return True  # неизвестный тип — консервативно считаем messaging
        v = getattr(t, "value", t)
        return v in self._MSG_CHANNEL_TYPES

    async def _exempt_new_surface(self, rt: Runtime, channel) -> None:
        """Новый канал/thread во время активного вопроса: добавляем в exempt
        текущего AutoMod-правила, иначе правильные ответы там не блокируются
        (утечка). При невозможности — fail closed: останавливаем сессию."""
        rnd = rt.current or rt.opening
        if rnd is None or rt.state not in {"preparing", "question_open"}:
            return
        if not self._is_messaging_surface(channel):
            return
        if channel.id == rt.channel_id:
            return
        parent_id = getattr(channel, "parent_id", None)
        rule_id = rnd.automod_rule_id
        if not rule_id:
            await self._safety_abort(rt, "no_automod_rule_id")
            return
        try:
            async with self._automod_lock:
                rule = await channel.guild.fetch_automod_rule(int(rule_id))
        except Exception:
            logger.critical("quiz cannot fetch rule %s for new surface",
                            rule_id)
            await self._safety_abort(rt, "rule_fetch_failed")
            return
        exempt = {int(x) for x in (rule.exempt_channel_ids or [])}
        # Thread под уже exempt-родителем покрыт родителем.
        if parent_id and int(parent_id) in exempt:
            return
        if channel.id in exempt:
            return
        if len(exempt) >= 50:
            logger.critical(
                "quiz exempt limit reached; cannot isolate new channel %s",
                channel.id)
            await self._safety_abort(rt, "exempt_limit")
            return
        try:
            async with self._automod_lock:
                await rule.edit(
                    exempt_channels=_snowflakes(
                        sorted(exempt | {channel.id})),
                    reason="Quiz Time new surface isolation")
        except Exception:
            logger.exception("quiz failed to exempt new channel %s",
                             channel.id)
            await self._safety_abort(rt, "exempt_edit_failed")

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel) -> None:
        try:
            v2 = self._v2()
            if v2 is not None:
                vrt = v2.runtime_for_guild(int(channel.guild.id))
                if vrt is not None and self._is_messaging_surface(channel):
                    res = await v2.exempt_surface(
                        int(channel.guild.id), channel)
                    if res in {"limit", "error"}:
                        logger.critical(
                            "qt2 v2 new surface isolation failed: %s",
                            res)
                    return
            rt = self._runtime_for_guild(int(channel.guild.id))
            if rt is not None:
                await self._exempt_new_surface(rt, channel)
        except Exception:
            logger.exception("quiz on_guild_channel_create failed")

    @commands.Cog.listener()
    async def on_thread_create(self, thread) -> None:
        try:
            v2 = self._v2()
            if v2 is not None:
                vrt = v2.runtime_for_guild(int(thread.guild.id))
                if vrt is not None:
                    res = await v2.exempt_surface(
                        int(thread.guild.id), thread)
                    if res in {"limit", "error"}:
                        logger.critical(
                            "qt2 v2 new thread isolation failed: %s", res)
                    return
            rt = self._runtime_for_guild(int(thread.guild.id))
            if rt is not None:
                await self._exempt_new_surface(rt, thread)
        except Exception:
            logger.exception("quiz on_thread_create failed")

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before, after) -> None:
        """Channel move/parent-change во время V2: category-дерево
        exempt-списка могло измениться — полная пересинхронизация."""
        try:
            v2 = self._v2()
            if v2 is None:
                return
            guild_id = int(getattr(after, "guild", None)
                           and after.guild.id or 0)
            if not guild_id:
                return
            vrt = v2.runtime_for_guild(guild_id)
            if vrt is None:
                return
            if getattr(before, "parent_id", None) == \
                    getattr(after, "parent_id", None):
                return  # rename/perm-change не влияет на exempt
            res = await v2.exempt_surface(guild_id, after)
            if res in {"limit", "error"}:
                logger.critical(
                    "qt2 v2 channel move isolation failed: %s", res)
        except Exception:
            logger.exception("quiz on_guild_channel_update failed")

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel) -> None:
        """Удалённый канал остаётся stale-ID в exempt — пересинхронизация
        убирает его из правила (Discord отклонил бы edit с мёртвым ID)."""
        try:
            v2 = self._v2()
            if v2 is None:
                return
            guild = getattr(channel, "guild", None)
            guild_id = int(getattr(guild, "id", 0) or 0)
            if not guild_id:
                return
            vrt = v2.runtime_for_guild(guild_id)
            if vrt is None:
                return
            res = await v2.exempt_surface(guild_id, channel)
            if res in {"limit", "error"}:
                logger.critical(
                    "qt2 v2 channel delete isolation failed: %s", res)
        except Exception:
            logger.exception("quiz on_guild_channel_delete failed")

    @commands.Cog.listener()
    async def on_thread_delete(self, thread) -> None:
        try:
            v2 = self._v2()
            if v2 is None:
                return
            guild = getattr(thread, "guild", None)
            guild_id = int(getattr(guild, "id", 0) or 0)
            if not guild_id:
                return
            vrt = v2.runtime_for_guild(guild_id)
            if vrt is None:
                return
            res = await v2.exempt_surface(guild_id, thread)
            if res in {"limit", "error"}:
                logger.critical(
                    "qt2 v2 thread delete isolation failed: %s", res)
        except Exception:
            logger.exception("quiz on_thread_delete failed")

    async def _try_record_answer(self, rt: Runtime, rnd: RuntimeRound,
                                 user_id: int, content: str,
                                 source: str, received_at: float,
                                 received_monotonic: float | None = None
                                 ) -> dict[str, Any] | None:
        rt.inflight_answers += 1
        try:
            # Граница публикации: до db_open ответы только буферизуем —
            # начисление до фактической публикации/открытия в БД запрещено.
            # Сохраняем wall-clock и monotonic метки момента события.
            if not rnd.db_open and not rnd.closed:
                rt.pending_answers.append(
                    (user_id, content, source, received_at,
                     received_monotonic if received_monotonic is not None
                     else time.monotonic()))
                return None
            return await self._settle_answer(
                rt, rnd, user_id, content, source, received_at,
                received_monotonic)
        finally:
            rt.inflight_answers = max(0, rt.inflight_answers - 1)

    async def _settle_answer(self, rt: Runtime, rnd: RuntimeRound,
                             user_id: int, content: str,
                             source: str, received_at: float,
                             received_monotonic: float | None = None
                             ) -> dict[str, Any] | None:
        # Round fencing: не принимаем события после закрытия/дедлайна
        # и до фактической публикации карточки.
        if rnd.closed or time.time() > rnd.deadline_at:
            return None
        if rnd.published_at and received_at < rnd.published_at - 1.0:
            return None
        question = rnd.question
        accepted = list(question.get("right_answers") or [])
        matched = qm_engine.answer_matches(content, accepted)
        if not matched:
            return None
        if source == "automod":
            # Unified Answer Contract: обычный игрок получает очки только за
            # вариант, который AutoMod реально скрыл (regex coverage). Админы
            # идут через on_message и не ограничены этой проверкой.
            pats = rnd.answer_patterns.get(matched) or []
            if not qm_automod.content_matches_any(content, pats):
                return None
        # Monotonic clock по метке момента события (не обработки):
        # задержка drain/очереди не раздувает elapsed.
        if received_monotonic is not None and rnd.opened_monotonic:
            elapsed_ms = max(0, int((received_monotonic
                                    - rnd.opened_monotonic) * 1000))
        elif rnd.opened_monotonic:
            elapsed_ms = max(0, int((time.monotonic()
                                    - rnd.opened_monotonic) * 1000))
        else:
            elapsed_ms = max(0, int((received_at - rnd.opened_at) * 1000))
        duration_ms = int((rnd.deadline_monotonic - rnd.opened_monotonic)
                          * 1000) if rnd.deadline_monotonic else \
            int((rnd.deadline_at - rnd.opened_at) * 1000)
        score = qm_engine.score_for_elapsed(
            elapsed_ms=elapsed_ms, duration_ms=duration_ms,
            max_score=1000, min_score=100)
        row = await quiz_time_store.record_answer(
            session_id=rt.session_id, round_id=rnd.round_id,
            user_id=user_id, answer_source=source, score=score,
            elapsed_ms=elapsed_ms, matched_answer=matched,
            received_at=received_at)
        if row is None:
            return None  # duplicate
        # Restrict normal players after correct answer.
        if source == "automod":
            channel = await self._channel(rt.guild_id, rt.channel_id)
            if channel is not None and time.time() <= rnd.deadline_at:
                mgr = qm_restrictions.RestrictionManager(channel)
                res = await mgr.apply(
                    guild_id=rt.guild_id, user_id=user_id,
                    session_id=rt.session_id, round_id=rnd.round_id,
                    release_after=datetime.fromtimestamp(
                        rnd.deadline_at, tz=UTC))
                if not res.get("ok"):
                    # Не игнорируем: ledger-запись (если создана) остаётся
                    # obligation для watchdog; до применения mute — нет.
                    logger.warning(
                        "quiz restriction apply incomplete user=%s "
                        "round=%s result=%s", user_id, rnd.round_id, res)
                # Если mute применился уже после дедлайна (cleanup успел
                # раньше) — снимаем сразу, не дожидаясь watchdog.
                if time.time() > rnd.deadline_at:
                    try:
                        await mgr.release_all(round_id=rnd.round_id)
                    except Exception:
                        logger.exception("quiz late restriction release failed")
        return {"user_id": user_id, "score": score, "source": source,
                "elapsed_ms": elapsed_ms}

    async def _queue_notification(self, rt: Runtime,
                                  info: dict[str, Any]) -> None:
        # Административные ответы — скрытое начисление, без публичных
        # сообщений/реакций ни при каких обстоятельствах.
        if info.get("source") == "admin":
            return
        name = "🛡" if info.get("source") == "admin" else "⚡"
        rt.notify_buffer.append(
            f"{name} <@{info['user_id']}> угадал! **+{info['score']} очков**")
        if rt.notify_task is None or rt.notify_task.done():
            rt.notify_task = asyncio.create_task(self._notify_loop(rt))

    async def _notify_loop(self, rt: Runtime) -> None:
        await asyncio.sleep(1.0)
        await self._flush_notifications(rt, None)

    async def _flush_notifications(self, rt: Runtime,
                                   channel: discord.TextChannel | None
                                   ) -> None:
        if not rt.notify_buffer:
            return
        if channel is None:
            channel = await self._channel(rt.guild_id, rt.channel_id)
        if channel is None:
            rt.notify_buffer.clear()
            return
        batch = rt.notify_buffer[:20]
        rt.notify_buffer = rt.notify_buffer[20:]
        try:
            await channel.send("\n".join(batch),
                               allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            logger.exception("quiz notify send failed")
        if rt.notify_buffer:
            rt.notify_task = asyncio.create_task(self._notify_loop(rt))

    # ------------------------------------------------------------ recovery

    @staticmethod
    def _session_engine(s: dict) -> str:
        cfg = s.get("config") or {}
        if isinstance(cfg, str):
            try:
                cfg = json.loads(cfg)
            except Exception:
                cfg = {}
        return str((cfg or {}).get("engine") or "")

    async def _v2_session_ids(self, states: list[dict]) -> set[str]:
        """session_id'ы V2-сессий среди automod_state строк.

        V1-контур НЕ управляет V2-правилами: V2 хранит свои runtime'ы в
        ``_v2_host`` (не в ``self.runtimes``), поэтому без этой проверки
        watchdog считает живые V2-правила сиротами и удаляет их
        посреди раунда (P0: правильные ответы оставались видимыми и не
        засчитывались)."""
        out: set[str] = set()
        for st in states:
            sid = str(st.get("session_id") or "")
            if not sid or sid in out:
                continue
            s = await quiz_time_store.get_session(sid)
            if s is not None and self._session_engine(s) == "quiz_time_v2":
                out.add(sid)
        return out

    def _live_v2_session_ids(self, sessions: list[dict]) -> set[str]:
        """session_id'ы ЖИВЫХ V2-сессий из quiz_sessions-строк.

        V2 gate держит slowmode=0 + ``slowmode_original`` на время
        вопроса — V1 watchdog не должен восстанавливать slowmode
        посреди живого V2-раунда. Мёртвые/завершённые V2-сессии
        с незакрытым обязательством V1 восстанавливает как общий
        fallback (recover_session мог не добежать)."""
        runtimes = getattr(getattr(self, "_v2_host", None),
                           "runtimes", None) or {}
        out: set[str] = set()
        for s in sessions:
            sid = str(s.get("id") or s.get("session_id") or "")
            if not sid or sid in out:
                continue
            if self._session_engine(s) != "quiz_time_v2":
                continue
            rt = runtimes.get(sid)
            if rt is not None and not getattr(rt, "stopped", True):
                out.add(sid)
        return out

    def _live_v2_runtime_ids(self) -> set[str]:
        """session_id'ы V2-runtime'ов, реально живых в памяти.

        V1 защищает от sweep только ЖИВЫЕ V2-сессии. V2-строки
        мёртвых сессий (crash/abort без рестарта) — бесхозные
        обязательства: их правила/overwrites/slowmode V1 добивает
        как обычные orphans, иначе они остались бы навсегда
        (guard_recovery не подключён к runtime-циклу)."""
        runtimes = getattr(getattr(self, "_v2_host", None),
                           "runtimes", None) or {}
        return {sid for sid, rt in runtimes.items()
                if not getattr(rt, "stopped", False)}

    async def _recover_on_start(self) -> None:
        try:
            # Recovery includes Discord-bound cleanup (restrictions/AutoMod).
            # cog_load runs before gateway READY; wait for guild/channel
            # caches before touching recovered session state.
            await self.bot.wait_until_ready()
            sessions = await quiz_time_store.list_unfinished_sessions()
            # Quiz Time V2 делит quiz_sessions (config.engine marker),
            # но имеет собственный fail-closed reconciliation:
            # recover_session помечает in-flight playback failed,
            # отменяет незавершённые rounds и идемпотентно
            # финализирует finished-сессии. Выполняется и при
            # выключенном feature flag — чистая DB-бухгалтерия без
            # публикаций, обязательное условие безопасного rollback.
            v2_sessions: dict[str, dict] = {}
            for s in sessions:
                if self._session_engine(s) == "quiz_time_v2":
                    v2_sessions[str(s["id"])] = s
            for s in sessions:
                sid = str(s["id"])
                if sid in v2_sessions:
                    continue
                logger.warning("quiz recovery: unfinished session %s guild=%s",
                               s["id"], s["guild_id"])
                await self._emergency_cleanup(int(s["guild_id"]),
                                              int(s["channel_id"]))
                await quiz_time_store.update_session(
                    sid, state="cancelled",
                    finished_at=datetime.now(UTC))
            # Незавершённая финализация: finished без finalized_at —
            # доводим идемпотентно (rewards по grant_key, stats атомарно
            # по stats_applied). V2-сессии финализирует recover_session.
            for s in await quiz_time_store.sessions_needing_finalize():
                sid = str(s["id"])
                if self._session_engine(s) == "quiz_time_v2":
                    v2_sessions.setdefault(sid, s)
                    continue
                logger.warning(
                    "quiz recovery: unfinished finalization %s",
                    s["id"])
                rt = Runtime(
                    session_id=sid,
                    guild_id=int(s["guild_id"]),
                    channel_id=int(s["channel_id"]),
                    state=str(s.get("state") or "finished"))
                await self._finalize_session(rt, cancelled=False)
            if v2_sessions:
                from services.quiz_time.v2 import session as _v2s
                for sid, s in v2_sessions.items():
                    logger.warning("qt2 v2 recovery: session %s", sid)
                    try:
                        rep = await _v2s.recover_session(sid)
                        logger.warning("qt2 v2 recovery report %s -> %s",
                                       sid, rep)
                    except Exception:
                        logger.exception("qt2 v2 recovery failed %s", sid)
                    try:
                        await self._emergency_cleanup(
                            int(s["guild_id"]), int(s["channel_id"]))
                    except Exception:
                        # Ошибка cleanup одной сессии не должна прерывать
                        # recovery остальных V2-сессий.
                        logger.exception(
                            "qt2 v2 recovery cleanup failed %s", sid)
        except Exception:
            logger.exception("quiz recovery failed")

    async def _emergency_cleanup(self, guild_id: int,
                                 channel_id: int | None) -> dict[str, Any]:
        stats: dict[str, Any] = {}
        # Release all pending restrictions for guild sessions.
        try:
            rows = await quiz_time_store.pending_release_restrictions()
            guild_rows = [r for r in rows if int(r["guild_id"]) == guild_id]
            # V2-ownership: V1 emergency cleanup не снимает overwrites
            # ЖИВЫХ V2-сессий (round-scoped release делает V2 gate).
            # Строки мёртвых V2-сессий — бесхозные обязательства,
            # V1 закрывает их как orphan fallback.
            v2_r_sids = (await self._v2_session_ids(
                [{"session_id": r.get("session_id")} for r in guild_rows])
                & self._live_v2_runtime_ids())
            guild_rows = [r for r in guild_rows
                          if str(r.get("session_id") or "")
                          not in v2_r_sids]
            stats["restrictions"] = len(guild_rows)
            if channel_id:
                channel = await self._channel(guild_id, channel_id)
                if channel is not None:
                    mgr = qm_restrictions.RestrictionManager(channel)
                    for row in guild_rows:
                        if int(row["channel_id"]) == channel_id:
                            await mgr.release_one(row)
        except Exception as e:
            stats["restrictions_error"] = str(e)[:200]
        # Delete active automod rules for guild (active + creating).
        try:
            async with self._automod_lock:
                states = await quiz_time_store.active_automod_states(guild_id)
                states += await quiz_time_store.creating_automod_states(
                    older_than_seconds=0, guild_id=guild_id)
                # V2-правилами ЖИВЫХ сессий управляет V2 gate —
                # emergency cleanup одного контура не должен сносить
                # чужие live-правила. Правила мёртвых V2-сессий —
                # бесхозные: снимаем как orphan fallback.
                v2_sids = (await self._v2_session_ids(states)
                           & self._live_v2_runtime_ids())
                stats["automod"] = len(states)
                for st in states:
                    if str(st.get("session_id") or "") in v2_sids:
                        continue
                    rid = st.get("rule_id")
                    res = "error"
                    if rid and channel_id:
                        channel = await self._channel(guild_id, channel_id)
                        if channel is not None:
                            res = await self._delete_automod_rule(
                                channel, int(rid))
                    elif not rid:
                        # create-intent без rule_id: правила может не быть,
                        # но если оно появилось позже — sweep по имени
                        # добьёт его; строку закрываем.
                        res = "deleted"
                    if res in {"deleted", "notfound"}:
                        await quiz_time_store.update_automod_state(
                            int(st["id"]), status="deleted")
                    else:
                        stats["automod_pending"] = (
                            stats.get("automod_pending", 0) + 1)
        except Exception as e:
            stats["automod_error"] = str(e)[:200]
        # Slowmode restore: обязательства ищем по ВСЕМ сессиям гильдии
        # независимо от terminal state — finished/failed не должны
        # терять незавершённое восстановление.
        try:
            sessions = await quiz_time_store.sessions_with_slowmode_original(
                guild_id)
            live_v2 = self._live_v2_session_ids(sessions)
            sessions = [s for s in sessions
                        if str(s.get("id") or "") not in live_v2]
            stats["slowmode_pending"] = len(sessions)
            for s in sessions:
                orig = s.get("slowmode_original")
                if orig is None:
                    continue
                ch = await self._channel(guild_id, int(s["channel_id"]))
                if ch is not None and await qm_restrictions.restore_slowmode(
                        ch, int(orig)):
                    await quiz_time_store.update_session(
                        str(s["id"]), slowmode_original=None)
        except Exception as e:
            stats["slowmode_error"] = str(e)[:200]
        # Session permission overwrites (V2 threads/voice denies):
        # обязательства мёртвых сессий — бесхозные, восстанавливаем
        # по snapshot; живые V2-сессии пропускаем.
        try:
            from services.quiz_time.v2 import channel_perms as _cp
            perm_sessions = await quiz_time_store \
                .sessions_with_channel_overwrites(guild_id)
            live_v2p = self._live_v2_session_ids(perm_sessions)
            perm_sessions = [s for s in perm_sessions
                             if str(s.get("id") or "") not in live_v2p]
            stats["perms_pending"] = len(perm_sessions)
            for s in perm_sessions:
                ch = await self._channel(guild_id, int(s["channel_id"]))
                if ch is None:
                    continue
                await _cp.restore_session_permissions(ch, s)
        except Exception as e:
            stats["perms_error"] = str(e)[:200]
        return stats

    async def _watchdog_loop(self) -> None:
        # This watchdog may release Discord channel restrictions and delete
        # orphaned AutoMod rules. cog_load runs before gateway READY, so wait
        # for guild/channel caches before the first reconciliation pass.
        await self.bot.wait_until_ready()
        while True:
            try:
                await asyncio.sleep(60)
                rows = await quiz_time_store.overdue_restrictions(200)
                for row in rows:
                    guild_id = int(row["guild_id"])
                    channel_id = int(row["channel_id"])
                    channel = await self._channel(guild_id, channel_id)
                    if channel is None:
                        continue
                    mgr = qm_restrictions.RestrictionManager(channel)
                    await mgr.release_one(row)
                # AutoMod reconcile: правила-сироты/устаревших раундов
                # удаляем, чтобы не было окна утечки или зависшего правила.
                # Сериализовано с create/delete/edit правил.
                async with self._automod_lock:
                    try:
                        states = await quiz_time_store.active_automod_states()
                        creating = await quiz_time_store.creating_automod_states(
                            older_than_seconds=0)
                        # V2-сессии обслуживает собственный gate —
                        # V1 не имеет их runtime'ов и не должен трогать
                        # их правила/ledger-строки. Защищаем только
                        # ЖИВЫЕ V2-runtime'ы: строки мёртвых V2-сессий
                        # (crash без рестарта) — бесхозные orphan
                        # obligations, иначе они утекли бы навсегда.
                        v2_sids = (await self._v2_session_ids(
                            states + creating)
                            & self._live_v2_runtime_ids())
                        # Зависшие create-intent'ы: сессия не жива —
                        # помечаем failed (правило при наличии снимет sweep).
                        for st in creating:
                            sid = str(st.get("session_id") or "")
                            if sid in v2_sids:
                                continue
                            rt = self.runtimes.get(sid)
                            if rt is not None and rt.state in {
                                    "preparing", "question_open",
                                    "closing", "cleanup", "intermission",
                                    "paused"}:
                                continue
                            if st.get("created_at") and \
                                    (datetime.now(UTC) - st["created_at"]
                                     ).total_seconds() > 600:
                                await quiz_time_store.update_automod_state(
                                    int(st["id"]), status="failed")
                        for st in states:
                            sid = str(st.get("session_id") or "")
                            if sid in v2_sids:
                                continue
                            rt = self.runtimes.get(sid)
                            # Правило живой сессии в активной фазе (включая
                            # PREPARING, где rt.current ещё не установлен) —
                            # не трогаем.
                            if rt is not None and rt.state in {
                                    "preparing", "question_open",
                                    "closing", "cleanup", "intermission",
                                    "paused"}:
                                continue
                            gid = int(st["guild_id"])
                            cid = int(st["channel_id"])
                            ch = await self._channel(gid, cid)
                            rid = st.get("rule_id")
                            res = "error"
                            if rid and ch is not None:
                                res = await self._delete_automod_rule(
                                    ch, int(rid))
                            if res in {"deleted", "notfound"}:
                                await quiz_time_store.update_automod_state(
                                    int(st["id"]), status="deleted")
                        # Crash-window sweep: правила QuizTime-*, которых
                        # нет в ledger (падение между create intent и
                        # сохранением rule_id), удаляем по имени +
                        # проверке creator_id бота. keep = правила живых
                        # сессий.
                        keep: dict[int, set[int]] = {}
                        for rt in self.runtimes.values():
                            if rt.state in {"finished", "cancelled",
                                            "failed"}:
                                continue
                            ids = set()
                            if rt.current is not None \
                                    and rt.current.automod_rule_id:
                                ids.add(int(rt.current.automod_rule_id))
                            if rt.opening is not None \
                                    and rt.opening.automod_rule_id:
                                ids.add(int(rt.opening.automod_rule_id))
                            keep.setdefault(rt.guild_id, set()).update(ids)
                        for st in states + creating:
                            sid = str(st.get("session_id") or "")
                            rt = self.runtimes.get(sid)
                            if rt is not None and rt.state in {
                                    "preparing", "question_open",
                                    "closing", "cleanup", "intermission",
                                    "paused"} and st.get("rule_id"):
                                keep.setdefault(
                                    int(st["guild_id"]), set()).add(
                                        int(st["rule_id"]))
                        # Guilds со stale creating-строками без runtime
                        # тоже попадают в sweep — create intent без
                        # сохранённого rule_id после рестарта.
                        guild_ids = set(keep) | {
                            int(s["guild_id"]) for s in states + creating}
                        bot_id = getattr(
                            getattr(self.bot, "user", None), "id", None)
                        for gid in guild_ids:
                            guild = self.bot.get_guild(gid)
                            if guild is None:
                                continue
                            try:
                                rules = await guild.fetch_automod_rules()
                            except Exception:
                                logger.exception(
                                    "quiz automod rule list failed guild=%s",
                                    gid)
                                continue
                            kept = keep.get(gid, set())
                            for rule in rules:
                                if not str(rule.name).startswith(
                                        "QuizTime-"):
                                    continue
                                if rule.id in kept:
                                    continue
                                # Ownership: правило должно быть создано
                                # этим ботом — чужие QuizTime-* не трогаем.
                                creator = getattr(rule, "creator_id", None)
                                if (bot_id is not None
                                        and creator is not None
                                        and int(creator) != int(bot_id)):
                                    continue
                                try:
                                    await rule.delete(
                                        reason="Quiz Time orphan sweep")
                                except discord.NotFound:
                                    pass
                                except Exception:
                                    logger.exception(
                                        "quiz orphan rule delete failed %s",
                                        rule.id)
                    except Exception:
                        logger.exception("quiz automod reconcile failed")
                # Slowmode recovery: незавершённые обязательства по ВСЕМ
                # сессиям независимо от terminal state. Изменения
                # модераторов не перезаписываем.
                try:
                    slow_sessions = await quiz_time_store.sessions_with_slowmode_original()
                    live_v2 = self._live_v2_session_ids(slow_sessions)
                    for s in slow_sessions:
                        if str(s.get("id") or "") in live_v2:
                            continue
                        orig = s.get("slowmode_original")
                        if orig is None:
                            continue
                        ch = await self._channel(int(s["guild_id"]),
                                                 int(s["channel_id"]))
                        if ch is None:
                            continue
                        cur = int(getattr(ch, "slowmode_delay", 0) or 0)
                        if cur == int(orig):
                            # Уже восстановлено — просто закрываем флаг.
                            await quiz_time_store.update_session(
                                str(s["id"]), slowmode_original=None)
                        elif cur == 0:
                            if await qm_restrictions.restore_slowmode(
                                    ch, int(orig)):
                                await quiz_time_store.update_session(
                                    str(s["id"]), slowmode_original=None)
                        else:
                            # slowmode изменён модератором — не трогаем,
                            # обязательство закрываем с warning.
                            logger.warning(
                                "quiz slowmode conflict session=%s "
                                "current=%s original=%s",
                                s["id"], cur, orig)
                            await quiz_time_store.update_session(
                                str(s["id"]), slowmode_original=None)
                except Exception:
                    logger.exception("quiz slowmode watchdog failed")
                # Session permission-overwrite recovery: обязательства
                # мёртвых V2-сессий (crash/restart). Живые сессии
                # восстанавливают сами в engine finally.
                try:
                    from services.quiz_time.v2 import channel_perms as _cp
                    perm_sessions = await quiz_time_store \
                        .sessions_with_channel_overwrites()
                    live_v2p = self._live_v2_session_ids(perm_sessions)
                    for s in perm_sessions:
                        if str(s.get("id") or "") in live_v2p:
                            continue
                        ch = await self._channel(int(s["guild_id"]),
                                                 int(s["channel_id"]))
                        if ch is None:
                            continue
                        res = await _cp.restore_session_permissions(
                            ch, s)
                        if res in {"restored", "already", "none"}:
                            logger.info(
                                "quiz perms watchdog session=%s -> %s",
                                s.get("id"), res)
                except Exception:
                    logger.exception("quiz perms watchdog failed")
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("quiz watchdog failed")

    async def _reward_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(30)
                rows = await quiz_time_store.pending_rewards(50)
                for row in rows:
                    await self._process_reward(row)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("quiz reward loop failed")

    async def _process_reward(self, row: dict[str, Any]) -> None:
        grant_key = row["grant_key"]
        claimed = await quiz_time_store.claim_reward(grant_key)
        if not claimed:
            return
        try:
            amount = int(claimed["amount"])
            if amount > 0:
                await user_balance_store.add_balance_once(
                    int(claimed["guild_id"]), int(claimed["user_id"]),
                    amount, grant_key)
            await quiz_time_store.complete_reward(
                grant_key, attempts=int(claimed.get("attempts") or 0))
        except Exception as e:
            await quiz_time_store.fail_reward(
                grant_key, int(claimed.get("attempts") or 0),
                str(e)[:300], delay_seconds=60)


async def setup(bot: TournamentBot) -> None:
    await bot.add_cog(QuizTimeCog(bot))
