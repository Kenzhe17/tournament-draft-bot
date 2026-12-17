"""I9.6 — единый финальный preview ``docs/riz3_final_preview.html``.

Самодостаточный HTML: все изображения — data URI. Секции:

- реальные CV2-панели (to_components → HTML mock, как
  tools/d8_panel_preview.py) с утверждёнными иллюстрациями;
- presence social (demo — внешний сервис недоступен в preview);
- 20 цветовых оформлений (точные HEX-градиенты + иконки);
- 9 дополнительных значков ролей;
- 15 core-эмодзи;
- I9.7: каталог 20 коллекционных значков (те же PNG ролей I8.8),
  коллекция, 4 кейса с реальными шансами, примеры значков
  рядом с никнеймом в карточках/рейтингах;
- 4 мини-игры G2.3/G3 (реальные рендеры + GIF монеты + правила);
- Whoami / Quiz Time / магазин / коллекция / кошелёк / рейтинги
  (real render или честный fail-closed/fallback, DEMO помечен).

Тёмная/светлая темы и мобильный режим — переключатели в шапке.

Использование:
    python tools/final_preview.py [out.html]
"""

from __future__ import annotations

import asyncio
import base64
import html
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

GID = 1196165488565289012
CID = 555000111222333444
UID = 555000999888777666

ROUTES = {
    "info": CID, "roles": CID + 1, "bots": CID + 2, "tickets": CID + 3,
    "ratings": CID + 4, "org": CID + 5, "rules": CID + 6,
    "chat": CID + 7, "ticket": CID + 8, "social": CID + 9,
}

# ---------------------------------------------------------------- assets

_ASSET_CACHE: dict[str, str] = {}


def data_uri(rel: str) -> str:
    """data: URI для файла репозитория (кэшируется)."""
    if rel in _ASSET_CACHE:
        return _ASSET_CACHE[rel]
    path = ROOT / rel
    mime = {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".webp": "image/webp", ".gif": "image/gif",
    }.get(path.suffix.lower(), "application/octet-stream")
    uri = f"data:{mime};base64," + base64.b64encode(
        path.read_bytes()).decode("ascii")
    _ASSET_CACHE[rel] = uri
    return uri


# attachment://name → data URI (иллюстрации карточек)
ART_FILES = {
    "info.webp": "assets/panels/info.webp",
    "roles_top.webp": "assets/panels/roles_top.webp",
    "roles_bottom.webp": "assets/panels/roles_bottom.webp",
    "social.jpg": "assets/social/social.jpg",
    "queue_banner.png": "assets/queue_banner.png",
}


def art_uri(name: str) -> str | None:
    rel = ART_FILES.get(name)
    return data_uri(rel) if rel else None


# ---------------------------------------------------------------- markdown


def _md(text: str) -> str:
    out = html.escape(text)
    import re
    import time as _time

    def _ts(m):
        delta = max(0, int(m.group(1)) - int(_time.time()))
        return (f'<span style="color:#f0b232">'
                f'⏱ {delta // 60}:{delta % 60:02d}</span>')

    out = re.sub(r"&lt;t:(\d+):R&gt;", _ts, out)
    out = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", out)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(
        r"\[([^\]]+)\]\((https://[^)\s]+)\)",
        r'<a href="\2">\1</a>', out)
    lines = []
    for line in out.split("\n"):
        if line.startswith("-# "):
            lines.append(f'<div class="foot">{line[3:]}</div>')
        else:
            lines.append(line.replace("\n", "<br>"))
    return "<br>".join(lines)


# ---------------------------------------------------------------- renderer

_BTN_STYLES = {
    1: ("#5865f2", "#fff"), 2: ("#248046", "#fff"),
    3: ("#da373c", "#fff"), 4: ("#4e5058", "#dbdee1"),
    5: ("#4e5058", "#dbdee1"),
}


def _btn(node: dict) -> str:
    label = html.escape(str(node.get("label") or "…"))
    url = node.get("url")
    disabled = node.get("disabled")
    style = node.get("style", 4)
    bg, fg = _BTN_STYLES.get(style, _BTN_STYLES[4])
    if disabled:
        bg, fg = "#3f4147", "#949ba4"
    cls = ' class="btn disabled"' if disabled else ' class="btn"'
    style_attr = f'style="background:{bg};color:{fg}"'
    inner = f'<span>{label}</span>'
    if url:
        return (f'<a class="btn link" style="{style_attr}" '
                f'href="{html.escape(url)}" target="_blank" '
                f'rel="noopener">{inner}</a>')
    return f'<span{cls} {style_attr}>{inner}</span>'


def _select(node: dict) -> str:
    ph = html.escape(str(node.get("placeholder") or "Выберите…"))
    disabled = node.get("disabled")
    opts = node.get("options") or []
    opt_html = "".join(
        f'<div class="opt"><span>{html.escape(str(o.get("label","")))}</span>'
        f'<small>{html.escape(str(o.get("description") or ""))}</small></div>'
        for o in opts
    )
    cls = "select disabled" if disabled else "select"
    badge = '<span class="badge">disabled</span>' if disabled else ""
    return (f'<div class="{cls}">{badge}<div class="ph">{ph}</div>'
            f'{opt_html}</div>')


def _media_src(media) -> str | None:
    """attachment://X → data URI; http(s) → как есть; прочее → None.

    media может быть строкой или {"url": ...} (CV2 serialization).
    """
    if isinstance(media, dict):
        media = media.get("url")
    if not isinstance(media, str):
        return None
    if media.startswith("attachment://"):
        return art_uri(media.split("://", 1)[1])
    if media.startswith("https://"):
        return media
    return None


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
        if acc.get("type") == 11:
            src = _media_src(acc.get("media") or "")
            thumb = (f'<img class="thumb" src="{html.escape(src)}" alt="">'
                     if src else "")
        td = node.get("text_display")
        txt = td.get("content", "") if isinstance(td, dict) else ""
        out.append(f'<div class="section"><div>{_md(str(txt))}</div>{thumb}</div>')
    elif t == 14:
        out.append('<hr class="sep">')
    elif t == 12:  # MediaGallery
        for it in (node.get("items") or [])[:4]:
            media = it.get("media") if isinstance(it, dict) else None
            src = _media_src(media)
            raw = media.get("url") if isinstance(media, dict) else media
            if src:
                out.append(f'<img class="gallery" src="{html.escape(src)}" alt="">')
            elif raw:
                out.append(f'<div class="gallery ph">'
                           f'{html.escape(str(raw))}</div>')
    elif t == 2:
        out.append(_btn(node))
    elif t == 3:
        out.append(_select(node))
    else:
        _render(node.get("components"), out)


# ---------------------------------------------------------------- panels


def _guild():
    return SimpleNamespace(
        id=GID, name="r!z3 community",
        description="Тестовое сообщество для превью панелей.",
        get_member=lambda uid: SimpleNamespace(
            id=uid, display_name="Участник", bot=False,
            display_avatar=SimpleNamespace(url="")),
        get_role=lambda rid: (
            SimpleNamespace(id=rid, name="Бустер")
            if rid == 1207709399016013887 else None),
        icon=None,
    )


async def _panel_cards() -> list[tuple[str, str, object]]:
    """(slot, kind[real|demo|failclosed], view|None)."""
    from services import d8_panels, ratings_board, role_catalog
    from services import channel_routing

    guild = _guild()

    # Полный role_map → все селекты заполнены реальными названиями.
    full_map = {r.id: 900000 + i
                for i, r in enumerate(role_catalog.load_catalog())}
    orig_rm = role_catalog.role_map
    role_catalog.role_map = lambda gid: dict(full_map)

    orig_rows = ratings_board._rows

    async def fake_rows(kind, guild_id, start, limit, offset):
        sample = {
            "rep": [(UID, 80), (555000999888777667, 45),
                    (555000999888777668, 20)],
            "voice": [(UID, 5400), (555000999888777667, 3600)],
            "msgs": [(UID, 128), (555000999888777667, 64)],
        }
        rows = sample.get(kind, [])
        return rows[offset:offset + limit], len(rows)

    orig_cfg = channel_routing.configured_id
    channel_routing.configured_id = lambda gid, route, **kw: ROUTES.get(
        route, 0)
    ratings_board._rows = fake_rows

    out = []
    try:
        for slot in d8_panels.ALL_SLOTS:
            if slot == "org":
                continue
            try:
                view, reason = await d8_panels.build_slot_view(
                    slot, guild, CID)
            except Exception as exc:  # noqa: BLE001
                view, reason = None, f"error: {exc}"
            kind = "real" if view is not None else "failclosed"
            out.append((slot, kind, view))
    finally:
        ratings_board._rows = orig_rows
        channel_routing.configured_id = orig_cfg
        role_catalog.role_map = orig_rm
    return out


async def _social_card():
    """Каноническая социальная карточка (real builder)."""
    from cogs.social_panels import _panel_view
    try:
        return _panel_view(guild_id=GID, channel_id=ROUTES["social"])
    except Exception as exc:  # noqa: BLE001
        return None


async def _org_card():
    try:
        from views.org_role_view import OrgPanelView, load_state
        return OrgPanelView(guild=_guild(), state=load_state())
    except Exception:  # noqa: BLE001
        return None


async def _ephemeral_cards() -> list[tuple[str, object]]:
    from services import panel_factories, channel_routing

    guild = _guild()
    user = SimpleNamespace(
        id=UID, bot=False, display_name="Участник",
        display_avatar=SimpleNamespace(
            url="https://cdn.discordapp.com/embed/avatars/0.png"))
    interaction = SimpleNamespace(
        guild=guild, guild_id=GID, channel_id=CID, user=user,
        response=SimpleNamespace())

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
                    cards.append((title, kwargs.get("view")))
                except Exception as exc:  # noqa: BLE001
                    cards.append(
                        (title + f" — недоступно ({type(exc).__name__})",
                         None))
        return cards
    finally:
        channel_routing.configured_id = orig


# ---------------------------------------------------------------- static

CSS = """
:root{
 --bg:#313338;--panel:#2b2d31;--container:#111214;--border:#3f4147;
 --text:#dbdee1;--bright:#f2f3f5;--dim:#949ba4;--link:#00a8fc;
 --btn2:#248046;--input:#1e1f22;--code:#1e1f22;
}
body.light{
 --bg:#ffffff;--panel:#f2f3f5;--container:#ffffff;--border:#d4d7dc;
 --text:#313338;--bright:#060607;--dim:#5c5e66;--link:#0068e0;
 --input:#f7f8fa;--code:#f2f3f5;
}
*{box-sizing:border-box}
body{background:var(--bg);color:var(--text);
 font-family:'gg sans','Segoe UI',sans-serif;margin:0;padding:24px}
h1{font-size:20px;color:var(--bright)}
.sub{color:var(--dim);font-size:13px;margin-bottom:16px}
.toolbar{position:sticky;top:0;background:var(--bg);padding:10px 0;
 z-index:9;display:flex;gap:8px;flex-wrap:wrap;border-bottom:1px solid var(--border)}
.tbtn{background:var(--input);border:1px solid var(--border);color:var(--text);
 border-radius:6px;padding:6px 12px;font-size:12px;cursor:pointer}
.tbtn.on{background:var(--btn2);color:#fff;border-color:var(--btn2)}
.stage{max-width:860px;margin:0 auto}
.stage.mobile{max-width:400px}
.panel{margin:0 auto 40px}
.pname{font-size:12px;color:#f0b232;margin:0 0 6px 46px;font-family:monospace}
.msg{background:var(--panel);border-radius:8px;padding:16px;position:relative}
.msg::before{content:"";position:absolute;left:-40px;top:0;width:32px;height:32px;
 border-radius:50%;background:linear-gradient(135deg,#5865f2,#eb459e)}
.container{background:var(--container);border:1px solid var(--border);
 border-radius:8px;padding:12px 16px;margin:8px 0}
.row{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0}
.text{white-space:pre-wrap;line-height:1.45;font-size:14px}
.foot{color:var(--dim);font-size:11px}
.btn{display:inline-flex;align-items:center;justify-content:center;
 min-width:80px;padding:8px 14px;border-radius:4px;font-size:13px;
 font-weight:500;border:none;text-decoration:none}
.btn.disabled{opacity:.55}
.btn.link{opacity:.9}
.select{border:1px solid var(--border);border-radius:4px;padding:10px 12px;
 margin:8px 0;background:var(--input);max-width:420px}
.select.disabled{opacity:.6}
.select .ph{color:var(--dim);font-size:13px}
.opt{display:flex;justify-content:space-between;gap:12px;padding:6px 0;
 border-top:1px solid var(--border);font-size:13px}
.opt small{color:var(--dim)}
.badge{float:right;font-size:10px;color:#f0b232;border:1px solid #f0b232;
 border-radius:3px;padding:1px 6px}
.section{display:flex;gap:12px;align-items:center}
.thumb{width:64px;height:64px;border-radius:8px;object-fit:cover}
.gallery{max-width:100%;border-radius:8px;margin:6px 0;display:block}
.gallery.ph{background:var(--input);padding:40px;text-align:center;
 color:var(--dim)}
.sep{border:none;border-top:1px solid var(--border);margin:10px 0}
code{background:var(--code);padding:1px 5px;border-radius:3px;font-size:12px}
a{color:var(--link)}
h2{color:var(--text);font-size:16px;margin:30px 0 12px}
h3{color:var(--dim);font-size:13px;margin:18px 0 8px;font-weight:600}
.tag{display:inline-block;font-size:10px;border-radius:3px;padding:1px 6px;
 margin-left:8px;vertical-align:middle}
.tag.real{color:#3ba55c;border:1px solid #3ba55c}
.tag.demo{color:#f0b232;border:1px solid #f0b232}
.tag.fail{color:#ed4245;border:1px solid #ed4245}
.tag.block{color:#ed4245;border:1px solid #ed4245;background:#3f1113}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));
 gap:10px}
.cell{background:var(--panel);border:1px solid var(--border);
 border-radius:8px;padding:10px;text-align:center;font-size:12px}
.cell img{max-width:100%;border-radius:6px;display:block;margin:0 auto 6px}
.swatch{height:14px;border-radius:4px;margin:6px 0}
.nickrow{display:flex;align-items:center;gap:8px;padding:6px 10px;
 background:var(--panel);border-radius:6px;margin:4px 0;font-size:14px}
.nickrow .ava{width:32px;height:32px;border-radius:50%;
 background:linear-gradient(135deg,#5865f2,#eb459e);flex:none}
.nickicon{width:20px;height:20px;object-fit:contain}
table.rules{border-collapse:collapse;width:100%;font-size:13px}
table.rules th,table.rules td{border:1px solid var(--border);
 padding:6px 10px;text-align:left}
table.rules th{color:var(--dim);font-weight:600}
.legend{background:var(--container);border:1px solid var(--border);
 border-radius:8px;padding:12px 16px;font-size:12px;color:var(--dim)}
"""

JS = """
function setTheme(t){document.body.classList.toggle('light',t==='light');
 document.getElementById('th-dark').classList.toggle('on',t==='dark');
 document.getElementById('th-light').classList.toggle('on',t==='light');}
function setMobile(m){document.getElementById('stage').classList.toggle('mobile',m);
 document.getElementById('mb-on').classList.toggle('on',m);
 document.getElementById('mb-off').classList.toggle('on',!m);}
"""


def _tag(kind: str) -> str:
    labels = {"real": "REAL · to_components", "demo": "DEMO данные",
              "failclosed": "FAIL-CLOSED", "block": "БЛОКЕР"}
    return f'<span class="tag {kind}">{labels[kind]}</span>'


def _panel_html(title: str, kind: str, view) -> str:
    parts = [f'<div class="panel"><div class="pname">{html.escape(title)}'
             f'{_tag(kind)}</div><div class="msg">']
    if view is None:
        parts.append('<div class="container"><div class="text">'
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
    return "".join(parts)


def _static_card(title: str, inner: str, kind: str = "demo") -> str:
    return (f'<div class="panel"><div class="pname">{html.escape(title)}'
            f'{_tag(kind)}</div><div class="msg"><div class="container">'
            f'{inner}</div></div></div>')


# ------------------------------------------------------- static sections


def _roles_showcase() -> str:
    """20 цветовых оформлений: градиент + иконка + ник справа."""
    from services import role_catalog
    parts = ['<div class="grid">']
    catalog = {r.id: r for r in role_catalog.load_catalog()}
    # Ник-строка демо: градиентный «дисплей» роли приближён CSS-градиентом.
    for group_label, group in (("Обычные (15)", "regular"),
                               ("Бустерские (5)", "booster")):
        parts.append(f'<h3>{group_label}</h3>')
        for r in role_catalog.by_group(group):
            icon = data_uri(f"assets/{r.file}")
            c1, c2 = r.colors
            parts.append(
                f'<div class="cell">'
                f'<img src="{icon}" alt="{html.escape(r.id)}" '
                f'style="width:64px;height:64px;object-fit:contain">'
                f'<div class="swatch" style="background:linear-gradient('
                f'90deg,{c1},{c2})"></div>'
                f'<b>{html.escape(r.name)}</b><br>'
                f'<code>{c1} → {c2}</code><br>'
                f'<span class="foot">{r.id}</span></div>')
    parts.append("</div>")
    # Пример отображения справа от никнейма
    parts.append(
        '<h3>Как выглядит справа от никнейма (демо)</h3>'
        '<div class="msg"><div class="container">')
    for r in list(role_catalog.by_group("regular"))[:6]:
        icon = data_uri(f"assets/{r.file}")
        parts.append(
            f'<div class="nickrow"><div class="ava"></div>'
            f'<span><b style="color:{r.colors[0]}">Участник</b></span>'
            f'<img class="nickicon" src="{icon}" alt="">'
            f'<span class="foot">{html.escape(r.name)}</span></div>')
    parts.append(
        '<div class="foot" style="margin-top:6px">'
        'Discord показывает иконку роли рядом с ником при role icon '
        '(boost ≥2); градиент двухцветный — color + secondary_color. '
        'Точные HEX — из утверждённого catalog.json.</div>'
        '</div></div>')
    return "".join(parts)


def _badges_showcase() -> str:
    from services import role_catalog
    parts = ['<div class="grid">']
    for group, label in (("notification", "Уведомления (3)"),
                         ("functional", "Функциональные (6)")):
        parts.append(f'<h3>{label}</h3>')
        for r in role_catalog.by_group(group):
            icon = data_uri(f"assets/{r.file}")
            c1, c2 = r.colors
            sa = "self-assign" if r.self_assign else "admin-only"
            parts.append(
                f'<div class="cell"><img src="{icon}" alt="" '
                f'style="width:56px;height:56px;object-fit:contain">'
                f'<b>{html.escape(r.name)}</b><br>'
                f'<code>{c1} → {c2}</code><br>'
                f'<span class="foot">{r.id} · {sa}</span></div>')
    parts.append("</div>")
    return "".join(parts)


def _emoji_showcase() -> str:
    from config import ASSET_EMOJIS, ASSET_EMOJI_FALLBACKS, \
        ASSET_EMOJI_USAGE
    parts = ['<div class="grid">']
    for key in ASSET_EMOJIS:
        path = ROOT / "assets" / "emoji" / f"{key}.png"
        img = data_uri(f"assets/emoji/{key}.png") if path.exists() \
            else ""
        parts.append(
            f'<div class="cell">'
            + (f'<img src="{img}" alt="{key}" '
               f'style="width:48px;height:48px;object-fit:contain">'
               if img else "")
            + f'<b>:{key}:</b><br>'
            f'<span class="foot">fallback {ASSET_EMOJI_FALLBACKS.get(key,"")}'
            f' · {ASSET_EMOJI_USAGE.get(key,"")}</span></div>')
    parts.append("</div>")
    parts.append(
        '<div class="foot" style="margin-top:8px">'
        'Custom emoji ID — env EMOJI_ASSET_*; без ID показывается '
        'Unicode fallback. Существующие rank-эмблемы и GIF монеты '
        'не заменяются.</div>')
    return "".join(parts)


def _badge_catalog_section() -> str:
    """I9.7 — коллекционный каталог значков: 20 PNG I8.8 как
    custom emoji badge_<key>, редкости/цены, коллекция, кейсы,
    примеры отображения рядом с никнеймом."""
    from services import role_catalog
    from services.badge_catalog import badge_shop_items
    from storage.case_store import DEFAULT_CASE_DROP_RATES
    from config import BADGE_EMOJI_FALLBACKS

    items = badge_shop_items()
    parts = ['<h2>I9.7 · Коллекционные значки (20)</h2>']
    parts.append(
        '<div class="legend" style="margin-bottom:12px">'
        'Те же 20 PNG, что у цветовых ролей I8.8 '
        '(<code>assets/roles/&lt;key&gt;.png</code>), зарегистрированные '
        'как отдельные custom emoji <code>badge_&lt;key&gt;</code> '
        '(env <code>EMOJI_BADGE_*</code>). Значки и цветовые Discord-роли '
        'полностью независимы. Без custom ID — Unicode fallback.</div>')

    # --- каталог ---
    rarity_label = {"basic": "Basic", "premium": "Premium",
                    "elite": "Elite", "special": "Special"}
    for group_label, group in (("Основные (15)", "regular"),
                               ("Бустерские (5)", "booster")):
        parts.append(f'<h3>{group_label}</h3><div class="grid">')
        for it in items:
            key = it.id[len("badge_"):]
            asset = role_catalog.get(key)
            if asset is None or asset.group != group:
                continue
            img = data_uri(f"assets/{asset.file}")
            fb = BADGE_EMOJI_FALLBACKS.get(it.id, "")
            parts.append(
                f'<div class="cell">'
                f'<img src="{img}" alt="{html.escape(key)}" '
                f'style="width:56px;height:56px;object-fit:contain">'
                f'<b>{html.escape(it.name)}</b><br>'
                f'<span class="foot">{rarity_label[it.rarity.value]} · '
                f'{it.price} монет · :{it.id}: · fallback {fb}</span></div>')
        parts.append('</div>')

    # --- коллекция (demo) ---
    parts.append('<h3>Коллекция — значки рядом с никнеймом (demo)</h3>')
    parts.append(
        '<div class="msg"><div class="container">')
    demo_badges = [it for it in items
                   if it.id in ("badge_sun", "badge_sakura",
                                "badge_shadow", "badge_kitsune")]
    nicks = [("Участник", ["badge_sun", "badge_sakura"]),
             ("Игрок", ["badge_jade", "badge_iris", "badge_ruby"]),
             ("Ветеран", ["badge_shadow", "badge_kitsune"])]
    for nick, bids in nicks:
        icons = "".join(
            f'<img class="nickicon" src="{data_uri("assets/" + role_catalog.get(b[6:]).file)}" alt="">'
            for b in bids if role_catalog.get(b[6:]))
        parts.append(
            f'<div class="nickrow"><div class="ava"></div>'
            f'<span><b>{nick}</b></span>{icons}</div>')
    parts.append(
        '<div class="foot" style="margin-top:6px">Экипированные значки '
        'отображаются рядом с никнеймом через format_player_name — '
        'турнирные карточки, составы, рейтинги и прочие существующие '
        'места. Новых мест отображения I9.7 не добавляет.</div>')
    parts.append('</div></div>')

    # --- 4 кейса ---
    case_meta = {"basic": ("Basic", 200), "premium": ("Premium", 500),
                 "elite": ("Elite", 1000), "special": ("Special", 2000)}
    parts.append('<h3>Четыре кейса — новые шансы (I9.7)</h3>')
    parts.append('<table class="rules"><tr><th>Кейс</th><th>Цена</th>'
                 '<th>Предмет</th><th>Монеты</th><th>Ничего</th></tr>')
    for cid in ("basic", "premium", "elite", "special"):
        rates = DEFAULT_CASE_DROP_RATES[cid]
        total = sum(rates.values())
        item_p = sum(v for k, v in rates.items() if k.startswith("item_"))
        coin_p = sum(v for k, v in rates.items() if k.startswith("coins_"))
        name, price = case_meta[cid]
        parts.append(
            f'<tr><td><b>{name}</b></td><td>{price} монет</td>'
            f'<td>{item_p/total*100:.0f}%</td>'
            f'<td>{coin_p/total*100:.0f}%</td>'
            f'<td>{rates["nothing"]/total*100:.0f}%</td></tr>')
    parts.append('</table>')
    parts.append(
        '<div class="foot" style="margin:6px 0">Пулы предметов — '
        'значки соответствующей редкости (и теги, как и раньше); '
        'boosters падают только из Special-кейса. Шансы перебалансированы: '
        '+5 п.п. к предмету в младших кейсах, «ничего» 50% → 45%. '
        'Вероятности — фактические из drop_rates.</div>')

    # --- примеры в карточках/рейтингах ---
    parts.append('<h3>Примеры: турнирная карточка и рейтинг (demo)</h3>')
    card = items_by_id = {it.id: it for it in items}

    def _icon(bid: str) -> str:
        asset = role_catalog.get(bid[len("badge_"):])
        return (f'<img class="nickicon" src="{data_uri("assets/" + asset.file)}" alt="">'
                if asset else "")

    parts.append(
        '<div class="grid" style="grid-template-columns:repeat('
        'auto-fill,minmax(300px,1fr))">')
    parts.append(
        '<div class="cell" style="text-align:left">'
        '<b>ТУРНИРНАЯ КАРТОЧКА</b><br><br>'
        f'{_icon("badge_moonlight")} <b>Участник</b> '
        '<span class="foot">· ранг «Хищник» · 1 240 монет</span><br>'
        f'{_icon("badge_dawn")} <b>Игрок</b> '
        '<span class="foot">· ранг «Ветеран» · 980 монет</span><br>'
        f'{_icon("badge_cosmos")} <b>Новичок</b> '
        '<span class="foot">· без ранга</span>'
        '<div class="foot" style="margin-top:6px">format_player_name / '
        'display_name_for — существующий механизм ника+значок.</div></div>')
    parts.append(
        '<div class="cell" style="text-align:left">'
        '<b>РЕЙТИНГ REP</b><br><br>'
        f'1. {_icon("badge_kitsune")} <b>Участник</b> — <b>80 REP</b><br>'
        f'2. {_icon("badge_ether")} <b>Игрок</b> — <b>45 REP</b><br>'
        f'3. {_icon("badge_maple")} <b>Новичок</b> — <b>20 REP</b>'
        '<div class="foot" style="margin-top:6px">Рейтинги используют '
        'тот же display_name_for — значок отображается без изменения '
        'дизайна таблицы.</div></div>')
    parts.append('</div>')
    return "".join(parts)


def _games_section() -> str:
    from services import game_rules
    parts = ['<h2>Мини-игры · G2.3/G3</h2>']
    parts.append(
        '<div class="legend" style="margin-bottom:12px">'
        'Правила <code>g3.0</code>: min bet 100, max net profit '
        '10 000/сессия, выплаты floor, версия правил заморожена '
        'в сессии. RTP ≈ 80% при оптимальной стратегии.</div>')
    parts.append('<table class="rules"><tr><th>Игра</th><th>Кэф</th>'
                 '<th>Max bet</th><th>RTP</th><th>Лимит прибыли</th></tr>')
    names = {"blackjack": "Blackjack", "coin_flip": "Орёл или решка",
             "guess_number": "Угадай число", "high_low": "High-Low"}
    for g, rule in game_rules.RULES.items():
        parts.append(
            f'<tr><td>{names[g]}</td><td>×{rule.gross_percent/100:.2f}'
            f'</td><td>{rule.max_bet:,}</td><td>{rule.rtp}</td>'
            f'<td>10 000</td></tr>')
    parts.append('</table>')
    parts.append(
        '<div class="foot" style="margin:6px 0">High-Low прогресс: '
        '1.30 / 1.70 / 2.20 / 2.90 / 3.80 — выплата только после '
        '5 раундов; равное число = верный ответ.</div>')

    shots = [
        ("high_low.png", "High-Low — активная сессия"),
        ("high_low_revealed.png", "High-Low — раскрытие"),
        ("guess_hint.png", "Угадай число — подсказка"),
        ("blackjack_mid.png", "Blackjack — раздача"),
        ("blackjack_end.png", "Blackjack — итог"),
    ]
    parts.append('<div class="grid" style="grid-template-columns:'
                 'repeat(auto-fill,minmax(280px,1fr))">')
    for fn, cap in shots:
        img = data_uri(f"docs/i8_7_games_preview_assets/{fn}")
        parts.append(
            f'<div class="cell" style="text-align:left">'
            f'<img src="{img}" alt="{cap}" style="width:100%">'
            f'<div class="foot">{cap}</div></div>')
    parts.append("</div>")

    # Coin flip GIF — оригинальная анимация монеты.
    for side in ("heads", "tails"):
        gif = data_uri(f"assets/coin_flip/{side}.gif")
        parts.append(
            f'<div class="panel"><div class="pname">coin_flip · '
            f'{side}.gif{_tag("real")}</div><div class="msg">'
            f'<div class="container"><div class="text">'
            f'Орёл или решка — крутящаяся монета (оригинальный GIF, '
            f'показывается только после settlement)</div>'
            f'<img class="gallery" src="{gif}" alt="{side}"></div></div></div>')
    return "".join(parts)


def _misc_demo() -> str:
    """Presence, Whoami, Quiz, магазин — demo-карточки."""
    parts = ['<h2>Отдельные механики и состояния</h2>']

    parts.append(_static_card(
        "presence status (ephemeral) — ВЫБОР ОФОРМЛЕНИЯ",
        '<div class="text">◜ статус<br>'
        '<span class="foot">бесплатное оформление активности в Discord'
        '</span><br><br>'
        '<div class="section"><div>'
        '<b>Киберпанк</b><br><span class="foot">В сети · с таймером</span>'
        '</div></div><br>'
        '<div class="select"><div class="ph">Выбери оформление</div>'
        '<div class="opt"><span>Киберпанк</span><small>Используют: 12</small></div>'
        '<div class="opt"><span>Ретро</span><small>Используют: 8</small></div>'
        '<div class="opt"><span>Минимализм</span><small></small></div></div><br>'
        '<div class="row"><span class="btn" style="background:#248046;'
        'color:#fff"><span>Установить · Бесплатно</span></span>'
        '<span class="btn" style="background:#4e5058;color:#dbdee1">'
        '<span>Отключить</span></span>'
        '<span class="btn" style="background:#4e5058;color:#dbdee1">'
        '<span>Доступ</span></span></div><br>'
        '<span class="foot">Первая установка бесплатна; смена '
        'оформления — 3 REP. Каталог шаблонов — внешний Presence '
        'сервис, в preview показан demo-набор.</span></div>'))

    parts.append(_static_card(
        "whoami — коллекционирование (demo)",
        '<div class="text">◜ whoami<br><br>'
        '<b>Участник</b> · уровень 7<br>'
        'Собрано: 12/48 карточек<br>'
        'Редкие: 2 ★★★ · Эпические: 1 ★★★★<br><br>'
        '<span class="foot">Отдельная механика коллекционирования — '
        'не мини-игра. Состояние показано на demo-данных.</span></div>'))

    parts.append(_static_card(
        "quiz time — викторины (demo)",
        '<div class="text">◜ quiz time<br><br>'
        'Текущий тур: «Общие знания · раунд 3/10»<br>'
        '⏱ 15 сек на вопрос · начисление REP за верные ответы<br><br>'
        '<div class="row"><span class="btn" style="background:#248046;'
        'color:#fff"><span>Ответить</span></span></div><br>'
        '<span class="foot">Отдельная система викторин — сохранена '
        'вне мини-игр.</span></div>'))

    parts.append(_static_card(
        "shop / коллекция / кошелёк — состояния (demo)",
        '<div class="text">◜ магазин<br><br>'
        'Кошелёк: <b>12 500</b> монет · REP: <b>340</b><br>'
        'Инвентарь: 18 предметов · экипировано: 3<br>'
        'Коллекция whoami: 12/48<br><br>'
        '<div class="row">'
        '<span class="btn" style="background:#248046;color:#fff">'
        '<span>Магазин</span></span>'
        '<span class="btn" style="background:#248046;color:#fff">'
        '<span>Кошелёк</span></span>'
        '<span class="btn" style="background:#248046;color:#fff">'
        '<span>Инвентарь</span></span></div><br>'
        '<span class="foot">Демо-состояние; реальные ephemeral-'
        'карточки требуют PG — см. секцию выше (real/fail-closed).'
        '</span></div>'))

    parts.append(_static_card(
        "рейтинги — недельные (demo-строки; real render выше)",
        '<div class="text">◜ недельный REP<br>'
        '✧ · неделя с 01.12 · участников: 3<br>'
        '· 1. Участник — <b>80 REP</b><br>'
        '· 2. Участник — <b>45 REP</b><br>'
        '· 3. Участник — <b>20 REP</b><br>'
        '<span class="foot">страница 1/1 · пагинация ‹ ›</span></div>'))
    return "".join(parts)


# ---------------------------------------------------------------- main


async def main() -> None:
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else (
        ROOT / "docs" / "riz3_final_preview.html")

    panels = await _panel_cards()
    social = await _social_card()
    org = await _org_card()
    ephemerals = await _ephemeral_cards()

    parts = [
        "<!doctype html><html lang=ru><head><meta charset=utf-8>",
        "<meta name=viewport content='width=device-width,initial-scale=1'>",
        "<title>r!z3 — финальный preview (I9.6/I9.7)</title>",
        f"<style>{CSS}</style></head><body>",
        '<div class="toolbar">',
        '<button class="tbtn on" id="th-dark" onclick="setTheme(\'dark\')">'
        'Тёмная</button>',
        '<button class="tbtn" id="th-light" onclick="setTheme(\'light\')">'
        'Светлая</button>',
        '<button class="tbtn on" id="mb-off" onclick="setMobile(false)">'
        'Desktop</button>',
        '<button class="tbtn" id="mb-on" onclick="setMobile(true)">'
        'Mobile</button>',
        "</div>",
        '<div class="stage" id="stage">',
        "<h1>r!z3 · Финальный preview сервера</h1>",
        '<div class="sub">Единый релиз-кандидат I9.6 + коллекционный '
        'каталог значков I9.7 · SHA ветки '
        'integration/presence-social-i8 · теги REAL/DEMO/FAIL-CLOSED/'
        'БЛОКЕР размечают происхождение каждого блока.</div>',
        '<div class="legend"><b>Легенда:</b> '
        '<span class="tag real">REAL</span> — реальные CV2-компоненты '
        '(to_components → mock); '
        '<span class="tag demo">DEMO</span> — демонстрационные данные; '
        '<span class="tag fail">FAIL-CLOSED</span> — честное состояние '
        'без настроек; '
        '<span class="tag block">БЛОКЕР</span> — ожидает ресурс '
        'владельца.</div>',
        "<h2>Постоянные панели (D8)</h2>",
    ]

    for slot, kind, view in panels:
        parts.append(_panel_html(f"slot: {slot}", kind, view))
    parts.append(_panel_html("slot: social (SocialPanelsCog)", "real",
                             social))
    parts.append(_panel_html("slot: org (OrgPanelView)",
                             "real" if org is not None else "failclosed",
                             org))
    if org is None:
        parts.append(
            '<div class="panel"><div class="pname">org · иллюстрация'
            '<span class="tag block">БЛОКЕР</span></div><div class="msg">'
            '<div class="container"><div class="text">'
            'Утверждённая иллюстрация «Организаторы» (Годжо) — '
            'исходный арт не предоставлен; композиционный макет НЕ '
            'является исходником и в production не используется. '
            'Панель публикуется без изображения до получения файла.'
            '</div></div></div></div>')

    parts.append("<h2>Личные ephemeral-карточки</h2>")
    for title, view in ephemerals:
        kind = "real" if view is not None else "failclosed"
        parts.append(_panel_html(title, kind, view))

    parts.append(_roles_showcase())
    parts.append("<h2>Дополнительные значки ролей</h2>")
    parts.append(_badges_showcase())
    parts.append("<h2>Core-эмодзи (15)</h2>")
    parts.append(_emoji_showcase())
    parts.append(_badge_catalog_section())
    parts.append(_games_section())
    parts.append(_misc_demo())
    parts.append("</div>")
    parts.append(f"<script>{JS}</script></body></html>")

    out_path.write_text("".join(parts), encoding="utf-8")
    print(f"written: {out_path} ({out_path.stat().st_size/1e6:.1f} MB)")


if __name__ == "__main__":
    asyncio.run(main())
