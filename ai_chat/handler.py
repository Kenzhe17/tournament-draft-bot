"""Обработка Discord-сообщений для r!z3 AI."""

from __future__ import annotations

import logging
import random
import re
from collections import deque

import discord

from config import guild_allowed

from .config import AIChatConfig
from .personality import (
    SYSTEM_PROMPT,
    build_user_content,
    clean_response,
    detect_language,
)
from .provider import (
    AIProvider,
    AIProviderError,
    AIResponseError,
    AIUnavailableError,
    AIDailyLimitError,
)
from .rate_limiter import AcquireStatus, AIRateLimiter

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .memory_engine import MemoryEngine
    from .proactive import ProactiveEngine

logger = logging.getLogger(__name__)

_MEMBER_PICK_RE = re.compile(
    r"(кто|кого|участник|участника|случайн|подозрительн|подозрева|"
    r"выбери|назови|тролл|who|whom|anyone|someone|random|suspicious|"
    r"pick|choose|member|participant|roast|suspect|"
    r"\bkim\b|\bкім\b|таңда|таңдау|күмәнді)",
    re.IGNORECASE,
)

_FALLBACKS = {
    "ru": "Секунду, я сейчас немного притормозил.",
    "kk": "Бір секунд, қазір аздап баяулап жатырмын.",
    "en": "Give me a sec, I'm a bit lagging right now.",
}

_DAILY_LIMIT_MSGS = {
    "ru": "У меня на сегодня лимит ответов закончился — загляну после сброса.",
    "kk": "Бүгінгі жауап лимитім бітті — тазартудан кейін келемін.",
    "en": "I've hit my daily reply limit — I'll be back after the reset.",
}

_ANY_USER_MENTION_RE = re.compile(r"<@!?(\d+)>")

_MAX_MEMORY_USERS = 2000
_MEMORY_ENTRY_CHARS = 500


class AIChatHandler:
    """Активация по mention/reply, подготовка промпта и отправка ответа."""

    def __init__(
        self,
        bot: discord.Client,
        config: AIChatConfig,
        provider: AIProvider | None,
        limiter: AIRateLimiter,
        memory_engine: "MemoryEngine | None" = None,
        proactive: "ProactiveEngine | None" = None,
    ) -> None:
        self.bot = bot
        self.config = config
        self.provider = provider
        self.limiter = limiter
        self.memory = memory_engine
        self.proactive = proactive
        self._mention_patterns: dict[int, re.Pattern[str]] = {}
        self._last_candidate: dict[int, int] = {}
        self._memory: dict[
            tuple[int, int], deque[tuple[str, str]]
        ] = {}

    @property
    def is_active(self) -> bool:
        return bool(
            self.config.enabled and self.provider is not None
        )

    def _bot_id(self) -> int | None:
        user = getattr(self.bot, "user", None)
        return getattr(user, "id", None)

    def _mention_pattern(self, bot_id: int) -> re.Pattern[str]:
        pattern = self._mention_patterns.get(bot_id)
        if pattern is None:
            pattern = re.compile(rf"<@!?{re.escape(str(bot_id))}>")
            self._mention_patterns[bot_id] = pattern
        return pattern

    def _is_candidate_message(self, message: discord.Message) -> bool:
        if not self.is_active:
            return False
        if message.guild is None or message.author.bot or message.webhook_id:
            return False
        if not guild_allowed(message.guild.id):
            return False
        allowed_types = {discord.MessageType.default}
        reply_type = getattr(discord.MessageType, "reply", None)
        if reply_type is not None:
            allowed_types.add(reply_type)
        return getattr(message, "type", discord.MessageType.default) in allowed_types

    def _is_mention(self, message: discord.Message, bot_id: int) -> bool:
        mentions = getattr(message, "mentions", []) or []
        bot_user = getattr(self.bot, "user", None)
        if bot_user is not None and bot_user in mentions:
            return True
        return bool(
            self._mention_pattern(bot_id).search(message.content or "")
        )

    @staticmethod
    def _as_message(obj: object) -> object | None:
        if obj is None:
            return None
        if all(hasattr(obj, attr) for attr in ("id", "author", "content")):
            return obj
        return None

    async def _fetch_reference(
        self, message: discord.Message, reference: discord.MessageReference
    ) -> object | None:
        channel = getattr(message, "channel", None)
        message_id = getattr(reference, "message_id", None)
        if channel is None or message_id is None:
            return None
        try:
            fetched = await channel.fetch_message(message_id)
        except (discord.HTTPException, discord.NotFound):
            return None
        except Exception:
            logger.debug("AI reply reference fetch failed", exc_info=True)
            return None
        return self._as_message(fetched)

    async def _referenced_ai_message(
        self, message: discord.Message
    ) -> object | None:
        reference = getattr(message, "reference", None)
        bot_id = self._bot_id()
        if reference is None or bot_id is None:
            return None
        message_id = getattr(reference, "message_id", None)
        if message_id is None:
            return None
        ref_type = getattr(
            reference, "type", discord.MessageReferenceType.default
        )
        if ref_type == discord.MessageReferenceType.forward:
            return None

        referenced = self._as_message(getattr(reference, "resolved", None))
        if referenced is None:
            referenced = self._as_message(getattr(reference, "cached_message", None))
        if referenced is None:
            referenced = await self._fetch_reference(message, reference)
        if referenced is None:
            return None

        author = getattr(referenced, "author", None)
        if getattr(author, "id", None) == bot_id and getattr(
            author, "bot", False
        ):
            return referenced
        return None

    def _memory_for(
        self, key: tuple[int, int]
    ) -> deque[tuple[str, str]] | None:
        if self.config.memory_messages <= 0:
            return None
        memory = self._memory.get(key)
        if memory is None:
            if len(self._memory) >= _MAX_MEMORY_USERS:
                self._memory.pop(next(iter(self._memory)))
            memory = deque(maxlen=self.config.memory_messages)
            self._memory[key] = memory
        return memory

    def _remember(
        self, key: tuple[int, int], role: str, content: str
    ) -> None:
        memory = self._memory_for(key)
        if memory is None or not content:
            return
        memory.append((role, content[:_MEMORY_ENTRY_CHARS]))

    def _extract_text(self, content: str, bot_id: int) -> str:
        text = self._mention_pattern(bot_id).sub(" ", content or "")
        return re.sub(r"\s+", " ", text).strip()

    @staticmethod
    def _reply_context(referenced: object | None) -> str | None:
        if referenced is None:
            return None
        content = (getattr(referenced, "content", "") or "").strip()
        if not content:
            return "(previous AI message had no text)"
        return content[:700]

    def _might_pick_member(self, text: str) -> bool:
        return bool(_MEMBER_PICK_RE.search(text or ""))

    def _pick_random_member_id(
        self, guild: discord.Guild, requester_id: int
    ) -> int | None:
        bot_id = self._bot_id()
        members = [
            member
            for member in (getattr(guild, "members", []) or [])
            if not getattr(member, "bot", False)
            and getattr(member, "id", None) not in {requester_id, bot_id}
        ]
        if not members:
            return None
        rng = random.SystemRandom()
        choice = rng.choice(members)
        last = self._last_candidate.get(guild.id)
        if len(members) > 1 and getattr(choice, "id", None) == last:
            others = [m for m in members if getattr(m, "id", None) != last]
            choice = rng.choice(others)
        member_id = getattr(choice, "id", None)
        if member_id is not None:
            self._last_candidate[guild.id] = member_id
        return member_id

    def _allowed_user_ids(
        self,
        candidate_id: int | None,
        referenced: object | None = None,
    ) -> set[int]:
        ids: set[int] = set()
        if candidate_id is not None:
            ids.add(candidate_id)
        if referenced is not None:
            previous = getattr(referenced, "content", "") or ""
            ids.update(
                int(match.group(1))
                for match in _ANY_USER_MENTION_RE.finditer(previous)
            )
        return {int(user_id) for user_id in ids}

    def _neutral_text(self, source: str) -> str:
        lang = detect_language(source)
        return _FALLBACKS.get(lang, _FALLBACKS["ru"])

    def _daily_limit_text(self, source: str) -> str:
        lang = detect_language(source)
        return _DAILY_LIMIT_MSGS.get(lang, _DAILY_LIMIT_MSGS["ru"])

    async def _send_text(
        self,
        message: discord.Message,
        text: str,
        *,
        allowed_mentions: discord.AllowedMentions | None = None,
    ) -> None:
        try:
            await message.reply(
                text,
                mention_author=False,
                allowed_mentions=allowed_mentions
                or discord.AllowedMentions.none(),
            )
        except (discord.HTTPException, discord.Forbidden) as exc:
            logger.warning("AI Discord reply failed: %s", exc)
        except Exception:
            logger.exception("AI Discord reply failed unexpectedly")

    async def _send_error_reply(
        self, message: discord.Message, source_text: str
    ) -> str | None:
        if not self.config.error_replies:
            return None
        text = self._neutral_text(source_text)
        await self._send_text(message, text)
        return text

    def _should_send_provider_error(self, exc: AIProviderError) -> bool:
        # Rate limit/auth/bad request — конфигурационные или квотные
        # проблемы: молчим, чтобы не спамить чат. Временные сбои —
        # одна нейтральная реплика.
        return isinstance(exc, (AIUnavailableError, AIResponseError))

    async def handle_message(self, message: discord.Message) -> bool:
        """Обработать сообщение. True — сообщение было обращением к ИИ."""
        if not self._is_candidate_message(message):
            return False
        bot_id = self._bot_id()
        if bot_id is None:
            return False

        mentioned = self._is_mention(message, bot_id)
        referenced_ai = await self._referenced_ai_message(message)
        if not mentioned and referenced_ai is None:
            return False

        text = self._extract_text(message.content or "", bot_id)
        if len(text) > self.config.max_request_chars:
            text = text[: self.config.max_request_chars].rstrip()

        # Управление памятью («что помнишь», «забудь», opt-out) —
        # детерминированно, без вызова LLM.
        if self.memory is not None:
            try:
                privacy_reply = await self.memory.handle_privacy_intent(
                    message.guild.id,
                    message.author.id,
                    text,
                    display_name=str(
                        getattr(message.author, "display_name", "") or ""
                    ),
                )
            except Exception:
                logger.debug("AI memory privacy intent failed",
                             exc_info=True)
                privacy_reply = None
            if privacy_reply is not None:
                await self._send_text(message, privacy_reply)
                return True

        # «Не пиши мне первым» / «пиши мне первым» — настройка
        # инициативных обращений, без LLM.
        if self.proactive is not None:
            try:
                from .proactive import (
                    no_contact_reply, resume_reply,
                    ProactiveEngine as _PE,
                )
                if _PE.wants_no_contact(text):
                    await self.proactive.set_do_not_contact(
                        message.guild.id, message.author.id, True
                    )
                    lang = detect_language(text or "")
                    await self._send_text(
                        message, no_contact_reply(lang)
                    )
                    return True
                if _PE.resume_contact(text):
                    await self.proactive.set_do_not_contact(
                        message.guild.id, message.author.id, False
                    )
                    lang = detect_language(text or "")
                    await self._send_text(
                        message, resume_reply(lang)
                    )
                    return True
            except Exception:
                logger.debug("proactive contact pref failed",
                             exc_info=True)

        if referenced_ai is not None:
            prompt_key = f"reply:{getattr(referenced_ai, 'id', 0)}:{text}"
        else:
            prompt_key = text or "mention"

        status = self.limiter.try_acquire(
            guild_id=message.guild.id,
            user_id=message.author.id,
            prompt=prompt_key,
        )
        if status is not AcquireStatus.OK:
            logger.debug("AI request rejected: %s", status.value)
            return True

        memory_key = (message.guild.id, message.author.id)
        memory = self._memory_for(memory_key)
        memory_entries = list(memory) if memory is not None else None
        self._remember(memory_key, "user", text or "[ping]")

        about_user = None
        display_name = str(
            getattr(message.author, "display_name", "") or ""
        )
        if self.memory is not None:
            try:
                await self.memory.record_user_message(
                    message.guild.id,
                    message.author.id,
                    text or "",
                    display_name=display_name,
                )
                about_user = await self.memory.build_user_context(
                    message.guild.id,
                    message.author.id,
                    display_name=display_name,
                )
            except Exception:
                logger.debug("AI memory context failed", exc_info=True)
            if self.proactive is not None:
                try:
                    await self.proactive.note_exchange(
                        message.guild.id,
                        message.author.id,
                        int(getattr(message.channel, "id", 0) or 0),
                    )
                except Exception:
                    logger.debug("proactive note_exchange failed",
                                 exc_info=True)

        candidate_id = None
        if text and self._might_pick_member(text):
            candidate_id = self._pick_random_member_id(
                message.guild, message.author.id
            )
        random_member = f"<@{candidate_id}>" if candidate_id else None
        reply_context = self._reply_context(referenced_ai)
        server_context = None
        try:
            from .server_context import build_server_context
            server_context = await build_server_context(
                self.bot, message.guild, text or ""
            )
        except Exception:
            logger.debug("AI server context build failed", exc_info=True)
        user_content = build_user_content(
            text=text,
            reply_context=reply_context,
            random_member=random_member,
            memory=memory_entries,
            author_id=message.author.id,
            server_context=server_context,
            about_user=about_user,
        )

        try:
            raw_response = await self.provider.generate(  # type: ignore[union-attr]
                system=SYSTEM_PROMPT,
                user=user_content,
                max_tokens=self.config.max_completion_tokens,
            )
        except AIProviderError as exc:
            logger.warning("AI provider error: %s", exc)
            if isinstance(exc, AIDailyLimitError):
                await self._send_text(
                    message,
                    self._daily_limit_text(text or reply_context or ""),
                )
                return True
            if self._should_send_provider_error(exc):
                sent = await self._send_error_reply(
                    message, text or reply_context or ""
                )
                if sent:
                    self._remember(memory_key, "assistant", sent)
            return True
        finally:
            self.limiter.release()

        allowed_ids = self._allowed_user_ids(candidate_id, referenced_ai)
        response = clean_response(
            raw_response,
            max_chars=self.config.max_response_chars,
            allowed_user_ids=allowed_ids,
            bot_user_id=bot_id,
        )
        if not response:
            response = self._neutral_text(text or reply_context or "")
        self._remember(memory_key, "assistant", response)
        if self.memory is not None:
            try:
                fresh_entries = list(memory) if memory is not None else [
                    ("user", text or ""), ("assistant", response)
                ]
                self.memory.maybe_schedule_extraction(
                    message.guild.id,
                    message.author.id,
                    fresh_entries,
                    display_name=display_name,
                )
            except Exception:
                logger.debug("AI memory extraction schedule failed",
                             exc_info=True)
        if self.proactive is not None:
            try:
                self.proactive.note_ai_reply()
            except Exception:
                pass
        await self._send_text(
            message,
            response,
            allowed_mentions=discord.AllowedMentions(
                everyone=False,
                users=[
                    discord.Object(i) for i in sorted(allowed_ids)
                ],
                roles=False,
                replied_user=False,
            ),
        )
        return True
