"""ELO delta → одно кастомное эмодзи на значение (V3).

Пак из 41 эмодзи (assets/emoji/elo_v2/*.png):
- elo_plus_01..elo_plus_20 — зелёные «+N»;
- elo_minus_01..elo_minus_20 — красные «−N»;
- elo_zero — нейтральный «0».

Дельта ограничена ±MAX_ELO_DELTA (см. storage.weekly_elo_store) —
диапазон эмодзи покрывает все возможные фактические значения.
Знак и цвет зашиты в само изображение: стрелки и сборка из
отдельных цифр больше не используются.

Discord emoji IDs: новый набор загружается на сервер
1535342238635270194 отдельно (инструкция — в PR). Пока ID не
заполнены, formatter отдаёт текстовый fallback («+7», «−3», «0») —
карточки не ломаются и разметка не собирается из старых эмодзи.
"""

ELO_DELTA_FILES = {
    **{f"elo_plus_{i:02d}": f"elo_plus_{i:02d}.png" for i in range(1, 21)},
    **{f"elo_minus_{i:02d}": f"elo_minus_{i:02d}.png" for i in range(1, 21)},
    "elo_zero": "elo_zero.png",
}

# Discord emoji IDs — заполняются после загрузки набора V3
# на сервер 1535342238635270194 (см. инструкцию в PR).
ELO_DELTA_IDS: dict[str, int] = {}


def _emoji_name(delta: int) -> str | None:
    """Имя эмодзи для дельты; None — значение вне диапазона V3."""
    if delta == 0:
        return "elo_zero"
    if 1 <= delta <= 20:
        return f"elo_plus_{delta:02d}"
    if -20 <= delta <= -1:
        return f"elo_minus_{-delta:02d}"
    return None


def _fallback(delta: int) -> str:
    if delta > 0:
        return f"+{delta}"
    if delta < 0:
        return f"−{abs(delta)}"
    return "0"


def format_elo_delta(delta: int) -> str:
    """Строка дельты: один custom emoji либо текстовый fallback.

    0 → нейтральное эмодзи/fallback «0». Значения |delta| > 20
    (вне диапазона V3, например legacy last_delta) — текстовый
    fallback с реальным числом, без битой разметки.
    """
    delta = int(delta or 0)
    name = _emoji_name(delta)
    eid = ELO_DELTA_IDS.get(name) if name else None
    if name and eid:
        return f"<:{name}:{eid}>"
    return _fallback(delta)
