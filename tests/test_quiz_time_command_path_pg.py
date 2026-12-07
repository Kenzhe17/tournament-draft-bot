"""Command-path PG integration — /quiz start categories/collections,
/quiz categories, categories autocomplete.

Real Discord command callbacks (``app_commands.Command.callback``)
against real PostgreSQL (pgserver). Discord transport is faked at
channel/message/interaction level; pack/revision seeding, category
classification, collection resolution, mutual-exclusion precheck,
session creation and V2 engine wiring are the real code paths.
"""
from __future__ import annotations

import asyncio
import contextlib
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio

pgserver = pytest.importorskip("pgserver")
asyncpg = pytest.importorskip("asyncpg")

discord = pytest.importorskip("discord")

import storage.db as dbmod
import config as _config
from cogs.quiz_time import QuizTimeCog
from storage import event_store as _event_store_mod
from storage.event_store import event_store
from storage.quiz_review_store import REVIEW_DDL, quiz_review_store
from storage.quiz_time_store import DDL as LEGACY_DDL
from storage.quiz_time_store import QuizTimeStore, quiz_time_store
from storage.quiz_time_v2_store import V2_DDL, QuizTimeV2Store

GUILD = 991001
CH = 992001
OWNER = 555001


# ----------------------------------------------------------------- fakes


class _FakeMessage:
    def __init__(self, mid: int):
        self.id = mid
        self.content = ""
        self.embeds: list = []
        self.attachments: list = []
        self.components: list = []
        self.pinned = False
        self.deleted = False
        self.channel = None
        self.guild = None
        self.created_at = None
        self.flags = SimpleNamespace()
        self._mid = mid

    async def edit(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        return self

    async def delete(self, **kw):
        self.deleted = True

    async def pin(self):
        self.pinned = True

    async def unpin(self):
        self.pinned = False

    async def add_reaction(self, *a, **kw):
        return None

    async def remove_reaction(self, *a, **kw):
        return None

    async def clear_reactions(self):
        return None

    async def reply(self, **kw):
        return _FakeMessage(70000 + self._mid)

    async def fetch_message(self, mid):
        return self


class FakeChannel(discord.TextChannel):
    """TextChannel subclass — проходит isinstance(discord.TextChannel).

    Слоты родителя заполняем вручную; свои атрибуты — через __dict__.
    """

    def __init__(self, cid: int, guild):
        self.id = cid
        self.guild = guild
        self.name = "quiz-cmd"
        self.topic = None
        self._state = None
        self.nsfw = False
        self.category_id = None
        self.position = 0
        self.slowmode_delay = 0
        self._overwrites = {}
        self._type = discord.ChannelType.text
        self.last_message_id = None
        self.default_auto_archive_duration = 10080
        self.default_thread_slowmode_delay = 0
        self.sent: list[tuple[_FakeMessage, dict]] = []
        self.messages: dict[int, _FakeMessage] = {}
        self._next = 1

    def archived_threads(self, **kw):
        async def _gen():
            return
            yield  # pragma: no cover
        return _gen()

    async def send(self, **kw):
        msg = _FakeMessage(80000 + self._next)
        self._next += 1
        msg.channel = self
        msg.guild = self.guild
        self.messages[msg.id] = msg
        self.sent.append((msg, kw))
        return msg

    async def edit(self, **kw):
        if "slowmode_delay" in kw:
            self.slowmode_delay = int(kw["slowmode_delay"])
        for k, v in kw.items():
            if hasattr(type(self), k) or k in self.__slots__:
                try:
                    setattr(self, k, v)
                except AttributeError:
                    pass
        return self

    async def fetch_message(self, mid):
        msg = self.messages.get(int(mid))
        if msg is None:
            raise discord.NotFound(
                SimpleNamespace(status=404, reason="nf", message="nf"),
                "nf")
        return msg

    def permissions_for(self, _member):
        return SimpleNamespace(
            send_messages=True, read_message_history=True,
            manage_messages=True, embed_links=True)


class FakeGuild:
    def __init__(self, gid: int):
        self.id = gid
        self.channels: list = []
        self.threads: list = []
        self.me = SimpleNamespace(
            id=999, guild_permissions=SimpleNamespace(
                manage_guild=True, manage_channels=True,
                manage_roles=True, administrator=True,
                manage_messages=True, read_message_history=True,
                send_messages=True, embed_links=True,
                attach_files=True))

    def get_channel(self, cid):
        for c in self.channels:
            if c.id == cid:
                return c
        return None

    async def fetch_channel(self, cid):
        return self.get_channel(cid)

    def get_member(self, uid):
        return None

    async def fetch_automod_rules(self):
        return []

    async def create_automod_rule(self, **kw):
        return SimpleNamespace(id=7000 + len(self.channels))


class FakeBot:
    def __init__(self, guild: FakeGuild):
        self._guild = guild
        self.user = SimpleNamespace(id=999, bot=True)

    def get_guild(self, gid):
        return self._guild if gid == self._guild.id else None

    async def fetch_guild(self, gid):
        return self.get_guild(gid)


class _FakeResponse:
    def __init__(self):
        self.sent: list[dict] = []
        self.deferred = False

    async def defer(self, **kw):
        self.deferred = True

    async def send_message(self, content=None, **kw):
        self.sent.append({"content": content, **kw})
        return _FakeMessage(60000 + len(self.sent))


class _FakeFollowup:
    def __init__(self):
        self.sent: list[dict] = []

    async def send(self, content=None, **kw):
        self.sent.append({"content": content, **kw})
        return _FakeMessage(61000 + len(self.sent))


class FakeInteraction:
    def __init__(self, guild: FakeGuild, channel: FakeChannel):
        self.guild = guild
        self.guild_id = guild.id
        self.channel = channel
        self.user = SimpleNamespace(id=OWNER, mention="<@u>",
                                    display_name="owner",
                                    global_name="owner")
        self.response = _FakeResponse()
        self.followup = _FakeFollowup()

    @property
    def client(self):
        return None


# ----------------------------------------------------------------- seeds


def _pack():
    q = SimpleNamespace(
        ordinal=1, round_name="R", theme_name="T", question_type="text",
        text="2+2?", right_answers=["4"], wrong_answers=["5"],
        cost=None, comments="", showman_comments="", sources=[],
        media=[], fingerprint="fp1", image_phash=None,
        status="active", exclude_reason=None)
    return SimpleNamespace(
        name="Cmd Pack", version=5, package_id="cmdpkg",
        language="ru", difficulty=None, publisher="", restriction="",
        date="", authors=[], sources=[], comments="", tags=[],
        questions=[q], media_files={}, zip_sha256=uuid.uuid4().hex,
        zip_size=1, warnings=[])


def _q(key: str, ordinal: int, text: str) -> dict:
    return {
        "question_key": key, "ordinal": ordinal,
        "phases": [
            {"kind": "question", "items": [
                {"kind": "text", "value": text}]},
            {"kind": "answer", "items": [
                {"kind": "text", "value": f"Ответ {ordinal}"}]},
        ],
        "answer": {"kind": "aliases", "aliases": [f"ans{ordinal}"]},
    }


def _ir(questions: list[dict], *, tags: list[str] | None = None) -> dict:
    return {
        "package_key": "cmdpkg", "name": "Cmd Pack", "siq_version": 5,
        "tags": tags or [],
        "rounds": [{
            "round_key": "cmdpkg/r1", "name": "Раунд",
            "themes": [{
                "theme_key": "cmdpkg/r1/t1", "name": "Тема",
                "questions": questions,
            }],
        }],
        "source_digest": uuid.uuid4().hex,
    }


# Тексты вопросов подбирались под needle'ы services/quiz_categories:
# anime — «аниме»/«ванпис»; movies — «фильм»/«марвел»; mobile —
# «бравл»; без категорийных слов — не классифицируется.
Q_ANIME = [
    "Какой Transmission Gear носят герои Ванписа?",
    "В каком аниме герой носит очки и находит книгу смерти?",
    "Кто является президентом в кодовом имени «Лелуш»?",
]
Q_MOVIES = [
    "В каком фильме Марвел Железный Человек впервые появляется?",
    "Какой фильм Disney о львёнке Симбе стал классикой?",
]
Q_MOBILE = [
    "Сколько игроков в матче Бравл Старс на стандартной карте?",
]
Q_PLAIN = [
    "Сколько будет дважды два умножить на три?",
]


def _all_questions() -> list[dict]:
    qs = []
    for i, t in enumerate(Q_ANIME + Q_MOVIES + Q_MOBILE + Q_PLAIN, 1):
        qs.append(_q(f"cmdpkg#{i}", i, t))
    return qs


# ----------------------------------------------------------------- env


@pytest.fixture(scope="module")
def pg_uri(tmp_path_factory):
    pgdata = tmp_path_factory.mktemp("pgdata_qt_cmd")
    srv = pgserver.get_server(str(pgdata))
    return srv.get_uri()


@pytest_asyncio.fixture
async def env(pg_uri):
    pool = await asyncpg.create_pool(pg_uri, min_size=1, max_size=4)
    prev_url, prev_pool = dbmod.DATABASE_URL, dbmod._pool
    dbmod.DATABASE_URL = pg_uri
    dbmod._pool = pool
    async with pool.acquire() as conn:
        await conn.execute(LEGACY_DDL)
        await conn.execute(V2_DDL)
        # DDL в обход singleton-гардов (_ddl_done/_ddl_guard глобальны
        # на процесс, а pgserver-БД у каждого модуля своя — в полном
        # прогоне guard уже "сработал" на чужой БД).
        for stmt in (_event_store_mod.DDL, _event_store_mod.INDEX_DDL,
                     _event_store_mod.CHANNEL_DDL,
                     _event_store_mod.CHANNEL_ALTER_DDL,
                     _event_store_mod.EVENT_ALTER_DDL, REVIEW_DDL):
            await conn.execute(stmt)
    try:
        yield {"pool": pool}
    finally:
        dbmod.DATABASE_URL = prev_url
        dbmod._pool = prev_pool
        await pool.close()


async def _seed_pack(pool, guild_id: int,
                     questions: list[dict] | None = None,
                     tags: list[str] | None = None
                     ) -> tuple[int, int]:
    """quiz_packs(approved) + quiz_v2_revisions с IR — реальный
    store-путь (create_revision, идемпотентный digest)."""
    legacy = QuizTimeStore()
    pack_id = await legacy.import_pack(
        _pack(), guild_id=guild_id, zip_path="cmd.zip",
        media_dir="cmdmedia")
    await pool.execute(
        "UPDATE quiz_packs SET status='approved' WHERE id=$1", pack_id)
    v2 = QuizTimeV2Store()
    res = await v2.create_revision(
        pack_id=pack_id,
        ir=_ir(questions if questions is not None else _all_questions(),
               tags=tags),
        asset_manifest=[], compat_status="supported",
        source_format="siq5", source_digest=uuid.uuid4().hex)
    rev = res["revision"]
    return pack_id, int(rev["id"])


def _world(gid: int, cid: int) -> tuple[FakeBot, FakeGuild, FakeChannel,
                                     FakeInteraction]:
    guild = FakeGuild(gid)
    channel = FakeChannel(cid, guild)
    guild.channels.append(channel)
    bot = FakeBot(guild)
    ix = FakeInteraction(guild, channel)
    return bot, guild, channel, ix


def _cog(bot: FakeBot) -> QuizTimeCog:
    return QuizTimeCog(bot)


async def _stop_v2(cog: QuizTimeCog, v2, gid: int) -> None:
    """Остановить V2-runtime и закрыть сессию — изоляция тестов."""
    rt = v2.runtime_for_guild(gid)
    if rt is not None:
        rt.stopped = True
        try:
            rt.engine.request_stop("test_cleanup")
        except Exception:  # noqa: BLE001
            pass
        if rt.task is not None:
            rt.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await rt.task
    async with dbmod._pool.acquire() as conn:
        await conn.execute(
            "UPDATE quiz_sessions SET state='finished', "
            "finished_at=now() WHERE guild_id=$1 AND state NOT IN "
            "('finished','cancelled','failed')", gid)


def _texts(ix: FakeInteraction) -> list[str]:
    return [str(m.get("content") or "")
            for m in ix.followup.sent] + [
        str(m.get("content") or "")
        for m in ix.response.sent]


# ------------------------------------------------------- categories cmd


@pytest.mark.asyncio
async def test_categories_command_reports_counts(env):
    gid = GUILD + 1
    await _seed_pack(env["pool"], gid)
    _bot, _g, _ch, ix = _world(gid, CH + 1)
    cog = _cog(_bot)
    await cog.quiz_categories_cmd.callback(cog, ix)
    text = "\n".join(_texts(ix))
    assert "Категории" in text
    # 3 anime + 5 movies + 1 mobile + 1 plain = 10 вопросов в IR;
    # счётчики — по classify() каждого вопроса.
    assert "anime" in text and "movies" in text
    assert "mobile" in text
    # anime >= 3 (тексты с «аниме»/«ванпис»/«Лелуш»)
    import re
    m = re.search(r"`anime`[^\d]*(\d+)", text)
    assert m and int(m.group(1)) >= 3


@pytest.mark.asyncio
async def test_categories_autocomplete_counts(env):
    gid = GUILD + 2
    await _seed_pack(env["pool"], gid)
    _bot, _g, _ch, ix = _world(gid, CH + 2)
    cog = _cog(_bot)
    choices = await cog._categories_autocomplete(ix, "аниме")
    vals = {c.value: c.name for c in choices}
    assert "anime" in vals
    assert "Аниме" in vals["anime"]
    assert "вопросов" in vals["anime"]
    # фильтр по подстроке: 'моб' -> mobile (+все категории)
    choices2 = await cog._categories_autocomplete(ix, "моб")
    vals2 = {c.value for c in choices2}
    assert "mobile" in vals2
    assert "all" in vals2


# ------------------------------------------------------------- rejections


@pytest.mark.asyncio
async def test_start_rejects_unknown_category(env):
    gid = GUILD + 3
    await _seed_pack(env["pool"], gid)
    _bot, _g, _ch, ix = _world(gid, CH + 3)
    cog = _cog(_bot)
    await cog.quiz_start.callback(
        cog, ix, packs="approved", topics="", count=2, duration=5,
        pause=5, prize=0, channel=None,
        categories="nonexistent-cat", collections="")
    text = "\n".join(_texts(ix))
    assert "Неизвестные категории" in text


@pytest.mark.asyncio
async def test_start_blocked_by_active_event(env):
    """Командный путь mutual exclusion: активное событие ->
    ephemeral отказ ДО создания сессии; после finish — старт."""
    gid = GUILD + 4
    await _seed_pack(env["pool"], gid)
    _bot, _g, _ch, ix = _world(gid, CH + 4)
    cog = _cog(_bot)
    eid = uuid.uuid4().hex[:8]
    await event_store.create(
        eid, gid, CH + 4, "speed",
        {"kind": "coins", "amount": 10}, {},
        datetime.now(UTC) + timedelta(minutes=5))
    await cog.quiz_start.callback(
        cog, ix, packs="approved", topics="", count=2, duration=5,
        pause=5, prize=0, channel=None,
        categories="", collections="")
    text = "\n".join(_texts(ix))
    assert "спонтанное событие" in text
    # сессия не создана
    n = await env["pool"].fetchval(
        "SELECT count(*) FROM quiz_sessions WHERE guild_id=$1", gid)
    assert n == 0
    # событие завершено -> блокировка снята, квиз стартует
    await event_store.finish(eid, "cancelled", {"reason": "test"})
    ix2 = FakeInteraction(_g, _ch)
    _config.QUIZ_TIME_V2_ENABLED = True
    try:
        await cog.quiz_start.callback(
            cog, ix2, packs="approved", topics="", count=2, duration=5,
            pause=5, prize=0, channel=None,
            categories="", collections="")
    finally:
        _config.QUIZ_TIME_V2_ENABLED = False
        v2 = cog._v2_host
        if v2 is not None:
            await _stop_v2(cog, v2, gid)
    text2 = "\n".join(_texts(ix2))
    assert "V2 запущен" in text2, text2
    row = await _session_row(env["pool"], gid)
    assert row is not None
    assert int(row["question_count"]) == 2  # count=2 в вызове


@pytest.mark.asyncio
async def test_start_blocked_by_unfinished_session(env):
    gid = GUILD + 5
    await _seed_pack(env["pool"], gid)
    sid = str(uuid.uuid4())
    await quiz_time_store.create_session(
        session_id=sid, guild_id=gid, channel_id=CH + 5,
        owner_id=1, config={}, pack_ids=[], topic_filter=[],
        question_count=1, prize_pool=0)
    _bot, _g, _ch, ix = _world(gid, CH + 5)
    cog = _cog(_bot)
    await cog.quiz_start.callback(
        cog, ix, packs="approved", topics="", count=2, duration=5,
        pause=5, prize=0, channel=None,
        categories="", collections="")
    text = "\n".join(_texts(ix))
    assert "незавершённая сессия" in text
    await quiz_time_store.update_session(sid, state="finished")


# ------------------------------------------------------- V2 command path


async def _run_start(cog: QuizTimeCog, ix: FakeInteraction, **kw) -> str:
    args = dict(packs="approved", topics="", count=2, duration=5,
                pause=5, prize=0, channel=None, categories="",
                collections="")
    args.update(kw)
    _prev = _config.QUIZ_TIME_V2_ENABLED
    _config.QUIZ_TIME_V2_ENABLED = True
    try:
        await cog.quiz_start.callback(cog, ix, **args)
    finally:
        _config.QUIZ_TIME_V2_ENABLED = _prev
    return "\n".join(_texts(ix))


async def _session_row(pool, gid: int) -> dict | None:
    row = await pool.fetchrow(
        "SELECT * FROM quiz_sessions WHERE guild_id=$1 "
        "ORDER BY created_at DESC LIMIT 1", gid)
    return dict(row) if row else None


@pytest.mark.asyncio
async def test_start_v2_default_uses_whole_library(env):
    """Без categories — весь eligible pool (default random)."""
    gid = GUILD + 10
    await _seed_pack(env["pool"], gid)
    _bot, _g, _ch, ix = _world(gid, CH + 10)
    cog = _cog(_bot)
    text = await _run_start(cog, ix, count=100)
    assert "V2 запущен" in text, text
    row = await _session_row(env["pool"], gid)
    assert row is not None
    # 7 вопросов всего (3 anime + 2 movies + 1 mobile + 1 plain),
    # count=100 -> все usable.
    assert int(row["question_count"]) == 7, row["question_count"]
    v2 = cog._v2_host
    await _stop_v2(cog, v2, gid)


@pytest.mark.asyncio
async def test_start_v2_single_category_filter(env):
    """categories=anime — только anime-классифицированные вопросы."""
    gid = GUILD + 11
    await _seed_pack(env["pool"], gid)
    _bot, _g, _ch, ix = _world(gid, CH + 11)
    cog = _cog(_bot)
    text = await _run_start(cog, ix, count=100, categories="anime")
    assert "V2 запущен" in text, text
    row = await _session_row(env["pool"], gid)
    # ровно 3 anime-вопроса; movies/mobile/plain отфильтрованы.
    assert int(row["question_count"]) == 3, row["question_count"]
    cfg = row["config"]
    if isinstance(cfg, str):
        import json as _j
        cfg = _j.loads(cfg)
    assert cfg.get("engine") == "quiz_time_v2"
    v2 = cog._v2_host
    await _stop_v2(cog, v2, gid)


@pytest.mark.asyncio
async def test_start_v2_mixed_categories(env):
    """categories=anime,movies — объединение пулов, без
    cross-category substitution."""
    gid = GUILD + 12
    await _seed_pack(env["pool"], gid)
    _bot, _g, _ch, ix = _world(gid, CH + 12)
    cog = _cog(_bot)
    text = await _run_start(
        cog, ix, count=100, categories="anime,movies")
    assert "V2 запущен" in text, text
    row = await _session_row(env["pool"], gid)
    assert int(row["question_count"]) == 5, row["question_count"]
    v2 = cog._v2_host
    await _stop_v2(cog, v2, gid)


@pytest.mark.asyncio
async def test_start_v2_collection_selection(env):
    """collections=<name> — пул ограничен вопросами review-
    коллекции (совпадение по нормализованному тексту)."""
    gid = GUILD + 13
    await _seed_pack(env["pool"], gid)
    # Review-коллекция с одним вопросом — текст совпадает с
    # Q_ANIME[0] после _norm.
    from services.quiz_categories import _norm as _qn
    await quiz_review_store.list_collections(gid)  # ensure DDL
    target_text = Q_ANIME[0]
    pack_row = await env["pool"].fetchval(
        "INSERT INTO quiz_review_packs (guild_id, content_ref,"
        " pack_key, name) VALUES ($1,$2,$3,$4) RETURNING id",
        gid, f"ext:test-{gid}", f"test-{gid}", "Test Pack")
    q_row = await env["pool"].fetchval(
        "INSERT INTO quiz_review_questions (guild_id, pack_row_id,"
        " content_ref, question_key, text, payload)"
        " VALUES ($1,$2,$3,$4,$5,$6::jsonb) RETURNING id",
        gid, pack_row, f"ext:test-{gid}", "cmdpkg#1",
        target_text,
        '{"text": "%s"}' % target_text.replace('"', '\\"'))
    col = await quiz_review_store.create_collection(
        guild_id=gid, name="Командная", slug="cmd-col")
    await quiz_review_store.set_collection_items(
        int(col["id"]), gid, [int(q_row)], add=True)

    _bot, _g, _ch, ix = _world(gid, CH + 13)
    cog = _cog(_bot)
    text = await _run_start(cog, ix, count=100,
                            collections="cmd-col")
    assert "V2 запущен" in text, text
    row = await _session_row(env["pool"], gid)
    assert int(row["question_count"]) == 1, row["question_count"]
    v2 = cog._v2_host
    await _stop_v2(cog, v2, gid)


@pytest.mark.asyncio
async def test_start_v2_insufficient_pool_diagnostics(env):
    """Пустая категория -> честный отказ с диагностикой, без
    подмены вопросами из других категорий."""
    gid = GUILD + 14
    await _seed_pack(env["pool"], gid)
    _bot, _g, _ch, ix = _world(gid, CH + 14)
    cog = _cog(_bot)
    text = await _run_start(cog, ix, count=5, categories="kz")
    assert "не стартовал" in text or "не смог" in text, text
    row = await _session_row(env["pool"], gid)
    assert row is None  # сессия не создана


# ------------------------------------------------------- /quiztest


@pytest.mark.asyncio
async def test_quiztest_start_runs_v2_test_mode(env):
    """/quiztest start — реальный command callback: V2-сессия с
    test_mode (config.test_mode, prize_pool=0, engine.test_mode,
    preview_hook установлен). Привилегия — owner-only как у /quiz."""
    from cogs.quiz_time import QuizTestCog
    gid = GUILD + 20
    await _seed_pack(env["pool"], gid)
    _bot, _g, _ch, ix = _world(gid, CH + 20)
    cog = _cog(_bot)
    qtc = QuizTestCog(_bot, cog)
    _prev = _config.QUIZ_TIME_V2_ENABLED
    _config.QUIZ_TIME_V2_ENABLED = True
    try:
        await qtc.quiztest_start.callback(
            qtc, ix, packs="approved", topics="", count=3,
            duration=5, pause=5, channel=None,
            categories="", collections="")
    finally:
        _config.QUIZ_TIME_V2_ENABLED = _prev
    text = "\n".join(_texts(ix))
    assert "V2 запущен" in text, text
    row = await _session_row(env["pool"], gid)
    assert row is not None
    assert int(row["prize_pool"]) == 0
    cfg = row["config"]
    if isinstance(cfg, str):
        import json as _j
        cfg = _j.loads(cfg)
    assert cfg.get("test_mode") is True
    assert cfg.get("engine") == "quiz_time_v2"
    v2 = cog._v2_host
    rt = v2.runtime_for_guild(gid)
    assert rt is not None and rt.engine.test_mode is True
    assert rt.engine.preview_hook is not None
    await _stop_v2(cog, v2, gid)
