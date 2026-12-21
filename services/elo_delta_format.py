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

# Discord emoji IDs — набор V2 загружен на сервер
# 1535342238635270194 (41 эмодзи, assets/emoji/elo_v2).
ELO_DELTA_IDS: dict[str, int] = {
    "elo_plus_01": 1584621884106997931,
    "elo_plus_02": 1584621888208900206,
    "elo_plus_03": 1584621893279948842,
    "elo_plus_04": 1584621899307286610,
    "elo_plus_05": 1584621904042660052,
    "elo_plus_06": 1584621909281087576,
    "elo_plus_07": 1584621915132399629,
    "elo_plus_08": 1584621920043794474,
    "elo_plus_09": 1584621924657668106,
    "elo_plus_10": 1584621932479778820,
    "elo_plus_11": 1584621936976338964,
    "elo_plus_12": 1584621942239924336,
    "elo_plus_13": 1584621948606881883,
    "elo_plus_14": 1584621954697007265,
    "elo_plus_15": 1584621958505435406,
    "elo_plus_16": 1584621962481762334,
    "elo_plus_17": 1584621972191711333,
    "elo_plus_18": 1584621976029495360,
    "elo_plus_19": 1584621980685041694,
    "elo_plus_20": 1584621987949453463,
    "elo_minus_01": 1584621995188813995,
    "elo_minus_02": 1584622000888873061,
    "elo_minus_03": 1584622005297094676,
    "elo_minus_04": 1584622009088999525,
    "elo_minus_05": 1584622012536459509,
    "elo_minus_06": 1584622017045332052,
    "elo_minus_07": 1584622021613060236,
    "elo_minus_08": 1584622025274818673,
    "elo_minus_09": 1584622029318135980,
    "elo_minus_10": 1584622033550053436,
    "elo_minus_11": 1584622037572517929,
    "elo_minus_12": 1584622042706219222,
    "elo_minus_13": 1584622051195355176,
    "elo_minus_14": 1584622056283046069,
    "elo_minus_15": 1584622059974041720,
    "elo_minus_16": 1584622064214483064,
    "elo_minus_17": 1584622068190675105,
    "elo_minus_18": 1584622072674517022,
    "elo_minus_19": 1584622076407324672,
    "elo_minus_20": 1584622080408953123,
    "elo_zero": 1584622084443611278,
}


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
