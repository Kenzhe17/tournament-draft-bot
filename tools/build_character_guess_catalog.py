#!/usr/bin/env python3
"""Build the Kazakhstan-edition character_guess catalog (30 tasks)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services.character_guess import (  # noqa: E402
    CATALOG_PATH,
    CONTENT_VERSION,
    GAME,
    LOCALE,
    SCHEMA_VERSION,
    character_key,
    stable_id,
)

MEDIA_LABELS = {
    "film": "фильм",
    "series": "сериал",
    "anime": "аниме",
    "cartoon": "мультфильм",
    "game": "видеоигра",
}

# (answer, franchise, work_id, media_type, aliases, question, difficulty)
CHARACTERS: list[tuple] = [
    # easy — 18
    ("Марио", "Super Mario", "super_mario", "game",
     ["Mario"], "Сантехник в красной кепке, прыгающий по трубам и грибам.", "easy"),
    ("Стив", "Minecraft", "minecraft", "game",
     ["Steve"], "Блоковый герой с киркой и квадратной голубой рубашкой.", "easy"),
    ("Шелли", "Brawl Stars", "brawl_stars", "game",
     ["Shelly"], "Ковбойша с дробовиком и минами из аркадного шутера.", "easy"),
    ("Алок", "Free Fire", "free_fire", "game",
     ["Alok"], "Герой королевской битвы, усиливающий команду звуком.", "easy"),
    ("Сон Гоку", "Жемчуг дракона", "dragon_ball", "anime",
     ["Goku", "Гоку", "Kakarot"], "Сайянин-землянин, выросший в защитника планеты.", "easy"),
    ("Монки Д. Луффи", "Ван Пис", "one_piece", "anime",
     ["Monkey D. Luffy", "Луффи"], "Капитан пиратов с резиновым телом и шляпой.", "easy"),
    ("Наруто Удзумаки", "Наруто", "naruto", "anime",
     ["Naruto Uzumaki", "Наруто"], "Ниндзя с лисим духом и мечтой стать хокаге.", "easy"),
    ("Сайтама", "Ванпанчмен", "one_punch_man", "anime",
     ["Saitama", "Один"], "Сверхсильный герой-корешок, тренирующийся по 100 отжиманий.", "easy"),
    ("Микки Маус", "Disney", "disney", "cartoon",
     ["Mickey Mouse", "Микки"], "Мышонок в шортах с белыми перчатками и улыбкой.", "easy"),
    ("Спанч Боб Скверпатчс", "Губка Боб", "spongebob", "cartoon",
     ["SpongeBob SquarePants", "Спанч Боб"], "Губка из Бикини-Боттом, повар и вечный оптимист.", "easy"),
    ("Скуби-Ду", "Скуби-Ду", "scooby_doo", "cartoon",
     ["Scooby-Doo", "Скуби"], "Говорящий пёс-детектив с фразой Zoinks.", "easy"),
    ("Барт Симпсон", "Симпсоны", "the_simpsons", "cartoon",
     ["Bart Simpson", "Барт"], "Сын Гомера, автор скетчей и нарушитель правил.", "easy"),
    ("Багз Банни", "Looney Tunes", "looney_tunes", "cartoon",
     ["Bugs Bunny", "Банни"], "Хвастливый кролик в сером костюме.", "easy"),
    ("Том", "Том и Джерри", "tom_and_jerry", "cartoon",
     ["Tom", "Кот Том"], "Озорной кот, вечно гоняющийся за мышью.", "easy"),
    ("Гарри Поттер", "Гарри Поттер", "harry_potter", "film",
     ["Harry Potter", "Поттер"], "Очкастый мальчик со шрамом молнии из Хогвартса.", "easy"),
    ("Гермиона Грейнджер", "Гарри Поттер", "harry_potter", "film",
     ["Hermione Granger", "Гермиона"], "Эрудитка-мисс Грейнджер, чья память спасала друзей.", "easy"),
    ("Человек-паук", "Человек-паук", "spider_man", "film",
     ["Spider-Man", "Питер Паркер"], "Герой в красно-синем костюме на паутине.", "easy"),
    ("Люк Скайуокер", "Звёздные войны", "star_wars", "film",
     ["Luke Skywalker", "Люк"], "Джедай с Татуина, ученик Йоды.", "easy"),
    # medium — 9
    ("Ророноа Зоро", "Ван Пис", "one_piece", "anime",
     ["Roronoa Zoro", "Зоро"], "Мечник с тремя катанами в команде Луффи.", "medium"),
    ("Танджиро Камадо", "Клинок, рассекающий демонов", "demon_slayer", "anime",
     ["Tanjiro Kamado", "Танджиро"], "Демоноборец с чёрным мечом и добрым сердцем.", "medium"),
    ("Мастер Чиф", "Halo", "halo", "game",
     ["Master Chief", "Чиф", "Джон-117"], "Спартанец-119, молчаливый защитник человечества.", "medium"),
    ("Лара Крофт", "Tomb Raider", "tomb_raider", "game",
     ["Lara Croft", "Лара"], "Археологка-авантюристка с двумя пистолетами.", "medium"),
    ("Натан Дрейк", "Uncharted", "uncharted", "game",
     ["Nathan Drake", "Нейт"], "Кладоискатель с браслетом и шутками.", "medium"),
    ("Геральт из Ривии", "Ведьмак", "the_witcher", "game",
     ["Geralt of Rivia", "Геральт"], "Ведьмак с мечом и контрактами на монстров.", "medium"),
    ("Уэнсдей Аддамс", "Уэнсдей", "wednesday", "series",
     ["Wednesday Addams", "Уэнсдей"], "Дочь семейства Аддамс, любительница тайн.", "medium"),
    ("Одиннадцать", "Очень странные дела", "stranger_things", "series",
     ["Eleven", "Джейн Хантер"], "Девочка с силой, бежавшая из лаборатории.", "medium"),
    ("Профессор", "Бумажный дом", "money_heist", "series",
     ["The Professor", "Серхио"], "Мозг ограбления монетного двора в костюме.", "medium"),
    # hard — 3
    ("Мэгуми Фусигуро", "Магическая битва", "jujutsu_kaisen", "anime",
     ["Megumi Fushiguro", "Мэгуми"], "Юки-маг с десятью тенями и двуликим характером.", "hard"),
    ("Изуку Мидория", "Моя геройская академия", "my_hero_academia", "anime",
     ["Izuku Midoriya", "Деку", "Мидория"], "Ученик с одним зелёным волосом и криком Deka.", "hard"),
    ("Сон Джун-хо", "Игра в кальмара", "squid_game", "series",
     ["Seong Gi-hun", "Сон Джунхо", "Игрок 456"], "Должник, попавший в детскую игру со смертельным итогом.", "hard"),
]


def build() -> dict:
    entries = []
    for answer, franchise, work_id, media, aliases, q, diff in CHARACTERS:
        ckey = character_key(answer, franchise)
        entries.append({
            "id": stable_id(q, answer, franchise),
            "character_key": ckey,
            "work_id": work_id,
            "answer": answer,
            "accepted": [answer, *aliases],
            "franchise": franchise,
            "media_type": media,
            "category": media,
            "difficulty": diff,
            "enabled": True,
            "hint_type": "text",
            "question": q,
            "explanation": f"Канонический персонаж {MEDIA_LABELS[media]} «{franchise}».",
            "source_refs": [f"work:{work_id}"],
            "origin": "original_adapted",
            "review_status": "editorial_reviewed",
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "content_version": CONTENT_VERSION,
        "locale": LOCALE,
        "game": GAME,
        "entries": entries,
    }


def main() -> int:
    catalog = build()
    from services.character_guess import validate_catalog, catalog_stats
    errors = validate_catalog(catalog)
    if errors:
        print("validation failed:")
        for err in errors[:80]:
            print(" -", err)
        return 1
    CATALOG_PATH.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    print(f"wrote {len(catalog['entries'])} entries -> {CATALOG_PATH}")
    print(json.dumps(catalog_stats(), ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
