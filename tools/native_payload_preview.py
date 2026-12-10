"""Native payload dump: реальные to_components() всех D8-панелей.

Собирает view-строители services/d8_panels + ephemeral-фабрики
services/panel_factories с фиктивными guild/channel (как
tools/d8_panel_preview.py) и пишет СЫРОЙ Discord JSON —
to_components() это именно тот payload, что уходит в API.
Не HTML-аппроксимация: каждый файл — фактическая структура
CV2-компонентов (типы, текст, custom_id, media attachment://).

Использование:
    python tools/native_payload_preview.py [out_dir]
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

GID = 1196165488565289012
CID = 555000111222333444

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


def _dump(view) -> dict:
    """to_components() → plain JSON-able структура."""
    if view is None:
        return {"error": "view is None"}
    try:
        return {"components": view.to_components()}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


async def collect() -> dict[str, dict]:
    from services import d8_panels, ratings_board, channel_routing
    from cogs import social_tickets
    from services import panel_factories

    guild = _guild()
    result: dict[str, dict] = {}

    # --- patches -----------------------------------------------------
    orig_cfg = channel_routing.configured_id
    channel_routing.configured_id = lambda gid, route, **kw: ROUTES.get(
        route, 0)

    async def _noop_click(interaction, action):
        return None
    fake_service = SimpleNamespace(click=_noop_click)
    orig_services = dict(social_tickets._services)
    social_tickets._services[GID] = fake_service

    orig_rows = ratings_board._rows

    async def fake_rows(kind, guild_id, start, limit, offset):
        sample = {
            "rep": [(555000999888777666, 80),
                    (555000999888777667, 45), (555000999888777668, 20)],
            "voice": [(555000999888777666, 5400),
                      (555000999888777667, 3600)],
            "msgs": [(555000999888777666, 128),
                     (555000999888777667, 64)],
        }
        rows = sample.get(kind, [])
        return rows[offset:offset + limit], len(rows)

    ratings_board._rows = fake_rows

    try:
        # --- permanent slots -----------------------------------------
        for slot in d8_panels.ALL_SLOTS:
            if slot == "org":
                continue
            try:
                view, reason = await d8_panels.build_slot_view(
                    slot, guild, CID)
            except Exception as exc:  # noqa: BLE001
                view, reason = None, f"error: {exc}"
            entry = _dump(view)
            if reason:
                entry["build_reason"] = reason
            result[f"panel:{slot}"] = entry

        # --- org -----------------------------------------------------
        try:
            from views.org_role_view import OrgPanelView, load_state
            org = OrgPanelView(guild=guild, state=load_state())
            result["panel:org"] = _dump(org)
        except Exception as exc:  # noqa: BLE001
            result["panel:org"] = {"error": f"{type(exc).__name__}: {exc}"}

        # --- social panel (social_panels, не d8 slot) ------------------
        try:
            from cogs import social_panels
            result["panel:social"] = _dump(social_panels._panel_view(
                guild_id=GID, channel_id=CID))
        except Exception as exc:  # noqa: BLE001
            result["panel:social"] = {
                "error": f"{type(exc).__name__}: {exc}"}

        # --- ephemeral factories (PG-free where possible) -------------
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
        for surface, factories in panel_factories.FACTORIES.items():
            for route, factory in factories.items():
                key = f"ephemeral:{surface}/{route}"
                try:
                    kwargs = await factory(interaction)
                    result[key] = _dump(kwargs.get("view"))
                except Exception as exc:  # noqa: BLE001
                    result[key] = {
                        "error": f"{type(exc).__name__}: {exc}",
                        "note": "PG/Discord-dependent — expected in preview",
                    }
    finally:
        channel_routing.configured_id = orig_cfg
        social_tickets._services.clear()
        social_tickets._services.update(orig_services)
        ratings_board._rows = orig_rows

    return result


async def main() -> None:
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else (
        ROOT / "docs" / "native_payloads")
    out_dir.mkdir(parents=True, exist_ok=True)

    payloads = await collect()
    index = []
    for name, payload in payloads.items():
        safe = name.replace(":", "_").replace("/", "_")
        path = out_dir / f"{safe}.json"
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        status = "error" if "error" in payload else "ok"
        index.append({"surface": name, "file": path.name, "status": status})
        print(f"{status:5s} {name}")

    (out_dir / "_index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    print(f"written: {out_dir}")


if __name__ == "__main__":
    asyncio.run(main())
