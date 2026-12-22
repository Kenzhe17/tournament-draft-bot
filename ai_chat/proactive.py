"""Инициативное общение r!z3 AI.

Планировщик НЕ работает по жёсткому расписанию: периодически
проверяет условия и лишь иногда отправляет одно естественное
обращение подходящему близкому участнику.

Условия (все сразу):
- AI_MEMORY/AI_PROACTIVE включены, есть provider;
- низкая активность бота (иначе не мешаем обычному общению);
- не «тихие часы» по локальному времени сервера;
- случайный шанс (редкость);
- кандидат: relationships familiarity>=10, нет обиды,
  не do_not_contact, backoff по игнору не истёк, нет
  неотвеченного pending-обращения;
- есть канал последнего взаимодействия.

Антиспам: max 1 сообщение за тик, экспоненциальный backoff
при игноре (до ~3 недель), после 3 игноров — длинная пауза,
do_not_contact по просьбе пользователя.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import re
import time
from collections import deque
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import discord

from .personality import clean_response

logger = logging.getLogger(__name__)

_TRUE = {"1", "true", "yes", "on"}


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


# --- конфигурация ---------------------------------------------------------

MIN_FAMILIARITY = 10.0
REPLY_WINDOW = 172800.0          # 48ч — окно «ответил/проигнорировал»
BASE_BACKOFF = 172800.0          # 2 дня базовый интервал
MAX_BACKOFF = 1814400.0          # 21 день потолок
IGNORE_PAUSE = 3                 # >=3 игноров → длинная пауза
IGNORE_LONG_BACKOFF = 2592000.0  # 30 дней
ACTIVITY_WINDOW = 21600.0        # 6 часов
DEFAULT_ACTIVE_THRESHOLD = 30    # ответов ИИ за окно → бот «активен»
DEFAULT_TICK_INTERVAL = 900.0    # проверка каждые 15 мин
DEFAULT_CHANCE = 0.25            # вероятность отправки за проверку
GLOBAL_WINDOW = 86400.0          # ≤1 инициативное сообщение / 24ч на guild
DEFAULT_IDLE_MIN = 7200.0        # мин. тишина ИИ перед инициативой (2ч)
DEFAULT_USER_IDLE = 86400.0      # cooldown после активности юзера (24ч)
DEFAULT_QUIET_START = 23
DEFAULT_QUIET_END = 9
DEFAULT_TZ = "Asia/Almaty"

_PROACTIVE_SYSTEM = """You are r!z3 AI, a Discord companion. The user has \
NOT written to you — you are starting the conversation yourself.

Write ONE short, natural Discord message (max ~280 characters) that \
feels like a familiar friend checking in: greet them, ask how they are, \
reference something from your shared memory if it fits naturally.

Rules:
- Warmth matches the relationship: close friends may get "miss you" \
  vibes; casual acquaintances get a simple hello.
- Use the language the user usually writes in (see memories); default \
  Russian if unclear.
- No questions stacked, no markdown, no lists, no @everyone/roles.
- Mention the user once as <@USER_ID> at the start.
- Do not pretend stronger attachment than the relationship level.
- If an offense is recorded, do not initiate friendly contact.
- Output only the message text."""


class ProactiveEngine:
    """Движок инициативных обращений."""

    def __init__(
        self,
        store: Any,
        memory_engine: Any,
        provider: Any,
        bot: Any,
        *,
        enabled: bool = True,
        tick_interval: float = DEFAULT_TICK_INTERVAL,
        chance: float = DEFAULT_CHANCE,
        active_threshold: int = DEFAULT_ACTIVE_THRESHOLD,
        quiet_start: int = DEFAULT_QUIET_START,
        quiet_end: int = DEFAULT_QUIET_END,
        tz_name: str = DEFAULT_TZ,
        idle_min: float = DEFAULT_IDLE_MIN,
        user_idle: float = DEFAULT_USER_IDLE,
        rng: random.Random | None = None,
    ) -> None:
        self.store = store
        self.memory = memory_engine
        self.provider = provider
        self.bot = bot
        self.enabled = enabled
        self.tick_interval = tick_interval
        self.chance = chance
        self.active_threshold = active_threshold
        self.quiet_start = quiet_start
        self.quiet_end = quiet_end
        self.idle_min = idle_min
        self.user_idle = user_idle
        try:
            self._tz = ZoneInfo(tz_name)
        except Exception:
            self._tz = ZoneInfo("UTC")
        self._rng = rng or random.SystemRandom()
        # Времена последних ответов ИИ (для гейта активности)
        # и последнего любого взаимодействия (idle-гейт).
        self._ai_activity: deque[float] = deque()
        self._last_exchange = 0.0
        self._task: asyncio.Task | None = None

    # ------------------------------------------------------------------
    # Публичный интерфейс
    # ------------------------------------------------------------------

    async def note_exchange(
        self, guild_id: int, user_id: int, channel_id: int
    ) -> None:
        """Пользователь написал боту: активность + ответ на outreach."""
        self._ai_activity.append(time.time())
        self._last_exchange = time.time()
        try:
            await self.store.note_user_activity(guild_id, user_id)
            if channel_id:
                await self.store.touch_outreach_channel(
                    guild_id, user_id, channel_id
                )
        except Exception:
            logger.debug("proactive note_exchange failed", exc_info=True)

    def note_ai_reply(self) -> None:
        """ИИ ответил — учитываем в гейте активности и idle."""
        now = time.time()
        self._ai_activity.append(now)
        self._last_exchange = now

    async def run_loop(self) -> None:
        """Фоновый цикл проверок. Запускается cog'ом."""
        while True:
            try:
                await asyncio.sleep(self.tick_interval)
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("proactive tick failed")

    async def tick(self) -> bool:
        """Одна проверка условий. True — обращение отправлено."""
        if not self.enabled or self.provider is None:
            return False
        if self._in_quiet_hours():
            return False
        if self._bot_is_active():
            return False
        if not self._idle_long_enough():
            return False
        if self._rng.random() > self.chance:
            return False

        candidate = await self._pick_candidate()
        if candidate is None:
            return False
        # Глобальный лимит: ≤1 инициативное / 24ч на guild.
        # Атомарный claim в store — устойчив к рестарту и
        # конкурентным процессам/репликам.
        guild_id = candidate[0]
        claim = getattr(self.store, "claim_proactive_slot", None)
        if claim is not None:
            try:
                if not await claim(
                    guild_id, min_interval=GLOBAL_WINDOW
                ):
                    return False
            except Exception:
                logger.debug("proactive slot claim failed",
                             exc_info=True)
                return False
        try:
            sent = await self._send_outreach(*candidate)
        except Exception:
            sent = False
        if not sent and claim is not None:
            # Отправка не состоялась — слот не сжигаем.
            release = getattr(self.store, "release_proactive_slot", None)
            if release is not None:
                try:
                    await release(guild_id)
                except Exception:
                    pass
        return sent

    # ------------------------------------------------------------------
    # Условия
    # ------------------------------------------------------------------

    def _in_quiet_hours(self) -> bool:
        try:
            hour = datetime.now(self._tz).hour
        except Exception:
            hour = datetime.utcnow().hour
        if self.quiet_start == self.quiet_end:
            return False
        if self.quiet_start < self.quiet_end:
            return self.quiet_start <= hour < self.quiet_end
        return hour >= self.quiet_start or hour < self.quiet_end

    def _idle_long_enough(self) -> bool:
        """ИИ давно никто не трогал — или вообще никогда.

        Если last_exchange=0 (бот ещё никому не отвечал с запуска
        proactive) — считаем достаточно давно.
        """
        if self._last_exchange <= 0:
            return True
        return (time.time() - self._last_exchange) >= self.idle_min

    def _bot_is_active(self) -> bool:
        now = time.time()
        cutoff = now - ACTIVITY_WINDOW
        while self._ai_activity and self._ai_activity[0] < cutoff:
            self._ai_activity.popleft()
        return len(self._ai_activity) >= self.active_threshold

    async def _pick_candidate(
        self,
    ) -> tuple[int, int, int] | None:
        """(guild_id, user_id, channel_id) случайного знакомого.

        Получатель выбирается СЛУЧАЙНО среди всех подходящих
        знакомых (не только «лучший»), с небольшим приоритетом
        более близким отношениям: weight = 1 + score/max_score.
        """
        try:
            guilds = self._known_guild_ids()
        except Exception:
            return None
        candidates: list[tuple[float, int, int, int]] = []
        for guild_id in guilds:
            try:
                top = await self.store.top_relations(
                    guild_id,
                    min_familiarity=MIN_FAMILIARITY,
                    limit=50,
                )
            except Exception:
                continue
            for rel in top:
                if rel.offense_level > 0:
                    continue
                try:
                    outreach = await self.store.get_outreach(
                        guild_id, rel.user_id
                    )
                except Exception:
                    continue
                if outreach.get("do_not_contact"):
                    continue
                if not self._backoff_ok(outreach):
                    continue
                if self._has_pending(outreach):
                    continue
                if not self._user_idle_ok(outreach):
                    continue
                channel_id = int(outreach.get("last_channel_id") or 0)
                if not channel_id:
                    continue
                score = rel.affection * 2 + rel.trust + rel.familiarity / 100
                candidates.append(
                    (score, guild_id, rel.user_id, channel_id)
                )
        if not candidates:
            return None
        # Взвешенно-случайный выбор: базовый вес 1.0 у всех,
        # близкие отношения дают до ~2x веса — лёгкий приоритет,
        # но не детерминированный «лучший».
        max_score = max(c[0] for c in candidates)
        weights = [
            1.0 + (score / max_score if max_score > 0 else 0.0)
            for score, *_ in candidates
        ]
        total = sum(weights)
        pick = self._rng.random() * total
        acc = 0.0
        chosen = candidates[-1]
        for c, w in zip(candidates, weights):
            acc += w
            if pick <= acc:
                chosen = c
                break
        _, guild_id, user_id, channel_id = chosen
        return guild_id, user_id, channel_id

    @staticmethod
    def _backoff_ok(outreach: dict[str, Any]) -> bool:
        ignored = int(outreach.get("ignored") or 0)
        last = float(outreach.get("last_attempt_ts") or 0)
        if last <= 0:
            return True
        if ignored >= IGNORE_PAUSE:
            backoff = IGNORE_LONG_BACKOFF
        else:
            backoff = min(
                MAX_BACKOFF, BASE_BACKOFF * (2 ** ignored)
            )
        return (time.time() - last) >= backoff

    def _user_idle_ok(self, outreach: dict[str, Any]) -> bool:
        """Пользователь недавно сам писал боту — не дёргаем его."""
        last_user = float(outreach.get("last_user_ts") or 0)
        if last_user <= 0:
            return True
        return (time.time() - last_user) >= self.user_idle

    @staticmethod
    def _has_pending(outreach: dict[str, Any]) -> bool:
        pending_since = float(outreach.get("pending_since") or 0)
        return pending_since > 0 and (
            time.time() - pending_since < REPLY_WINDOW
        )

    def _known_guild_ids(self) -> list[int]:
        """Гильдии, где у ИИ есть отношения. Через relations store."""
        # У store нет метода «все гильдии» — используем кэш гильдий бота.
        guilds = getattr(self.bot, "guilds", None) or []
        return [int(g.id) for g in guilds]

    # ------------------------------------------------------------------
    # Отправка
    # ------------------------------------------------------------------

    async def _send_outreach(
        self, guild_id: int, user_id: int, channel_id: int
    ) -> bool:
        channel = await self._resolve_channel(channel_id)
        if channel is None:
            return False
        # Только guild-каналы этого сервера: никаких DM/чужих чатов.
        ch_guild = getattr(channel, "guild", None)
        ch_gid = getattr(ch_guild, "id", None)
        if ch_gid != guild_id:
            logger.info(
                "proactive skip: channel %s guild mismatch "
                "(got %s want %s)", channel_id, ch_gid, guild_id,
            )
            return False
        about = await self.memory.build_user_context(
            guild_id, user_id
        )
        relation = await self.store.get_relation(guild_id, user_id)
        if relation.offense_level > 0:
            return False

        prompt = (
            "Recipient Discord user ID: "
            f"{user_id}\n\n{about or 'No prior memories.'}"
        )
        try:
            raw = await self.provider.generate(
                system=_PROACTIVE_SYSTEM,
                user=prompt,
                max_tokens=350,
            )
        except Exception as exc:
            logger.debug("proactive generation failed: %s", exc)
            return False
        text = clean_response(
            raw,
            max_chars=300,
            allowed_user_ids={user_id},
        )
        if not text:
            return False
        # Гарантируем единственное упоминание адресата в начале.
        mention = f"<@{user_id}> "
        if not text.startswith("<@"):
            text = mention + text
        text = text[:300]
        try:
            msg = await channel.send(
                text,
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=[discord.Object(user_id)],
                    roles=False, replied_user=False,
                ),
            )
        except (discord.HTTPException, discord.Forbidden) as exc:
            logger.info("proactive send failed ch=%s: %s",
                        channel_id, exc)
            return False
        except Exception:
            logger.exception("proactive send failed unexpectedly")
            return False
        try:
            await self.store.record_outreach_attempt(
                guild_id, user_id,
                channel_id=channel_id,
                message_id=int(getattr(msg, "id", 0)),
            )
        except Exception:
            logger.debug("outreach record failed", exc_info=True)
        logger.info(
            "proactive outreach sent guild=%s user=%s ch=%s",
            guild_id, user_id, channel_id,
        )
        # Отправка — тоже активность ИИ: idle-гейт отсчитывает
        # от неё, следующий proactive не раньше idle_min.
        now = time.time()
        self._ai_activity.append(now)
        self._last_exchange = now
        return True

    async def _resolve_channel(self, channel_id: int):
        channel = self.bot.get_channel(channel_id)
        if channel is not None:
            return channel
        try:
            return await self.bot.fetch_channel(channel_id)
        except Exception:
            return None

    # ------------------------------------------------------------------
    # do-not-contact intent («не пиши мне первым»)
    # ------------------------------------------------------------------

    @staticmethod
    def wants_no_contact(text: str) -> bool:
        low = (text or "").lower()
        return bool(re.search(
            r"не\s+пиши\s+(мне\s+)?первым|не\s+пиши\s+мне\s+сам|"
            r"stop\s+(messaging|pinging|writing)\s+me\s+first|"
            r"не\s+начинай\s+разговор|"
            r"first\s+do\s+not\s+(message|write)",
            low,
        ))

    @staticmethod
    def resume_contact(text: str) -> bool:
        low = (text or "").lower()
        return bool(re.search(
            r"пиши\s+мне\s+первым|можешь\s+писать\s+мне|"
            r"you\s+can\s+(message|write)\s+me\s+first|"
            r"начинай\s+разговор",
            low,
        ))

    async def set_do_not_contact(
        self, guild_id: int, user_id: int, value: bool
    ) -> None:
        await self.store.set_do_not_contact(guild_id, user_id, value)


_NO_CONTACT_REPLY = {
    "ru": "Понял, первым писать не буду.",
    "en": "Got it, I won't message you first.",
    "kk": "Түсінікті, бірінші-жазбаймын.",
}
_RESUME_REPLY = {
    "ru": "Хорошо, снова могу писать первым.",
    "en": "Okay, I can message you first again.",
    "kk": "Жақсы, қайта-жазамын.",
}


def no_contact_reply(lang: str) -> str:
    return _NO_CONTACT_REPLY.get(lang) or _NO_CONTACT_REPLY["ru"]


def resume_reply(lang: str) -> str:
    return _RESUME_REPLY.get(lang) or _RESUME_REPLY["ru"]
