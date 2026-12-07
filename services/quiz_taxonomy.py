"""Quiz Time V3 — вопрос-уровневая таксономия.

Классифицирует КАЖДЫЙ вопрос (не пак): первичная категория, листовые
топики (предметы голосования), формат, субъект/франшиза, сложность,
язык, уверенность и источник классификации.

Используется тремя потребителями:
- офлайн-пайплайн ``scripts/quiz_v3_classify.py`` (каталог Review
  Center, 11.5k вопросов) — персистит результат, low-confidence
  уходит в review queue;
- Vote Mode (``services/quiz_time/v2/vote.py``) — определяет
  eligible-топики для голосования и фильтрует блоки;
- Review Center — показывает классификацию и позволяет править.

Принципы:
- pack tags — сильный, но не единственный сигнал; «солянки»
  (пакеты со всеми тегами) обесценивают pack-сигнал — как в
  ``services/quiz_categories.py``;
- image-вложение само по себе НЕ делает вопрос «угадай по кадру» —
  frame-формат требует текстового/тематического подтверждения;
- low-confidence вопросы остаются ``classified=False`` и идут в
  review queue — никаких принудительных классификаций.
"""

from __future__ import annotations

import re
from typing import Any

from services.quiz_categories import _norm  # noqa: F401  (re-export)

CLASSIFIER_VERSION = "qt3-taxonomy/2"

# ------------------------------------------------------------------
# Первичные категории (10) — совпадают с UI-группировкой V3.
# ------------------------------------------------------------------

CATEGORIES: dict[str, str] = {
    "anime": "Аниме и манхва",
    "memes": "Мемы и интернет",
    "games": "Компьютерные игры",
    "mobile": "Мобильные игры",
    "doramas": "Дорамы",
    "kpop": "K-pop",
    "music": "Музыка",
    "movies": "Фильмы и мультфильмы",
    "kz": "Казахстан и СНГ",
    "general": "Общие знания",
}

# ------------------------------------------------------------------
# Листовые топики — предметы голосования. ``format`` — канонический
# формат вопроса; ``pack`` — needle'ы по тегам пака (только для
# dedicated-паков; солянки отфильтровываются выше по тексту).
# ------------------------------------------------------------------

# needle sources: theme (theme_name+round_name), text (вопрос),
# answer (display+aliases), pack (теги пака).
TOPICS: dict[str, dict[str, Any]] = {
    # ---- Аниме и манхва ----
    "anime_frame": {
        "name": "Угадай аниме по кадру", "category": "anime",
        "format": "frame",
        "theme": ("кадр", "скриншот", "по картинке", "по изображению",
                  "где это", "из какого аниме"),
        "text": ("кадр", "скриншот", "по картинке", "по изображению",
                 "из какого аниме", "какого аниме", "сцена из"),
        "answer": ("аниме",),
    },
    "anime_character": {
        "name": "Угадай персонажа", "category": "anime",
        "format": "character",
        "theme": ("персонаж", "герой аниме", "кто это", "имя персонажа"),
        "text": ("персонаж", "кто этот", "кто эта", "герой аниме",
                 "имя героя", "узнай героя"),
    },
    "anime_op": {
        "name": "Угадай опенинг", "category": "anime",
        "format": "opening",
        "theme": ("опенинг", "opening", "эндинг", "ending", "опен",
                  "титры", "заставка"),
        "text": ("опенинг", "opening", "эндинг", "ending",
                 "титры аниме", "заставка"),
        "answer": ("опенинг", "opening", "эндинг"),
    },
    "manhwa": {
        "name": "Угадай манхву", "category": "anime",
        "format": "trivia",
        "theme": ("манхва", "манхва ", "webtoon", "вебтун", "манхва:"),
        "text": ("манхва", "webtoon", "вебтун", "корейская комикс",
                 "новелла"),
        "pack": ("манхва", "webtoon", "вебтун"),
    },
    "anime_abilities": {
        "name": "Способности персонажей", "category": "anime",
        "format": "trivia",
        "theme": ("способност", "сила", "техника", "банк", "чакира",
                  "хак", "power", "ability", "возможност"),
        "text": ("способность", "способен", "какая сила", "какая техника",
                 "банк", "чакира", "хак", "проклятие", "дьявол",
                 "банкай"),
    },
    # ---- Мемы и интернет ----
    "meme_guess": {
        "name": "Угадай мем", "category": "memes", "format": "meme",
        "theme": ("мем", "мемы", "прикол", "смешн", "юмор", "copypasta",
                  "копипаста", "internet"),
        "text": ("мем", "какой мем", "название мема", "этот мем",
                 "популярный мем", "старый мем"),
    },
    "meme_continue": {
        "name": "Продолжи мем", "category": "memes",
        "format": "continue",
        "theme": ("продолжи", "продолжение", "допиши", "next part",
                  "что дальше"),
        "text": ("продолжи", "продолжение мема", "допиши", "что дальше",
                 "продолжи фразу", "продолжи мем"),
    },
    "meme_sound": {
        "name": "Угадай мем по звуку", "category": "memes",
        "format": "sound",
        "theme": ("звук", "аудио", "по звуку", "услышь", "мелодия",
                  "трек"),
        "text": ("по звуку", "услышь", "аудио", "звук из", "какая песня"
                 " по звуку", "мем по звуку"),
    },
    "bloggers": {
        "name": "Блогеры и стримеры", "category": "memes",
        "format": "trivia",
        "theme": ("блогер", "стример", "стрим", "тиктокер", "блог",
                  "ютубер", "youtube", "инфлюенсер"),
        "text": ("блогер", "стример", "стрим", "тиктокер", "ютубер",
                 "youtube", "инфлюенсер", "летсплей", "летсплеи"),
    },
    "tiktok": {
        "name": "TikTok", "category": "memes", "format": "trivia",
        "theme": ("tiktok", "тикток", "tik tok"),
        "text": ("tiktok", "тикток", "tik tok", "тренд тт"),
    },
    # ---- Компьютерные игры ----
    "game_frame": {
        "name": "Угадай игру по кадру", "category": "games",
        "format": "frame",
        "theme": ("кадр", "скриншот", "по картинке", "по изображению",
                  "где это из игры", "какая игра"),
        "text": ("кадр", "скриншот", "по картинке", "по изображению",
                 "из какой игры", "какая игра на", "игра по кадру"),
    },
    "game_characters": {
        "name": "Игровые персонажи", "category": "games",
        "format": "character",
        "theme": ("персонаж", "герой игры", "кто это", "имя персонажа",
                  "персонажи"),
        "text": ("персонаж игры", "герой игры", "игровой персонаж",
                 "кто этот персонаж", "имя персонажа"),
    },
    "game_items": {
        "name": "Игровые предметы", "category": "games",
        "format": "trivia",
        "theme": ("предмет", "вещь", "оружие", "предметы", "итем",
                  "снаряжение", "карточк"),
        "text": ("игровой предмет", "предмет в", "оружие в",
                 "карточка", "итем", "что это за предмет"),
    },
    "game_sounds": {
        "name": "Игровые звуки", "category": "games",
        "format": "sound",
        "theme": ("звук", "аудио", "по звуку", "услышь", "озвучка",
                  "саунд"),
        "text": ("звук из игры", "по звуку", "услышь", "озвучка",
                 "игровой звук", "саунд из"),
    },
    "game_trivia": {
        "name": "Игровые знания", "category": "games",
        "format": "trivia",
        "theme": ("игр", "dota", "csgo", "cs:go", "counter", "minecraft",
                  "стим", "playstation", "xbox", "nintendo", "valorant",
                  "genshin", "fifa", "валорант", "дота", "кибер", "клан",
                  "турнир", "steam", "wow", "гта", "gta", "fortnite",
                  "роблокс", "roblox", "фифа", "хоккей"),
        "text": ("дота", "dota", "csgo", "cs:go", "контра", "counter",
                 "минак", "кирка", "крипер", "валорант", "valorant",
                 "геншин", "genshin", "фауст", "торрент", "кряк",
                 "пиратк", "майнкрафт", "minecraft", "гта", "gta",
                 "фортайт", "fortnite", "роблокс", "roblox", "фифа",
                 "fifa", "хоккей", "standoff", "стандофф", "among us",
                 "амонг", "terraria", "террария", "subnautica",
                 "субнарктик", "симс", "sims"),
    },
    # ---- Мобильные игры ----
    "mobile_icon": {
        "name": "Угадай игру по иконке", "category": "mobile",
        "format": "icon",
        "theme": ("иконк", "по иконке", "логотип игры", "эмблема",
                  "мобильные приложени", "мобильное приложени",
                  "mobile app"),
        "text": ("иконк", "по иконке", "иконку игры", "логотип игры",
                 "эмблема игры", "узнай игру по",
                 "мобильные приложени", "мобильное приложени",
                 "mobile app"),
    },
    "freefire": {
        "name": "Free Fire", "category": "mobile", "format": "trivia",
        "theme": ("free fire", "freefire", "фри файр", "гарена",
                  "garena", "alok", "хроно", "chrono",
                  "shirou", "капелла", "kapella"),
        "text": ("free fire", "freefire", "фри файр", "фрифайр",
                 "гарена", "garena", "alok", "хроно",
                 "chrono", "shirou", "капелла", "kapella",
                 "ff max", "фри файр макс"),
        "pack": ("free fire", "freefire", "фри файр", "гарена",
                 "garena"),
    },
    "brawlstars": {
        "name": "Brawl Stars", "category": "mobile", "format": "trivia",
        "theme": ("brawl", "бравл", "brawl stars", "бравл старс"),
        "text": ("brawl stars", "бравл старс", "бравл", "brawl",
                 "shelly", "bull", "jessie", "dynamike", "bo"),
        "pack": ("brawl", "бравл"),
    },
    "pubgmobile": {
        "name": "PUBG Mobile", "category": "mobile",
        "format": "trivia",
        "theme": ("pubg", "пубг", "pubg mobile"),
        "text": ("pubg mobile", "пубг", "pubg", "эрangel", "эрланг",
                 "miromaine"),
        "pack": ("pubg", "пубг"),
    },
    "mobile_other": {
        "name": "Другие мобильные игры", "category": "mobile",
        "format": "trivia",
        "theme": ("мобильн", "mobile", "android", "ios", "clash",
                  "кляш", "clash royale", "standoff", "стандофф",
                  "among us", "амонг", "hay day",
                  "mobile legends", "mlbb", "royal match", "toy blast",
                  "самолётик", "самолетик", "зомби", "выживальщик",
                  "гемы", "казуал"),
        "text": ("мобильная игра", "мобильн", "clash royale",
                 "clash of clans", "кляш", "clash", "стандофф",
                 "standoff", "амонг", "among us", "hay day",
                 "mobile legends", "mlbb", "royal match", "toy blast",
                 "самолётик", "самолетик", "зомби в", "бравл старс",
                 "выживальщик", "гемы", "temple run", "temple",
                 "subway surf", "subway", "бравл", "brawl",
                 "казуал", "idle", "инкери", "block strike",
                 "блок страйк", "lords mobile", "honor of kings",
                 "8 ball pool", "8 ball"),
        "pack": ("мобильн", "mobile", "android", "ios", "clash",
                 "кляш", "pubg mobile", "pubg", "standoff",
                 "стандофф", "among us", "амонг", "hay day",
                 "mobile legends", "mlbb", "royal match",
                 "toy blast", "samolet", "самолётик"),
    },
    # ---- Дорамы ----
    "dorama_frame": {
        "name": "Угадай дораму по кадру", "category": "doramas",
        "format": "frame",
        "theme": ("дорам", "кадр", "скриншот", "по картинке",
                  "корейский сериал", "kdrama"),
        "text": ("дорам", "кадр", "скриншот", "по картинке",
                 "корейский сериал", "kdrama", "из какой дорамы"),
    },
    "dorama_actor": {
        "name": "Угадай актёра", "category": "doramas",
        "format": "actor",
        "theme": ("актёр", "актер", "актриса", "артист", "kdrama",
                  "корейский актер", "кто снялся", "исполнитель роли"),
        "text": ("актёр", "актер", "актриса", "корейский актер",
                 "кто снялся", "исполнитель роли", "какой актер"),
    },
    "dorama_characters": {
        "name": "Персонажи дорам", "category": "doramas",
        "format": "character",
        "theme": ("персонаж дорамы", "персонажи", "герой дорамы",
                  "имя персонажа", "кто этот"),
        "text": ("персонаж дорамы", "герой дорамы", "имя персонажа",
                 "кто этот персонаж", "персонажи дорамы"),
    },
    "dorama_plot": {
        "name": "Угадай дораму по сюжету", "category": "doramas",
        "format": "plot",
        "theme": ("сюжет", "дорам", "сериал", "kdrama", "по сюжету",
                  "о чем", "завязка"),
        "text": ("дорам", "сюжет", "о чем дорама", "завязка",
                 "корейский сериал", "kdrama", "какая дорама",
                 "по сюжету"),
    },
    "dorama_soundtrack": {
        "name": "Саундтреки дорам", "category": "doramas",
        "format": "soundtrack",
        "theme": ("саундтрек", "ost", "опенинг", "эндинг", "клип",
                  "песня дорамы", "музыка дорамы", "трек"),
        "text": ("саундтрек", "ost", "песня дорамы", "музыка дорамы",
                 "опенинг дорамы", "клип дорамы", "трек из дорамы"),
    },
    # ---- K-pop ----
    "kpop_group": {
        "name": "Угадай группу", "category": "kpop",
        "format": "trivia",
        "theme": ("группа", "ай돌", "k-pop", "kpop", "корейская группа",
                  "айдолы", "бтс", "blackpink", "stray kids"),
        "text": ("какая группа", "название группы", "корейская группа",
                 "k-pop", "kpop", "айдол", "бтс", "bts", "blackpink",
                 "black pink", "stray kids", "twice", "aespa",
                 "newjeans", " seventeen", "эксо", "exo", "itzy"),
    },
    "kpop_idol": {
        "name": "Угадай айдола", "category": "kpop",
        "format": "character",
        "theme": ("айдол", "k-pop", "kpop", "участник", "солист",
                  "кто это", "имя айдола", "корейский айдол"),
        "text": ("айдол", "кто этот айдол", "имя айдола", "участник",
                 "солист группы", "корейский айдол", "k-pop", "kpop"),
    },
    "kpop_song": {
        "name": "Угадай песню", "category": "kpop",
        "format": "song",
        "theme": ("песня", "трек", "k-pop", "kpop", "музыка",
                  "композиция", "хит"),
        "text": ("песня", "трек", "композиция", "какая песня",
                 "k-pop", "kpop", "музыка группы", "название песни"),
    },
    "kpop_mv": {
        "name": "Угадай клип", "category": "kpop",
        "format": "clip",
        "theme": ("клип", "mv", "музыкальное видео", "видео", "по клипу",
                  "кадр клипа"),
        "text": ("клип", "mv", "музыкальное видео", "по клипу",
                 "кадр клипа", "видео группы", "какой клип"),
    },
    "kpop_fandom": {
        "name": "Фандомы", "category": "kpop",
        "format": "trivia",
        "theme": ("фандом", "фанат", "стэн", "k-pop", "kpop",
                  "айдол", "комьюнити"),
        "text": ("фандом", "фанат", "стэн", "k-pop", "kpop",
                 "айдол", "фандомное", "комьюнити айдолов"),
    },
    # ---- Музыка ----
    "song_guess": {
        "name": "Угадай песню", "category": "music", "format": "song",
        "theme": ("песня", "трек", "музыка", "композиция", "хит",
                  "исполнитель", "артист", "альбом"),
        "text": ("какая песня", "название песни", "трек", "композиция",
                 "песня по", "угадай песню", "музыкальный хит"),
    },
    "artist_guess": {
        "name": "Угадай исполнителя", "category": "music",
        "format": "trivia",
        "theme": ("исполнител", "артист", "певец", "певица", "музыкант",
                  "кто поет", "кто исполняет", "автор"),
        "text": ("исполнитель", "артист", "певец", "певица",
                 "музыкант", "кто поет", "кто исполняет", "автор песни",
                 "какой артист"),
    },
    "lyrics_continue": {
        "name": "Продолжи текст песни", "category": "music",
        "format": "lyrics",
        "theme": ("текст песни", "слова", "продолжи", "куплет",
                  "припев", "lyrics"),
        "text": ("продолжи текст", "текст песни", "слова песни",
                 "продолжи куплет", "продолжи припев", "lyrics",
                 "допиши слова"),
    },
    "phonk_rap": {
        "name": "Фонк и рэп", "category": "music", "format": "trivia",
        "theme": ("фанк", "phonk", "фонк", "рэп", "rap", "хип-хоп",
                  "hip-hop", "трэп", "trap", "drill"),
        "text": ("рэп", "rap", "фанк", "phonk", "фонк", "трек",
                 "хип-хоп", "hip-hop", "трэп", "trap", "drill",
                 "рэпер", "исполнитель рэпа"),
    },
    "hits": {
        "name": "Популярные хиты", "category": "music",
        "format": "trivia",
        "theme": ("хит", "популярн", "топ", "чарт", "billboard",
                  "spotify", "тренд", "новинка"),
        "text": ("популярная песня", "хит", "топ песен", "чарт",
                 "billboard", "spotify", "трендовая песня",
                 "новинка музыки"),
    },
    # ---- Фильмы и мультфильмы ----
    "movie_guess": {
        "name": "Угадай фильм", "category": "movies",
        "format": "trivia",
        "theme": ("фильм", "кино", "movie", "cinema", "какой фильм",
                  "название фильма", "голливуд"),
        "text": ("какой фильм", "название фильма", "фильм по",
                 "кино", "movie", "фильм про", "из какого фильма"),
    },
    "cartoon_guess": {
        "name": "Угадай мультфильм", "category": "movies",
        "format": "trivia",
        "theme": ("мульт", "cartoon", "дисней", "disney", "мультфильм",
                  "пиксар", "pixar", "мультсериал"),
        "text": ("мультфильм", "какой мульт", "мульт по", "дисней",
                 "disney", "пиксар", "pixar", "мультсериал",
                 "из какого мультфильма"),
    },
    "movie_character": {
        "name": "Угадай персонажа", "category": "movies",
        "format": "character",
        "theme": ("персонаж", "герой фильма", "кто это", "имя персонажа",
                  "актёр", "актер"),
        "text": ("персонаж фильма", "герой фильма", "имя персонажа",
                 "кто этот персонаж", "персонаж кино", "герой кино"),
    },
    "movie_quotes": {
        "name": "Фильмы по цитатам", "category": "movies",
        "format": "quote",
        "theme": ("цитат", "фраза", "слова", "знаменитая фраза",
                  "крылатая"),
        "text": ("цитата", "знаменитая фраза", "крылатая фраза",
                 "из какого фильма фраза", "по цитате", "продолжи фразу"),
    },
    "movie_soundtrack": {
        "name": "Саундтреки", "category": "movies", "format": "soundtrack",
        "theme": ("саундтрек", "ost", "песня фильма", "музыка фильма",
                  "тема фильма", "клип"),
        "text": ("саундтрек", "ost", "песня фильма", "музыка фильма",
                 "тема фильма", "трек из фильма", "композиция фильма"),
    },
    # ---- Казахстан и СНГ ----
    "kz_memes": {
        "name": "Казахстанские мемы", "category": "kz",
        "format": "meme",
        # Только KZ-специфичные сигналы: generic «мем/юмор» утянуло
        # бы в KZ любой смешной вопрос.
        "theme": ("казахстан", "казах", "қазақ", "солянка", "снг",
                  "бешбармак", "тенге", "алматы", "астана"),
        "text": ("казахстан", "казах", "қазақ", "солянка", "снг",
                 "бешбармак", "тенге", "алматы", "астана", "караганда",
                 "самса", "қымыз", "кумыс", "смешной казах",
                 "казахский мем", "братан"),
        "pack": ("казахстан", "казах", "қазақ", "kz", "снг",
                 "солянка", "салат", "брат", "тётя", "кукуруз",
                 "бешбармак", "тенге", "кфс", "алматы", "астана",
                 "караганда"),
    },
    "kz_celebrities": {
        "name": "Знаменитости", "category": "kz",
        "format": "trivia",
        "theme": ("знаменитост", "звезда", "актёр", "актер", "казахстан",
                  "казах", "кумир", "селебрити", "селебрити", "блогер"),
        "text": ("знаменитость", "звезда", "казахстанская звезда",
                 "актёр", "актер", "кумир", "селебрити", "казахстан",
                 "казах", "известный казах", "популярный казах"),
    },
    "kz_music": {
        "name": "Музыка", "category": "kz", "format": "trivia",
        # Требуется KZ-маркер: «музыка/песня/рэп» без Казахстана —
        # обычная music-категория.
        "theme": ("казахстан", "казах", "қазақ", "эстрада"),
        "text": ("казахстанская песня", "казахская песня", "музыка",
                 "песня", "рэп", "казахстан", "казах", "эстрада",
                 "исполнитель", "казахстанский исполнитель",
                 "казахский рэпер", "казахстанская музыка",
                 "казахская музыка"),
    },
    "kz_cities": {
        "name": "Города", "category": "kz", "format": "trivia",
        "theme": ("город", "алматы", "астана", "караганда", "шымкент",
                  "актобе", "казахстан", "казах", "аул", "село"),
        "text": ("город", "алматы", "астана", "караганда", "шымкент",
                 "актобе", "тараз", "кызылорда", "усть-каменогорск",
                 "семей", "павлодар", "казахстан", "казах", "аул",
                 "село"),
    },
    "kz_culture": {
        "name": "Культура", "category": "kz", "format": "trivia",
        "theme": ("культур", "традиц", "обычай", "праздник", "наурыз",
                  "бешбармак", "казахстан", "казах", "досы", "қазақ"),
        "text": ("казахстан", "казах", "қазақ", "традиция", "обычай",
                 "наурыз", "бешбармак", "досы", "праздник", "культура",
                 "казахская культура", "национальн", "этнограф"),
    },
    # ---- Общие знания ----
    "logic": {
        "name": "Логика", "category": "general", "format": "logic",
        "theme": ("логик", "головоломк", "загадк", "ребус", "шифр",
                  "код", "последовательност", "найди отлич"),
        "text": ("логическ", "головоломк", "ребус", "шифр",
                 "последовательность", "какой ответ логич",
                 "найди отлич"),
    },
    "brands": {
        "name": "Бренды", "category": "general", "format": "logo",
        "theme": ("бренд", "логотип", "логотипы", "компани", "марка",
                  "товар", "продукт", "реклам"),
        "text": ("бренд", "логотип", "компания", "марка",
                 "какой бренд", "узнай бренд", "товар", "продукт",
                 "рекламный", "слоган"),
    },
    "flags": {
        "name": "Флаги", "category": "general", "format": "flag",
        "theme": ("флаг", "страна", "государств", "герб", "столиц"),
        "text": ("флаг", "стран", "государ", "какая страна", "герб",
                 "столица", "флаг какой страны", "узнай страну",
                 "карта"),
    },
    "riddles": {
        "name": "Загадки", "category": "general", "format": "riddle",
        "theme": ("загадк", "riddle", "угадай", "что это", "кто я",
                  "загадка"),
        "text": ("загадка", "riddle", "отгадай", "что я",
                 "кто я", "загадк"),
    },
    "facts": {
        "name": "Интересные факты", "category": "general",
        "format": "facts",
        "theme": ("факт", "интересн", "знаешь ли", "почему",
                  "сколько", "когда", "кто первый", "рекорд"),
        "text": ("интересный факт", "знаешь ли ты", "факт о",
                 "почему", "сколько", "кто первый", "рекорд",
                 "самый", "самая", "первый в мире"),
    },
}

# ------------------------------------------------------------------
# Франшизы/субъекты — best-effort словарь для поля ``subject``.
# ------------------------------------------------------------------

SUBJECTS: dict[str, tuple[str, ...]] = {
    "dota 2": ("dota", "дота", "dota 2"),
    "cs2": ("cs2", "cs:go", "csgo", "контра", "counter-strike"),
    "minecraft": ("minecraft", "майнкрафт"),
    "valorant": ("valorant", "валорант"),
    "genshin impact": ("genshin", "геншин"),
    "gta": ("gta", "гта", "grand theft auto"),
    "fortnite": ("fortnite", "фортайт"),
    "roblox": ("roblox", "роблокс"),
    "world of warcraft": ("wow", "warcraft", "варкрафт"),
    "terraria": ("terraria", "террария"),
    "standoff 2": ("standoff", "стандофф"),
    "among us": ("among us", "амонг"),
    "brawl stars": ("brawl stars", "бравл старс", "бравл"),
    "free fire": ("free fire", "freefire", "фри файр"),
    "pubg mobile": ("pubg mobile", "pubg", "пубг"),
    "clash royale": ("clash royale", "clash of clans", "кляш"),
    "mobile legends": ("mobile legends", "mlbb"),
    "hay day": ("hay day",),
    "subnautica": ("subnautica", "субнарктик"),
    "the sims": ("sims", "симс"),
    "fifa": ("fifa", "фифа", "ea fc"),
    "one piece": ("ванпис", "one piece"),
    "naruto": ("наруто", "naruto"),
    "attack on titan": ("атака титанов", "attack on titan", "снк",
                        "snk", "гигант"),
    "death note": ("твоё имя", "death note", "твой имя"),
    "fullmetal alchemist": ("fullmetal", "фулл метал",
                            "стальной алхимик"),
    "evangelion": ("евангелион", "evangelion"),
    "futurama": ("футурума", "futurama"),
    "jojo": ("джоджо", "jojo"),
    "demon slayer": ("клинок рассекающий демонов", "demon slayer",
                    "кимэцу"),
    "my hero academia": ("мой герой академия", "my hero academia",
                         "бнха", "bnha", "гцу"),
    "tokyo ghoul": ("токийский гул", "tokyo ghoul", "тг"),
    "spy x family": ("шпион х семья", "spy x family", "анья"),
    "solo leveling": ("одинокий охотник", "solo leveling",
                      "ван пао", "ван но"),
    "squid game": ("игра в кальмара", "squid game", "кальмар"),
    "crash landing on you": ("краш лендинг", "crash landing"),
    "goblin": ("токийский призрак", "goblin", "гоблин"),
    "vincenzo": ("винченцо", "vincenzo"),
    "descendants of the sun": ("наследники солнца",
                               "descendants of the sun", "dots"),
    "hotel del luna": ("отель дел луна", "hotel del luna"),
    "my name": ("мой имя", "my name"),
    "business proposal": ("деловое предложение", "business proposal"),
    "bts": ("bts", "бтс", "bangtan", "бангтан"),
    "blackpink": ("blackpink", "black pink", "блэкпинк"),
    "stray kids": ("stray kids", "страй кидс"),
    "txt": ("txt", "tomo", "томо"),
    "enhypen": ("enhypen", "энайпин"),
    "twice": ("twice", "трайс"),
    "aespa": ("aespa", "эсапа", "эспа"),
    "newjeans": ("newjeans", "нюджинс"),
    "seventeen": ("seventeen", "севентин"),
    "exo": ("exo", "эксо"),
    "nct": ("nct",),
    "got7": ("got7",),
    "itzy": ("itzy", "ицзи"),
    "ive": ("ive", "айви"),
    "marvel": ("marvel", "марвел", "mcu", "mcu"),
    "disney": ("disney", "дисней", "пиксар", "pixar"),
    "harry potter": ("гарри поттер", "harry potter"),
    "star wars": ("звёздные войны", "star wars", "звездные войны"),
    "fast & furious": ("форсаж", "fast & furious", "fast and furious",
                       "форсаж"),
    "shrek": ("шрек", "shrek"),
    "frozen": ("холодное сердце", "frozen", "ледяное сердце"),
    "lion king": ("король лев", "lion king"),
    "minions": ("миньоны", "minions"),
    "avatar": ("аватар", "avatar"),
    "joker": ("джокер", "joker"),
    "oppenheimer": ("оппенгеймер", "oppenheimer"),
    "spider-man": ("человек-паук", "spider-man", "spiderman"),
    "batman": ("батман", "batman"),
    "matrix": ("матрица", "matrix"),
    "lord of the rings": ("властелин колец", "lord of the rings",
                          "lotr"),
    "game of thrones": ("игра престолов", "game of thrones",
                        "got"),
    "tiktok": ("tiktok", "тикток", "tik tok"),
}

# ------------------------------------------------------------------
# Форматные эвристики — когда топик не дал формата.
# ------------------------------------------------------------------

_FORMAT_TEXT: tuple[tuple[str, str], ...] = (
    ("продолжи", "continue"), ("продолжение", "continue"),
    ("допиши", "continue"), ("текст песни", "lyrics"),
    ("слова песни", "lyrics"), ("куплет", "lyrics"),
    ("припев", "lyrics"), ("цитат", "quote"), ("фраза из", "quote"),
    ("знаменитая фраза", "quote"), ("иконк", "icon"),
    ("по иконке", "icon"), ("логотип", "logo"), ("флаг", "flag"),
    ("страна", "flag"), ("загадк", "riddle"), ("отгадай", "riddle"),
    ("логическ", "logic"), ("головоломк", "logic"),
    ("ребус", "logic"), ("саундтрек", "soundtrack"), ("ost", "soundtrack"),
    ("опенинг", "opening"), ("эндинг", "ending"),
    ("по звуку", "sound"), ("услышь", "sound"), ("аудио", "sound"),
    ("кадр", "frame"), ("скриншот", "frame"),
    ("по картинке", "frame"), ("по изображению", "frame"),
    ("персонаж", "character"), ("кто это", "character"),
    ("песня", "song"), ("трек", "song"), ("клип", "clip"),
    ("mv", "clip"), ("сюжет", "plot"), ("мем", "meme"),
)

# (фразы, format, бонус) — сильные форматные сигналы.
_FORMAT_BOOSTS: tuple[tuple[tuple[str, ...], str, int], ...] = (
    (("по звуку", "по звуку", "услышь", "по аудио", "по мелодии"),
     "sound", 4),
    (("текст песни", "слова песни", "куплет", "припев", "lyrics"),
     "lyrics", 4),
    (("продолжи", "допиши", "что дальше", "next part"),
     "continue", 5),
    (("по кадру", "по картинке", "по скриншоту", "по изображению",
      "скриншот"), "frame", 3),
    (("по иконке", "иконка", "иконку"), "icon", 3),
    (("цитат", "знаменитая фраза", "крылатая фраза"), "quote", 3),
    (("сюжет", "о чем", "завязка"), "plot", 2),
)

_MIXED_PACK_KEYS = (
    "солянка", "смешанная", "смешанный", "mixed", "solyanka",
    "рекурсия", "recursion", "микс", "assorted",
)

_CYR = re.compile(r"[а-яА-ЯёЁқҚғҒүҮұҰөӨһҺіІңҢ]")
_HANGUL = re.compile(r"[가-힯]")
_LATIN = re.compile(r"[a-zA-Z]")


def _hit(nd: Any, hay: str) -> bool:
    """needle match: >=5 chars substring; <5 — word-boundary, а для
    кириллических needle'ов — префикс слова (русская флексия:
    «кадр» ловит «кадру/кадрах», «мем» — «мемы/мема»)."""
    n = _norm(str(nd))
    if not n:
        return False
    if len(n) >= 5:
        return n in hay
    if _CYR.search(n):
        return bool(re.search(r"(?<!\w)" + re.escape(n), hay))
    return bool(re.search(r"(?<!\w)" + re.escape(n) + r"(?!\w)", hay))


def detect_language(*parts: str) -> str:
    """ru|kk|ko|en|mixed|unknown по преобладанию алфавитов."""
    text = " ".join(p for p in parts if p)
    if not text.strip():
        return "unknown"
    counts = {
        "ko": len(_HANGUL.findall(text)),
        "cyr": len(_CYR.findall(text)),
        "lat": len(_LATIN.findall(text)),
    }
    total = sum(counts.values())
    if total == 0:
        return "unknown"
    top = max(counts, key=counts.get)
    share = counts[top] / total
    if share < 0.6:
        return "mixed"
    if top == "ko":
        return "ko"
    if top == "cyr":
        #Separate казахские-only буквы -> kk, иначе ru.
        kk_only = len(re.findall(r"[қғүұөһіҢҒҮҰӨҺІҢ]", text))
        return "kk" if kk_only > 8 else "ru"
    return "en"


def detect_format(*, topics: list[str], text: str, theme: str,
                  question_type: str = "", has_media: bool = False,
                  media_kinds: list[str] | tuple[str, ...] = ()
                  ) -> str:
    """Канонический формат. Приоритет: format топика > текстовая
    эвристика > media-подсказка > 'trivia'."""
    for t in topics:
        f = TOPICS.get(t, {}).get("format")
        if f:
            return f
    hay = _norm(" ".join((text, theme, question_type)))
    for needle, fmt in _FORMAT_TEXT:
        if _hit(needle, hay):
            return fmt
    kinds = {str(k).lower() for k in (media_kinds or ())}
    if kinds & {"audio", "sound"} and not kinds & {"image", "video"}:
        return "sound"
    if has_media and kinds & {"image"}:
        # Изображение без текстового сигнала — НЕ «угадай по кадру».
        return "media"
    return "trivia"


def detect_subject(*parts: str) -> str | None:
    """Первое совпадение по словарю франшиз (лучший по длине needle)."""
    hay = _norm(" ".join(p for p in parts if p))[:3000]
    best: tuple[int, str] | None = None
    for subject, needles in SUBJECTS.items():
        for nd in needles:
            n = _norm(nd)
            if not n:
                continue
            if len(n) >= 5:
                hit = n in hay
            else:
                hit = bool(re.search(r"(?<!\w)" + re.escape(n)
                                     + r"(?!\w)", hay))
            if hit and (best is None or len(n) > best[0]):
                best = (len(n), subject)
    return best[1] if best else None


_CATEGORY_NEEDLES_CACHE: dict[str, Any] | None = None


def _category_needles() -> dict[str, dict[str, Any]]:
    """Category-level needles: наследуем services.quiz_categories
    (7 категорий) + дополняем doramas/kpop/general."""
    global _CATEGORY_NEEDLES_CACHE
    if _CATEGORY_NEEDLES_CACHE is not None:
        return _CATEGORY_NEEDLES_CACHE
    from services.quiz_categories import CATEGORIES as _LEGACY
    out: dict[str, dict[str, Any]] = {
        slug: {"pack": d["pack"], "theme": d["theme"],
               "text": d["text"]}
        for slug, d in _LEGACY.items()
    }
    out.update({
        "doramas": {
            "pack": ("дорам", "dorama", "kdrama", "корейск сериал",
                     "корейская дорама", "k-drama"),
            "theme": ("дорам", "kdrama", "k-drama",
                      "корейский сериал", "корейская дорама"),
            "text": ("дорам", "kdrama", "k-drama",
                     "корейский сериал", "корейская дорама"),
        },
        "kpop": {
            "pack": ("k-pop", "kpop", "к-поп", "k pop", "айдол",
                     "айрол", "k-pop"),
            "theme": ("k-pop", "kpop", "к-поп", "айдол", "айрол",
                      "бтс", "bts", "blackpink", "stray kids"),
            "text": ("k-pop", "kpop", "к-поп", "айдол", "айрол",
                     "бтс", "bts", "blackpink", "stray kids",
                     "twice", "aespa", "newjeans", "seventeen",
                     "enhypen", "txt", "itzy", "ive"),
        },
        "general": {
            "pack": ("общие", "знания", "факт", "логик", "викторина"),
            "theme": ("общие знания", "факт", "логик", "загадк",
                      "викторина", "энциклопед"),
            "text": ("факт", "интересный факт", "логика", "загадка",
                     "викторина", "знаешь ли", "почему",
                     "сколько", "когда", "кто первый"),
        },
    })
    _CATEGORY_NEEDLES_CACHE = out
    return out


def _pack_is_mixed(pack_tags: list[str] | tuple[str, ...] | None
                   ) -> bool:
    flat = _norm(" ".join(str(t) for t in (pack_tags or ())))
    return any(k in flat for k in _MIXED_PACK_KEYS)


def classify_question(*, text: str = "", theme_name: str = "",
                      round_name: str = "", question_type: str = "",
                      answer_display: str = "",
                      aliases: list[str] | tuple[str, ...] | None = None,
                      media_kinds: list[str] | tuple[str, ...] | None = None,
                      has_media: bool = False,
                      pack_tags: list[str] | tuple[str, ...] | None = None,
                      pack_meta: dict[str, Any] | None = None
                      ) -> dict[str, Any]:
    """Полная классификация одного вопроса.

    Возвращает::

        {
          "classified": bool,          # False -> review queue
          "primary_category": slug|None,
          "primary_topic": slug|None,
          "topics": [slug, ...],       # все topic'и с score>0
          "secondary_tags": [slug, ...],# не-primary категории/топики
          "format": str,
          "subject": str|None,
          "difficulty": "easy|medium|hard|unknown",
          "language": "ru|kk|ko|en|mixed|unknown",
          "confidence": "high|medium|low",
          "source": "pack_tag|theme|text|answer|none",
          "scores": {slug: int},       # debug/аудит
        }
    """
    theme = _norm(f"{theme_name} {round_name}")
    tx = _norm(text)[:2000]
    ans = _norm(" ".join([answer_display, *(aliases or [])]))[:1000]
    tags = ""
    if pack_tags and not _pack_is_mixed(pack_tags):
        tags = _norm(" ".join(str(t) for t in pack_tags))

    scores: dict[str, int] = {}
    sources: dict[str, str] = {}
    for slug, d in TOPICS.items():
        sc = 0
        src = "none"
        for nd in d.get("pack", ()):
            if _hit(nd, tags):
                sc += 4
                src = "pack_tag"
        for nd in d.get("theme", ()):
            if _hit(nd, theme):
                sc += 3
                if src == "none":
                    src = "theme"
        for nd in d.get("text", ()):
            if _hit(nd, tx):
                sc += 2
                if src == "none":
                    src = "text"
        for nd in d.get("answer", ()):
            if _hit(nd, ans):
                sc += 1
                if src == "none":
                    src = "answer"
        if sc:
            scores[slug] = sc
            sources[slug] = src

    # Format-фразы — сильный сигнал формата: «по звуку», «текст
    # песни», «продолжи». Буст применяется только к уже набравшим
    # score топикам (не создаёт классификацию с нуля).
    hay_fmt = tx + " " + theme
    for phrases, fmt, bonus in _FORMAT_BOOSTS:
        if any(_hit(p, hay_fmt) for p in phrases):
            for slug in list(scores):
                if TOPICS[slug].get("format") == fmt:
                    scores[slug] += bonus

    # ---- category-level signal ----------------------------------
    # Наследуем needle'ы services.quiz_categories (7 категорий) и
    # дополняем doramas/kpop/general. Категория — контекст для
    # буста консистентных топиков и fallback, когда листовой топик
    # не определился.
    cat_scores: dict[str, int] = {}
    cat_src: dict[str, str] = {}
    for cat, d in _category_needles().items():
        sc = 0
        src = "none"
        for nd in d.get("pack", ()):
            if _hit(nd, tags):
                sc += 4
                src = "pack_tag"
        for nd in d.get("theme", ()):
            if _hit(nd, theme):
                sc += 3
                if src == "none":
                    src = "theme"
        for nd in d.get("text", ()):
            if _hit(nd, tx):
                sc += 2
                if src == "none":
                    src = "text"
        if sc:
            cat_scores[cat] = sc
            cat_src[cat] = src
    best_cat = (max(cat_scores.items(), key=lambda kv: (kv[1], kv[0]))
                if cat_scores else (None, 0))
    best_cat_slug, best_cat_score = best_cat
    # Категорийный буст: топик своей категории получает +3 —
    # «Угадайте аниме по кадру» классифицируется в anime_frame,
    # а не повисает в low-confidence.
    if best_cat_slug:
        for slug, d in TOPICS.items():
            if d["category"] == best_cat_slug and slug in scores:
                scores[slug] += 3

    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    topics = [s for s, _ in ordered]
    primary_topic = topics[0] if topics else None

    # Уверенность: topic-level (с бустом) -> category-level fallback.
    best_score = scores.get(primary_topic, 0) if primary_topic else 0
    topic_ok = primary_topic is not None and best_score >= 3
    cat_ok = (not topic_ok and best_cat_slug is not None
              and best_cat_score >= 4)

    if topic_ok:
        primary_category = TOPICS[primary_topic]["category"]
        confidence = ("high" if best_score >= 5 else "medium")
        classified = True
    elif cat_ok:
        # Классификация только на уровне категории: вопрос виден в
        # Review Center и статистике, но НЕ eligible для
        # тематического голосования (нет листового топика).
        primary_category = best_cat_slug
        primary_topic = None
        topics = []
        confidence = ("high" if best_cat_score >= 8 else "medium")
        classified = True
    else:
        primary_category = None
        primary_topic = None
        topics = []
        confidence = "low"
        classified = False

    # Вторичные категории — другие категории с topic-score.
    secondary: list[str] = []
    seen_cats = {primary_category} if primary_category else set()
    for slug in topics[1:]:
        cat = TOPICS[slug]["category"]
        if cat not in seen_cats:
            seen_cats.add(cat)
            secondary.append(cat)
    secondary_tags = secondary + [s for s in topics[1:]
                                  if TOPICS[s]["category"]
                                  == primary_category]

    # Переопределение/усиление из pack meta (level, curated topic).
    meta = pack_meta or {}
    difficulty = str(meta.get("level") or meta.get("difficulty")
                     or "unknown").lower()
    if difficulty not in ("easy", "medium", "hard"):
        difficulty = "unknown"

    if primary_topic:
        src = sources.get(primary_topic, "none")
    elif cat_ok:
        src = cat_src.get(best_cat_slug, "none")
    else:
        src = "none"

    return {
        "classified": classified,
        "primary_category": primary_category,
        "primary_topic": primary_topic,
        "topics": topics if classified else [],
        "secondary_tags": secondary_tags if classified else [],
        "format": detect_format(
            topics=topics if classified else [],
            text=text, theme=f"{theme_name} {round_name}",
            question_type=question_type, has_media=has_media,
            media_kinds=media_kinds or ()),
        "subject": detect_subject(text, theme_name, round_name,
                                  answer_display,
                                  *(aliases or ())),
        "difficulty": difficulty,
        "language": detect_language(text, answer_display,
                                    *(aliases or ())),
        "confidence": confidence,
        "source": src,
        "scores": scores,
    }


def topic_label(slug: str) -> str:
    t = TOPICS.get(slug)
    return str(t["name"]) if t else slug


def category_label(slug: str) -> str:
    return CATEGORIES.get(slug, slug)


# ------------------------------------------------------------------
# Адаптеры: QuestionIR (V2 contracts) -> classify_question kwargs.
# ------------------------------------------------------------------

def question_ir_text(q: Any) -> str:
    """Публичный текст QUESTION-фазы QuestionIR: TEXT-items
    (value), в порядке следования. Медиа-итемы дают пустой
    вклад — их учитывает ``question_ir_media_kinds``."""
    from services.quiz_time.v2 import contracts as C
    phase = q.phase(C.PhaseKind.QUESTION) if hasattr(q, "phase") else None
    parts: list[str] = []
    for it in (getattr(phase, "items", ()) or ()):
        kind = getattr(it, "kind", None)
        k = getattr(kind, "value", kind)
        if k == C.ItemKind.TEXT.value or k == "text":
            v = str(getattr(it, "value", "") or "")
            if v.strip():
                parts.append(v)
        else:
            v = str(getattr(it, "value", "") or "")
            if v.strip() and not getattr(it, "asset_key", None):
                parts.append(v)
    return "\n".join(parts)


def question_ir_media_kinds(q: Any,
                            assets: dict[str, Any] | None = None
                            ) -> tuple[list[str], bool]:
    """(media_kinds, has_media) для QuestionIR по manifest entries
    (AssetManifestEntry.kind) либо по item.asset_key."""
    from services.quiz_time.v2 import contracts as C
    kinds: set[str] = set()
    has = False
    amap = assets or {}
    for key in (getattr(q, "media_asset_keys", ()) or ()):
        has = True
        entry = amap.get(str(key))
        k = getattr(getattr(entry, "kind", None), "value",
                    getattr(entry, "kind", ""))
        if k:
            kinds.add(str(k))
    phase = q.phase(C.PhaseKind.QUESTION) if hasattr(q, "phase") else None
    for it in (getattr(phase, "items", ()) or ()):
        akey = getattr(it, "asset_key", None)
        if not akey:
            continue
        has = True
        entry = amap.get(str(akey))
        k = getattr(getattr(entry, "kind", None), "value",
                    getattr(entry, "kind", ""))
        if k:
            kinds.add(str(k))
    return sorted(kinds), has


def taxonomy_for_question_ir(q: Any, *,
                             assets: dict[str, Any] | None = None,
                             pack_tags: list[str] | tuple[str, ...]
                             | None = None,
                             pack_meta: dict[str, Any] | None = None
                             ) -> dict[str, Any]:
    """``classify_question`` для QuestionIR: текст из QUESTION-фазы,
    ответ — display+aliases+composite, медиа — из asset manifest."""
    from services.quiz_time.v2 import contracts as C
    spec = getattr(q, "answer", None)
    display = ""
    aliases: list[str] = []
    composite: list[str] = []
    if spec is not None:
        try:
            display = C.answer_display_text(spec) or ""
        except Exception:  # noqa: BLE001
            display = ""
        aliases = [str(a) for a in (getattr(spec, "aliases", ()) or ())]
        composite = [str(a) for a in (getattr(spec, "composite", ())
                                      or ())]
    media_kinds, has_media = question_ir_media_kinds(q, assets)
    return classify_question(
        text=question_ir_text(q),
        theme_name=str(getattr(q, "theme_name", "") or ""),
        round_name=str(getattr(q, "round_name", "") or ""),
        question_type=str(getattr(q, "question_type", "") or ""),
        answer_display=display,
        aliases=aliases + composite,
        media_kinds=media_kinds,
        has_media=has_media,
        pack_tags=pack_tags,
        pack_meta=pack_meta)


def slim_taxonomy(tax: dict[str, Any]) -> dict[str, Any]:
    """Версия для payload/БД: без scores-debug."""
    return {k: v for k, v in tax.items() if k != "scores"}


def pack_tags_of_ir(ir_raw: dict[str, Any]) -> list[str]:
    """Теги пака из IR dict (package.extra.tags / meta) — тот же
    источник, что ``quiz_categories.pack_tags_of``."""
    from services.quiz_categories import pack_tags_of
    try:
        return list(pack_tags_of(ir_raw) or [])
    except Exception:  # noqa: BLE001
        return []
