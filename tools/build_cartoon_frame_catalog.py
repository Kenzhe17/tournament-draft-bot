"""Генератор bundled-каталога ``cartoon_frame`` — Kazakhstan
Edition (Entertainment Content Reset).

30 заданий для аудитории KZ 14–22 (RU/KK, Free Fire-комьюнити):
только популярные и легендарные не-аниме анимационные
произведения. Сложность: 18 easy / 9 medium / 3 hard.

ВАЖНО — медиа: реальные кадры с подтверждёнными правами в этой
среде недоступны. Все записи ``media_status='pending_license'``
со ссылкой на несуществующий asset_id → engine исключает их
fail-closed (verify_config_assets). Никаких fixture/AI/постеров.
Лицензионные кадры добавляются позже как ``licensed_frame``.

Формат записи — CONTRACT v1 (как anime_frame): scene —
публичный prompt (тип+год), shot — приватное описание
задуманного кадра, answer — каноническое RU-название,
accepted — проверенные алиасы (RU/EN/оригинал, точное
совпадение после normalize).

Детерминированно: id = cf_<sha256(work|frame)[:16]>.
Запуск: python tools/build_cartoon_frame_catalog.py
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.event_types import cartoon_frame as cf  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "content" / "events" / "cartoon_frame.json"

CONTENT_VERSION = "cartoon_frame-kz-2026-12-01.1"

KIND_CAT = {"film": "Мультфильм", "series": "Мультсериал"}
SCENE_KIND = {"film": "мультфильма", "series": "мультсериала"}
FMT = {"film": "movie", "series": "tv"}
TECH_RU = {"2d": "2D", "3d": "3D", "stop_motion": "stop-motion",
           "other": "другая техника"}

# (key, answer, extra_aliases, title_en, original_title, kind,
#  technique, country, year, studio, difficulty, shot_desc,
#  wiki_slugs[, ru_wiki_slug])
# whitelist KZ-audience: все произведения общеизвестны для
# RU/KK-молодёжи 14–22; canonical work_id = key.
WORKS = [
    # ---------------- easy (18) ----------------
    ("masha-and-the-bear", "Маша и Медведь",
     ["Masha and the Bear", "Маша мен аю"],
     "Masha and the Bear", "Маша и Медведь",
     "series", "3d", "RU", 2007, "Animaccord", "easy",
     "Девочка в розовом платье и платке угощает большого "
     "медведя кашей из ложки.",
     ["Masha_and_the_Bear"], "Маша_и_Медведь"),
    ("spongebob", "Губка Боб Квадратные Штаны",
     ["SpongeBob SquarePants", "Спанч Боб"],
     "SpongeBob SquarePants", "SpongeBob SquarePants",
     "series", "2d", "US", 1999, "Nickelodeon Animation Studio",
     "easy",
     "Жёлтый квадратный персонаж с круглым носом и "
     "решёткой вместо зубов у окна кухни.",
     ["SpongeBob_SquarePants"], "Губка_Боб_Квадратные_Штаны"),
    ("lion-king", "Король Лев", ["The Lion King"],
     "The Lion King", "The Lion King",
     "film", "2d", "US", 1994, "Walt Disney Productions",
     "easy",
     "Маленький львёнок стоит на скале и тянется лапой к "
     "светящемуся солнцу над каньоном.",
     ["The_Lion_King"], "Король_Лев"),
    ("shrek", "Шрек", ["Shrek"], "Shrek", "Shrek",
     "film", "3d", "US", 2001, "DreamWorks Animation",
     "easy",
     "Зелёный огр с бочкообразным носом сидит в болоте "
     "рядом с осликом.",
     ["Shrek"], "Шрек"),
    ("smeshariki", "Смешарики", ["Smeshariki", "Смешаруиктер"],
     "Смешарики", "Смешарики",
     "series", "2d", "RU", 2003, "Piksar", "easy",
     "Круглый синий ёжик с ушами стоит рядом с "
     "фиолетовым бараном у дерева на поляне.",
     ["Смешарики_(мультсериал)"], "Смешарики"),
    ("nu-pogodi", "Ну, погоди!", ["Nu, pogodi!"],
     "Nu, pogodi!", "Ну, погоди!",
     "series", "2d", "RU", 1969, "Союзмультфильм", "easy",
     "Волк в клетчатой рубашке и шапке-ушанке крадётся "
     "за зайцем по снегу.",
     ["Nu,_pogodi!"], "Ну,_погоди!"),
    ("simpsons", "Симпсоны", ["The Simpsons"], "The Simpsons",
     "The Simpsons",
     "series", "2d", "US", 1989, "Gracie Films", "easy",
     "Жёлтая семья сидит на диване у телевизора в "
     "гостиной.",
     ["The_Simpsons"], "Симпсоны"),
    ("madagascar", "Мадагаскар", ["Madagascar"],
     "Madagascar", "Madagascar",
     "film", "3d", "US", 2005, "DreamWorks Animation",
     "easy",
     "Зебра в полоску, лев и жираф едут в ящике для "
     "транспортировки животных.",
     ["Madagascar_(film)"], "Мадагаскар_(мультфильм,_2005)"),
    ("toy-story", "История игрушек", ["Toy Story"],
     "Toy Story", "Toy Story",
     "film", "3d", "US", 1995, "Pixar Animation Studios",
     "easy",
     "Ковбой-игрушка с ремнём и шляпой стоит на кровати "
     "перед ёлкой.",
     ["Toy_Story"], "История_игрушек"),
    ("finding-nemo", "В поисках Немо", ["Finding Nemo"],
     "Finding Nemo", "Finding Nemo",
     "film", "3d", "US", 2003, "Pixar Animation Studios",
     "easy",
     "Рыбка-клоун с белыми полосками плавает рядом с "
     "кораллами.",
     ["Finding_Nemo"], "В_поисках_Немо"),
    ("luntik", "Лунтик", ["Luntik"], "Лунтик", "Лунтик",
     "series", "3d", "RU", 2016, "Studio 2000", "easy",
     "Маленький пушистый фиолетовый зверёк с большими "
     "ушами сидит в траве.",
     ["Лунтик_(мультсериал)"], "Лунтик"),
    ("cars", "Тачки", ["Cars"], "Cars", "Cars",
     "film", "3d", "US", 2006, "Pixar Animation Studios",
     "easy",
     "Красная гоночная машина с глазами смотрит на "
     "трассу в пустыне.",
     ["Cars_(film)"], "Тачки_(мультфильм)"),
    ("frozen", "Холодное сердце", ["Frozen"], "Frozen",
     "Frozen",
     "film", "3d", "US", 2013, "Walt Disney Pictures", "easy",
     "Две сестры — блондинка в зелёном и рыжеволосая в "
     "бирюзовом — стоят у ледяного дворца, рядом снеговик.",
     ["Frozen_(2013_film)"], "Холодное_сердце_(мультфильм,_2013)"),
    ("family-guy", "Гриффины", ["Family Guy"], "Family Guy",
     "Family Guy",
     "series", "2d", "US", 1999, "Fox Animation", "easy",
     "Толстый мужчина в очках и зелёном свитере сидит "
     "в кресле у телевизора.",
     ["Family_Guy"], "Гриффины"),
    ("fixies", "Фиксики", ["Fixies"], "Фиксики", "Фиксики",
     "series", "3d", "RU", 2010, "Rosnano", "easy",
     "Маленький жук-фиксик с гаечным ключом чинит "
     "шестерёнку внутри часов.",
     ["Фиксики_(мультсериал)"], "Фиксики"),
    ("kung-fu-panda", "Кунг-фу Панда", ["Kung Fu Panda"],
     "Kung Fu Panda", "Kung Fu Panda",
     "film", "3d", "US", 2008, "DreamWorks Animation",
     "easy",
     "Большая круглая панда в воинской повязке держит "
     "палочки для еды как мечи.",
     ["Kung_Fu_Panda_(film)"], "Кунг-фу_Панда_(мультфильм)"),
    ("mlp", "Мой маленький пони: Дружба — это волшебство",
     ["My Little Pony: Friendship Is Magic"],
     "My Little Pony: Friendship Is Magic",
     "My Little Pony: Friendship Is Magic",
     "series", "2d", "US", 2010, "Hasbro Studios", "easy",
     "Розовая единорожья кобыла с радужной гривой "
     "стоит на лугу.",
     ["My_Little_Pony:_Friendship_Is_Magic"],
     "Мой_маленький_пони:_Дружба_—_это_волшебство"),
    ("rick-and-morty", "Рик и Морти",
     ["Rick and Morty"], "Rick and Morty", "Rick and Morty",
     "series", "2d", "US", 2013, "Adult Swim", "easy",
     "Маленький мальчик с причёской в штопор и старик "
     "в белом халате сидят в гараже.",
     ["Rick_and_Morty"], "Рик_и_Морти"),
    # ---------------- medium (9) ----------------
    ("futurama", "Футурама", ["Futurama"], "Futurama",
     "Futurama",
     "series", "2d", "US", 1999, "Fox Animation", "medium",
     "Повар-робот с одной рукой раздаёт еду в космическом "
     "ресторане будущего.",
     ["Futurama"], "Футурама"),
    ("south-park", "Южный парк", ["South Park"], "South Park",
     "South Park",
     "series", "other", "US", 1997, "Comedy Central",
     "medium",
     "Два мальчика — один в красной куртке, другой в "
     "синем капюшоне — идут по заснеженной улице "
     "маленького городка.",
     ["South_Park"], "Южный_парк_(мультсериал)"),
    ("adventure-time", "Время приключений",
     ["Adventure Time"], "Adventure Time", "Adventure Time",
     "series", "2d", "US", 2010, "Cartoon Network Studios",
     "medium",
     "Мальчик с белыми волосами и шляпой лежит на траве "
     "рядом с розовым псом.",
     ["Adventure_Time"], "Время_приключений_(мультсериал)"),
    ("zootopia", "Зверополис", ["Zootopia"], "Zootopia",
     "Zootopia",
     "film", "3d", "US", 2016, "Walt Disney Pictures",
     "medium",
     "Маленькая крольчиха в полицейской форме стоит "
     "перед огромным городом со зданиями.",
     ["Zootopia"], "Зверополис_(мультфильм,_2016)"),
    ("ice-age", "Ледниковый период", ["Ice Age"], "Ice Age",
     "Ice Age",
     "film", "3d", "US", 2002, "Blue Sky Studios / "
     "20th Century Fox", "medium",
     "Мамонт, ленивец и саблезубый тигр идут по снегу "
     "с рюкзаками.",
     ["Ice_Age_(2002_film)"], "Ледниковый_период_(мультфильм)"),
    ("barboshki", "Барбоскины", ["The Barboskini"],
     "Барбоскины", "Барбоскины",
     "series", "3d", "RU", 2016, "Yellow, Black and White",
     "medium",
     "Девочка-подросток с фиолетовыми волосами "
     "сидит за компьютером в комнате.",
     ["Барбоскины_(мультсериал)"], "Барбоскины"),
    ("wall-e", "ВАЛЛ-И", ["WALL-E"], "WALL-E", "WALL·E",
     "film", "3d", "US", 2008, "Pixar Animation Studios",
     "medium",
     "Маленький рыжий робот с одной гусеницей катает "
     "мусор на постапокалиптической планете.",
     ["WALL-E"], "ВАЛЛ-И"),
    ("crocodile-gena", "Крокодил Гена и его друзья",
     ["Crocodile Gena and His Friends"],
     "Крокодил Гена и его друзья", "Крокодил Гена "
     "и его друзья",
     "film", "2d", "RU", 1969, "Союзмультфильм", "medium",
     "Зелёный крокодил в клетчатой рубашке играет на "
     "гармони у реки.",
     ["Крокодил_Гена_и_его_друзья"], "Крокодил_Гена"),
    ("kot-leopold", "Кот Леопольд", ["Cat Leopold"],
     "Кот Леопольд", "Кот Леопольд",
     "film", "2d", "RU", 1975, "Союзмультфильм", "medium",
     "Серый кот в очках и галстуке сидит в кресле с "
     "книгой, рядом белый мышонок.",
     ["Кот_Леопольд"], "Кот_Леопольд_(мультфильм)"),
    # ---------------- hard (3) ----------------
    ("tryam", "Трям! Здравствуйте!",
     ["Tryam! Zdravstvuyte!"], "Трям! Здравствуйте!",
     "Трям! Здравствуйте!",
     "film", "2d", "RU", 1965, "Союзмультфильм", "hard",
     "Мальчик в шапке-ушанке с красным шарфом стоит "
     "рядом с белым медвежонком на льдине.",
     ["Трям!_Здравствуйте!"], "Трям!_Здравствуйте"),
    ("troe-iz-prostokvashino", "Трое из Простоквашино",
     ["The Three from Prostokvashino"],
     "Трое из Простоквашино", "Трое из Простоквашино",
     "film", "2d", "RU", 1978, "Союзмультфильм", "hard",
     "Пёс с повязкой на глазу сидит на веранде "
     "деревенского дома.",
     ["Трое_из_Простоквашино"], "Трое_из_Простоквашино_(мультфильм)"),
    ("bremen", "Бременские музыканты",
     ["The Bremen Town Musicians"],
     "Бременские музыканты", "Бременские музыканты",
     "film", "2d", "RU", 1969, "Союзмультфильм", "hard",
     "Осёл, пёс, кот и петух идут гуськом по дороге "
     "к городу.",
     ["Бременские_музыканты"], "Бременские_музыканты_(мультфильм)"),
]


def stable_id(work_key: str, frame_key: str) -> str:
    h = hashlib.sha256(
        f"{cf.normalize(work_key)}|{cf.normalize(frame_key)}"
        .encode("utf-8")).hexdigest()
    return "cf_" + h[:16]


def build_entries() -> list[dict]:
    out: list[dict] = []
    for w in WORKS:
        (key, answer, acc, title_en, orig, kind, tech, country,
         year, studio, diff, shot, slugs, *rest) = w
        ru_slug = rest[0] if rest else ""
        aid = f"cf_pending_{key}_0"
        out.append({
            "id": stable_id(key, "frame1"),
            "work_id": key,
            "answer": answer,
            "accepted": [answer] + list(acc),
            "scene": f"Кадр из {SCENE_KIND[kind]} · {year}",
            "shot": shot,
            "year": year,
            "format": FMT[kind],
            "kind": kind,
            "technique": tech,
            "country": country,
            "studio": studio,
            "title_en": title_en,
            "original_title": orig,
            "difficulty": diff,
            "category": f"{KIND_CAT[kind]} · {TECH_RU[tech]}",
            "non_anime": True,
            "source_refs": [f"wikipedia:en:{s}" for s in slugs]
                           + ([f"wikipedia:ru:{ru_slug}"]
                              if ru_slug else []),
            "explanation": (
                f"{KIND_CAT[kind]} {year} г., {studio} — "
                "не-аниме анимация, популярна у KZ-аудитории."),
            "enabled": True,
            "media_status": "pending_license",
            "asset": None,
            "media": {"frame": aid},
        })
    return out


def main() -> int:
    entries = build_entries()
    catalog = {
        "schema_version": 1,
        "content_version": CONTENT_VERSION,
        "game": "cartoon_frame",
        "locale": "ru",
        "media_policy": "fail_closed_pending",
        "audience": "KZ 14-22, RU/KK, Free Fire community",
        "source_note": (
            "Kazakhstan Edition reset: 30 curated popular "
            "non-anime works (18 easy/9 medium/3 hard). "
            "Реальные кадры НЕ загружены — все записи "
            "pending_license, engine исключает их "
            "fail-closed до появления licensed_frame."),
        "ace": {
            "purpose": "Auto Content Engine (agent 24) — "
                       "ежедневное обновление каталога",
            "canonical_work_id_rule":
                "work_id = стабильный slug произведения "
                "(a-z, '-', без года/части); один work_id = "
                "одно произведение; ремейки/продолжения — "
                "отдельные work_id",
            "dedupe_rules": [
                "дубликат work_id в одном content_version "
                "запрещён",
                "нормализованный answer (cf.normalize) "
                "уникален внутри каталога; коллизия "
                "answer↔work_id — ошибка",
                "asset_id media.frame уникален; "
                "cf_pending_<work_id>_<n> — только "
                "pending-записи",
                "entry.id детерминирован "
                "sha256(work_id|frame_key)[:16] — "
                "повторная генерация даёт тот же id",
            ],
            "license_requirements": {
                "allowed": ["своя графика", "CC0/CC-BY "
                            "с атрибуцией", "public domain",
                            "письменное разрешение правообладателя"],
                "forbidden": ["AI-генерация кадров",
                              "постеры вместо кадров",
                              "тестовые/fixture-изображения",
                              "скриншоты без прав",
                              "кадры неизвестных произведений"],
                "manifest_fields_required": [
                    "asset_id", "sha256", "mime", "bytes",
                    "width", "height", "source_url",
                    "license", "attribution", "obtained_at"],
            },
            "media_source_candidates": [
                "Wikimedia Commons (public domain / CC "
                "still-кадры)",
                "официальные press-kits студий "
                "(Disney/Pixar/DreamWorks/Nickelodeon)",
                "права на кадры через агентства/дистрибьюторов",
                "для RU-мультфильмов — архивы правообладателей "
                "(МАРС, «Союзмультфильм» и т.д.)"],
            "quality_validators": [
                "cf.validate_catalog: схема, алиасы, "
                "scene-без-утечки, media_status",
                "event_media.verify_config_assets: "
                "fail-closed для pending/broken refs",
                "ручной QA-гейт: кадр должен однозначно "
                "указывать на произведение из whitelist",
                "dedupe по normalize(answer) и work_id "
                "(см. dedupe_rules)",
            ],
            "whitelist_works": sorted({w[0] for w in WORKS}),
            "auto_generation_rules": [
                "новые произведения — только после "
                "попадания в whitelist (review человеком)",
                "1 кадр = 1 задание; work_id уникален; "
                "макс. 2 кадра/произведение при расширении",
                "difficulty: easy — общеизвестные хиты, "
                "medium — известные, hard — культовые, "
                "но менее очевидные; целевое соотношение "
                "18/9/3 на 30 заданий",
                "каждая запись обязана иметь source_refs "
                "(Wikipedia EN/RU) и непустой shot "
                "(приватное описание задуманного кадра)",
            ],
        },
        "entries": entries,
    }
    errors = cf.validate_catalog(catalog)
    if errors:
        print("CATALOG VALIDATION ERRORS:")
        for er in errors[:50]:
            print(" -", er)
        return 1
    CATALOG_PATH.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    stats = cf.catalog_stats(catalog)
    print(f"catalog: {stats['tasks']} tasks, "
          f"{stats['works']} works, "
          f"diff={stats['by_difficulty']}, "
          f"fmt={stats['by_format']}, "
          f"media={stats['by_media_status']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
