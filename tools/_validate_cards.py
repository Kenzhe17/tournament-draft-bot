"""Валидация CV2-сериализации всех карточек против правил Discord."""
import asyncio
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tools.community_cards_preview as P

MAX_COMP_ROW = 5
MAX_SELECT_OPTS = 25
MAX_CUSTOM_ID = 100
MAX_LABEL = 80
MAX_TEXT = 4000

TOP_ALLOWED = {1, 2, 3, 9, 10, 12, 14, 17}  # ActionRow,Button,Select,Section,Text,Gallery,Sep,Container
ROW_ALLOWED = {2, 3}
SECTION_ACCESSORY = {11, 2}

errors = []


def err(view_name, msg):
    errors.append(f"{view_name}: {msg}")


def check_node(node, path, view_name):
    if isinstance(node, list):
        for i, v in enumerate(node):
            check_node(v, f"{path}[{i}]", view_name)
        return
    if not isinstance(node, dict):
        return
    t = node.get("type")
    if t == 1:  # ActionRow
        comps = node.get("components") or []
        if len(comps) > MAX_COMP_ROW:
            err(view_name, f"{path}: action row {len(comps)} > 5")
        selects = sum(1 for c in comps if c.get("type") == 3)
        if selects > 1:
            err(view_name, f"{path}: >1 select in row")
        for c in comps:
            if c.get("type") not in ROW_ALLOWED:
                err(view_name, f"{path}: illegal row child type {c.get('type')}")
    elif t == 3:  # Select
        opts = node.get("options") or []
        if len(opts) > MAX_SELECT_OPTS:
            err(view_name, f"{path}: {len(opts)} options > 25")
        cid = node.get("custom_id") or ""
        if len(cid) > MAX_CUSTOM_ID:
            err(view_name, f"{path}: custom_id too long")
        if node.get("max_values", 1) > len(opts):
            err(view_name, f"{path}: max_values > options")
    elif t == 2:  # Button
        cid = node.get("custom_id")
        label = node.get("label") or ""
        url = node.get("url")
        if url and cid:
            err(view_name, f"{path}: button has both url and custom_id")
        if not url and not cid:
            err(view_name, f"{path}: button without url/custom_id")
        if len(label) > MAX_LABEL:
            err(view_name, f"{path}: label too long")
        if cid and len(cid) > MAX_CUSTOM_ID:
            err(view_name, f"{path}: custom_id too long")
    elif t == 9:  # Section
        acc = node.get("accessory") or {}
        if acc.get("type") not in SECTION_ACCESSORY:
            err(view_name, f"{path}: bad section accessory {acc.get('type')}")
        kids = node.get("components") or []
        if len(kids) != 1 or kids[0].get("type") != 10:
            err(view_name, f"{path}: section must hold exactly one TextDisplay")
    elif t == 10:
        if len(node.get("content") or "") > MAX_TEXT:
            err(view_name, f"{path}: text > 4000")
    elif t == 17:
        if len(node.get("components") or []) > 40:
            err(view_name, f"{path}: container > 40 children")
    for k, v in node.items():
        if k != "components":
            check_node(v, path, view_name)
    check_node(node.get("components"), path, view_name)


async def main():
    jobs = [
        (P._welcome(), "welcome"), (P._info(), "info"),
        (P._roles(), "roles"),
    ]
    jobs += await P._status()
    jobs += await P._ratings()
    jobs.append((P._files(), "files"))

    all_cids = {}
    for coro, name in jobs:
        view = await coro if asyncio.iscoroutine(coro) else coro
        comps = view.to_components()
        if isinstance(comps, dict):
            comps = [comps]
        # top-level types
        for i, top in enumerate(comps):
            if top.get("type") not in TOP_ALLOWED:
                err(name, f"top[{i}] illegal type {top.get('type')}")
        check_node(comps, "$", name)
        # custom_id uniqueness внутри view
        seen = {}
        def collect(n):
            if isinstance(n, dict):
                cid = n.get("custom_id")
                if cid:
                    if cid in seen:
                        err(name, f"duplicate custom_id {cid}")
                    seen[cid] = 1
                for v in n.values():
                    collect(v)
            elif isinstance(n, list):
                for v in n:
                    collect(v)
        collect(comps)
        for cid in seen:
            all_cids.setdefault(cid, []).append(name)

    # custom_id не должны пересекаться между РАЗНЫМИ типами dispatch
    # (role select vs role clear vs hub vs rating) — проверяем regex.
    import services.role_selects as rs
    import services.ratings_board as rb
    import services.social_private_hub as hub
    for cid, owners in all_cids.items():
        kinds = []
        if re.fullmatch(rs._ROLES_RE.pattern, cid): kinds.append("role_select")
        if re.fullmatch(rs._ROLES_CLEAR_RE.pattern, cid): kinds.append("role_clear")
        if re.fullmatch(rb._RT_RE, cid): kinds.append("rating")
        if re.fullmatch(hub._HUB_RE.pattern, cid): kinds.append("hub")
        if len(kinds) > 1:
            err("GLOBAL", f"custom_id {cid} matches {kinds}")

    # persistent coverage: каждый custom_id кнопок/селектов карточек
    # должен матчиться хотя бы одним DynamicItem template.
    dyn_templates = [
        ("role_select", rs._ROLES_RE.pattern),
        ("role_clear", rs._ROLES_CLEAR_RE.pattern),
        ("rating", rb._RT_RE),
        ("hub", hub._HUB_RE.pattern),
    ]
    url_or_static = 0
    unmatched = []
    for cid, owners in all_cids.items():
        if any(rx.fullmatch(cid) for _, rx in
               [(k, re.compile(p)) for k, p in dyn_templates]):
            continue
        unmatched.append((cid, owners))
    for cid, owners in unmatched:
        print(f"  static/custom_id без dynamic dispatch: {cid} ({owners})")

    print(f"\nerrors: {len(errors)}")
    for e in errors:
        print(" -", e)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
