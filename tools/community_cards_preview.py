"""Preview всех публичных карточек r!z3 в HTML (без Discord/БД).

    python tools/community_cards_preview.py

Рендерит: Welcome, Info, Roles, Status, Top Messages, Top Voice, Files.
"""
from __future__ import annotations

import asyncio
import html
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import discord

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Переиспользуем CSS/рендерер из d8_panel_preview.
_spec = importlib.util.spec_from_file_location(
    "d8_panel_preview", ROOT / "tools" / "d8_panel_preview.py")
_prev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_prev)
CSS = _prev.CSS

GID = 111
CID = 555
OUT = ROOT / "docs" / "community_cards_preview.html"


_ART_DIR = ROOT / "assets" / "panels"


def _media_url(media: str) -> str:
    """attachment://name → реальный файл assets/panels/name (превью
    лежит в docs/, поэтому относительный путь ../assets/...)."""
    if isinstance(media, str) and media.startswith("attachment://"):
        name = media.split("://", 1)[1]
        if (_ART_DIR / name).exists():
            return f"../assets/panels/{name}"
    return media


def _sanitize(node):
    """media в discord.py 2.7 сериализуется как {'url': ...}, Section
    несёт components[] — рендерер d8_panel_preview ждёт иначе.
    attachment:// резолвится в реальный файл, а не заглушку."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "media":
                if isinstance(v, dict) and "url" in v:
                    node[k] = _media_url(str(v["url"]))
                else:
                    node[k] = _media_url(v)
            else:
                _sanitize(v)
        if node.get("type") == 9 and "text_display" not in node:
            for comp in node.get("components") or []:
                if isinstance(comp, dict) and comp.get("type") == 10:
                    node["text_display"] = {
                        "content": comp.get("content", "")}
                    break
    elif isinstance(node, list):
        for v in node:
            _sanitize(v)
    return node


def _prev_render(view, label: str) -> str:
    out: list[str] = []
    _prev._render(_sanitize(view.to_components()), out)
    body = "".join(out)
    return (f'<div class="panel"><div class="pname">'
            f'{html.escape(label)}</div><div class="msg">{body}</div></div>')


class _Avatar:
    url = "https://cdn.discordapp.com/embed/avatars/0.png"


class _Me:
    display_avatar = _Avatar()


class _Guild:
    """Минимальный guild для построения карточек без Discord."""
    id = GID
    member_count = 42
    me = _Me()
    # Кастомные эмодзи карточек (id -> PartialEmoji).
    emojis = [
        discord.PartialEmoji(name="002_white_swirl", id=1582519223421378730),
        discord.PartialEmoji(name="002_mwhite", id=1582518913646723133),
        discord.PartialEmoji(name="002_aheart", id=1582518881442988194),
        discord.PartialEmoji(name="info_e", id=1579554593912660020),
        discord.PartialEmoji(name="voice_e", id=1579554938214809640),
        discord.PartialEmoji(name="chat_e", id=1579554403512225882),
        discord.PartialEmoji(name="voice", id=1570000000000000001),
        discord.PartialEmoji(name="chat", id=1570000000000000002),
        # Иконки Files Card — в превью рендерятся локальными PNG
        # (см. _LOCAL_EMOJI в d8_panel_preview), id здесь фиктивный.
        discord.PartialEmoji(name="file_ff", id=1583000000000000001),
        discord.PartialEmoji(name="file_bsc", id=1583000000000000002),
        discord.PartialEmoji(name="file_msi", id=1583000000000000003),
        discord.PartialEmoji(name="file_win", id=1583000000000000004),
        # Эмодзи заголовка Welcome (реальный id, имя в гильдии неизвестно).
        discord.PartialEmoji(name="join_e", id=1554202269594034227),
    ]
    _roles = {999001: SimpleNamespace(id=999001),
              999002: SimpleNamespace(id=999002)}
    _members = {
        11: SimpleNamespace(id=11, display_name="Kenzhe", mention="<@11>"),
        12: SimpleNamespace(id=12, display_name="Marusya", mention="<@12>"),
        13: SimpleNamespace(id=13, display_name="Timur", mention="<@13>"),
    }

    def get_role(self, rid):
        return self._roles.get(rid)

    def get_member(self, uid):
        return self._members.get(uid)

    def get_channel(self, cid):
        return None


def _member(uid=999, name="Player"):
    return SimpleNamespace(
        id=uid, mention=f"<{uid}>", display_name=name, guild=_Guild(),
        display_avatar=_Avatar())


def _routes(guild_id, route, *, default=0, **kw):
    return {
        "info": 888, "roles": 222, "status": 999, "files": 444,
        "rules": 555, "faq": 556, "chat": 333, "social": 333,
        "ratings": 666,
    }.get(route, default)


# ------------------------------------------------------------- 1. Welcome

async def _welcome():
    from services import welcome_card
    guild = _Guild()
    member = _member(424242, "NewPlayer")
    member.guild = guild
    view = welcome_card.build_welcome_view(
        member,
        member_count=42,
        rules_channel_id=555,
        roles_channel_id=222,
        chat_channel_id=333,
        social_channel_id=333,
        info_channel_id=888,
    )
    return view


# ------------------------------------------------------------- 2. Info

async def _info():
    from services import d8_panels, channel_routing
    orig = channel_routing.configured_id
    channel_routing.configured_id = _routes
    try:
        view, reason = await d8_panels.build_slot_view(
            "info", _Guild(), CID)
    finally:
        channel_routing.configured_id = orig
    assert view is not None, reason
    return view


# ------------------------------------------------------------- 3. Roles

async def _roles():
    from services import d8_panels, channel_routing, role_catalog
    from config import BOOSTER_ROLE_ID

    role_map = {
        "iskra": 111, "yantar": 112, "moonlight": 211,
        "events": 311, "news": 312,
        "boy": 411, "girl": 412,
        "organizer": 511, "admin": 512, "bot": 513, "member": 514,
    }
    orig_map = role_catalog.role_map
    role_catalog.role_map = lambda gid: dict(role_map)
    orig_cfg = channel_routing.configured_id
    channel_routing.configured_id = _routes
    guild = _Guild()
    guild.get_role = lambda rid: (
        SimpleNamespace(id=rid) if rid == BOOSTER_ROLE_ID else None)
    try:
        view, reason = await d8_panels.build_slot_view(
            "roles", guild, CID)
    finally:
        channel_routing.configured_id = orig_cfg
        role_catalog.role_map = orig_map
    assert view is not None, reason
    return view


# ------------------------------------------------------------- 4. Status

async def _status():
    from cogs.presence import StatusCardView, StatusView

    templates = [
        {"id": "val", "display_name": "В Валоранте", "details": "online",
         "image": "https://placehold.co/600x400/1a1a2e/eee?text=VALORANT",
         "activity_type": 0, "activity_name": "VALORANT", "timer": "none"},
        {"id": "cs2", "display_name": "В CS2", "details": "online",
         "image": "https://placehold.co/600x400/16213e/eee?text=CS2",
         "activity_type": 0, "activity_name": "Counter-Strike 2",
         "timer": "none"},
        {"id": "spotify", "display_name": "Слушает Spotify",
         "details": "online",
         "image": "https://placehold.co/600x400/1e1e1e/eee?text=Spotify",
         "activity_type": 2, "activity_name": "Spotify", "timer": "none"},
    ]
    catalog = {"kill_switch": False, "templates": templates}
    card_view = StatusCardView(catalog)

    user = {
        "linked": True, "connected": True, "enabled": True,
        "template_id": "val", "status": "active",
        "first_install_used": True, "last_installed_template_id": "val",
    }
    view = StatusView(424242, catalog, user, guild_id=GID)

    # Второй ephemeral: не установлено — видна кнопка «Установить».
    user2 = dict(user, enabled=False, connected=False,
                 template_id=None, last_installed_template_id=None)
    view2 = StatusView(424242, catalog, user2, guild_id=GID)
    return [
        (card_view, "4a · Status Card (публичная)"),
        (view, "4b · Status Card (ephemeral · установлено «В Валоранте»)"),
        (view2, "4c · Status Card (ephemeral · кнопка «Установить»)"),
    ]


# ------------------------------------------------------ 5/6. Ratings cards

async def _ratings():
    from services import ratings_board

    async def _fake_rows(kind, guild_id, start, limit, offset):
        data = {
            "voice": [(11, 532800), (12, 345600), (13, 147600)],
            "msgs": [(11, 1627), (12, 834), (13, 12)],
        }[kind]
        return data[offset:offset + limit], len(data)

    orig_rows = ratings_board._rows
    ratings_board._rows = _fake_rows
    try:
        msgs = await ratings_board.render_card("msgs", _Guild(), 0)
        voice = await ratings_board.render_card("voice", _Guild(), 0)
    finally:
        ratings_board._rows = orig_rows
    return [
        (msgs, "5 · Top Messages"),
        (voice, "6 · Top Voice"),
    ]


# ------------------------------------------------------------- 7. Files

async def _files():
    from services import d8_panels, channel_routing
    orig = channel_routing.configured_id
    channel_routing.configured_id = _routes
    try:
        view, reason = await d8_panels.build_slot_view(
            "files", _Guild(), CID)
    finally:
        channel_routing.configured_id = orig
    assert view is not None, reason
    return view


async def main():
    jobs = [
        (_welcome(), "1 · Welcome Card"), (_info(), "2 · Info Card"),
        (_roles(), "3 · Roles Card"),
    ]
    jobs += await _status()
    jobs += await _ratings()
    jobs.append((_files(), "7 · Files Card"))
    parts = []
    for coro, label in jobs:
        try:
            view = await coro if asyncio.iscoroutine(coro) else coro
            parts.append(_prev_render(view, label))
        except Exception:  # noqa: BLE001
            import traceback
            tb = html.escape(traceback.format_exc())
            parts.append(
                '<div class="panel"><div class="pname">'
                f'{label} — ОШИБКА</div><pre>{tb}</pre></div>')
    page = ("<!doctype html><html><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,"
            "initial-scale=1\">"
            "<title>r!z3 — превью карточек</title>"
            f"<style>{CSS}</style></head>"
            "<body><h1>r!z3 · превью карточек</h1>"
            f"{''.join(parts)}</body></html>")
    OUT.write_text(page, encoding="utf-8")
    print(f"written: {OUT}")


if __name__ == "__main__":
    asyncio.run(main())
