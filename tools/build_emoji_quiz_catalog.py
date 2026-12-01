"""Сборка и аудит bundled-каталога emoji_quiz (KZ-reset, 30 записей).

Запуск:
    python tools/build_emoji_quiz_catalog.py            # JSON + галерея
    python tools/build_emoji_quiz_catalog.py --check    # только валидация

Генерирует:
    content/events/emoji_quiz.json          — bundled-каталог для GameSpec
    docs/EMOJI_QUIZ_GALLERY.md              — галерея 30 заданий
        (emoji-пазл, категория, сложность, work_id,
         ответ под <details>, aliases, объяснение, источники)

Правила контента (KZ-reset):
- Ровно 30 оригинальных emoji-ребусов, без переноса старого пула.
- Целевая аудитория: Казахстан, 14–22, RU/KZ молодёжь, комьюнити Free Fire.
- Только популярные современные и легендарные произведения.
- Распределение: 18 easy / 9 medium / 3 hard; work_id уникален.
- Каждая запись: puzzle (3–7 emoji-юнитов), answer, accepted
  (RU/EN/транслитерация, уникальные нормализованные формы),
  explanation, category (RU-метка), difficulty, work_id,
  enabled, source_refs, origin=original_rebus,
  review_status=editorial_reviewed.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.event_types.emoji_quiz import (
    _TAG_RE,
    _coverage_errors,
    _emoji_units,
    normalize,
    stable_id,
    validate_catalog,
)

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "content" / "events" / "emoji_quiz.json"
GALLERY_PATH = ROOT / "docs" / "EMOJI_QUIZ_GALLERY.md"
CONTENT_VERSION = "2.0.0"
SOURCE_REFS = ["original_rebus", "kz_youth_reset_v1"]

# (work_id, puzzle, answer, accepted, explanation,
#  category, difficulty)
# accepted[0] всегда совпадает с answer.
ENTRIES = [
    # ---------------- Кино (8) ----------------
    ("film:transformers", "🤖🚗⚡", "Трансформеры",
     ["Трансформеры", "Transformers"],
     "Роботы превращаются в машины — «Трансформеры».",
     "Кино", "easy"),
    ("film:pirates-of-the-caribbean", "🏴‍☠️⚔️🌊",
     "Пираты Карибского моря",
     ["Пираты Карибского моря", "Pirates of the Caribbean",
      "Пираты"],
     "Пиратский флаг, сабля и море — «Пираты Карибского моря».",
     "Кино", "easy"),
    ("film:inception", "🌀🧠🌆", "Начало",
     ["Начало", "Inception"],
     "Волчок, разум и город во сне — «Начало».",
     "Кино", "easy"),
    ("film:john-wick", "🔫🐕👔", "Джон Уик",
     ["Джон Уик", "John Wick"],
     "Пистолет, пёс Дейзи и костюм киллера — «Джон Уик».",
     "Кино", "easy"),
    ("film:300", "🛡️⚔️🌊", "300 спартанцев",
     ["300 спартанцев", "300", "Three Hundred"],
     "Щит, меч и море у Фермопил — «300 спартанцев».",
     "Кино", "easy"),
    ("film:gladiator", "🏟️⚔️🏆", "Гладиатор",
     ["Гладиатор", "Gladiator"],
     "Арена, меч и победа — «Гладиатор».",
     "Кино", "medium"),
    ("film:peter-pan", "🧚‍♂️⛵🪝", "Питер Пэн",
     ["Питер Пэн", "Peter Pan"],
     "Фея, корабль Нетленда и крюк — «Питер Пэн».",
     "Кино", "medium"),
    ("film:pacific-rim", "🤖🌊👹", "Тихоокеанский рубеж",
     ["Тихоокеанский рубеж", "Pacific Rim"],
     "Робот-егерь, океан и кайдзю — «Тихоокеанский рубеж».",
     "Кино", "hard"),

    # ---------------- Аниме (8) ----------------
    ("anime:yuri-on-ice", "⛸️🧊🏆", "Юрий на льду",
     ["Юрий на льду", "Yuri on Ice"],
     "Фигурное катание, лёд и золото — «Юрий на льду».",
     "Аниме", "easy"),
    ("anime:yu-gi-oh", "🃏⚔️👹", "Ю-ги-о",
     ["Ю-ги-о", "Yu-Gi-Oh", "YuGiOh"],
     "Карты, дуэльные мечи и демон — «Ю-ги-о!».",
     "Аниме", "easy"),
    ("anime:captain-tsubasa", "⚽👟🌟", "Капитан Тсубаса",
     ["Капитан Тсубаса", "Captain Tsubasa"],
     "Футбол, бутсы и звезда героя — «Капитан Тсубаса».",
     "Аниме", "easy"),
    ("anime:oshi-no-ko", "🌟🎤👶", "Oshi no Ko",
     ["Oshi no Ko", "Оси но ко"],
     "Звезда, микрофон и ребёнок — «Oshi no Ko».",
     "Аниме", "easy"),
    ("anime:k-on", "🎸🏫🎵", "K-On",
     ["K-On", "Ки-он", "Keion"],
     "Гитара, школа и музыка — «K-On!».",
     "Аниме", "easy"),
    ("anime:dandadan", "👽👻💥", "Дандадан",
     ["Дандадан", "Dandadan", "Dan Da Dan"],
     "Инопланетянин, призрак и взрыв — «Дандадан».",
     "Аниме", "medium"),
    ("anime:rurouni-kenshin", "⚔️👊🌸", "Рурони Кеншин",
     ["Рурони Кеншин", "Rurouni Kenshin"],
     "Меч, кулак и сакура странника — «Рурони Кеншин».",
     "Аниме", "medium"),
    ("anime:ghost-in-the-shell", "🐚👻⚙️",
     "Призрак в доспехах",
     ["Призрак в доспехах", "Ghost in the Shell",
      "Koukaku Kidoutai"],
     "Панцирь, призрак и механика — «Призрак в доспехах».",
     "Аниме", "hard"),

    # ---------------- Мультфильмы (7) ----------------
    ("cartoon:cheburashka", "🐊🍊🏠", "Чебурашка",
     ["Чебурашка", "Крокодил Гена и Чебурашка",
      "Gena the Crocodile"],
     "Крокодил, апельсин и домик — «Чебурашка».",
     "Мультфильмы", "easy"),
    ("cartoon:masha-and-bear", "👧🐻🍯",
     "Маша и Медведь",
     ["Маша и Медведь", "Masha and the Bear"],
     "Девочка, медведь и мёд — «Маша и Медведь».",
     "Мультфильмы", "easy"),
    ("cartoon:smeshariki", "🐰🦔🐷", "Смешарики",
     ["Смешарики", "Smeshariki"],
     "Заяц, ёж и свин — герои «Смешариков».",
     "Мультфильмы", "easy"),
    ("cartoon:nu-pogodi", "🐺🥕⏰", "Ну, погоди!",
     ["Ну, погоди!", "Волк и заяц", "Nu Pogodi"],
     "Волк, морковь и будильник — «Ну, погоди!».",
     "Мультфильмы", "easy"),
    ("cartoon:winnie-the-pooh", "🐻🍯🌳", "Винни-Пух",
     ["Винни-Пух", "Winnie the Pooh"],
     "Медведь, мёд и лес — «Винни-Пух».",
     "Мультфильмы", "medium"),
    ("cartoon:tmnt", "🐢🥷🍕", "Черепашки-ниндзя",
     ["Черепашки-ниндзя", "Teenage Mutant Ninja Turtles",
      "TMNT"],
     "Черепахи, повязки ниндзя и пицца — «Черепашки-ниндзя».",
     "Мультфильмы", "medium"),
    ("cartoon:101-dalmatians", "🐶1️⃣0️⃣1️⃣",
     "101 далматинец",
     ["101 далматинец", "101 Dalmatians",
      "Сто один далматинец"],
     "Сто один пёс в пятнах — «101 далматинец».",
     "Мультфильмы", "hard"),

    # ---------------- Игры (7) ----------------
    ("game:free-fire", "🔥🎯💥", "Free Fire",
     ["Free Fire", "Фри Файр", "FreeFire"],
     "Огонь, прицел и взрыв — мобильная королева «Free Fire».",
     "Игры", "easy"),
    ("game:pubg", "🔫🪖🍗", "PUBG",
     ["PUBG", "Пабг", "PUBG Mobile",
      "PlayerUnknown's Battlegrounds"],
     "Автомат, шлем и курица победителя — «PUBG».",
     "Игры", "easy"),
    ("game:brawl-stars", "⭐🥊💥", "Brawl Stars",
     ["Brawl Stars", "Бравл Старс"],
     "Звезда, перчатка и удар — «Brawl Stars».",
     "Игры", "easy"),
    ("game:clash-royale", "👑⚔️🎴", "Clash Royale",
     ["Clash Royale", "Клеш Рояль"],
     "Корона, мечи и карты — «Clash Royale».",
     "Игры", "easy"),
    ("game:plants-vs-zombies", "🏠🧟🌻",
     "Plants vs Zombies",
     ["Plants vs Zombies", "Растения против зомби", "PvZ"],
     "Дом, зомби и подсолнух — «Plants vs. Zombies».",
     "Игры", "medium"),
    ("game:angry-birds", "🐦😠🐷", "Angry Birds",
     ["Angry Birds", "Злые птицы", "Рэд"],
     "Злая птица и свинья-мишень — «Angry Birds».",
     "Игры", "medium"),
    ("game:geometry-dash", "🔺⬛😈", "Geometry Dash",
     ["Geometry Dash", "Джеметри Даш", "GD"],
     "Треугольник, квадрат и бес — «Geometry Dash».",
     "Игры", "medium"),
]

DIFF_ORDER = {"easy": 0, "medium": 1, "hard": 2}
CAT_ORDER = {"Кино": 0, "Аниме": 1, "Мультфильмы": 2, "Игры": 3}


def build_entries() -> list[dict]:
    entries = []
    for work_id, puzzle, answer, accepted, explanation, \
            category, difficulty in ENTRIES:
        entry = {
            "id": stable_id(puzzle),
            "work_id": work_id,
            "puzzle": puzzle,
            "answer": answer,
            "accepted": list(accepted),
            "explanation": explanation,
            "category": category,
            "difficulty": difficulty,
            "enabled": True,
            "source_refs": list(SOURCE_REFS),
            "origin": "original_rebus",
            "review_status": "editorial_reviewed",
        }
        entries.append(entry)
    entries.sort(key=lambda e: (CAT_ORDER[e["category"]],
                                DIFF_ORDER[e["difficulty"]],
                                e["work_id"]))
    return entries


def build_catalog() -> dict:
    return {
        "schema_version": 1,
        "game": "emoji_quiz",
        "locale": "ru",
        "content_version": CONTENT_VERSION,
        "source_note":
            "Original emoji rebuses for r!z3 KZ youth reset; "
            "no external media or copied puzzle text.",
        "entries": build_entries(),
    }


def _gallery_md(catalog: dict) -> str:
    lines = [
        "# Emoji Quiz — галерея каталога (KZ-reset)",
        "",
        (f"Версия контента: `{catalog['content_version']}` · "
         f"записей: {len(catalog['entries'])}"),
        "",
        ("Распределение: 18 easy / 9 medium / 3 hard. "
         "Ответы скрыты в `<details>` — клик для раскрытия."),
        "",
    ]
    last_cat = None
    for e in catalog["entries"]:
        if e["category"] != last_cat:
            last_cat = e["category"]
            lines += ["", f"## {last_cat}", ""]
        aliases = ", ".join(f"`{a}`" for a in e["accepted"])
        lines += [
            f"### {e['puzzle']} — {e['work_id']}",
            "",
            (f"- Категория: {e['category']} · "
             f"Сложность: {e['difficulty']}"),
            f"- Объяснение: {e['explanation']}",
            "- Источники: "
            + ", ".join(f"`{s}`" for s in e["source_refs"]),
            f"- Алиасы ответа: {aliases}",
            "",
            "<details><summary>Ответ</summary>",
            "",
            f"**{e['answer']}**",
            "",
            "</details>",
            "",
        ]
    return "\n".join(lines)


def main() -> int:
    catalog = build_catalog()
    all_errors = validate_catalog(catalog) + _coverage_errors(catalog)

    # самопроверки генератора: единицы эмодзи, теги, нормализация
    for e in catalog["entries"]:
        units = _emoji_units(e["puzzle"])
        if units is None or not 3 <= units <= 7:
            all_errors.append(
                f"{e['id']}: puzzle units {units} out of 3..7")
        if _TAG_RE.search(e["puzzle"]) or \
                _TAG_RE.search(e["answer"]) or \
                _TAG_RE.search(e["explanation"]):
            all_errors.append(f"{e['id']}: unsafe tag chars")
        if normalize(e["answer"]) not in \
                {normalize(a) for a in e["accepted"]}:
            all_errors.append(f"{e['id']}: answer not in accepted")

    diff_counts: dict[str, int] = {}
    cat_counts: dict[str, int] = {}
    for e in catalog["entries"]:
        diff_counts[e["difficulty"]] = \
            diff_counts.get(e["difficulty"], 0) + 1
        cat_counts[e["category"]] = \
            cat_counts.get(e["category"], 0) + 1
    expected = {"easy": 18, "medium": 9, "hard": 3}
    if diff_counts != expected:
        all_errors.append(f"difficulty counts {diff_counts} "
                          f"!= {expected}")

    if all_errors:
        for err in all_errors:
            print("ERROR:", err)
        return 1

    if "--check" in sys.argv:
        print(f"check ok: {len(catalog['entries'])} entries, "
              f"diffs={diff_counts}, cats={cat_counts}")
        return 0

    CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CATALOG_PATH.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    GALLERY_PATH.parent.mkdir(parents=True, exist_ok=True)
    GALLERY_PATH.write_text(_gallery_md(catalog), encoding="utf-8")
    print(f"wrote {len(catalog['entries'])} entries -> "
          f"{CATALOG_PATH.relative_to(ROOT)}")
    print(f"wrote gallery -> {GALLERY_PATH.relative_to(ROOT)}")
    print(f"diffs={diff_counts}, cats={cat_counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
