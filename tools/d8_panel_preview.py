"""HTML-preview интегрированных D8-панелей (Discord-dark mock).

Собирает реальные view-строители services/d8_panels + ephemeral
фабрики services/panel_factories с фиктивными guild/channel и
сериализует to_components() в статический HTML. Без Discord/PG:
PG-зависимые карточки показывают честный fallback («нет данных»).

Использование:
    .venv/Scripts/python.exe tools/d8_panel_preview.py [out.html]
"""

from __future__ import annotations

import asyncio
import html
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

GID = 1196165488565289012
CID = 555000111222333444

# Фиктивные ID каналов — только для preview, не продакшен-настройки.
ROUTES = {
    "info": CID, "roles": CID + 1, "bots": CID + 2, "tickets": CID + 3,
    "ratings": CID + 4, "org": CID + 5, "rules": CID + 6,
    "chat": CID + 7, "ticket": CID + 8, "social": CID + 9,
}


def _guild():
    return SimpleNamespace(
        id=GID,
        name="r!z3 community",
        description="Тестовое сообщество для превью панелей.",
        get_member=lambda uid: SimpleNamespace(
            id=uid, display_name="Участник", bot=False,
            display_avatar=SimpleNamespace(url=""),
        ),
        get_role=lambda rid: (
            SimpleNamespace(id=rid, name="Бустер")
            if rid == 1207709399016013887 else None
        ),
        icon=None,
    )


# ---------------------------------------------------------------- markdown


# Эмодзи-иконки Files Card: в Discord это кастомные эмодзи гильдии,
# в превью показываем исходные локальные PNG 128×128.
_LOCAL_EMOJI = {
    "file_ff": "../assets/panels/file_icons/ff.png",
    "file_bsc": "../assets/panels/file_icons/bs_cleaner.png",
    "file_msi": "../assets/panels/file_icons/msi.png",
    "file_win": "../assets/panels/file_icons/windows.png",
}


def _md(text: str) -> str:
    """Минимальный markdown→HTML: **bold**, `code`, [t](u), -# мелкий."""
    out = html.escape(text)
    import re
    out = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", out)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(
        r"\[([^\]]+)\]\((https://[^)\s]+)\)",
        r'<a href="\2">\1</a>', out)
    # Кастомные эмодзи <:name:id> / <a:name:id> → реальные CDN-картинки.
    # Анимированные (<a:>) — .gif, статические — .png с gif-fallback.
    def _ce(m):
        animated, _name, eid = m.group(1), m.group(2), m.group(3)
        local = _LOCAL_EMOJI.get(_name)
        if local:
            return (f'<img class="emoji" alt=":{_name}:" '
                    f'src="{local}">')
        src = f"https://cdn.discordapp.com/emojis/{eid}."
        if animated:
            return (f'<img class="emoji" alt=":{_name}:" '
                    f'src="{src}gif">')
        return (f'<img class="emoji" alt=":{_name}:" '
                f'src="{src}png" onerror="this.src=\'{src}gif\'">')
    out = re.sub(r"&lt;(a?):([A-Za-z0-9_]+):(\d+)&gt;", _ce, out)
    # Упоминание роли <@&id> → @метка как в Discord.
    out = re.sub(r"&lt;@&amp;(\d+)&gt;",
                 r'<span style="color:#c9cdfb">@роль</span>', out)
    lines = []
    for line in out.split("\n"):
        if line.startswith("-# "):
            lines.append(f'<div class="foot">{line[3:]}</div>')
        else:
            lines.append(line.replace("\n", "<br>"))
    return "<br>".join(lines)


# ---------------------------------------------------------------- renderer

_BTN_STYLES = {
    1: ("#5865f2", "#fff"),   # primary
    2: ("#248046", "#fff"),   # success
    3: ("#da373c", "#fff"),   # danger
    4: ("#4e5058", "#dbdee1"),  # secondary
    5: ("#4e5058", "#dbdee1"),  # secondary (link)
}


def _btn(node: dict) -> str:
    label = html.escape(str(node.get("label") or "…"))
    emoji = node.get("emoji") or {}
    emoji_html = ""
    if isinstance(emoji, dict) and emoji.get("id"):
        # Кастомный эмодзи гильдии — реальный CDN-рендер. Для
        # анимированных emoji .png может не отдаться — fallback .gif.
        eid = emoji["id"]
        emoji_html = (
            f'<img class="emoji" alt=":{emoji.get("name","")}:" '
            f'src="https://cdn.discordapp.com/emojis/{eid}.png" '
            f'onerror="this.src=\'https://cdn.discordapp.com/'
            f'emojis/{eid}.gif\'">'
        )
    url = node.get("url")
    disabled = node.get("disabled")
    style = node.get("style", 4)
    bg, fg = _BTN_STYLES.get(style, _BTN_STYLES[4])
    if disabled:
        bg, fg = "#3f4147", "#949ba4"
    cls = ' class="btn disabled"' if disabled else ' class="btn"'
    style_attr = f'style="background:{bg};color:{fg}"'
    inner = f'<span>{emoji_html}{label}</span>'
    if url:
        # Link-кнопки в Discord выглядят как secondary — рендерим
        # идентично обычной кнопке (отличие только в поведении).
        return f'<a{cls} {style_attr} href="{html.escape(url)}" target="_blank" rel="noopener">{inner}</a>'
    return f'<span{cls} {style_attr}>{inner}</span>'


def _select(node: dict) -> str:
    ph = html.escape(str(node.get("placeholder") or "Выберите…"))
    disabled = node.get("disabled")
    opts = node.get("options") or []
    opt_html = "".join(
        f'<div class="opt"><span>{html.escape(str(o.get("label","")))}</span>'
        f'<small>{html.escape(str(o.get("description") or ""))}</small></div>'
        for o in opts[:8]
    )
    cls = "select disabled" if disabled else "select"
    badge = '<span class="badge">disabled</span>' if disabled else ""
    return (f'<div class="{cls}">{badge}<div class="ph">{ph}</div>'
            f'{opt_html}</div>')


def _render(node, out: list[str]) -> None:
    if isinstance(node, list):
        for v in node:
            _render(v, out)
        return
    if not isinstance(node, dict):
        return
    t = node.get("type")
    if t == 17:  # Container
        out.append('<div class="container">')
        _render(node.get("components"), out)
        out.append("</div>")
    elif t == 1:  # ActionRow
        out.append('<div class="row">')
        _render(node.get("components"), out)
        out.append("</div>")
    elif t == 10:  # TextDisplay
        out.append(f'<div class="text">{_md(str(node.get("content","")))}</div>')
    elif t == 9:  # Section
        acc = node.get("accessory") or {}
        thumb = ""
        if acc.get("type") == 11:  # Thumbnail
            media = acc.get("media") or ""
            # Только реальные URL/локальные файлы — attachment:// без
            # файла показываем честной заглушкой, а не битой картинкой.
            if media and not str(media).startswith(("http", "../", "data:")):
                thumb = (f'<div class="gallery ph">'
                         f'{html.escape(str(media))}</div>')
            elif media:
                thumb = (f'<img class="thumb" src="{html.escape(media)}" alt="">')
        out.append(f'<div class="section"><div>{_md(str(node.get("text_display",{}).get("content","") if isinstance(node.get("text_display"),dict) else ""))}</div>{thumb}</div>')
    elif t == 14:  # Separator
        out.append('<hr class="sep">')
    elif t == 12:  # MediaGallery
        items = node.get("items") or []
        for it in items[:4]:
            media = it.get("media") if isinstance(it, dict) else None
            if media and str(media).startswith(("http", "../", "data:")):
                out.append(f'<img class="gallery" src="{html.escape(str(media))}" alt="">')
            elif media:
                out.append(f'<div class="gallery ph">{html.escape(str(media))}</div>')
    elif t == 2:
        out.append(_btn(node))
    elif t == 3:
        out.append(_select(node))
    else:
        _render(node.get("components"), out)


CSS = """
body{background:#313338;color:#dbdee1;font-family:'gg sans','Segoe UI',sans-serif;margin:0;padding:24px}
h1{font-size:20px;color:#f2f3f5}.sub{color:#949ba4;font-size:13px;margin-bottom:24px}
.panel{max-width:720px;margin:0 auto 48px}
.msg{background:#2b2d31;border-radius:8px;padding:16px;position:relative}
.msg::before{content:"";position:absolute;left:-40px;top:0;width:32px;height:32px;border-radius:50%;background:linear-gradient(135deg,#5865f2,#eb459e)}
.container{background:#111214;border:1px solid #3f4147;border-radius:8px;padding:12px 16px;margin:8px 0}
.row{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0}
.text{white-space:pre-wrap;line-height:1.45;font-size:14px}
.foot{color:#949ba4;font-size:11px}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-width:80px;padding:8px 14px;border-radius:4px;font-size:13px;font-weight:500;border:none;cursor:default;text-decoration:none}
.btn.disabled{opacity:.55}
.emoji{width:20px;height:20px;object-fit:contain;vertical-align:-4px}
.select{border:1px solid #3f4147;border-radius:4px;padding:10px 12px;margin:8px 0;background:#1e1f22;max-width:420px}
.select.disabled{opacity:.6}
.select .ph{color:#949ba4;font-size:13px}
.opt{display:flex;justify-content:space-between;gap:12px;padding:6px 0;border-top:1px solid #2b2d31;font-size:13px}
.opt small{color:#949ba4}
.badge{float:right;font-size:10px;color:#f0b232;border:1px solid #f0b232;border-radius:3px;padding:1px 6px}
.section{display:flex;gap:12px;align-items:center}
.thumb{width:64px;height:64px;border-radius:8px;object-fit:cover}
.gallery{max-width:100%;border-radius:8px;margin:6px 0}
.gallery.ph{background:#1e1f22;padding:40px;text-align:center;color:#949ba4}
.sep{border:none;border-top:1px solid #3f4147;margin:10px 0}
code{background:#1e1f22;padding:1px 5px;border-radius:3px;font-size:12px}
a{color:#00a8fc}
.pname{font-size:12px;color:#f0b232;margin:0 0 6px 46px;font-family:monospace}
h2{color:#dbdee1;font-size:16px;margin:28px 0 12px}
"""


async def _panel_cards() -> list[tuple[str, object]]:
    """(заголовок, LayoutView) для каждого слота."""
    from services import d8_panels, ratings_board

    guild = _guild()
    out = []

    # Preview-данные для рейтингов: реальный layout, фейковые строки.
    # В проде _rows читает PG — здесь подменяем только для рендера.
    orig_rows = ratings_board._rows

    async def fake_rows(kind, guild_id, start, limit, offset):
        sample = {
            "rep": [(UID := 555000999888777666, 80),
                    (555000999888777667, 45), (555000999888777668, 20)],
            "voice": [(UID, 5400), (555000999888777667, 3600)],
            "msgs": [(UID, 128), (555000999888777667, 64)],
        }
        rows = sample.get(kind, [])
        return rows[offset:offset + limit], len(rows)

    from services import channel_routing
    orig_cfg = channel_routing.configured_id
    channel_routing.configured_id = lambda gid, route, **kw: ROUTES.get(
        route, 0)

    ratings_board._rows = fake_rows
    try:
        async def add(slot):
            try:
                view, reason = await d8_panels.build_slot_view(
                    slot, guild, CID)
            except Exception as exc:  # noqa: BLE001
                view, reason = None, f"error: {exc}"
            out.append((slot, view, reason))

        for slot in d8_panels.ALL_SLOTS:
            if slot == "org":
                continue  # org — существующий OrgPanelView, отдельно
            await add(slot)
    finally:
        ratings_board._rows = orig_rows
        channel_routing.configured_id = orig_cfg
    return out


async def _org_card():
    try:
        from views.org_role_view import OrgPanelView, load_state
        return OrgPanelView(guild=_guild(), state=load_state())
    except Exception as exc:  # noqa: BLE001
        return None


async def _ephemeral_cards() -> list[tuple[str, object]]:
    """Ephemeral-фабрики — честный рендер или fallback."""
    from services import panel_factories
    from services import channel_routing

    guild = _guild()
    user = SimpleNamespace(
        id=555000999888777666, bot=False,
        display_name="Участник",
        display_avatar=SimpleNamespace(
            url="https://cdn.discordapp.com/embed/avatars/0.png"),
    )
    interaction = SimpleNamespace(
        guild=guild, guild_id=GID, channel_id=CID, user=user,
        response=SimpleNamespace(),
    )

    # channel_routing → фиктивные ID для preview
    orig = channel_routing.configured_id
    channel_routing.configured_id = lambda gid, route, **kw: ROUTES.get(
        route, 0)
    try:
        cards = []
        for surface, factories in panel_factories.FACTORIES.items():
            for route, factory in factories.items():
                title = f"{surface}/{route} (ephemeral)"
                try:
                    kwargs = await factory(interaction)
                    view = kwargs.get("view")
                except Exception as exc:  # noqa: BLE001
                    view = None
                    title += f" — недоступно ({type(exc).__name__})"
                cards.append((title, view))
        return cards
    finally:
        channel_routing.configured_id = orig


async def main() -> None:
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else (
        ROOT / "docs" / "d8_panels_preview.html")

    panels = await _panel_cards()
    org = await _org_card()
    ephemerals = await _ephemeral_cards()

    parts = [
        "<!doctype html><html lang=ru><head><meta charset=utf-8>",
        "<meta name=viewport content='width=device-width,initial-scale=1'>",
        f"<title>D8 panels preview</title><style>{CSS}</style></head><body>",
        "<h1>D8 · постоянные панели — предпросмотр</h1>",
        "<div class=sub>Реальные CV2-компоненты (to_components → HTML mock). "
        "Ephemeral-карточки требуют PG/Discord — показан fallback.</div>",
    ]

    def emit(title: str, view) -> None:
        parts.append(
            f'<div class="panel"><div class="pname">{html.escape(title)}'
            '</div><div class="msg">')
        if view is None:
            parts.append(
                '<div class="container"><div class="text">'
                "панель не построена — нет данных/настроек "
                "(fail-closed)</div></div>")
        else:
            body: list[str] = []
            try:
                _render(view.to_components(), body)
            except Exception as exc:  # noqa: BLE001
                body.append(f'<div class="text">render error: {exc}</div>')
            parts.extend(body)
        parts.append("</div></div>")

    parts.append("<h2>Публичные панели</h2>")
    for slot, view, reason in panels:
        emit(f"slot: {slot}" + (f" ({reason})" if reason else ""), view)
    emit("slot: org (OrgPanelView)", org)

    parts.append("<h2>Личные ephemeral-карточки</h2>")
    for title, view in ephemerals:
        emit(title, view)

    parts.append("</body></html>")
    out_path.write_text("".join(parts), encoding="utf-8")
    print(f"written: {out_path}")


if __name__ == "__main__":
    asyncio.run(main())
