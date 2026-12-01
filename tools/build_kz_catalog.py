#!/usr/bin/env python3
"""KZ-edition catalog builder for movie_frame (Entertainment Reset).

Reuses the Wikimedia Commons pipeline from build_movie_frame_catalog.py
but with a curated whitelist of works recognizable to the KZ youth
audience (14-22): Soviet cartoons/cult films + iconic public-domain
Western features. One best still per work by default.

Output: provisional builder-format catalog (entries[].asset) + opaque
JPEGs + JSON report. Convert with convert_movie_frame_contract.py.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import tools.build_movie_frame_catalog as _bmf  # noqa: E402
from tools.build_movie_frame_catalog import (  # noqa: E402
    Commons, build_entry, candidate_stills, choose_stills, normalize,
    process_image, stable_hash, thumb_url,
)

# Studio/series qualifiers seen on Commons categories for Soviet cartoons.
_bmf._CAT_OK_DROP.update({
    "soyuzmultfilm", "soyuz", "soyuzmult", "мультфильм", "мультсериал",
    "мультфильм,", "советский", "советская", "советское", "rsfsr",
})

# en = Commons category/search hint (must match category words after
# qualifier stripping); ru = canonical RU answer; kk = Kazakh alias;
# aliases = extra accepted forms (EN titles, abbreviations).
WORKS = [
    # --- Soviet cartoons (Soyuzmultfilm era, PD on Commons) -----------
    {"en": "Nu, pogodi!", "year": 1969, "genre": "comedy", "difficulty": "easy",
     "ru": "Ну, погоди!", "kk": "", "aliases": ["Nu pogodi", "Ну погоди"]},
    {"en": "Winnie-the-Pooh", "year": 1969, "genre": "comedy", "difficulty": "easy",
     "ru": "Винни-Пух", "kk": "Винни-Пух", "aliases": ["Винни-Пух и его друзья", "Winnie the Pooh"]},
    {"en": "Crocodile Gena", "year": 1969, "genre": "comedy", "difficulty": "easy",
     "ru": "Крокодил Гена и его друзья", "kk": "Крокодил Гена және оның достары",
     "aliases": ["Крокодил Гена", "Cheburashka"]},
    {"en": "The Bremen Town Musicians", "year": 1969, "genre": "comedy", "difficulty": "easy",
     "ru": "Бременские музыканты", "kk": "Бремен музыканттары",
     "aliases": ["Бременские музыканты (мультфильм)"]},
    {"en": "The Golden Key, or the Adventures of Buratino", "year": 1975, "genre": "comedy", "difficulty": "easy",
     "ru": "Приключения Буратино", "kk": "Буратино", "aliases": ["Буратино", "The Golden Key"]},
    {"en": "Ирония судьбы, или С лёгким паром!", "year": 1975, "genre": "comedy", "difficulty": "easy",
     "ru": "Ирония судьбы, или С лёгким паром!", "kk": "Қайғыру", "aliases": ["Ирония судьбы"]},
    {"en": "Cheburashka", "year": 1970, "genre": "comedy", "difficulty": "medium",
     "ru": "Чебурашка", "kk": "Шебурешка", "aliases": ["Чебурашка (мультфильм)"]},
    {"en": "Seventeen Moments of Spring", "year": 1972, "genre": "thriller", "difficulty": "medium",
     "ru": "Семнадцать мгновений весны", "kk": "Көктемгі он жеті сәт",
     "aliases": ["17 мгновений весны", "Семнадцать мгновений весны"]},
    {"en": "The Diamond Arm", "year": 1968, "genre": "comedy", "difficulty": "medium",
     "ru": "Бриллиантовая рука", "kk": "Алмас қол", "aliases": ["Бриллиантовая рука"]},
    {"en": "Kidnapping, Caucasian Style", "year": 1966, "genre": "comedy", "difficulty": "medium",
     "ru": "Кавказская пленница", "kk": "Кавказдық тұтқын", "aliases": ["Кавказская пленница, или Новый жених"]},
    {"en": "The Meeting Place Cannot Be Changed", "year": 1979, "genre": "crime", "difficulty": "medium",
     "ru": "Место встречи изменить нельзя", "kk": "Кездесу орнын өзгертуге болмайды",
     "aliases": ["Жестокий романс", "Место встречи"]},
    # --- iconic Soviet live-action ------------------------------------
    {"en": "White Sun of the Desert", "year": 1969, "genre": "western", "difficulty": "medium",
     "ru": "Белое солнце пустыни", "kk": "Шөлдің ақ күнашары", "aliases": ["Белое солнце пустыни"]},
    {"en": "The Adornments of the Dowry", "year": 1937, "genre": "comedy", "difficulty": "hard",
     "ru": "Приданое", "kk": "Приданое", "aliases": []},
    # --- iconic public-domain Western features ------------------------
    {"en": "Night of the Living Dead", "year": 1968, "genre": "horror", "difficulty": "easy",
     "ru": "Ночь живых мертвецов", "kk": "Өлілердің түнгі шабуылы",
     "aliases": ["Night of the Living Dead (1968)"]},
    {"en": "Plan 9 from Outer Space", "year": 1959, "genre": "sci-fi", "difficulty": "easy",
     "ru": "План 9 из космоса", "kk": "",
     "aliases": ["Plan 9"]},
    {"en": "King Kong", "year": 1933, "genre": "adventure", "difficulty": "easy",
     "ru": "Кинг-Конг", "kk": "Кинг Конг", "aliases": ["King Kong (1933)"]},
    {"en": "Dracula", "year": 1931, "genre": "horror", "difficulty": "easy",
     "ru": "Дракула", "kk": "Дракула", "aliases": ["Dracula (1931)"]},
    {"en": "Frankenstein", "year": 1931, "genre": "horror", "difficulty": "easy",
     "ru": "Франкенштейн", "kk": "Франкенштейн", "aliases": ["Frankenstein (1931)"]},
    {"en": "The Mummy", "year": 1932, "genre": "horror", "difficulty": "easy",
     "ru": "Мумия", "kk": "Мумия", "aliases": ["The Mummy (1932)"]},
    {"en": "The Invisible Man", "year": 1933, "genre": "horror", "difficulty": "easy",
     "ru": "Невидимка", "kk": "Көрінбейтін адам", "aliases": ["The Invisible Man (1933)"]},
    {"en": "The Wolf Man", "year": 1941, "genre": "horror", "difficulty": "medium",
     "ru": "Человек-волк", "kk": "Адам-бөрі", "aliases": ["The Wolf Man (1941)"]},
    {"en": "The Phantom of the Opera", "year": 1925, "genre": "horror", "difficulty": "medium",
     "ru": "Призрак Оперы", "kk": "Операның елтіркейі", "aliases": ["Phantom of the Opera"]},
    {"en": "Metropolis", "year": 1927, "genre": "sci-fi", "difficulty": "medium",
     "ru": "Метрополис", "kk": "Метрополь", "aliases": ["Metropolis (1927)"]},
    {"en": "Nosferatu", "year": 1922, "genre": "horror", "difficulty": "medium",
     "ru": "Носферату", "kk": "Носферату", "aliases": ["Nosferatu (1922)"]},
    {"en": "The General", "year": 1926, "genre": "comedy", "difficulty": "medium",
     "ru": "Генерал", "kk": "Генерал", "aliases": ["The General (1926)"]},
    {"en": "The Kid", "year": 1921, "genre": "comedy", "difficulty": "medium",
     "ru": "Малыш", "kk": "", "aliases": ["The Kid (1921)"]},
    {"en": "The Gold Rush", "year": 1925, "genre": "comedy", "difficulty": "medium",
     "ru": "Золотая лихорадка", "kk": "Алтын безгегі", "aliases": ["The Gold Rush (1925)"]},
    {"en": "City Lights", "year": 1931, "genre": "comedy", "difficulty": "medium",
     "ru": "Городские огни", "kk": "Қала шамдары", "aliases": ["City Lights (1931)"]},
    {"en": "Safety Last!", "year": 1923, "genre": "comedy", "difficulty": "hard",
     "ru": "Безопасность прежде всего!", "kk": "Алдымен қауіпсіздік!",
     "aliases": ["Safety Last", "Safety Last!"]},
    {"en": "Sherlock Jr.", "year": 1924, "genre": "comedy", "difficulty": "medium",
     "ru": "Шерлок мл.", "kk": "Шерлок кіші", "aliases": ["Sherlock Junior", "Шерлок Джуниор"]},
    {"en": "It Happened One Night", "year": 1934, "genre": "comedy", "difficulty": "hard",
     "ru": "Это случилось однажды ночью", "kk": "Бұл бір түнде болды",
     "aliases": ["It Happened One Night (1934)"]},
    {"en": "It's a Wonderful Life", "year": 1946, "genre": "fantasy", "difficulty": "medium",
     "ru": "Эта прекрасная жизнь", "kk": "Бұл тамаша өмір",
     "aliases": ["Its a Wonderful Life", "Чудесная жизнь"]},
    {"en": "Invasion of the Body Snatchers", "year": 1956, "genre": "sci-fi", "difficulty": "medium",
     "ru": "Вторжение похитителей тел", "kk": "Дене ұрлаушылардың шабуылы",
     "aliases": ["Invasion of the Body Snatchers (1956)"]},
    {"en": "The Thing from Another World", "year": 1951, "genre": "sci-fi", "difficulty": "medium",
     "ru": "Нечто с другого света", "kk": "Басқа әлемнен тыс жанды",
     "aliases": ["The Thing from Another World (1951)"]},
    {"en": "House on Haunted Hill", "year": 1959, "genre": "horror", "difficulty": "medium",
     "ru": "Дом на холме с призраками", "kk": "",
     "aliases": ["House on Haunted Hill (1959)"]},
    {"en": "The Little Shop of Horrors", "year": 1960, "genre": "comedy", "difficulty": "medium",
     "ru": "Маленький магазинчик ужасов", "kk": "Қорқынышты кішкентай дүкен",
     "aliases": ["Little Shop of Horrors (1960)"]},
    {"en": "Manos: The Hands of Fate", "year": 1966, "genre": "horror", "difficulty": "hard",
     "ru": "Манос: Руки судьбы", "kk": "Манос: Тағдырдың қолы",
     "aliases": ["Manos", "Манос"]},
    {"en": "Santa Claus Conquers the Martians", "year": 1964, "genre": "sci-fi", "difficulty": "medium",
     "ru": "Санта-Клаус побеждает марсиан", "kk": "",
     "aliases": ["Santa Claus Conquers the Martians (1964)"]},
    {"en": "Attack of the 50 Foot Woman", "year": 1958, "genre": "sci-fi", "difficulty": "medium",
     "ru": "Атака 50-футовой женщины", "kk": "50 футтік ананың шабуылы",
     "aliases": ["Attack of the 50 Foot Woman (1958)"]},
    {"en": "The Fly", "year": 1958, "genre": "sci-fi", "difficulty": "hard",
     "ru": "Муха", "kk": "Шыбын", "aliases": ["The Fly (1958)"]},
    {"en": "I Spit on Your Grave", "year": 1978, "genre": "crime", "difficulty": "hard",
     "ru": "Я плюю на твою могилу", "kk": "Қабырына түкіремін",
     "aliases": ["I Spit on Your Grave (1978)"]},
    {"en": "The Brain That Wouldn't Die", "year": 1962, "genre": "horror", "difficulty": "hard",
     "ru": "Мозг, который не хотел умирать", "kk": "Өлгісі келмейтін ми",
     "aliases": ["The Brain That Wouldn't Die (1962)"]},
    {"en": "Devil Doll", "year": 1964, "genre": "horror", "difficulty": "hard",
     "ru": "Чертова кукла", "kk": "Шайтанვითет кукла",
     "aliases": ["Devil Doll (1964)"]},
    {"en": "Blood Feast", "year": 1963, "genre": "horror", "difficulty": "hard",
     "ru": "Кровавый пир", "kk": "Қанмен құдайы ас",
     "aliases": ["Blood Feast (1963)"]},
    {"en": "Carnival of Souls", "year": 1962, "genre": "horror", "difficulty": "medium",
     "ru": "Карнавал душ", "kk": "",
     "aliases": ["Carnival of Souls (1962)"]},
    {"en": "Tormented", "year": 1960, "genre": "horror", "difficulty": "hard",
     "ru": "Торментед", "kk": "Тормент",
     "aliases": ["Tormented (1960)"]},
    {"en": "Glen or Glenda", "year": 1959, "genre": "horror", "difficulty": "hard",
     "ru": "Глен или Гленда", "kk": "Глен немесе Гленда",
     "aliases": ["Glen or Glenda (1959)"]},
    {"en": "The Mutilator", "year": 1983, "genre": "horror", "difficulty": "hard",
     "ru": "Увечитель", "kk": "Мүгедек",
     "aliases": ["The Mutilator (1983)"]},
    {"en": "King Chicken", "year": 1986, "genre": "horror", "difficulty": "hard",
     "ru": "Король-курица", "kk": "",
     "aliases": ["King Chicken (1986)"]},
    {"en": "The Legend of Boggy Creek", "year": 1972, "genre": "horror", "difficulty": "hard",
     "ru": "Легенда о Боги-Крик", "kk": "Боги-Крик туралы аңыз",
     "aliases": ["The Legend of Boggy Creek (1972)"]},
    {"en": "Moon Men Return", "year": 1975, "genre": "sci-fi", "difficulty": "hard",
     "ru": "Лунные люди возвращаются", "kk": "Айлықтар қайтады",
     "aliases": ["Moon Men Return (1975)"]},
    {"en": "Horror of the Blood Monsters", "year": 1970, "genre": "horror", "difficulty": "hard",
     "ru": "Ужасы кровавых монстров", "kk": "",
     "aliases": ["Horror of the Blood Monsters (1970)"]},
    {"en": "The Giant Claw", "year": 1957, "genre": "monster", "difficulty": "hard",
     "ru": "Гигантская клешня", "kk": "Аса тырнақ",
     "aliases": ["The Giant Claw (1957)"]},
    {"en": "Not of This Earth", "year": 1957, "genre": "sci-fi", "difficulty": "hard",
     "ru": "Не с этой Земли", "kk": "Бұл Жерден емес",
     "aliases": ["Not of This Earth (1957)"]},
    {"en": "The Monster That Challenged the World", "year": 1957, "genre": "monster", "difficulty": "hard",
     "ru": "Монстр, бросивший вызов миру", "kk": "",
     "aliases": ["The Monster That Challenged the World (1957)"]},
    {"en": "It! The Terror from Beyond Space", "year": 1958, "genre": "sci-fi", "difficulty": "hard",
     "ru": "Оно! Ужас из-за пределов космоса", "kk": "Ол! Аспаннан тыс қорқыныш",
     "aliases": ["It! The Terror from Beyond Space (1958)"]},
    {"en": "Attack of the Puppet People", "year": 1958, "genre": "sci-fi", "difficulty": "hard",
     "ru": "Атака кукольных людей", "kk": "Қуыршақ адамдардың шабуылы",
     "aliases": ["Attack of the Puppet People (1958)"]},
    {"en": "The Giant Gila Monster", "year": 1959, "genre": "monster", "difficulty": "hard",
     "ru": "Гигантская жаба-гила", "kk": "Аса гидра",
     "aliases": ["The Giant Gila Monster (1959)"]},
    {"en": "The Leech Woman", "year": 1960, "genre": "horror", "difficulty": "hard",
     "ru": "Женщина-пиявка", "kk": "",
     "aliases": ["The Leech Woman (1960)"]},
    {"en": "The Atom Age Vampire", "year": 1960, "genre": "horror", "difficulty": "hard",
     "ru": "Вампир атомной эры", "kk": "",
     "aliases": ["The Atom Age Vampire (1960)"]},
    {"en": "The Atomic Submarine", "year": 1960, "genre": "sci-fi", "difficulty": "hard",
     "ru": "Атомная подводная лодка", "kk": "Атомдық суасты қайық",
     "aliases": ["The Atomic Submarine (1960)"]},
    {"en": "The Crawling Hand", "year": 1963, "genre": "horror", "difficulty": "hard",
     "ru": "Ползучая рука", "kk": "Жолар қол",
     "aliases": ["The Crawling Hand (1963)"]},
    {"en": "The Last Man on Earth", "year": 1964, "genre": "horror", "difficulty": "hard",
     "ru": "Последний человек на Земле", "kk": "Жердегі соңғы адам",
     "aliases": ["The Last Man on Earth (1964)"]},
    {"en": "The Mole People", "year": 1956, "genre": "horror", "difficulty": "hard",
     "ru": "Люди-кроты", "kk": "",
     "aliases": ["The Mole People (1956)"]},
    {"en": "Earth vs. the Flying Saucers", "year": 1956, "genre": "sci-fi", "difficulty": "hard",
     "ru": "Земля против летающих тарелок", "kk": "",
     "aliases": ["Earth vs the Flying Saucers (1956)"]},
    {"en": "It Conquered the World", "year": 1956, "genre": "sci-fi", "difficulty": "hard",
     "ru": "Оно завоевало мир", "kk": "Әлемге билік етті",
     "aliases": ["It Conquered the World (1956)"]},
    {"en": "Girls in Prison", "year": 1956, "genre": "crime", "difficulty": "hard",
     "ru": "Девушки в тюрьме", "kk": "",
     "aliases": ["Girls in Prison (1956)"]},
    {"en": "Reformatory Girls", "year": 1957, "genre": "crime", "difficulty": "hard",
     "ru": "Девушки-исправительницы", "kk": "",
     "aliases": ["Reformatory Girls (1957)"]},
    {"en": "Reform School Girls", "year": 1957, "genre": "crime", "difficulty": "hard",
     "ru": "Школьницы исправительной школы", "kk": "Мектеп түзету",
     "aliases": ["Reform School Girls (1957)"]},
    {"en": "The Creeping Unknown", "year": 1956, "genre": "horror", "difficulty": "hard",
     "ru": "Ползучее неведомое", "kk": "",
     "aliases": ["The Creeping Unknown (1956)"]},
    {"en": "The Brute Man", "year": 1946, "genre": "horror", "difficulty": "hard",
     "ru": "Животный человек", "kk": "",
     "aliases": ["The Brute Man (1946)"]},
    {"en": "The Seventh Victim", "year": 1943, "genre": "horror", "difficulty": "hard",
     "ru": "Седьмая жертва", "kk": "",
     "aliases": ["The Seventh Victim (1943)"]},
    {"en": "I Walked with a Zombie", "year": 1943, "genre": "horror", "difficulty": "hard",
     "ru": "Я гуляла с зомби", "kk": "Зомбимен жүрдім",
     "aliases": ["I Walked with a Zombie (1943)"]},
    {"en": "The Ghost Ship", "year": 1943, "genre": "horror", "difficulty": "hard",
     "ru": "Корабль-призрак", "kk": "",
     "aliases": ["The Ghost Ship (1943)"]},
    {"en": "The Leopard Man", "year": 1943, "genre": "horror", "difficulty": "hard",
     "ru": "Человек-леопард", "kk": "Жолбарыс адам",
     "aliases": ["The Leopard Man (1943)"]},
    {"en": "The Picture of Dorian Gray", "year": 1945, "genre": "horror", "difficulty": "medium",
     "ru": "Портрет Дориана Грея", "kk": "Дориан Грей портреті",
     "aliases": ["Picture of Dorian Gray (1945)"]},
    {"en": "The Spiral Staircase", "year": 1946, "genre": "thriller", "difficulty": "hard",
     "ru": "Винтовая лестница", "kk": "Бұрандалы сатыл",
     "aliases": ["The Spiral Staircase (1946)"]},
    {"en": "Gilda", "year": 1946, "genre": "noir", "difficulty": "medium",
     "ru": "Гильда", "kk": "Гильда", "aliases": ["Gilda (1946)"]},
    {"en": "The Big Sleep", "year": 1946, "genre": "noir", "difficulty": "medium",
     "ru": "Большой сон", "kk": "Үлкен түс",
     "aliases": ["The Big Sleep (1946)"]},
    {"en": "Notorious", "year": 1946, "genre": "thriller", "difficulty": "medium",
     "ru": "Шантаж", "kk": "",
     "aliases": ["Notorious (1946)"]},
    {"en": "The Killers", "year": 1946, "genre": "noir", "difficulty": "medium",
     "ru": "Убийцы", "kk": "",
     "aliases": ["The Killers (1946)"]},
    {"en": "The Third Man", "year": 1949, "genre": "noir", "difficulty": "medium",
     "ru": "Третий человек", "kk": "Үшінші адам",
     "aliases": ["The Third Man (1949)"]},
    {"en": "The Postman Always Rings Twice", "year": 1946, "genre": "noir", "difficulty": "hard",
     "ru": "Почтальон всегда звонит дважды", "kk": "Пошташы әрқашан екі рет қоңырау шалу",
     "aliases": ["Postman Always Rings Twice"]},
    {"en": "The Treasure of the Sierra Madre", "year": 1948, "genre": "adventure", "difficulty": "hard",
     "ru": "Сокровища Сьерра-Мадре", "kk": "Сьерра-Мадре қазынасы",
     "aliases": ["Treasure of the Sierra Madre"]},
    {"en": "The Bicycle Thief", "year": 1948, "genre": "drama", "difficulty": "medium",
     "ru": "Похититель велосипедов", "kk": "Велосипед ұрлаушысы",
     "aliases": ["Bicycle Thief", "Похититель велосипедов (1948)"]},
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-work", type=int, default=1)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--only", default="", help="comma-separated en titles")
    ap.add_argument("--only-file", default="",
                    help="file with one en title per line")
    ap.add_argument("--out-catalog", default=str(ROOT / "tools" / "tmp_kz_catalog.json"))
    ap.add_argument("--asset-dir", default=str(ROOT / "tools" / "tmp_kz_assets"))
    ap.add_argument("--report", default=str(ROOT / "tools" / "tmp_kz_report.json"))
    args = ap.parse_args()

    works = list(WORKS)
    if args.only_file:
        wanted = {x.strip().casefold() for x in
                  Path(args.only_file).read_text(encoding="utf-8").splitlines()
                  if x.strip()}
        works = [w for w in works if w["en"].casefold() in wanted]
    elif args.only:
        wanted = {x.strip().casefold() for x in args.only.split(",") if x.strip()}
        works = [w for w in works if w["en"].casefold() in wanted]

    out_dir = Path(args.asset_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    entries: list[dict] = []
    report = {"selected": [], "skipped": [], "entries": 0, "films": 0}
    _tls = threading.local()

    def worker_commons() -> Commons:
        c = getattr(_tls, "commons", None)
        if c is None:
            c = Commons()
            _tls.commons = c
        return c

    def process_one(cand: dict) -> dict:
        title = cand["en"]
        commons = worker_commons()
        try:
            found = candidate_stills(commons, cand)
        except Exception as exc:
            return {"title": title, "entries": [],
                    "skipped": [{"title": title, "reason": f"api error: {exc}"}]}
        if not found:
            return {"title": title, "entries": [],
                    "skipped": [{"title": title, "reason": "no licensed stills"}]}
        cat, items = found
        chosen = choose_stills(items, args.per_work)
        if not chosen:
            return {"title": title, "entries": [],
                    "skipped": [{"title": title, "reason": "no selectable stills"}]}
        film_key = "film_" + stable_hash(normalize(cand["en"]), str(cand["year"]))[:16]
        made, item_skips = [], []
        for idx, item in enumerate(chosen, 1):
            try:
                url = thumb_url(item, width=960)
                blob, w, h = process_image(url)
            except Exception as exc:
                item_skips.append({"title": title,
                                   "reason": f"download/process failed: {exc}"})
                continue
            if len(blob) > 2_500_000 or min(w, h) < 240:
                continue
            # Inject curated aliases/kk into the provisional entry.
            e = build_entry(cand, film_key, idx, item, blob, w, h, out_dir)
            acc = [a for a in (cand.get("ru"), cand.get("kk"), cand.get("en"),
                               *(cand.get("aliases") or [])) if a]
            seen, merged = set(), []
            for a in acc:
                n = normalize(a)
                if n and n not in seen:
                    seen.add(n)
                    merged.append(a)
            e["accepted"] = merged
            e["answer"] = cand.get("ru") or cand.get("en")
            if merged and normalize(e["answer"]) != normalize(merged[0]):
                merged.insert(0, e["answer"])
                e["accepted"] = merged
            made.append(e)
            time.sleep(0.4)
        out = {"title": title, "entries": made, "skipped": item_skips,
               "category": cat if made else None}
        time.sleep(0.4)
        return out

    total = len(works)
    workers = max(1, int(args.workers or 1))
    if workers == 1:
        results = (process_one(w) for w in works)
    else:
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
        results = pool.map(process_one, works)
    try:
        for n, res in enumerate(results, 1):
            title = res["title"]
            made = res.get("entries") or []
            for sk in res.get("skipped") or []:
                report["skipped"].append(sk)
            if made:
                entries.extend(made)
                report["selected"].append({
                    "title": title,
                    "year": next((w["year"] for w in works if w["en"] == title), None),
                    "category": res.get("category"), "tasks": len(made),
                    "files": [m["asset"]["commons_file"] for m in made]})
                print(f"[{n}/{total}] {title}: {len(made)} task(s) "
                      f"from {res.get('category')}", flush=True)
            elif not res.get("skipped"):
                report["skipped"].append({"title": title,
                                          "reason": "image processing failed"})
            report["processed"] = report.get("processed", []) + [title]
            # incremental flush
            catalog = {"schema_version": 1, "content_version": "0.1.0",
                       "game": "movie_frame", "locale": "ru",
                       "source_note": "KZ edition build",
                       "entries": entries}
            Path(args.out_catalog).write_text(
                json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8")
            report["entries"] = len(entries)
            report["films"] = len({e.get("film_key") for e in entries})
            Path(args.report).write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8")
    finally:
        if workers != 1:
            pool.shutdown(wait=True)

    print(f"Wrote {len(entries)} tasks / {report['films']} works -> {args.out_catalog}")
    print(f"Skipped {len(report['skipped'])} candidates")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
