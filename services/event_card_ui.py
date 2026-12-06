"""Components V2 рендер карточек спонтанных событий (compact UI).

Единый minimalist-стиль r!z3 CLASSIC: одна Container с акцентным
цветом игры, заголовок с иконкой, короткое правило/загадка,
один разделитель, строка приза и счётчик, кнопки или инструкция.

Инварианты (совместимость с coin_drop.py):
- custom_id кнопок не меняются: ``se2:{event_id}:{action}``;
- recovery-маркеры сохраняются в тексте карточки:
  ``se2:{eid}`` — активная/финальная карточка,
  ``se2res:{eid}`` — публичное сообщение результата;
- секреты (win_chest/number/word/burn/last_click deadline)
  раскрываются только в финальной карточке после завершения.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

import discord

from config import get_emoji
from services import event_games, event_rewards, event_types

if TYPE_CHECKING:
    from cogs.coin_drop import _EventSession


# ------------------------------------------------------------------
# Метаданные игр: иконка, заголовок, акцент, короткое правило
# ------------------------------------------------------------------

# Акценты — Container.accent_color (Components V2).
_ACCENT_TEXT = 0x5865F2    # текстовые игры
_ACCENT_DROP = 0xEAB308    # быстрый дроп и сундуки
_ACCENT_RAFFLE = 0x8B5CF6  # розыгрыш и меньшинство
_ACCENT_DICE = 0x14B8A6    # кубик
_ACCENT_GROW = 0xF59E0B    # куш
_ACCENT_CLICK = 0xF97316   # последний клик
_ACCENT_HISTORY = 0x00AFCA  # Қазақстан тарихы
_ACCENT_WIN = 0x23A559     # победа
_ACCENT_RESULT = 0xF1C40F  # карточка объявления победителя
_ACCENT_LOSE = 0x747F8D    # без победителя

_PUBLIC_TYPE_LABEL = {
    "coins": get_emoji("money"),
    "xp": "✨ XP",
    "rep": "🏆 REP",
    "item": "",
}


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n)) % 100
    if 11 <= n <= 14:
        return many
    n %= 10
    if n == 1:
        return one
    if 2 <= n <= 4:
        return few
    return many


_GAME_UI: dict[str, dict[str, Any]] = {
    "speed": {
        "icon": "⚡", "title": "Быстрый дроп",
        "accent": _ACCENT_DROP,
        "rule": "Успей забрать награду первым.",
        "button": ("Забрать", "claim", "success"),
    },
    "raffle": {
        "icon": "🎟️", "title": "Розыгрыш",
        "accent": _ACCENT_RAFFLE,
        "rule": "Случайный участник получит награду.",
        "button": ("Участвовать", "join", "primary"),
    },
    "chests": {
        "icon": "🗝️", "title": "Таинственные сундуки",
        "accent": _ACCENT_DROP,
        "rule": "Выбери один сундук. Среди угадавших — один победитель.",
        "chests": True,
    },
    "quick_math": {
        "icon": "🧮", "title": "Быстрый счёт",
        "accent": _ACCENT_TEXT, "chat_game": True,
        "rule": "Реши пример.",
    },
    "minority": {
        "icon": "⚖️", "title": "Меньшинство",
        "accent": _ACCENT_RAFFLE,
        "rule": ("Выбери сторону. Победитель — случайный игрок "
                 "из меньшинства. При равенстве — без победителя."),
        "buttons": [("Красные", "red", "danger"),
                    ("Синие", "blue", "primary")],
    },
    "dice": {
        "icon": "🎲", "title": "Счастливый кубик",
        "accent": _ACCENT_DICE,
        "rule": "Один бросок от 1 до 100. Побеждает наибольшее число.",
        "button": ("Бросить кубик", "roll", "primary"),
    },
    "growing": {
        "icon": "💰", "title": "Растущий куш",
        "accent": _ACCENT_GROW,
        "rule": ("Забери сейчас или рискни подождать. "
                 "Куш может сгореть."),
        "button": ("Забрать куш", "claim", "success"),
        "hidden_deadline": True,
    },
    "word": {
        "icon": "🔤", "title": "Перепутанное слово",
        "accent": _ACCENT_TEXT, "chat_game": True,
        "rule": "Собери слово.",
    },
    "last_click": {
        "icon": "👆", "title": "Последний клик",
        "accent": _ACCENT_CLICK,
        "rule": ("Победит последний нажавший до скрытого завершения. "
                 "Один клик на игрока."),
        "button": ("Кликнуть", "click", "secondary"),
        "hidden_deadline": True,
    },
    "guess_number": {
        "icon": "🎯", "title": "Угадай число",
        "accent": _ACCENT_TEXT, "chat_game": True,
        "rule": "Угадай число.",
    },
    "krokodil": {
        "icon": "🐊", "title": "Крокодил",
        "accent": _ACCENT_TEXT, "chat_game": True,
        "rule": "Угадай слово по подсказке.",
    },
    "history_kz": {
        "icon": "🇰🇿", "title": "Қазақстан тарихы",
        "accent": _ACCENT_HISTORY, "chat_game": True,
        "rule": "",
    },
}

_BTN_STYLES = {
    "primary": discord.ButtonStyle.primary,
    "secondary": discord.ButtonStyle.secondary,
    "success": discord.ButtonStyle.success,
    "danger": discord.ButtonStyle.danger,
}


def _ui(game: str) -> dict[str, Any]:
    return _GAME_UI.get(game) or {
        "icon": "🎲", "title": game, "accent": _ACCENT_TEXT,
        "rule": "",
    }


def _title(game: str) -> str:
    meta = _ui(game)
    return f"{meta['icon']} {meta['title']}"


def _actions_summary(game: str, actions: dict[str, Any]) -> dict[str, int]:
    """Публичные счётчики (без раскрытия секретов)."""
    out: dict[str, int] = {}
    if game == "raffle":
        out["participants"] = sum(
            1 for k in actions if k.startswith("p:"))
    elif game == "chests":
        out["participants"] = sum(
            1 for k in actions if k.startswith("choice:"))
    elif game == "minority":
        out["participants"] = sum(
            1 for k in actions if k.startswith("choice:"))
    elif game == "dice":
        out["rolls"] = sum(1 for k in actions if k.startswith("roll:"))
    elif game == "last_click":
        out["participants"] = sum(
            1 for k in actions if k.startswith("click:"))
    elif game == "growing":
        out["claims"] = (1 if "gclaim" in actions else
                         sum(1 for k in actions
                             if k.startswith("claim:")))
    return out


def _counter_text(game: str, actions: dict[str, Any]) -> str | None:
    summ = _actions_summary(game, actions or {})
    if not summ:
        return None
    n = next(iter(summ.values()))
    if game == "dice":
        word = _plural(n, "бросок", "броска", "бросков")
    elif game == "growing":
        word = _plural(n, "клейм", "клейма", "клеймов")
    else:
        word = _plural(n, "участник", "участника", "участников")
    return f"**{n}** {word}"


def _kk_prize_label(prize: dict[str, Any]) -> str:
    """Казахская подпись награды для history_kz."""
    prize = prize or {}
    rtype = prize.get("type")
    if rtype == "item":
        return str(prize.get("item_name") or "зат")
    amount = int(prize.get("amount") or 0)
    suffix = {"coins": "монета", "xp": "XP", "rep": "REP"}.get(
        str(rtype), "")
    return f"{amount:,} {suffix}".rstrip()


def _prize_text(prize: dict[str, Any], game: str = "",
                now: float | None = None,
                session: "_EventSession | None" = None) -> str:
    """Компактная строка приза: ``🎁 350 монет``."""
    rtype = (prize or {}).get("type")
    if game == "history_kz":
        return f"🎁 {_kk_prize_label(prize)}"
    if game == "growing" and session is not None:
        dur = float(event_games.GAME_DEFS[game]["duration"])
        t = time.time() if now is None else now
        elapsed = max(0.0, t - session.start_ts)
        value = event_games.growing_value(prize, elapsed, dur)
        final = int(prize.get("amount") or 0)
        suffix = _PUBLIC_TYPE_LABEL.get(rtype, "")
        return (f"🎁 Куш: **{value:,} → {final:,}** {suffix}".rstrip())
    label = event_rewards.prize_public_label(prize or {})
    if rtype == "item":
        return f"🎁 **{label}**"
    suffix = _PUBLIC_TYPE_LABEL.get(rtype, "")
    return f"🎁 **{label}** {suffix}".rstrip()


def _deadline_text(session: "_EventSession") -> str | None:
    """Относительный timestamp публичного дедлайна.

    None — скрытый дедлайн (last_click) или горящий куш (growing):
    точное время не раскрывается, таймер не требует edits.
    """
    if _ui(session.game).get("hidden_deadline"):
        return None
    ts = int(session.deadline_ts)
    return f"⏱ <t:{ts}:R>"


def _chat_hint(game: str, chat: bool,
               session: "_EventSession | None" = None
               ) -> str | None:
    """Строка-инструкция для чат-режима текстовых игр.

    «slowmode 5 сек» упоминаем ТОЛЬКО когда slowmode
    фактически применён (session.slowmode_applied) —
    при сбое прав/API карточка не должна заявлять
    несуществующее ограничение."""
    if not (chat and _ui(game).get("chat_game")):
        return None
    if game == "history_kz":
        return None  # казахская инструкция/meta — в active_view
    big = {
        "quick_math": "Реши пример и напиши ответ в чат.",
        "word": "Собери слово и напиши его в чат.",
        "guess_number": "Угадай число и напиши его в чат.",
        "krokodil": "Угадай слово и напиши ответ в чат.",
    }.get(game, "Напиши ответ в чат.")
    slowmode = " · slowmode 5 сек." \
        if getattr(session, "slowmode_applied", None) else "."
    return f"{big} Без лимита попыток{slowmode}"


def _puzzle_text(session: "_EventSession") -> str | None:
    """Крупный блок загадки (математика/слово/число/крокодил/куш).

    Текст обрезается до безопасной длины — аномально длинная
    загадка/категория не должна ломать отправку карточки
    (лимит TextDisplay ~4000, мобильная вёрстка тоже)."""
    def _clip(t: str) -> str:
        t = t.strip()
        return t if len(t) <= 1500 else t[:1497] + "…"
    game = session.game
    cfg = session.config or {}
    if game == "quick_math":
        return (f"## {cfg.get('a')} {cfg.get('op')} "
                f"{cfg.get('b')} = ?")
    if game == "word":
        scrambled = _clip(str(cfg.get("scrambled") or ""))
        return f"## {scrambled}" if scrambled else None
    if game == "guess_number":
        return "## 1 — 20"
    if game == "krokodil":
        clue = _clip(str(cfg.get("clue") or ""))
        return f"## {clue}" if clue else None
    if game == "history_kz":
        return str(cfg.get("question") or "")
    return None


def _marker(text: str) -> discord.ui.TextDisplay:
    return discord.ui.TextDisplay(content=f"-# {text}")


def _layout(container: discord.ui.Container) -> discord.ui.LayoutView:
    """LayoutView-обёртка одной Container-карточки (persistent:
    timeout=None — кнопки живут до финального edit)."""
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(container)
    return view


def _action_row(eid: str, items: list[tuple[str, str, str]],
                n_chests: int = 0) -> discord.ui.ActionRow | None:
    """ActionRow кнопок ``se2:{eid}:{action}`` внутри Container."""
    meta = None
    row = discord.ui.ActionRow()
    count = 0
    if n_chests:
        for i in range(n_chests):
            row.add_item(discord.ui.Button(
                label=str(i + 1),
                style=discord.ButtonStyle.secondary,
                emoji="📦",
                custom_id=f"se2:{eid}:chest:{i}"))
            count += 1
    else:
        for label, action, style_name in items:
            row.add_item(discord.ui.Button(
                label=label,
                style=_BTN_STYLES.get(style_name,
                                      discord.ButtonStyle.secondary),
                custom_id=f"se2:{eid}:{action}"))
            count += 1
    return row if count else None


def _chat_mode(session: "_EventSession") -> bool:
    from cogs.coin_drop import _chat_mode as _cm
    return _cm(session.config)


def _ext_clip(t: str, n: int = 1500) -> str:
    t = str(t).strip()
    return t if len(t) <= n else t[:n - 1] + "…"


def _extension_rows(eid: str, rows: Any) -> list:
    """ActionRow-кнопки из payload["rows"] spec.public_payload.

    Формат: [[{label, action, style}, ...], ...] — до 5 рядов
    по 5 кнопок (лимиты Discord). custom_id — тот же
    ``se2:{eid}:{action}``, что и у legacy."""
    out = []
    if not isinstance(rows, (list, tuple)):
        return out
    for row in rows[:5]:
        if not isinstance(row, (list, tuple)):
            continue
        ar = discord.ui.ActionRow()
        for b in row[:5]:
            if not isinstance(b, dict):
                continue
            action = str(b.get("action") or "")
            if not action:
                continue
            ar.add_item(discord.ui.Button(
                label=_ext_clip(b.get("label") or "•", 80),
                style=_BTN_STYLES.get(
                    str(b.get("style") or "secondary"),
                    discord.ButtonStyle.secondary),
                custom_id=f"se2:{eid}:{action}"))
        if ar.children:
            out.append(ar)
    return out


def _extension_active_view(session: "_EventSession",
                           spec,
                           now: float | None = None
                           ) -> discord.ui.LayoutView:
    """Активная карточка extension-игры (contract v1).

    Весь контент — из spec.ui + spec.public_payload(config);
    секреты в payload не попадают по контракту."""
    eid = session.event_id
    payload = event_types.spec_public_payload(
        spec, session.config or {},
        now=now if now is not None else time.time(),
        start_ts=session.start_ts)
    children: list[discord.ui.Item] = [
        discord.ui.TextDisplay(
            content=f"## {spec.ui.icon or '🎲'} "
                    f"{_ext_clip(spec.ui.title or spec.title, 80)}")]
    for key in ("puzzle", "hint", "status"):
        v = payload.get(key)
        if v:
            children.append(discord.ui.TextDisplay(
                content=_ext_clip(v)))
    rule = str(payload.get("rule") or spec.ui.rule or "")
    if rule and not payload.get("hide_rule"):
        children.append(discord.ui.TextDisplay(
            content=_ext_clip(rule, 500)))
    children.append(discord.ui.Separator())

    info_parts = [_prize_text(session.prize or {}, session.game,
                              now=now, session=session)]
    if not spec.ui.hidden_deadline and \
            not payload.get("hide_deadline"):
        info_parts.append(f"⏱ <t:{int(session.deadline_ts)}:R>")
    children.append(discord.ui.TextDisplay(
        content=" · ".join(info_parts)))

    counter = payload.get("counter")
    if counter:
        children.append(discord.ui.TextDisplay(
            content=str(counter) if isinstance(counter, str)
            else f"**{counter}**"))

    if spec.input_mode == event_types.InputMode.CHAT_FIRST_CORRECT:
        hint = spec.ui.chat_hint or "Напиши ответ в чат."
        slow = " · slowmode 5 сек." \
            if getattr(session, "slowmode_applied", None) else "."
        children.append(discord.ui.TextDisplay(
            content=f"-# {_ext_clip(hint, 300)}{slow}"))
    elif spec.ui.chat_hint:
        children.append(discord.ui.TextDisplay(
            content=f"-# {_ext_clip(spec.ui.chat_hint, 300)}"))

    children.append(_marker(f"se2:{eid}"))
    children.extend(_extension_rows(eid, payload.get("rows")))

    container = discord.ui.Container(
        *children, accent_color=int(spec.ui.accent or _ACCENT_TEXT))
    return _layout(container)


# ------------------------------------------------------------------
# Активная карточка
# ------------------------------------------------------------------

def active_view(session: "_EventSession",
                now: float | None = None) -> discord.ui.LayoutView:
    """Единая компактная карточка активного события (V2)."""
    game = session.game
    spec = event_types.get_spec(game)
    if spec is not None:
        return _extension_active_view(session, spec, now)
    meta = _ui(game)
    eid = session.event_id
    children: list[discord.ui.Item] = []

    children.append(discord.ui.TextDisplay(
        content=f"## {_title(game)}"))

    puzzle = _puzzle_text(session)
    if puzzle:
        children.append(discord.ui.TextDisplay(content=puzzle))
    # У чат-игр в chat-режиме общее правило дублирует
    # инструкцию-подсказку (_chat_hint) — показываем только
    # одно из двух, чтобы карточка не повторялась.
    chat_mode = _chat_mode(session)
    rule = str(meta.get("rule") or "")
    if rule and not (meta.get("chat_game") and chat_mode):
        children.append(discord.ui.TextDisplay(content=rule))

    children.append(discord.ui.Separator())

    info_parts = [_prize_text(session.prize or {}, game,
                              now=now, session=session)]
    dl = _deadline_text(session)
    if dl:
        info_parts.append(dl)
    children.append(discord.ui.TextDisplay(
        content=" · ".join(info_parts)))

    counter = _counter_text(game, session.actions)
    if counter:
        children.append(discord.ui.TextDisplay(content=counter))

    if game == "history_kz" and chat_mode:
        children.append(discord.ui.TextDisplay(
            content="Жауабыңды чатқа жаз!"))
        hint_meta = "Жауап саны шектеусіз"
        if getattr(session, "slowmode_applied", None):
            hint_meta += " · Баяу режим: 5 сек."
        children.append(discord.ui.TextDisplay(
            content=f"-# {hint_meta}"))
    else:
        hint = _chat_hint(game, chat_mode, session)
        if hint:
            children.append(discord.ui.TextDisplay(
                content=f"-# {hint}"))

    children.append(_marker(f"se2:{eid}"))

    if meta.get("chests"):
        n = int(event_games.GAME_DEFS[game].get("chests", 5))
        row = _action_row(eid, [], n_chests=n)
    elif meta.get("chat_game"):
        # Чат-ивенты: в chat-режиме ответ — сообщением (кнопок
        # нет), в старом модальном формате — кнопка «Ответить».
        if _chat_mode(session):
            row = None
        else:
            row = _action_row(
                eid, [("Ответить", "answer", "primary")])
    elif meta.get("buttons"):
        row = _action_row(eid, meta["buttons"])
    elif meta.get("button"):
        row = _action_row(eid, [meta["button"]])
    else:
        row = None
    if row is not None:
        children.append(row)

    container = discord.ui.Container(
        *children, accent_color=int(meta["accent"]))
    return _layout(container)


# ------------------------------------------------------------------
# Карточка победителя (новое публичное сообщение, чат-ивенты)
# ------------------------------------------------------------------

def _reveal_answer(session: "_EventSession") -> str | None:
    if session.game not in ("word", "krokodil", "guess_number",
                            "quick_math", "history_kz"):
        return None
    cfg = session.config or {}
    ans = cfg.get("word") or cfg.get("number") or cfg.get("answer")
    return str(ans) if ans is not None else None


def _prize_status_text(prize: dict[str, Any], grant_status: str,
                       rewards: dict[str, Any] | None,
                       winners: list[int]) -> str:
    """Текст награды с учётом фактического статуса выплаты.

    Не заявляет об успешном начислении до подтверждения
    (queued/pending/item-режимы)."""
    rtype = (prize or {}).get("type")
    if grant_status == "failed":
        return ("⛔ Награда не зафиксирована — "
                "обратитесь к администратору.")
    if rtype == "item":
        item_name = (prize or {}).get("item_name") or "предмет"
        mode = None
        wstatus = None
        for u in winners:
            info = (rewards or {}).get(str(u)) or {}
            if info.get("mode") or info.get("status"):
                mode = info.get("mode")
                wstatus = info.get("status")
                break
        if grant_status == "queued" or wstatus in (
                None, "queued", "pending", "processing"):
            return (f"**{item_name}** — предмет или компенсация "
                    "будут зафиксированы")
        if mode and str(mode).startswith("comp:"):
            comp = str(mode).split(":", 1)[1]
            return (f"**{item_name}** — уже был у вас, "
                    f"компенсация **{comp}** монет")
        if mode == "owned":
            return f"**{item_name}** — уже есть у вас"
        return f"**{item_name}** — добавлен в инвентарь"
    label = event_rewards.prize_public_label(prize or {})
    suffix = _PUBLIC_TYPE_LABEL.get(rtype, "")
    text = f"**{label}** {suffix}".strip()
    if grant_status == "queued":
        text += ("\n*Начисление подтверждается — "
                 "повторное начисление исключено.*")
    return text


def _kk_prize_status_text(prize: dict[str, Any], grant_status: str,
                          rewards: dict[str, Any] | None,
                          winners: list[int]) -> str:
    """Kazakh reward line for history_kz (actual grant status)."""
    prize = prize or {}
    rtype = prize.get("type")
    if grant_status == "failed":
        return "Сыйлықты есептеу сәтсіз аяқталды"
    if rtype == "item":
        item_name = str(prize.get("item_name") or "зат")
        mode = wstatus = None
        for u in winners:
            info = (rewards or {}).get(str(u)) or {}
            if info.get("mode") or info.get("status"):
                mode, wstatus = info.get("mode"), info.get("status")
                break
        if grant_status == "queued" or wstatus in (
                None, "queued", "pending", "processing"):
            return "Сыйлық есептелуде"
        if mode and str(mode).startswith("comp:"):
            return (f"{item_name} — өтемақы: "
                    f"**{str(mode).split(':', 1)[1]} монета**")
        if mode == "owned":
            return f"{item_name} — сізде бар"
        return f"{item_name} — инвентарға қосылды"
    label = _kk_prize_label(prize)
    text = f"**+{label}**" if label else ""
    if grant_status == "queued":
        text += "\n*Сыйлық есептелуде — қайта есептеу жоқ.*"
    return text


def _winner_elapsed(session: "_EventSession",
                    actions: dict[str, Any]) -> str | None:
    wt = (actions or {}).get("winner_ts")
    try:
        elapsed = float(wt) - session.start_ts
        if elapsed >= 0:
            return f"{elapsed:.1f}".replace(".", ",") + " сек."
    except (TypeError, ValueError):
        pass
    return None


def result_view(session: "_EventSession",
                outcome: dict[str, Any],
                grant_status: str,
                rewards: dict[str, Any] | None = None,
                avatar_url: str | None = None
                ) -> discord.ui.LayoutView | None:
    """Публичное сообщение «Победитель найден» (чат-ивенты).

    None — не чат-сессия или нет победителя."""
    from cogs.coin_drop import _is_chat_session
    if not _is_chat_session(session):
        return None
    winners = [int(w) for w in outcome.get("winners") or []]
    if not winners:
        return None
    uid = winners[0]
    prize = session.prize or {}

    kk = session.game == "history_kz"
    prize_txt = (_kk_prize_status_text(prize, grant_status,
                                       rewards, winners)
                 if kk else
                 _prize_status_text(prize, grant_status,
                                    rewards, winners))

    elapsed = _winner_elapsed(session, session.actions or {})
    meta_line = f"{_title(session.game)}"
    if elapsed:
        meta_line += f" · {elapsed}"

    children: list[discord.ui.Item] = []
    heading_text = discord.ui.TextDisplay(
        content=("## 🏆 Жеңімпаз анықталды" if kk
                 else "## 🏆 Победитель найден"))
    if avatar_url:
        children.append(discord.ui.Section(
            heading_text,
            accessory=discord.ui.Thumbnail(media=avatar_url)))
    else:
        children.append(heading_text)

    children.append(discord.ui.TextDisplay(
        content=f"<@{uid}>\n{meta_line}"))

    ans = _reveal_answer(session)
    lines = []
    if ans:
        lines.append((f"Дұрыс жауап: **{ans}**" if kk
                      else f"Ответ: **{ans}**"))
    spec = event_types.get_spec(session.game)
    if spec is not None:
        rev = event_types.spec_reveal(spec,
                                      session.config or {})
        if rev:
            lines.append(f"Ответ: **{_ext_clip(rev, 300)}**")
    lines.append(prize_txt if kk else f"Награда: {prize_txt}")
    children.append(discord.ui.TextDisplay(content="\n".join(lines)))
    if kk:
        expl = str((session.config or {}).get(
            "explanation") or "").strip()
        if expl:
            children.append(discord.ui.TextDisplay(
                content=expl[:600]))
    children.append(_marker(f"se2res:{session.event_id}"))

    container = discord.ui.Container(
        *children, accent_color=_ACCENT_RESULT)
    return _layout(container)


# ------------------------------------------------------------------
# Финальная карточка исходного сообщения (3–5 строк, без кнопок)
# ------------------------------------------------------------------

def _game_detail_line(session: "_EventSession",
                      outcome: dict[str, Any]) -> str | None:
    """Существенный итог кнопочных игр: кубик, сундук, меньшинство."""
    game = session.game
    actions = session.actions or {}
    cfg = session.config or {}
    winners = [int(w) for w in outcome.get("winners") or []]
    if game == "dice" and winners:
        for w in winners:
            v = actions.get(f"roll:{w}")
            if v is not None:
                return f"Кубик: **{v}**"
    elif game == "chests":
        win = cfg.get("win_chest")
        if win is not None:
            return f"Сундук: **{int(win) + 1}**"
    elif game == "minority":
        red = sum(1 for k, v in actions.items()
                  if k.startswith("choice:") and v == "red")
        blue = sum(1 for k, v in actions.items()
                   if k.startswith("choice:") and v == "blue")
        if red or blue:
            return f"🔴 **{red}** — 🔵 **{blue}**"
    return None


def final_view(session: "_EventSession",
               outcome: dict[str, Any],
               grant_status: str,
               rewards: dict[str, Any] | None = None
               ) -> discord.ui.LayoutView:
    """Компактный итог на исходной карточке; кнопки удаляются."""
    game = session.game
    meta = _ui(game)
    prize = session.prize or {}
    winners = [int(w) for w in outcome.get("winners") or []]
    reason = str(outcome.get("reason") or "")

    if game == "history_kz":
        children = [
            discord.ui.TextDisplay(content=f"## {_title(game)}"),
            discord.ui.TextDisplay(
                content=("✓ Аяқталды" if winners else "Уақыт аяқталды")),
        ]
        accent = _ACCENT_WIN if winners else _ACCENT_LOSE
        if winners:
            mentions = " ".join(f"<@{u}>" for u in winners)
            children.append(discord.ui.TextDisplay(
                content=(f"{mentions} · "
                         f"{_kk_prize_status_text(prize, grant_status, rewards, winners)}")))
        ans = _reveal_answer(session)
        if ans:
            children.append(discord.ui.TextDisplay(
                content=f"Дұрыс жауап: **{ans}**"))
        expl = str((session.config or {}).get(
            "explanation") or "").strip()
        if expl:
            children.append(discord.ui.TextDisplay(
                content=expl[:600]))
        if not winners:
            children.append(discord.ui.TextDisplay(
                content="Жеңімпаз жоқ"))
        children.append(_marker(f"se2:{session.event_id}"))
        container = discord.ui.Container(
            *children, accent_color=accent)
        return _layout(container)

    if winners:
        status = "✓ Завершено"
        accent = _ACCENT_WIN
    else:
        accent = _ACCENT_LOSE
        status = {"tie": "Ничья", "burned": "Куш сгорел",
                  "no_correct": "Никто не угадал"}.get(
                      reason, "Время вышло")

    children: list[discord.ui.Item] = [
        discord.ui.TextDisplay(content=f"## {_title(game)}"),
        discord.ui.TextDisplay(content=status),
    ]

    if winners:
        mentions = " ".join(f"<@{u}>" for u in winners)
        if grant_status == "failed":
            prize_txt = ("⛔ Награда не зафиксирована — "
                         "обратитесь к администратору.")
        elif game == "growing" and outcome.get("payout") is not None:
            rtype = prize.get("type")
            prize_txt = (f"**+{int(outcome['payout']):,}** "
                         f"{_PUBLIC_TYPE_LABEL.get(rtype, '')}")
        else:
            prize_txt = _prize_status_text(
                prize, grant_status, rewards, winners)
            if grant_status == "queued" and \
                    prize.get("type") != "item":
                prize_txt += ("\n*Зачисление подтверждается — "
                              "повторное начисление исключено.*")
            elif prize.get("type") == "coins":
                prize_txt += "\n*Проверить баланс: `/balance`*"
        children.append(discord.ui.TextDisplay(
            content=f"{mentions} · {prize_txt}"))
        ans = _reveal_answer(session)
        if ans:
            children.append(discord.ui.TextDisplay(
                content=f"Ответ: **{ans}**"))
    else:
        ans = _reveal_answer(session)
        if ans:
            children.append(discord.ui.TextDisplay(
                content=f"Правильный ответ: **{ans}**"))
        detail = outcome.get("detail") or ""
        if detail and detail != reason:
            children.append(discord.ui.TextDisplay(
                content=f"*- {detail}*"))
        if game == "growing":
            children.append(discord.ui.TextDisplay(
                content="Куш сгорел — приз не был выплачен."))

    detail_line = _game_detail_line(session, outcome)
    if detail_line:
        children.append(discord.ui.TextDisplay(content=detail_line))

    # Extension-игра: reveal (ответ/итог) и result_extra —
    # только после завершения, секреты раскрываются здесь.
    spec = event_types.get_spec(game)
    if spec is not None:
        rev = event_types.spec_reveal(spec,
                                      session.config or {})
        if rev:
            children.append(discord.ui.TextDisplay(
                content=f"Ответ: **{_ext_clip(rev, 300)}**"))
        for line in event_types.spec_result_extra(
                spec, session.config or {}, outcome):
            children.append(discord.ui.TextDisplay(
                content=_ext_clip(line, 500)))

    children.append(_marker(f"se2:{session.event_id}"))

    container = discord.ui.Container(*children, accent_color=accent)
    return _layout(container)


# ------------------------------------------------------------------
# Утилиты для тестов/диагностики
# ------------------------------------------------------------------

def iter_texts(view: discord.ui.LayoutView):
    """Все текстовые строки карточки (TextDisplay/Section content)."""
    stack = list(getattr(view, "children", None) or [])
    while stack:
        comp = stack.pop()
        content = getattr(comp, "content", None)
        if isinstance(content, str):
            yield content
        stack.extend(getattr(comp, "children", None) or [])
        accessory = getattr(comp, "accessory", None)
        if accessory is not None:
            stack.append(accessory)


def iter_buttons(view: discord.ui.LayoutView):
    """Все кнопки карточки (включая вложенные в Container/ActionRow)."""
    stack = list(getattr(view, "children", None) or [])
    while stack:
        comp = stack.pop()
        if isinstance(comp, discord.ui.Button):
            yield comp
        stack.extend(getattr(comp, "children", None) or [])
        accessory = getattr(comp, "accessory", None)
        if accessory is not None:
            stack.append(accessory)
