"""FACEIT-style ELO delta → Discord emoji string.

Пак из 22 кастомных эмодзи (assets/emoji/elo/*.png): зелёные/красные
стрелки и цифры 0–9. Плоская графика без обводки и градиентов.

Формат:
- delta > 0: стрелка вверх + зелёные цифры |delta|
- delta < 0: стрелка вниз + красные цифры |delta|
- delta = 0: нейтральный «0», без стрелки и цвета

Знаки «+»/«−» не выводятся.

Discord emoji ID: паки эмодзи нужно загрузить на сервер вручную —
ID нельзя сгенерировать локально. До заполнения ELO_EMOJI_IDS
formatter отдаёт unicode/text fallback (стрелки ↑/↓, цифры текстом),
поэтому карточки не ломаются до подключения эмодзи.

Таблица соответствия имя → файл → будущий Discord emoji ID:

| имя        | файл                  | Discord emoji ID |
|------------|-----------------------|------------------|
| elo_up     | arrow_up_green.png    | <заполнить>      |
| elo_down   | arrow_down_red.png    | <заполнить>      |
| elo_g0..g9 | digit_N_green.png     | <заполнить>      |
| elo_r0..r9 | digit_N_red.png       | <заполнить>      |
"""

ELO_EMOJI_FILES = {
    "elo_up": "arrow_up_green.png",
    "elo_down": "arrow_down_red.png",
    **{f"elo_g{d}": f"digit_{d}_green.png" for d in range(10)},
    **{f"elo_r{d}": f"digit_{d}_red.png" for d in range(10)},
}

# ID custom emoji после загрузки assets/emoji/elo/*.png на Discord-сервер.
# Пусто = fallback-режим (unicode ↑/↓ + текстовые цифры).
ELO_EMOJI_IDS: dict[str, int] = {}

_FALLBACK = {"elo_up": "🔼", "elo_down": "🔽"}
for _d in range(10):
    _FALLBACK[f"elo_g{_d}"] = str(_d)
    _FALLBACK[f"elo_r{_d}"] = str(_d)


def _em(name: str) -> str:
    """Custom emoji markup при наличии ID, иначе unicode/text fallback."""
    eid = ELO_EMOJI_IDS.get(name)
    if eid:
        return f"<:{name}:{eid}>"
    return _FALLBACK[name]


def elo_delta_arrow(delta: int) -> str:
    """Стрелка направления; для 0 — нейтральный unicode «➖»."""
    if delta > 0:
        return _em("elo_up")
    if delta < 0:
        return _em("elo_down")
    return "➖"


def elo_delta_digits(delta: int) -> str:
    """Абсолютное значение цветными цифрами; для 0 — нейтральный «0»."""
    if delta == 0:
        return "0"
    color = "g" if delta > 0 else "r"
    return "".join(_em(f"elo_{color}{d}") for d in str(abs(delta)))


def format_elo_delta(delta: int) -> str:
    """Каноническая строка дельты: «стрелка пробел цифры».

    0 → «0» (нейтрально, без стрелки). Без знаков +/−.
    """
    delta = int(delta or 0)
    if delta == 0:
        return "0"
    return f"{elo_delta_arrow(delta)} {elo_delta_digits(delta)}"
