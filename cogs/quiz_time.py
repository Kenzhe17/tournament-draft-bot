# ruff: noqa: BLE001, S110, S112
"""r!z3 QUIZ TIME 1.0 — Discord cog.

Owner-only управление SIQ-пакетами и Quiz Time сессиями; публичные
команды top/stats/history. Ответы обычных игроков скрываются Discord
AutoMod (block_message + neutral custom_message), администраторы —
через on_message без публичного подтверждения.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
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
from services.quiz_time import restrictions as qm_restrictions
from services.quiz_time.siq import SiqImportError, import_siq
from storage.quiz_time_store import quiz_time_store
from storage.user_balance_store import user_balance_store

if TYPE_CHECKING:
    from bot import TournamentBot

logger = logging.getLogger(__name__)

QUIZ_MEDIA_ROOT = DATA_DIR / "quiz_media"
QUIZ_PACKS_ROOT = DATA_DIR / "quiz_packs"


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


def _clip(text: str, limit: int = 3800) -> str:
    text = str(text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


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


class QuizTimeCog(commands.GroupCog, group_name="quiz",
                   group_description="r!z3 QUIZ TIME"):
    def __init__(self, bot: TournamentBot) -> None:
        self.bot = bot
        self.runtimes: dict[str, Runtime] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._watchdog_task: asyncio.Task | None = None
        self._reward_task: asyncio.Task | None = None

    async def cog_load(self) -> None:
        self._watchdog_task = asyncio.create_task(self._watchdog_loop())
        self._reward_task = asyncio.create_task(self._reward_loop())
        asyncio.create_task(self._recover_on_start())

    async def cog_unload(self) -> None:
        for t in (self._watchdog_task, self._reward_task):
            if t:
                t.cancel()
        for rt in list(self.runtimes.values()):
            rt.stop_event.set()
            rt.pause_event.set()
            if rt.task:
                rt.task.cancel()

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
                except discord.Forbidden:
                    logger.warning(
                        "quiz automod: cannot list %s archived threads "
                        "under channel %s (missing manage_threads?)",
                        "private" if private else "public", channel.id)
                except Exception:
                    logger.exception(
                        "quiz automod: archived_threads enumeration failed")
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

    @app_commands.command(name="import", description="Импортировать .siq пакет")
    @is_bot_owner()
    @app_commands.describe(file="SIGame .siq файл (v4/v5)")
    async def quiz_import(self, interaction: discord.Interaction,
                          file: discord.Attachment) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not file.filename.lower().endswith(".siq"):
            await interaction.followup.send("Нужен файл .siq", ephemeral=True)
            return
        try:
            data = await file.read()
        except Exception as e:
            await interaction.followup.send(f"Не удалось прочитать файл: {e}",
                                            ephemeral=True)
            return
        try:
            pack = import_siq(data)
        except SiqImportError as e:
            await interaction.followup.send(f"Ошибка импорта: {e}",
                                            ephemeral=True)
            return
        except Exception as e:
            logger.exception("siq import failed")
            await interaction.followup.send(f"Ошибка импорта: {e}",
                                            ephemeral=True)
            return

        sha = pack.zip_sha256
        pack_dir = QUIZ_PACKS_ROOT / sha[:16]
        media_dir = QUIZ_MEDIA_ROOT / sha[:16]
        try:
            pack_dir.mkdir(parents=True, exist_ok=True)
            media_dir.mkdir(parents=True, exist_ok=True)
            zip_path = pack_dir / f"{_safe_filename(pack.name)}.siq"
            zip_path.write_bytes(data)
            for rel, blob in pack.media_files.items():
                target = media_dir / Path(rel)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(blob)
        except Exception as e:
            await interaction.followup.send(f"Не удалось сохранить пакет: {e}",
                                            ephemeral=True)
            return

        try:
            pack_id = await quiz_time_store.import_pack(
                pack, guild_id=interaction.guild_id,
                zip_path=str(zip_path), media_dir=str(media_dir))
        except Exception as e:
            logger.exception("quiz pack store failed")
            await interaction.followup.send(f"Ошибка сохранения в БД: {e}",
                                            ephemeral=True)
            return

        active = sum(1 for q in pack.questions if q.status == "active")
        excluded = len(pack.questions) - active
        await interaction.followup.send(
            f"Пакет импортирован: **{pack.name}** (v{pack.version})\n"
            f"ID: `{pack_id}` · вопросов: {len(pack.questions)} "
            f"(активных {active}, исключено {excluded})\n"
            f"Медиа файлов: {len(pack.media_files)}\n"
            f"Статус: `imported` — одобрите через /quiz approve",
            ephemeral=True)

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
        for p in packs[:20]:
            lines.append(
                f"`{p['id']}` **{p['name']}** v{p['version']} "
                f"[{p['status']}] вопросов: {p.get('active_questions',0)}/"
                f"{p.get('total_questions',0)}")
        await interaction.followup.send("\n".join(lines), ephemeral=True)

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

    # ------------------------------------------------------------ session

    @app_commands.command(name="start", description="Запустить Quiz Time")
    @is_bot_owner()
    @app_commands.describe(
        packs="ID пакетов через запятую или 'approved'",
        topics="Темы через запятую (необязательно)",
        count="Количество вопросов (default 30)",
        duration="Время на вопрос, сек (default 30)",
        pause="Пауза между вопросами, сек (10-15, default 15)",
        prize="Призовой фонд в монетах (0 = без наград)",
        channel="Канал проведения (default — текущий)",
    )
    async def quiz_start(self, interaction: discord.Interaction,
                         packs: str = "approved",
                         topics: str = "",
                         count: int = 30,
                         duration: int = 30,
                         pause: int = 15,
                         prize: int = 0,
                         channel: discord.TextChannel | None = None) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("Только на сервере.",
                                                    ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self._lock(interaction.guild_id):
            existing = self._runtime_for_guild(interaction.guild_id)
            if existing is not None:
                await interaction.followup.send(
                    f"Quiz Time уже идёт (session `{existing.session_id[:8]}`).",
                    ephemeral=True)
                return
            db_session = await quiz_time_store.active_session_for_guild(
                interaction.guild_id)
            if db_session is not None:
                await interaction.followup.send(
                    "В БД есть незавершённая сессия — выполните "
                    "/quiz emergency_unlock или /quiz stop.", ephemeral=True)
                return

            pack_ids = await self._resolve_pack_ids(interaction.guild_id, packs)
            if pack_ids is None:
                await interaction.followup.send(
                    "Не удалось разрешить пакеты. Используйте 'approved' или ID.",
                    ephemeral=True)
                return
            if not pack_ids:
                await interaction.followup.send("Нет одобренных пакетов.",
                                                ephemeral=True)
                return

            topic_list = [t.strip() for t in topics.split(",") if t.strip()]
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
            await quiz_time_store.create_session(
                session_id=session_id, guild_id=guild.id,
                channel_id=target_channel.id, owner_id=interaction.user.id,
                config=config, pack_ids=pack_ids, topic_filter=topic_list,
                question_count=len(selected), prize_pool=max(0, prize))

            rt = Runtime(session_id=session_id, guild_id=guild.id,
                         channel_id=target_channel.id)
            rt.pause_event.set()
            rt.started_monotonic = time.monotonic()
            self.runtimes[session_id] = rt
            rt.task = asyncio.create_task(self._run_session(rt))

        await interaction.followup.send(
            f"Quiz Time запущен: **{len(selected)} вопросов**, "
            f"{duration}с/вопрос, призовой фонд `{max(0, prize)}`. "
            f"Канал: <#{target_channel.id}>", ephemeral=True)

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

    @app_commands.command(name="pause", description="Пауза Quiz Time")
    @is_bot_owner()
    async def quiz_pause(self, interaction: discord.Interaction) -> None:
        rt = self._runtime_for_guild(interaction.guild_id)
        if rt is None:
            await interaction.response.send_message("Нет активной игры.",
                                                    ephemeral=True)
            return
        rt.pause_event.clear()
        await self._set_state(rt, "paused")
        await self._cleanup_round(rt, publish_result=False)
        await interaction.response.send_message("Quiz Time на паузе.",
                                                ephemeral=True)

    @app_commands.command(name="resume", description="Продолжить Quiz Time")
    @is_bot_owner()
    async def quiz_resume(self, interaction: discord.Interaction) -> None:
        rt = self._runtime_for_guild(interaction.guild_id)
        if rt is None:
            await interaction.response.send_message("Нет активной игры.",
                                                    ephemeral=True)
            return
        rt.pause_event.set()
        await self._set_state(rt, "preparing")
        await interaction.response.send_message("Quiz Time продолжается.",
                                                ephemeral=True)

    @app_commands.command(name="skip", description="Пропустить текущий вопрос")
    @is_bot_owner()
    async def quiz_skip(self, interaction: discord.Interaction) -> None:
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
        rt = self._runtime_for_guild(interaction.guild_id)
        if rt is None or rt.current is None:
            await interaction.response.send_message("Нет активного вопроса.",
                                                    ephemeral=True)
            return
        await quiz_time_store.annul_round(rt.current.round_id)
        if rt.current is not None:
            rt.current.deadline_at = time.time()
            rt.current.closed = True
        await self._cleanup_round(rt, publish_result=False)
        # _close_round пропустится (closed=True) — проводим state machine
        # до intermission вручную, иначе следующий вопрос не стартует.
        for st in ("question_closing", "cleanup", "result", "intermission"):
            await self._set_state(rt, st)
        await interaction.response.send_message(
            "Вопрос аннулирован, очки не начисляются.", ephemeral=True)

    @app_commands.command(name="stop", description="Завершить Quiz Time")
    @is_bot_owner()
    async def quiz_stop(self, interaction: discord.Interaction) -> None:
        rt = self._runtime_for_guild(interaction.guild_id)
        if rt is None:
            await interaction.response.send_message("Нет активной игры.",
                                                    ephemeral=True)
            return
        rt.stop_event.set()
        rt.pause_event.set()
        await self._set_state(rt, "finished")
        await self._cleanup_round(rt, publish_result=False)
        await self._finalize_session(rt, cancelled=False)
        await interaction.response.send_message("Quiz Time завершён.",
                                                ephemeral=True)

    @app_commands.command(name="emergency_unlock", description="Аварийная очистка канала")
    @is_bot_owner()
    @app_commands.describe(channel="Канал (default — текущий)")
    async def quiz_emergency_unlock(self, interaction: discord.Interaction,
                                    channel: discord.TextChannel | None = None
                                    ) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        target = channel or interaction.channel
        stats = await self._emergency_cleanup(interaction.guild_id,
                                              target.id if target else None)
        await interaction.followup.send(
            f"Очистка выполнена: {stats}", ephemeral=True)

    @app_commands.command(name="config", description="Текущая конфигурация Quiz Time")
    @is_bot_owner()
    async def quiz_config(self, interaction: discord.Interaction) -> None:
        rt = self._runtime_for_guild(interaction.guild_id)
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
            config = dict(session.get("config") or {}) if session else {}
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
                await self._close_round(rt, channel, rnd)
                rt.current = None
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
        except Exception:
            logger.exception("quiz session failed %s", rt.session_id)
            try:
                await self._set_state(rt, "failed")
                await self._cleanup_round(rt, publish_result=False)
            except Exception:
                pass
        finally:
            self.runtimes.pop(rt.session_id, None)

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
            exempt_channels=exempt,
            reason="Quiz Time answer filter",
        )
        try:
            state_id = await quiz_time_store.upsert_automod_state(
                session_id=rt.session_id, round_id=round_id,
                guild_id=rt.guild_id, channel_id=channel.id,
                rule_id=rule.id, generation=generation,
                patterns=patterns, status="active")
            await quiz_time_store.update_round(
                round_id, automod_rule_id=rule.id,
                automod_generation=generation)
        except Exception:
            # Без ledger-записи правило стало бы «сиротой» — удаляем сразу.
            try:
                await rule.delete(reason="Quiz Time state persist failed")
            except Exception:
                pass
            raise

        if rt.stop_event.is_set():
            try:
                await rule.delete(reason="Quiz Time stopped during setup")
            except Exception:
                pass
            await quiz_time_store.update_automod_state(state_id, status="failed")
            raise RuntimeError("stopped")

        # Slowmode 0 during question.
        original_slowmode = await qm_restrictions.apply_slowmode_zero(channel)
        if original_slowmode is None:
            await rule.delete(reason="Quiz Time slowmode failed")
            await quiz_time_store.update_automod_state(state_id, status="failed")
            raise RuntimeError("slowmode_failed")
        session = await quiz_time_store.get_session(rt.session_id)
        if session and session.get("slowmode_original") is None:
            await quiz_time_store.update_session(
                rt.session_id, slowmode_original=original_slowmode)

        opened = time.time()
        deadline = opened + duration
        await quiz_time_store.update_round(
            round_id, state="question_open", opened_at=datetime.now(UTC),
            deadline_at=datetime.fromtimestamp(deadline, tz=UTC))

        if rt.stop_event.is_set():
            await self._cleanup_round(rt, publish_result=False)
            raise RuntimeError("stopped")

        media_files, media_items = await self._question_media(question)
        media_names = [name for name, _ in media_files]
        try:
            msg = await channel.send(
                view=_question_view(question, seq, total_questions,
                                    duration, deadline, media_names,
                                    media_items=media_items),
                files=[f for _, f in media_files] or None,
                allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            # Fail closed: вопрос не опубликован — правило и slowmode
            # снимаем, состояние остаётся preparing для следующего.
            await self._cleanup_round(rt, publish_result=False)
            raise
        # Публикация успешна — фиксируем показ и открываем вопрос.
        await quiz_time_store.mark_question_shown(
            int(question["id"]), rt.session_id, round_id)
        await self._set_state(rt, "question_open")
        rnd = RuntimeRound(
            round_id=round_id, seq=seq, question=question,
            opened_at=opened, deadline_at=deadline,
            automod_rule_id=rule.id, automod_state_id=state_id,
            question_message=msg, answer_patterns=answer_patterns,
            last_reminder_at=opened)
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
                           rnd: RuntimeRound) -> None:
        if rnd.closed:
            return
        rnd.closed = True
        await quiz_time_store.update_round(rnd.round_id, state="closing",
                                           closed_at=datetime.now(UTC))
        await self._set_state(rt, "question_closing")

        # Flush pending notifications.
        if rt.notify_task:
            rt.notify_task.cancel()
        await self._flush_notifications(rt, channel)

        # Answers that arrived before deadline are already recorded;
        # give in-flight events a short grace period.
        await asyncio.sleep(0.5)

        answers = await quiz_time_store.answers_for_round(rnd.round_id)
        question = rnd.question
        try:
            result_msg = await channel.send(
                view=_result_view(question, answers),
                allowed_mentions=discord.AllowedMentions.none())
            rnd.result_message = result_msg
            await quiz_time_store.update_round(
                rnd.round_id, state="result", result_message_id=result_msg.id)
        except Exception:
            logger.exception("quiz result send failed")

        await self._set_state(rt, "cleanup")
        await self._cleanup_round(rt, publish_result=False)
        await self._set_state(rt, "result")

        # Leaderboard every N questions.
        session = await quiz_time_store.get_session(rt.session_id)
        cfg = dict(session.get("config") or {}) if session else {}
        every = int(cfg.get("leaderboard_every") or 5)
        if rnd.seq % every == 0:
            await self._publish_leaderboard(rt, channel)

        await self._set_state(rt, "intermission")

    async def _cleanup_round(self, rt: Runtime, publish_result: bool = False
                             ) -> None:
        """Release restrictions, delete AutoMod rule, restore slowmode.

        Serialized per session so a manual stop/pause cannot race the normal
        round-close cleanup into double slowmode restores or orphaned rules.
        """
        async with rt.cleanup_lock:
            channel = await self._channel(rt.guild_id, rt.channel_id)
            if channel is None:
                return
            # Restrictions
            try:
                mgr = qm_restrictions.RestrictionManager(channel)
                await mgr.release_all(session_id=rt.session_id)
            except Exception:
                logger.exception("quiz restriction cleanup failed")
            # AutoMod
            try:
                states = await quiz_time_store.active_automod_states(
                    rt.guild_id)
                for st in states:
                    if str(st.get("session_id") or "") != rt.session_id:
                        continue
                    rid = st.get("rule_id")
                    if rid:
                        try:
                            rule = await channel.guild.fetch_automod_rule(
                                int(rid))
                            await rule.delete(reason="Quiz Time cleanup")
                        except Exception:
                            pass
                    await quiz_time_store.update_automod_state(
                        int(st["id"]), status="deleted")
            except Exception:
                logger.exception("quiz automod cleanup failed")
            # Slowmode restore
            session = await quiz_time_store.get_session(rt.session_id)
            orig = session.get("slowmode_original") if session else None
            if orig is not None:
                await qm_restrictions.restore_slowmode(channel, int(orig))
                await quiz_time_store.update_session(
                    rt.session_id, slowmode_original=None)
            # Reminder cleanup — чистим по всем раундам сессии, а не только
            # по текущему, чтобы старое напоминание не осталось в новом раунде.
            for r in rt.rounds:
                if r.reminder_message:
                    try:
                        await r.reminder_message.delete()
                    except Exception:
                        pass
                    r.reminder_message = None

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
        rows = await quiz_time_store.session_scores(rt.session_id)
        channel = await self._channel(rt.guild_id, rt.channel_id)
        prize = 0
        session = await quiz_time_store.get_session(rt.session_id)
        if session:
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
        # Update player stats once per user.
        for r in rows:
            await quiz_time_store.upsert_player_stats(
                rt.guild_id, int(r["user_id"]),
                delta_score=int(r["total_score"]),
                correct=int(r["correct_count"]),
                elapsed_ms=int(r.get("total_time_ms") or 0),
                is_first_correct=False)
        await quiz_time_store.update_session(
            rt.session_id, state="finished",
            finished_at=datetime.now(UTC))

    # ------------------------------------------------------------ automod/messages

    @commands.Cog.listener()
    async def on_automod_action(self, action: discord.AutoModAction) -> None:
        try:
            rt = self._runtime_for_guild(int(action.guild_id))
            if rt is None or rt.current is None:
                return
            rnd = rt.current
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
                source="automod", received_at=time.time())
            if matched:
                await self._queue_notification(rt, matched)
        except Exception:
            logger.exception("quiz on_automod_action failed")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        try:
            if message.author.bot or message.guild is None:
                return
            rt = self._runtime_for_guild(message.guild.id)
            if rt is None or rt.current is None:
                return
            rnd = rt.current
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
                source="admin", received_at=time.time())
            # No public notification for admins.
        except Exception:
            logger.exception("quiz on_message failed")

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message,
                              after: discord.Message) -> None:
        # Edits are not new answers — explicitly ignored.
        return

    async def _try_record_answer(self, rt: Runtime, rnd: RuntimeRound,
                                 user_id: int, content: str,
                                 source: str, received_at: float
                                 ) -> dict[str, Any] | None:
        # Round fencing: не принимаем события после закрытия/дедлайна.
        if rnd.closed or time.time() > rnd.deadline_at:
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
        elapsed_ms = max(0, int((received_at - rnd.opened_at) * 1000))
        duration_ms = int((rnd.deadline_at - rnd.opened_at) * 1000)
        score = qm_engine.score_for_elapsed(
            elapsed_ms=elapsed_ms, duration_ms=duration_ms,
            max_score=1000, min_score=100)
        row = await quiz_time_store.record_answer(
            session_id=rt.session_id, round_id=rnd.round_id,
            user_id=user_id, answer_source=source, score=score,
            elapsed_ms=elapsed_ms, matched_answer=matched)
        if row is None:
            return None  # duplicate
        # Restrict normal players after correct answer.
        if source == "automod":
            channel = await self._channel(rt.guild_id, rt.channel_id)
            if channel is not None and time.time() <= rnd.deadline_at:
                mgr = qm_restrictions.RestrictionManager(channel)
                await mgr.apply(
                    guild_id=rt.guild_id, user_id=user_id,
                    session_id=rt.session_id, round_id=rnd.round_id,
                    release_after=datetime.fromtimestamp(
                        rnd.deadline_at, tz=UTC))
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

    async def _recover_on_start(self) -> None:
        try:
            sessions = await quiz_time_store.list_unfinished_sessions()
            for s in sessions:
                logger.warning("quiz recovery: unfinished session %s guild=%s",
                               s["id"], s["guild_id"])
                await self._emergency_cleanup(int(s["guild_id"]),
                                              int(s["channel_id"]))
                await quiz_time_store.update_session(
                    str(s["id"]), state="cancelled",
                    finished_at=datetime.now(UTC))
        except Exception:
            logger.exception("quiz recovery failed")

    async def _emergency_cleanup(self, guild_id: int,
                                 channel_id: int | None) -> dict[str, Any]:
        stats: dict[str, Any] = {}
        # Release all pending restrictions for guild sessions.
        try:
            rows = await quiz_time_store.pending_release_restrictions()
            guild_rows = [r for r in rows if int(r["guild_id"]) == guild_id]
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
        # Delete active automod rules for guild.
        try:
            states = await quiz_time_store.active_automod_states(guild_id)
            stats["automod"] = len(states)
            for st in states:
                rid = st.get("rule_id")
                if rid and channel_id:
                    channel = await self._channel(guild_id, channel_id)
                    if channel is not None:
                        try:
                            rule = await channel.guild.fetch_automod_rule(int(rid))
                            await rule.delete(reason="Quiz Time emergency cleanup")
                        except Exception:
                            pass
                await quiz_time_store.update_automod_state(
                    int(st["id"]), status="deleted")
        except Exception as e:
            stats["automod_error"] = str(e)[:200]
        return stats

    async def _watchdog_loop(self) -> None:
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
                try:
                    states = await quiz_time_store.active_automod_states()
                    for st in states:
                        sid = str(st.get("session_id") or "")
                        rt = self.runtimes.get(sid)
                        cur = rt.current if rt else None
                        if (cur is not None
                                and cur.automod_rule_id == st.get("rule_id")):
                            continue
                        gid = int(st["guild_id"])
                        cid = int(st["channel_id"])
                        ch = await self._channel(gid, cid)
                        rid = st.get("rule_id")
                        if rid and ch is not None:
                            try:
                                rule = await ch.guild.fetch_automod_rule(
                                    int(rid))
                                await rule.delete(
                                    reason="Quiz Time watchdog reconcile")
                            except Exception:
                                pass
                        await quiz_time_store.update_automod_state(
                            int(st["id"]), status="deleted")
                except Exception:
                    logger.exception("quiz automod reconcile failed")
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
