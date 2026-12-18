"""Актуальное HTML-превью всех фаз турнира + орг-панели (minimal).

Рендерит реальные builders: utils/embeds.build_embed_for_phase +
views/* (та же связка, что bot_core.update_tournament_message →
compose()) и OrgPanelView. Без Discord-клиента и БД.

    python tools/tournament_preview.py [out.html]

Requires env (для орг-панели): ORG_1_ROLE_ID / ORG_2_ROLE_ID —
можно задать фейковые, кнопки станут активными.
"""

from __future__ import annotations

import asyncio
import base64
import html
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Изолированные данные: org_slot.json / room_store не трогаем.
os.environ.setdefault("DATA_DIR", str(ROOT / "tools" / "_preview_data"))
# В превью показываем кастомный guild_tag (PNG), а не unicode-fallback.
os.environ["EMOJI_ASSET_GUILD_TAG"] = os.environ.get(
    "EMOJI_ASSET_GUILD_TAG") or "0"

GID = 1196165488565289012
CID = 555000111222333444
UID_BASE = 555000999888770000

import discord  # noqa: E402
from models.tournament import (  # noqa: E402
    FormationMode,
    RegistrationState,
    Tournament,
    TournamentPhase,
    TournamentSize,
)

# ------------------------------------------------------------------
# Подмены имён: без Discord-lookup и косметики
# ------------------------------------------------------------------

def _short(name: str) -> str:
    return " ".join(str(name or "").split())[:10] or "Игрок"


import utils.cosmetics as _cos  # noqa: E402
import utils.tournament_names as _tn  # noqa: E402
import utils.embeds as _embeds  # noqa: E402

_tn.short_nickname = lambda s, fb="Игрок": _short(s) or fb  # noqa: E731
_tn.player_nickname = lambda t, s, gid=None: _short(s)  # noqa: E731
_tn.player_display = lambda t, s, gid=None: f"**{_short(s)}**"  # noqa: E731
_tn.team_display = lambda t, i, cap: (  # noqa: E731
    t.team_names.get(i) or _short(cap)
)
_embeds.player_display = _tn.player_display
_embeds.team_display = _tn.team_display
_embeds.short_nickname = _tn.short_nickname
_cos.display_name_for = lambda gid, uid, fb="": _short(fb)  # noqa: E731
_cos.format_player_name = lambda gid, uid, base: f"**{base}**"  # noqa: E731


def _names(prefix: str, n: int) -> list[str]:
    return [f"{prefix}{i + 1:02d}" for i in range(n)]


def _uid_map(t: Tournament, names: list[str]) -> None:
    for i, name in enumerate(names):
        t.player_user_ids[name] = UID_BASE + i


def _mk(
    *,
    mode: FormationMode,
    phase: TournamentPhase,
    registration: RegistrationState = RegistrationState.OPEN,
    size: TournamentSize = TournamentSize.SIXTEEN,
    creation: str = "1700000000001",
) -> Tournament:
    t = Tournament(
        guild_id=GID,
        channel_id=CID,
        size=size,
        registration=registration,
        formation_mode=mode,
        phase=phase,
        organizer_id=UID_BASE + 900,
    )
    t.creation_time = creation
    t.id = f"{GID}_{creation}"
    return t


def _fill_draft_reg(t: Tournament, fill: int = 10) -> None:
    t.circle1 = _names("Капитан", t.captain_count)
    pool = _names("Игрок", 40)
    t.circle2 = pool[:fill]
    _uid_map(t, t.circle1 + t.circle2 + t.circle3 + t.circle4)


def _fill_random_reg(t: Tournament, fill: int = 12) -> None:
    t.players_pool = _names("Игрок", fill)
    _uid_map(t, t.players_pool)


def _fill_teams(t: Tournament, n_teams: int = 8) -> None:
    per = 4
    all_names = _names("Игрок", n_teams * per)
    _uid_map(t, all_names)
    t.captains = [all_names[i * per] for i in range(n_teams)]
    t.teams = []
    for i in range(n_teams):
        roster = all_names[i * per:(i * per) + per]
        t.teams.append({
            "captain": roster[0],
            "players": roster,
            "circle1": roster[0],
            "circle2": roster[1],
            "circle3": roster[2],
            "circle4": roster[3],
        })
    if n_teams >= 8:
        t.qualifier_matches = [(0, 1), (2, 3), (4, 5), (6, 7)]
        t.qualifier_winners = [0, 2, None, None]
        t.semifinal_matches = [(0, 2), (4, 6)]
        t.semifinal_winners = [0, None]
        t.final_teams = [0, 4]
    elif n_teams >= 4:
        t.semifinal_matches = [(0, 1), (2, 3)]
        t.semifinal_winners = [0, 2]
        t.final_teams = [0, 2]
    else:
        t.final_teams = [0, 1]


def _view_for(t: Tournament):
    """Та же карта фаз, что bot_core.build_view_for_tournament."""
    phase = t.phase
    gid, cid = t.guild_id, t.channel_id
    try:
        if phase == TournamentPhase.SETUP:
            from views.setup_view import build_setup_view
            return build_setup_view(t)
        if phase == TournamentPhase.DRAFT:
            from views.draft_view import build_draft_view
            return build_draft_view(t)
        if phase == TournamentPhase.TEAMS:
            from views.matches_view import TeamsView
            return TeamsView(gid, cid, t)
        if phase == TournamentPhase.QUALIFIERS:
            from views.matches_view import QualifiersView
            return QualifiersView(
                gid, cid, t.qualifier_matches, t.qualifier_winners, t)
        if phase == TournamentPhase.SEMIFINALS:
            from views.matches_view import SemifinalsView
            return SemifinalsView(
                gid, cid, t.semifinal_matches, t.semifinal_winners, t)
        if phase == TournamentPhase.FINAL:
            from views.final_view import FinalView
            return FinalView(gid, cid, t.final_teams, t)
        if phase == TournamentPhase.COMPLETE:
            v = discord.ui.View(timeout=None)
            v.add_item(discord.ui.Button(
                style=discord.ButtonStyle.link,
                label="Журнал турнира",
                url="https://discord.com",
            ))
            return v
    except Exception as exc:  # noqa: BLE001
        return _fallback_view(phase, str(exc))
    return None


def _fallback_view(phase, reason=""):
    v = discord.ui.View(timeout=None)
    labels = {
        TournamentPhase.SETUP: ["Участвовать", "Участники"],
        TournamentPhase.DRAFT: ["Выбрать"],
    }
    for lab in labels.get(phase, ["Действие"]):
        v.add_item(discord.ui.Button(
            style=discord.ButtonStyle.primary, label=lab,
            custom_id=f"preview:{lab}", disabled=(lab == "Действие"),
        ))
    return v


GUILD = SimpleNamespace(id=GID, name="r!z3")


async def _card(t: Tournament):
    from utils.design import compose
    embed = await _embeds.build_embed_for_phase(t, GUILD)
    view = _view_for(t)
    return compose(embed, view)


# ------------------------------------------------------------------
# Состояния
# ------------------------------------------------------------------

async def _states() -> list[tuple[str, object]]:
    out: list[tuple[str, object]] = []

    t = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.SETUP)
    _fill_draft_reg(t, fill=6)
    out.append(("SETUP · регистрация DRAFT (6/16)", await _card(t)))

    t = _mk(mode=FormationMode.RANDOM, phase=TournamentPhase.SETUP)
    _fill_random_reg(t, fill=9)
    out.append(("SETUP · регистрация RANDOM (9/16)", await _card(t)))

    t = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.SETUP)
    _fill_draft_reg(t, fill=12)
    out.append(("SETUP · регистрация заполнена (16/16)", await _card(t)))

    t = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.DRAFT)
    _fill_draft_reg(t, fill=12)
    t.captains = _names("Капитан", t.captain_count)
    t.captain_order = list(range(t.captain_count))
    t.picks = {
        str(pos): {"2": f"Игрок{pos * 4 + 1:02d}",
                   "3": f"Игрок{pos * 4 + 2:02d}",
                   "4": f"Игрок{pos * 4 + 3:02d}"}
        for pos in range(t.captain_count)
    }
    t.current_circle = 2
    t.available = {"2": _names("Игрок", 30)}
    out.append(("DRAFT · выбор игроков", await _card(t)))

    t = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.QUALIFIERS,
            size=TournamentSize.THIRTY_TWO)
    _fill_teams(t, 8)
    t.qualifier_winners = [0, None, None, None]
    out.append(("QUALIFIERS · отбор (8 команд)", await _card(t)))

    t = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.SEMIFINALS,
            size=TournamentSize.SIXTEEN)
    _fill_teams(t, 4)
    out.append(("SEMIFINALS · полуфинал (4 команды)", await _card(t)))

    t = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.FINAL,
            size=TournamentSize.EIGHT)
    _fill_teams(t, 2)
    out.append(("FINAL · финал (2 команды)", await _card(t)))

    t = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.COMPLETE,
            size=TournamentSize.THIRTY_TWO)
    _fill_teams(t, 8)
    t.winner_team_index = 0
    out.append(("COMPLETE · победитель", await _card(t)))

    # Карточка игровой комнаты (room_publisher)
    try:
        from services import room_publisher as rp
        from views.room_view import iter_tournament_matches
        t2 = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.QUALIFIERS,
                 size=TournamentSize.THIRTY_TWO)
        _fill_teams(t2, 8)
        m = iter_tournament_matches(t2)[0]
        room = {"password": "pw1", "room_id": "123456"}
        out.append(("Комната · карточка в ROOM_DATA канале",
                    rp.build_room_card_view(t2, m, room)))
    except Exception as exc:  # noqa: BLE001
        out.append((f"Комната — ошибка: {exc}", None))

    # Орг-панель (OrgPanelView — CV2 LayoutView)
    try:
        from views.org_role_view import OrgPanelView, OrgSlotState
        state = OrgSlotState()
        state.guild_id = GID
        from config import ORG_1_ROLE_ID, ORG_2_ROLE_ID
        if ORG_1_ROLE_ID:
            state.role_holders[ORG_1_ROLE_ID] = [UID_BASE + 1]
        out.append(("ORG PANEL · панель организаторов",
                    OrgPanelView(guild=None, state=state)))
    except Exception as exc:  # noqa: BLE001
        out.append((f"ORG PANEL — ошибка: {exc}", None))

    return out


# ------------------------------------------------------------------
# HTML renderer (CV2 components → mock Discord)
# ------------------------------------------------------------------

_ASSET_CACHE: dict[str, str] = {}


def _data_uri(rel: str) -> str | None:
    if rel in _ASSET_CACHE:
        return _ASSET_CACHE[rel]
    path = ROOT / rel
    if not path.exists():
        return None
    mime = {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".webp": "image/webp", ".gif": "image/gif",
    }.get(path.suffix.lower(), "application/octet-stream")
    uri = f"data:{mime};base64," + base64.b64encode(
        path.read_bytes()).decode("ascii")
    _ASSET_CACHE[rel] = uri
    return uri


_ART_DIR = ROOT / "assets" / "panels"
_ART_MAP = {
    "info.webp": "assets/panels/info.webp",
    "roles_top.webp": "assets/panels/roles_top.webp",
    "roles_bottom.webp": "assets/panels/roles_bottom.webp",
    "social.jpg": "assets/social/social.jpg",
    "queue_banner.png": "assets/queue_banner.png",
}


def _media_src(media) -> str | None:
    if isinstance(media, dict):
        media = media.get("url")
    if not isinstance(media, str):
        return None
    if media.startswith("attachment://"):
        name = media.split("://", 1)[1]
        rel = _ART_MAP.get(name)
        if rel:
            return _data_uri(rel)
        p = _ART_DIR / name
        return _data_uri(f"assets/panels/{name}") if p.exists() else None
    if media.startswith("https://"):
        return media
    return None


def _md(text: str) -> str:
    out = html.escape(text)
    import re
    import time as _time

    def _ts(m):
        delta = max(0, int(m.group(1)) - int(_time.time()))
        return (f'<span style="color:#f0b232">'
                f'⏱ {delta // 60}:{delta % 60:02d}</span>')

    out = re.sub(r"&lt;t:(\d+):R&gt;", _ts, out)
    out = re.sub(r"&lt;@!?\d+&gt;", "@user", out)
    out = re.sub(r"&lt;#\d+&gt;", "#channel", out)

    def _custom_emoji(m):
        name = m.group(1)
        uri = _data_uri(f"assets/emoji/{name}.png")
        if uri:
            return (f'<img class="emoji" src="{uri}" alt=":{name}:">')
        return f":{name}:"

    out = re.sub(r"&lt;[a-z]?:([a-zA-Z0-9_]+):\d+&gt;", _custom_emoji, out)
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


_BTN_STYLES = {
    1: ("#5865f2", "#fff"), 2: ("#248046", "#fff"),
    3: ("#da373c", "#fff"), 4: ("#4e5058", "#dbdee1"),
    5: ("#4e5058", "#dbdee1"),
}


def _btn(node: dict) -> str:
    label = html.escape(str(node.get("label") or node.get("custom_id") or "…"))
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
            if src:
                out.append(f'<img class="gallery" src="{html.escape(src)}" alt="">')
    elif t == 2:
        out.append(_btn(node))
    elif t == 3:
        out.append(_select(node))
    else:
        _render(node.get("components"), out)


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
.select .ph{color:var(--dim);font-size:14px}
.select .opt{padding:8px 0;border-top:1px solid var(--border);
 display:flex;flex-direction:column}
.select .opt small{color:var(--dim)}
.badge{font-size:10px;color:var(--dim);border:1px solid var(--border);
 border-radius:4px;padding:1px 5px;margin-left:8px}
.section{display:flex;gap:12px;align-items:flex-start;margin:8px 0}
.section>div{flex:1}
.thumb{width:80px;height:80px;border-radius:50%;object-fit:cover;flex-shrink:0}
.gallery{max-width:100%;border-radius:8px;margin:8px 0;display:block}
.sep{border:none;border-top:1px solid var(--border);margin:10px 0}
code{background:var(--code);border-radius:4px;padding:1px 5px;font-size:12px}
.emoji{height:1.25em;width:1.25em;object-fit:contain;vertical-align:-0.25em}
a{color:var(--link)}
"""

JS = """
function setTheme(t){document.body.classList.toggle('light',t==='light');
 document.getElementById('th-dark').classList.toggle('on',t==='dark');
 document.getElementById('th-light').classList.toggle('on',t==='light');}
function setMobile(on){document.getElementById('stage').classList.toggle('mobile',on);
 document.getElementById('mb-on').classList.toggle('on',on);
 document.getElementById('mb-off').classList.toggle('on',!on);}
"""


def _components_of(view) -> list:
    """LayoutView/View → список component dicts."""
    if hasattr(view, "to_components"):
        return view.to_components()
    # Обычный discord.ui.View — кнопки в ActionRow
    items = []
    row = {"type": 1, "components": []}
    for child in getattr(view, "children", []) or []:
        if isinstance(child, discord.ui.Button):
            row["components"].append({
                "type": 2, "style": child.style.value,
                "label": child.label, "disabled": child.disabled,
                "url": getattr(child, "url", None),
                "custom_id": child.custom_id,
            })
    if row["components"]:
        items.append(row)
    return items


def _page(states) -> str:
    parts = [
        "<!doctype html><html lang='ru'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        "<title>r!z3 — турнирные фазы + орг меню</title>",
        f"<style>{CSS}</style></head><body>",
        "<div class='toolbar'>",
        "<button class='tbtn on' id='th-dark' onclick=\"setTheme('dark')\">Тёмная</button>",
        "<button class='tbtn' id='th-light' onclick=\"setTheme('light')\">Светлая</button>",
        "<button class='tbtn on' id='mb-off' onclick=\"setMobile(false)\">Desktop</button>",
        "<button class='tbtn' id='mb-on' onclick=\"setMobile(true)\">Мобильный</button>",
        "</div>",
        "<div class='stage' id='stage'>",
        "<h1>Турнирные фазы + орг меню — актуальный рендер (minimal)</h1>",
        "<div class='sub'>реальные builders utils/embeds + views/* → "
        "compose() → to_components()</div>",
    ]
    for title, view in states:
        parts.append(f'<h2>{html.escape(title)}</h2>')
        if view is None:
            parts.append(
                '<div class="panel"><div class="msg"><div class="container">'
                '<div class="text">не построено</div></div></div></div>')
            continue
        body: list[str] = []
        try:
            _render(_components_of(view), body)
        except Exception as exc:  # noqa: BLE001
            body.append(f'<div class="text">render error: {exc}</div>')
        parts.append('<div class="panel"><div class="msg">')
        parts.extend(body)
        parts.append("</div></div>")
    parts.append("</div>")
    parts.append(f"<script>{JS}</script></body></html>")
    return "".join(parts)


async def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else (
        ROOT / "docs" / "tournament_preview.html")
    states = await _states()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_page(states), encoding="utf-8")
    print(f"OK -> {out}".encode("ascii", "replace").decode())


if __name__ == "__main__":
    asyncio.run(main())
