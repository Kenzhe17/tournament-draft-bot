"""Minimal Manga — HTML-превью всех состояний турнирных карточек.

Генерирует docs/tournament_manga_preview.html: 8 состояний
(регистрация Draft/Random, заполненная регистрация, команды
Draft/Random, игровая комната, завершённый и отменённый
турнир) — реальные билдеры utils/embeds + compose() →
to_components() → HTML-мок (рендерер из tools/final_preview).

Использование:
    python tools/tournament_manga_preview.py [out.html]
"""

from __future__ import annotations

import asyncio
import html
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

GID = 1196165488565289012
CID = 555000111222333444
UID_BASE = 555000999888770000

# ------------------------------------------------------------------
# Данные-подмены: без Discord-клиента и БД
# ------------------------------------------------------------------

import utils.cosmetics as _cos  # noqa: E402
import utils.embeds as _embeds  # noqa: E402

_cos.display_name_for = lambda gid, uid, fb="": (fb or "").strip() or f"Игрок-{uid % 10000:04d}"
_cos.format_player_name = lambda gid, uid, base: f"**{base}**"
_cos.clean_tournament_nickname = lambda s: " ".join(str(s or "").split())[:32] or "Игрок"
_embeds.format_player_name = _cos.format_player_name
_embeds.clean_tournament_nickname = _cos.clean_tournament_nickname

_num = {"n": 0}
_embeds._tournament_number = lambda t: _num["n"]

import discord  # noqa: E402
from models.tournament import (  # noqa: E402
    FormationMode,
    RegistrationState,
    Tournament,
    TournamentPhase,
    TournamentSize,
)
from utils.design.adapter import compose  # noqa: E402


def _names(prefix: str, n: int) -> list[str]:
    return [f"{prefix}{i:02d}" for i in range(1, n + 1)]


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
    """Круги для draft-регистрации: circle1 = капитаны."""
    t.circle1 = _names("Капитан", t.captain_count)
    pool = _names("Игрок", 40)
    t.circle2 = pool[:fill]
    _uid_map(t, t.circle1 + t.circle2 + t.circle3 + t.circle4)


def _fill_random_reg(t: Tournament, fill: int = 12) -> None:
    t.players_pool = _names("Игрок", fill)
    _uid_map(t, t.players_pool)


def _fill_teams(t: Tournament, n_teams: int = 8) -> None:
    """Сформированные команды и сетка под реальное число команд.

    8 команд (size=32): отбор 4 матча -> полуфинал 2 -> финал.
    4 команды (size=16): полуфинал 2 матча -> финал.
    2 команды (size=8): сразу финал.
    """
    per = 4
    all_names = _names("Игрок", n_teams * per)
    _uid_map(t, all_names)
    t.captains = [all_names[i * per] for i in range(n_teams)]
    t.teams = []
    for i in range(n_teams):
        roster = all_names[i * per:(i * per) + per]
        t.teams.append({"captain": roster[0], "players": roster})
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
    """Реальный View по фазе (с fallback на минимальный)."""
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
            return QualifiersView(gid, cid, t.qualifier_matches, t.qualifier_winners, t)
        if phase == TournamentPhase.SEMIFINALS:
            from views.matches_view import SemifinalsView
            return SemifinalsView(gid, cid, t.semifinal_matches, t.semifinal_winners, t)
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


async def _card(t: Tournament):
    embed = await _embeds.build_embed_for_phase(t, SimpleNamespace(id=GID))
    view = _view_for(t)
    return compose(embed, view)


# ------------------------------------------------------------------
# Состояния
# ------------------------------------------------------------------

async def _states() -> list[tuple[str, str, object]]:
    out: list[tuple[str, str, object]] = []

    # 1. Регистрация Draft — частично заполнена
    _num["n"] = 1
    t = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.SETUP)
    _fill_draft_reg(t, fill=6)
    out.append(("1 · Регистрация — DRAFT", "real", await _card(t)))

    # 2. Регистрация Random — частично заполнена
    _num["n"] = 2
    t = _mk(mode=FormationMode.RANDOM, phase=TournamentPhase.SETUP)
    _fill_random_reg(t, fill=9)
    out.append(("2 · Регистрация — RANDOM", "real", await _card(t)))

    # 3. Заполненная регистрация Draft
    _num["n"] = 3
    t = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.SETUP)
    _fill_draft_reg(t, fill=14)
    out.append(("3 · Регистрация заполнена — DRAFT", "real", await _card(t)))

    # 4. DRAFT — фаза драфта; по завершении команды
    #    формируются автоматически и сразу открывается сетка
    #    (промежуточной фазы «Команды сформированы» нет).
    _num["n"] = 4
    t = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.DRAFT)
    _fill_draft_reg(t, fill=14)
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
    out.append(("4 · Драфт — выбор игроков (затем сразу сетка)",
                "real", await _card(t)))

    # 5. RANDOM — «Старт» сразу формирует команды и сетку:
    #    показываем карточку финала с командами.
    _num["n"] = 5
    t = _mk(mode=FormationMode.RANDOM, phase=TournamentPhase.FINAL,
            size=TournamentSize.EIGHT)
    names = _names("Игрок", 8)
    _uid_map(t, names)
    t.captains = names[:2]
    t.teams = [
        {"captain": names[0], "players": names[:4]},
        {"captain": names[4], "players": names[4:]},
    ]
    t.final_teams = [0, 1]
    out.append(("5 · RANDOM — после «Старт»: команды и финал",
                "real", await _card(t)))

    # 6. Квалификационные матчи — отбор (8 команд, size=32)
    _num["n"] = 6
    t = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.QUALIFIERS,
            size=TournamentSize.THIRTY_TWO)
    _fill_teams(t, 8)
    t.qualifier_winners = [0, None, None, None]
    out.append(("6 · Матчи — ОТБОР", "real", await _card(t)))

    # 7. Полуфиналы — 4 команды, size=16
    _num["n"] = 7
    t = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.SEMIFINALS,
            size=TournamentSize.SIXTEEN)
    _fill_teams(t, 4)
    t.phase = TournamentPhase.QUALIFIERS
    try:
        from storage.room_store import match_key, room_store
        room_store.upsert_room(GID, CID, match_key(t.id, "semifinal", 0),
                               "123456", "pw1", 101, tournament_id=t.id)
    except Exception:
        pass
    t.phase = TournamentPhase.SEMIFINALS
    out.append(("7 · Матчи — ПОЛУФИНАЛ", "real", await _card(t)))

    # 8. Финал — 2 команды, size=8
    _num["n"] = 8
    t = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.FINAL,
            size=TournamentSize.EIGHT)
    _fill_teams(t, 2)
    out.append(("8 · Матчи — ФИНАЛ", "real", await _card(t)))

    # Отдельно: карточка комнаты (room_publisher)
    try:
        from services import room_publisher as rp
        from views.room_view import iter_tournament_matches
        t2 = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.QUALIFIERS,
                 size=TournamentSize.THIRTY_TWO)
        _fill_teams(t2, 8)
        m = iter_tournament_matches(t2)[0]
        room = {"password": "pw1", "room_id": "123456"}
        rv = rp.build_room_card_view(t2, m, room)
        out.append(("9 · Карточка игровой комнаты", "real", rv))
    except Exception as exc:  # noqa: BLE001
        out.append((f"9 · Карточка игровой комнаты — ошибка: {exc}", "fail", None))

    # 7. Завершённый турнир
    _num["n"] = 10
    t = _mk(mode=FormationMode.DRAFT, phase=TournamentPhase.COMPLETE,
            size=TournamentSize.THIRTY_TWO)
    _fill_teams(t, 8)
    t.winner_team_index = 0
    out.append(("10 · Завершённый турнир", "real", await _card(t)))

    # 8. Отменённый турнир — карточка удаляется; остаётся только
    # ephemeral-подтверждение (cogs/tournament.py:640).
    _num["n"] = 11
    v = discord.ui.View(timeout=60)
    v.add_item(discord.ui.Button(
        label="Подтвердить удаление",
        style=discord.ButtonStyle.danger,
        custom_id="tourn_delete_ok:1:2",
    ))
    v.add_item(discord.ui.Button(
        label="Отмена",
        style=discord.ButtonStyle.secondary,
        custom_id="tourn_delete_no:1:2",
    ))
    cancelled = compose(
        text=(
            "### Отмена турнира\n"
            "Турнир будет удалён вместе с кнопками. "
            "Уже подтверждённые результаты и начисления "
            "сохраняются в истории.\n"
            "-# Подтвердите удаление."
        ),
        view=v,
    )
    out.append(("11 · Отменённый турнир — карточка удаляется, "
                "остаётся подтверждение (ephemeral)", "real", cancelled))

    # 9-10. Randomizer — регистрация и результат (Minimal Manga)
    try:
        import views.randomizer_view as rvz

        def _rz_state(**kw):
            st = {
                "id": "rz-preview", "name": "Вечерний рандом",
                "teams": 2, "players": 2, "capacity": 4,
                "participants": [UID_BASE + i for i in range(4)],
                "closed": False, "finished": False,
                "teams_result": None, "channel_id": CID,
                "message_id": 1, "organizer_id": UID_BASE + 900,
            }
            st.update(kw)
            return st

        st = _rz_state()
        out.append(("12 · Randomizer — регистрация", "real",
                    compose(rvz.card_embed(st), rvz.RandomizerView(st))))

        st = _rz_state(closed=True, finished=True,
                       teams_result=[[UID_BASE, UID_BASE + 1],
                                     [UID_BASE + 2, UID_BASE + 3]])
        out.append(("13 · Randomizer — результат", "real",
                    compose(rvz.card_embed(st), rvz.RandomizerView(st))))
    except Exception as exc:  # noqa: BLE001
        out.append((f"12-13 · Randomizer — ошибка: {exc}", "fail", None))

    return out


# ------------------------------------------------------------------
# HTML
# ------------------------------------------------------------------

def _page(states) -> str:
    import final_preview as fp  # renderer + css/js

    # Иллюстрации турниров → data URI для attachment://
    for name in ("tourney_register.png", "tourney_random.png",
                 "tourney_draft.png", "tourney_rooms.png",
                 "tourney_final.png"):
        fp.ART_FILES[name] = f"assets/tournament/{name}"

    parts = [
        "<!doctype html><html lang='ru'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        "<title>r!z3 — турниры · Minimal Manga</title>",
        f"<style>{fp.CSS}</style></head><body>",
        "<div class='toolbar'>",
        "<button class='tbtn on' id='th-dark' onclick=\"setTheme('dark')\">Тёмная</button>",
        "<button class='tbtn' id='th-light' onclick=\"setTheme('light')\">Светлая</button>",
        "<button class='tbtn on' id='mb-off' onclick=\"setMobile(false)\">Desktop</button>",
        "<button class='tbtn' id='mb-on' onclick=\"setMobile(true)\">Мобильный</button>",
        "</div>",
        "<div class='stage' id='stage'>",
        "<h1>Турнирные карточки — Minimal Manga</h1>",
        "<div class='sub'>13 состояний · реальные builders utils/embeds + "
        "compose() → to_components(). Иллюстрации: assets/tournament/*.png</div>",
    ]
    for title, kind, view in states:
        parts.append(f'<h2>{html.escape(title)}</h2>')
        if view is None:
            parts.append(
                '<div class="panel"><div class="msg"><div class="container">'
                '<div class="text">не построено</div></div></div></div>')
        else:
            body: list[str] = []
            try:
                fp._render(view.to_components(), body)
            except Exception as exc:  # noqa: BLE001
                body.append(f'<div class="text">render error: {exc}</div>')
            parts.append('<div class="panel"><div class="msg">')
            parts.extend(body)
            parts.append("</div></div>")
    parts.append("</div>")
    parts.append(f"<script>{fp.JS}</script></body></html>")
    return "".join(parts)


async def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else (
        ROOT / "docs" / "tournament_manga_preview.html")
    states = await _states()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_page(states), encoding="utf-8")
    print(f"OK -> {out}".encode("ascii", "replace").decode())


if __name__ == "__main__":
    asyncio.run(main())
