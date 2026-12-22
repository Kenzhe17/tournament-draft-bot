"""Server context для AI: живые каналы/роли/команды/панели.

Проверяем формирование контекста из fake-объектов Discord:
каналы с mention, роли, panel routes, правила ролей, команды.
Модель не вызывается — тесты про корректность контекста.
"""

from __future__ import annotations

import pytest

import ai_chat.server_context as sc
from ai_chat.personality import SYSTEM_PROMPT, build_user_content

from test_ai_chat import FakeAuthor, FakeGuild, FakeMessage, FakeProvider, make_handler


# --- Fakes -----------------------------------------------------------------


class FakeCategory:
    def __init__(self, name="Категория"):
        self.name = name


class FakeChannel:
    def __init__(self, cid, name, category=None, topic=""):
        self.id = cid
        self.name = name
        self.category = category
        self.topic = topic


class FakeRole:
    def __init__(self, rid, name, is_default=False):
        self.id = rid
        self.name = name
        self.is_default = is_default


class FakeGuildWithStructure(FakeGuild):
    def __init__(self, guild_id=1, channels=None, roles=None):
        super().__init__(guild_id)
        self.channels = channels or []
        self.roles = roles or []

    def get_channel(self, cid):
        for c in self.channels:
            if c.id == cid:
                return c
        return None


class FakeCommand:
    def __init__(self, name, description="", commands=None):
        self.name = name
        self.description = description
        self.commands = commands or []


class FakeTree:
    def __init__(self, commands):
        self._commands = commands

    def get_commands(self):
        return self._commands


class FakeBot:
    def __init__(self, commands=None, user_id=123):
        self.tree = FakeTree(commands or [])
        self.user = type("U", (), {"id": user_id, "bot": True})()


def make_guild(**kw):
    return FakeGuildWithStructure(
        channels=[
            FakeChannel(100, "общий", FakeCategory("Инфо"), "основной чат"),
            FakeChannel(101, "роли", FakeCategory("Сервисы"), "панель ролей"),
            FakeChannel(102, "правила", topic="правила сервера"),
        ],
        roles=[
            FakeRole(0, "@everyone", is_default=True),
            FakeRole(500, "Участник"),
            FakeRole(501, "Бустер"),
            FakeRole(502, "Цвет Розовый"),
        ],
        **kw,
    )


@pytest.fixture(autouse=True)
def _clear_caches():
    sc._guild_cache.clear()
    sc._commands_cache = None
    yield
    sc._guild_cache.clear()
    sc._commands_cache = None


# --- detect_topics ---------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("где получить роль?", {"roles"}),
        ("какие каналы есть на сервере?", {"channels"}),
        ("какие команды у бота?", {"commands"}),
        ("как работает магазин?", {"shop"}),
        ("что даёт бустерство?", {"boost"}),
        ("как повысить уровень?", {"levels"}),
        ("как создать тикет?", {"tickets"}),
        ("покажи правила", {"rules"}),
        ("как работает турнир?", {"tournament"}),
        ("кто ты и что умеешь?", {"self"}),
        ("привет, как дела?", set()),
        ("сколько будет 2+2?", set()),
        ("where do I get a role?", {"roles"}),
        ("how do I level up?", {"levels"}),
    ],
)
def test_detect_topics(text, expected):
    assert sc.detect_topics(text) == expected


# --- Команды бота ----------------------------------------------------------


def test_commands_text_lists_slash_commands():
    bot = FakeBot(commands=[
        FakeCommand("tournament", "турниры", [
            FakeCommand("create", "создать турнир"),
            FakeCommand("delete", "удалить турнир"),
        ]),
        FakeCommand("shop", "магазин"),
    ])
    text = sc._commands_text(bot)
    assert "/tournament/create" in text
    assert "/tournament/delete" in text
    assert "/shop" in text
    assert "создать турнир" in text


def test_commands_text_handles_missing_tree():
    class NoTree:
        pass
    assert "недоступен" in sc._commands_text(NoTree())


def test_commands_cached():
    bot = FakeBot(commands=[FakeCommand("a", "первая")])
    first = sc._commands_text(bot)
    bot.tree = FakeTree([FakeCommand("b", "вторая")])
    assert sc._commands_text(bot) == first


# --- Структура гильдии -----------------------------------------------------


def test_guild_structure_mentions_channels_and_roles():
    guild = make_guild()
    text = sc._guild_structure(guild, guild.id)
    assert "общий (<#100>)" in text
    assert "роли (<#101>)" in text
    assert "Участник (<@&500>)" in text
    assert "@everyone" not in text
    assert "основной чат" in text


def test_guild_structure_marks_empty_cache():
    guild = FakeGuildWithStructure(channels=[], roles=[])
    text = sc._guild_structure(guild, 1)
    assert "недоступны" in text


def test_guild_structure_cached():
    guild = make_guild()
    first = sc._guild_structure(guild, guild.id)
    guild.channels = []
    assert sc._guild_structure(guild, guild.id) == first


# --- Панели (channel_routing) ----------------------------------------------


def test_panel_routes_uses_configured_channels(monkeypatch):
    import services.channel_routing as routing

    def fake_configured(guild_id, route, **kw):
        return {"roles": 101, "rules": 102}.get(route, 0)

    monkeypatch.setattr(routing, "configured_id", fake_configured)
    guild = make_guild()
    text = sc._guild_structure(guild, guild.id)
    assert "панель ролей" in text
    assert "(<#101>)" in text
    assert "канал правил" in text
    assert "(<#102>)" in text


def test_panel_route_missing_channel_marked_not_deleted(monkeypatch):
    import services.channel_routing as routing

    monkeypatch.setattr(
        routing, "configured_id",
        lambda guild_id, route, **kw: 999 if route == "roles" else 0,
    )
    guild = make_guild()
    text = sc._guild_structure(guild, guild.id)
    assert "не найден" in text or "переименован" in text
    assert "удалён" in text


# --- Правила ролей ---------------------------------------------------------


def test_role_rules_lists_groups(monkeypatch):
    import services.role_catalog as rc

    class A:
        def __init__(self, i, name):
            self.id = i
            self.name = name
            self.self_assign = True

    monkeypatch.setattr(rc, "role_map", lambda gid: {"iskra": 777})
    monkeypatch.setattr(rc, "by_group", lambda g: {
        "regular": [A("iskra", "Разбитое сердце")],
        "booster": [A("b1", "Бустерский цвет")],
        "notification": [A("n1", "Уведомления")],
        "functional": [A("boy", "Мальчик"), A("admin", "Админ")],
    }.get(g, ()))
    monkeypatch.setattr(rc, "GROUP_REGULAR", "regular")
    monkeypatch.setattr(rc, "GROUP_BOOSTER", "booster")
    monkeypatch.setattr(rc, "GROUP_NOTIFICATION", "notification")
    monkeypatch.setattr(rc, "GROUP_FUNCTIONAL", "functional")
    monkeypatch.setattr(rc, "GENDER_KEYS", ("boy", "girl"))
    monkeypatch.setattr(rc, "ADMIN_ONLY_KEYS", frozenset({"admin"}))

    text = sc._role_rules_text(1)
    assert "Разбитое сердце (<@&777>)" in text
    assert "Бустерский цвет" in text
    assert "буст-сервер" in text
    assert "Админ" in text


# --- Полный контекст --------------------------------------------------------


@pytest.mark.asyncio
async def test_build_context_for_role_question():
    guild = make_guild()
    bot = FakeBot(commands=[FakeCommand("shop", "магазин")])
    text = await sc.build_server_context(bot, guild, "где получить роль?")
    assert text is not None
    assert "Server context" in text
    assert "Каналы сервера" in text
    assert "Роли сервера" in text
    assert "панель ролей" in text
    assert "self-assign" in text.lower() or "Self-assign" in text


@pytest.mark.asyncio
async def test_build_context_for_commands_question():
    guild = make_guild()
    bot = FakeBot(commands=[FakeCommand("tournament", "турниры")])
    text = await sc.build_server_context(bot, guild, "какие команды есть?")
    assert text is not None
    assert "/tournament" in text


@pytest.mark.asyncio
async def test_build_context_for_shop_question():
    guild = make_guild()
    bot = FakeBot()
    text = await sc.build_server_context(bot, guild, "как работает магазин?")
    assert text is not None
    assert "не реализован" in text.lower()


@pytest.mark.asyncio
async def test_build_context_for_levels_question():
    guild = make_guild()
    bot = FakeBot()
    text = await sc.build_server_context(bot, guild, "как повысить уровень?")
    assert text is not None
    assert "НЕ реализована" in text or "не реализован" in text.lower()


@pytest.mark.asyncio
async def test_build_context_for_tickets_question():
    guild = make_guild()
    bot = FakeBot()
    text = await sc.build_server_context(bot, guild, "как создать тикет?")
    assert text is not None
    assert "не реализована" in text.lower()


@pytest.mark.asyncio
async def test_build_context_for_tournament_uses_create_command():
    guild = make_guild()
    bot = FakeBot()
    text = await sc.build_server_context(bot, guild, "как работает турнир?")
    assert text is not None
    assert "/create" in text


@pytest.mark.asyncio
async def test_build_context_for_boost_question():
    guild = make_guild()
    bot = FakeBot()
    text = await sc.build_server_context(bot, guild, "что даёт бустерство?")
    assert text is not None
    assert "Бустерство" in text


@pytest.mark.asyncio
async def test_build_context_for_unrelated_question():
    guild = make_guild()
    bot = FakeBot()
    assert await sc.build_server_context(bot, guild, "привет!") is None
    assert await sc.build_server_context(bot, guild, "2+2?") is None


@pytest.mark.asyncio
async def test_build_context_requires_guild():
    bot = FakeBot()
    assert await sc.build_server_context(bot, None, "где роль?") is None


# --- Интеграция handler ------------------------------------------------------


@pytest.mark.asyncio
async def test_handler_injects_server_context_for_role_question(monkeypatch):
    handler, provider, bot_user = make_handler()
    # handler.bot — FakeBot без tree; добавим
    handler.bot.tree = FakeTree([FakeCommand("shop", "магазин")])
    guild = make_guild()
    message = FakeMessage(
        content=f"<@{bot_user.id}> где получить роль?",
        author=FakeAuthor(456),
        guild=guild,
        mentions=[bot_user],
    )
    assert await handler.handle_message(message) is True
    user_content = provider.calls[0]["user"]
    assert "Server context" in user_content
    assert "(<#101>)" in user_content
    assert "Author Discord user ID: 456" in user_content


@pytest.mark.asyncio
async def test_handler_no_context_for_smalltalk(monkeypatch):
    handler, provider, bot_user = make_handler()
    message = FakeMessage(
        content=f"<@{bot_user.id}> привет",
        author=FakeAuthor(456),
        mentions=[bot_user],
    )
    assert await handler.handle_message(message) is True
    assert "Server context" not in provider.calls[0]["user"]


@pytest.mark.asyncio
async def test_handler_survives_context_failure(monkeypatch):
    handler, provider, bot_user = make_handler()

    async def boom(bot, guild, text):
        raise RuntimeError("api down")

    import ai_chat.handler as hm
    monkeypatch.setattr(
        "ai_chat.server_context.build_server_context", boom
    )
    message = FakeMessage(
        content=f"<@{bot_user.id}> где роль?",
        author=FakeAuthor(456),
        mentions=[bot_user],
    )
    assert await handler.handle_message(message) is True
    assert "Server context" not in provider.calls[0]["user"]


# --- Промпт -----------------------------------------------------------------


def test_prompt_has_server_knowledge_rules():
    assert "Server context" in SYSTEM_PROMPT
    assert "never invent channels, roles, commands" in SYSTEM_PROMPT
    assert "cannot confirm" in SYSTEM_PROMPT


def test_prompt_creator_not_server_owner():
    assert "not the server owner or admin" in SYSTEM_PROMPT


def test_build_user_content_accepts_server_context():
    content = build_user_content(
        text="где роль?", server_context="Server context: test"
    )
    assert content.startswith("Server context: test")
