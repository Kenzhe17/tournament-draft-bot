"""FACEIT-style ELO delta → Discord emoji string.

Пак из 22 кастомных эмодзи (assets/emoji/elo/*.png): зелёные/красные
стрелки и цифры 0–9. Плоская графика без обводки и градиентов.

Формат:
- delta > 0: стрелка вверх + зелёные цифры |delta|
- delta < 0: стрелка вниз + красные цифры |delta|
- delta = 0: нейтральный «0», без стрелки и цвета

Знаки «+»/«−» не выводятся.

Discord emoji ID: паки эмодзи загружены на сервер
1535342238635270194, реальные ID — в ELO_EMOJI_IDS. Если ID
отсутствует для конкретного эмодзи, formatter отдаёт
unicode/text fallback (🔼/🔽 + текстовые цифры) — карточки не
ломаются.

Таблица соответствия имя → файл → Discord emoji ID — в
ELO_EMOJI_FILES / ELO_EMOJI_IDS ниже.
"""

ELO_EMOJI_FILES = {
    "elo_up": "arrow_up_green.png",
    "elo_down": "arrow_down_red.png",
    **{f"elo_g{d}": f"digit_{d}_green.png" for d in range(10)},
    **{f"elo_r{d}": f"digit_{d}_red.png" for d in range(10)},
}

# Discord emoji IDs — загружены на сервер 1535342238635270194
# из assets/emoji/elo/*.png (22 кастомных эмодзи).
ELO_EMOJI_IDS: dict[str, int] = {
    "elo_up": 1584586035369877535,
    "elo_down": 1584586121650765992,
    "elo_g0": 1584586124595040440,
    "elo_r0": 1584586156681593035,
    "elo_g1": 1584586127439044721,
    "elo_r1": 1584586160250818580,
    "elo_g2": 1584586130160881745,
    "elo_r2": 1584586163489079346,
    "elo_g3": 1584586132790976703,
    "elo_r3": 1584586166760513598,
    "elo_g4": 1584586135307550830,
    "elo_r4": 1584586173051969687,
    "elo_g5": 1584586138444632248,
    "elo_r5": 1584586178793836564,
    "elo_g6": 1584586143280799876,
    "elo_r6": 1584586181742428201,
    "elo_g7": 1584586145982058669,
    "elo_r7": 1584586184368201838,
    "elo_g8": 1584586149589164115,
    "elo_r8": 1584586187254009858,
    "elo_g9": 1584586152537489458,
    "elo_r9": 1584586190638686269,
}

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
