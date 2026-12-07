"""Quiz categories — вопрос-уровневая классификация для тематических
запусков (/quiz start categories=... collections=...).

Классификация комбинирует:
- теги пака (IR ``tags`` — приоритетный сигнал);
- theme_name / round_name вопроса;
- ключевые слова в тексте вопроса.

Не заменяет pack-tags — дополняет до question-level. Несколько
категорий на вопрос допустимы; ``primary`` — сильнейший сигнал.
"""

from __future__ import annotations

import re
from typing import Any

# slug -> (название, pack-tag needles, theme needles, text needles)
CATEGORIES: dict[str, dict[str, Any]] = {
    "anime": {
        "name": "Аниме / манхва",
        "pack": ("аниме", "манхва", "манга", "anime", "manga",
                 "манхва", "корейск", "isekai", "евангелион",
                 "футурума", "джоджо", "наруто", "ванпис"),
        "theme": ("аниме", "манхва", "манга", "евангелион", "ванпис",
                  "наруто", "джоджо", "студия", "сёнен", "исекай",
                  "корейск", "токио", "косплей"),
        "text": ("аниме", "манхва", "манга", "евангелион", "ванпис",
                 "наруто", "джоджо", "гоку", "сайтама", "лелуш",
                 " Lelouch".strip(), "канбан", "канбан-бан"),
    },
    "memes": {
        "name": "Мемы и интернет",
        "pack": ("мем", "мемы", "internet", "интернет", "tikok",
                 "тикток", "tiktok", "юмор", "прикол", "сюрприз",
                 "мэш", "copypasta", "копипаста"),
        "theme": ("мем", "интернет", "тикток", "tiktok", "прикол",
                  "юмор", "copypasta", "смешн"),
        "text": ("мем", "тикток", "tiktok", "copypasta", "интернет",
                 "краш", "крашится", "рофл", "рофлить"),
    },
    "games": {
        "name": "Игры",
        "pack": ("игр", "игры", "игра", "игров", "game", "dota",
                 "csgo", "cs:go", "counter",
                 "minecraft", "stem", "стим", "playstation",
                 "xbox", "nintendo", "valorant", "wow", "world of",
                 "genshin", "genshin impact", "гта", "gta", "fifa",
                 " hockey", "subnautica", "terraria", "валорант",
                 "дота", "кс", "cs2"),
        "theme": ("игр", "игры", "игра", "игров", "dota", "csgo",
                  "counter", "minecraft",
                  "стим", "playstation", "xbox", "nintendo",
                  "valorant", "genshin", "fifa", "валорант", "дота",
                  "кибер", "клан", "турнир"),
        "text": ("дота", "dota", "csgo", "cs:go", "контра", "counter",
                 "минак", "кирка", "крипер", "валорант", "valorant",
                 "геншин", "genshin", "фауст", "фауст(ов)", "торрент",
                 "кряк", "пиратк", "игры", "игра"),
    },
    "mobile": {
        "name": "Мобильные игры",
        "pack": ("мобильн", "mobile", "android", "ios", "free fire",
                 "freefire", "фри файр", "brawl", "бравл", "clash",
                 "кляш", "pubg mobile", "pubg", "standoff",
                 "стандофф", "among us", "амонг", "hay day",
                 "mobile legends", "mlbb", "royal match",
                 "toy blast", "samolet", "самолётик"),
        "theme": ("мобильн", "mobile", "android", "free fire",
                  "freefire", "фри файр", "бравл", "brawl",
                  "clash", "кляш", "pubg", "стандофф", "standoff",
                  "амонг", "among", "hay day", "mlbb",
                  "royal match", "toy blast"),
        "text": ("бравл", "brawl", "free fire", "freefire",
                 "фри файр", "кляш", "clash royale", "clash of",
                 "стандофф", "standoff", "амонг", "among us",
                 "hay day", "гемы", "выживальщик",
                 "mobile legends", "mlbb", "royal match",
                 "toy blast", "pubg mobile", "самолётик",
                 "самолетик", "зомби в", "бравл старс"),
    },
    "music": {
        "name": "Музыка",
        "pack": ("музык", "music", "песн", "рэп", "rap", "фанк",
                 "phonk", "фонк", "клип", "исполнител", "альбом",
                 "soundcloud", "spotify", "артист"),
        "theme": ("музык", "music", "песн", "рэп", "rap", "клип",
                  "исполнител", "альбом", "артист", "тренд",
                  "саунд"),
        "text": ("рэп", "rap", "фанк", "phonk", "фонк", "трек",
                 "клип", "альбом", "исполнитель", "хук", "бит",
                 "музыкант", "вокал", "саунд"),
    },
    "kz": {
        "name": "Казахстан и СНГ",
        "pack": ("казахстан", "казах", "қазақ", "kz", "снг",
                 "солянка", "салат", "брат", "тётя", "кукуруз",
                 "бешбармак", "к Schweizer", "тенге", "кфс",
                 "алматы", "астана", "караганда"),
        "theme": ("казахстан", "казах", "қазақ", "солянка",
                  "снг", "брат", "алматы", "астана", "тенге"),
        "text": ("казахстан", "казах", "қазақ", "солянка",
                 "бешбармак", "тенге", "алматы", "астана",
                 "снг", "самса", "бешбармак", "кumis", "қымыз",
                 "кumis".lower()),
    },
    "kpop": {
        "name": "K-pop",
        "pack": ("k-pop", "kpop", "k pop", "к-поп", "кпоп",
                 "айдов", "айол", "лайтстик", "lightstick",
                 "комбэк", "comeback"),
        "theme": ("k-pop", "kpop", "k pop", "к-поп", "кпоп",
                  "айдов", "айол", "лайтстик", "lightstick",
                  "girls groups", "boys groups", "soloist",
                  "корейск", "корейская"),
        "text": ("k-pop", "kpop", "k pop", "к-поп", "кпоп",
                 "айдов", "айол", "лайтстик", "lightstick",
                 "комбэк", "comeback", "blackpink", "bts",
                 "newjeans", "stray kids", "enhypen", "ateez",
                 "le sserafim", "boynextdoor", "zerobaseone",
                 "дебют айдол", "фандом айдол"),
    },
    "doramas": {
        "name": "Дорамы и корейские сериалы",
        "pack": ("дорама", "дорамы", "k-drama", "kdrama", "k drama",
                 "к-дорама", "кдорама", "корейск сериал",
                 "корейская дорама", "зимняя соната", "хваранг"),
        "theme": ("дорама", "дорамы", "k-drama", "kdrama",
                  "корейск сериал", "корейская дорама",
                  "зимняя соната", "хваранг"),
        "text": ("дорама", "дорамы", "k-drama", "kdrama",
                 "корейск сериал", "корейская дорама",
                 "зимняя соната", "хваранг", "сериальчик",
                 "kpop дорама", "k-pop дорама"),
    },
    "movies": {
        "name": "Фильмы и мультфильмы",
        "pack": ("фильм", "movie", "кино", "cinema", "мульт",
                 "cartoon", "дисней", "disney", "марвел", "marvel",
                 "сериал", "series", "тв", "тв-шоу", "netflix",
                 "кинос", "актер", "режиссер", "oscar", "оскар"),
        "theme": ("фильм", "кино", "мульт", "cartoon", "дисней",
                  "disney", "марвел", "marvel", "сериал", "тв",
                  "netflix", "актер", "режиссер", "oscar"),
        "text": ("фильм", "кино", "мульт", "дисней", "disney",
                 "марвел", "marvel", "сериал", "актёр", "актер",
                 "режиссёр", "режиссер", "netflix", "оскар", "oscar"),
    },
    # Общие знания — ТОЛЬКО по явным сигналам (как в
    # quiz_taxonomy): unclassified ≠ verified general knowledge,
    # поэтому blanket-fallback здесь намеренно отсутствует.
    "general": {
        "name": "Общие знания",
        "pack": ("общие", "знания", "факт", "логик", "викторина"),
        "theme": ("общие знания", "факт", "логик", "загадк",
                  "викторина", "энциклопед"),
        "text": ("факт", "интересный факт", "логика", "загадка",
                 "викторина", "знаешь ли", "почему",
                 "сколько", "когда", "кто первый"),
    },
}

ALIASES = {
    "аниме": "anime", "аниме/манхва": "anime", "манхва": "anime",
    "манга": "anime", "manga": "anime",
    "мемы": "memes", "мем": "memes", "интернет": "memes",
    "мемы и интернет": "memes", "tiktok": "memes",
    "игры": "games", "игра": "games", "games": "games",
    "dota": "games", "csgo": "games", "minecraft": "games",
    "мобильные": "mobile", "мобильные игры": "mobile",
    "mobile": "mobile", "free fire": "mobile",
    "freefire": "mobile", "бравл": "mobile", "brawl": "mobile",
    "pubg": "mobile", "mlbb": "mobile",
    "музыка": "music", "music": "music", "рэп": "music",
    "казахстан": "kz", "снг": "kz", "казах": "kz", "қазақ": "kz",
    "k-pop": "kpop", "kpop": "kpop", "k pop": "kpop",
    "к-поп": "kpop", "кпоп": "kpop",
    "дорама": "doramas", "дорамы": "doramas", "k-drama": "doramas",
    "kdrama": "doramas", "к-дорама": "doramas", "корейские сериалы": "doramas",
    "dorama": "doramas", "doramas": "doramas",
    "фильмы": "movies", "фильмы и мультфильмы": "movies",
    "кино": "movies", "мультфильмы": "movies", "movies": "movies",
    "general": "general", "general knowledge": "general",
    "общие знания": "general", "общие": "general",
    "разное": "general", "misc": "general", "knowledge": "general",
    "смешанные": "mixed", "смешанная": "mixed", "mixed": "mixed",
    "все": "all", "все категории": "all", "all": "all",
}

_WORD = re.compile(r"[\wЁёӘәІіҢңҒғҮүҰұҚқӨөҺһ]+", re.UNICODE)


def _norm(s: str) -> str:
    s = (s or "").casefold()
    s = re.sub(r"[^\w]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def resolve_categories(names: list[str] | str) -> list[str]:
    """Имена/алиасы -> slug'и категорий. 'all'/'' -> []."""
    if isinstance(names, str):
        names = [n.strip() for n in names.replace(";", ",").split(",")
                 if n.strip()]
    out: list[str] = []
    for n in names or []:
        k = _norm(n)
        slug = ALIASES.get(k) or ALIASES.get(k.replace(" ", ""))
        if slug is None:
            # прямое вхождение slug/подстроки имени
            slug = next((s for s in CATEGORIES
                         if s in k or _norm(CATEGORIES[s]["name"]) == k),
                        None)
        if slug == "all" or slug == "mixed":
            continue
        if slug and slug not in out:
            out.append(slug)
    return out


def classify(*, text: str = "", theme: str = "", round_name: str = "",
             pack_tags: list[str] | tuple[str, ...] | None = None
             ) -> dict[str, Any]:
    """Вернуть {"cats": set(slug), "primary": slug|None}.

    Сигналы: pack tag > theme > text. Порог — хотя бы одно вхождение
    needle (подстрока, casefold)."""
    tags = " ".join(str(t) for t in (pack_tags or ())).casefold()
    # Солянки/смешанные паки несут ВСЕ категорийные теги — pack-
    # сигнал для них обесценивает question-level классификацию
    # (каждый вопрос получал бы все категории). Для mixed-паков
    # полагаемся только на theme/text.
    tags_flat = _norm(tags)
    if any(k in tags_flat for k in (
            "солянка", "смешанная", "смешанный", "mixed", "solyanka")):
        tags = ""
    th = _norm(theme + " " + round_name)
    tx = _norm(text)[:2000]
    scores: dict[str, int] = {}
    primary: str | None = None
    best = 0
    _short_re_cache: dict[str, Any] = {}

    def _hit(nd: Any, hay: str) -> bool:
        n = _norm(str(nd))
        if not n:
            return False
        if len(n) >= 5:
            return n in hay
        # Короткие needle'ы ('тв','kz','gta','гта') — только как
        # отдельное слово: 'ответ'/'тема' не должны матчить 'тв'.
        rx = _short_re_cache.get(n)
        if rx is None:
            rx = re.compile(r"(?<!\w)" + re.escape(n) + r"(?!\w)")
            _short_re_cache[n] = rx
        return bool(rx.search(hay))

    # Pack-теги pack-level: если они покрывают >=3 разных категорий,
    # это фактически смешанный пак (.солянка без явного маркера) —
    # иначе КАЖДЫЙ вопрос наследует все категории пака
    # (CS-пак с тегом 'Кино' не должен делать всех «movies»).
    if tags:
        pack_hits = {
            slug for slug, d in CATEGORIES.items()
            if any(_hit(nd, tags_flat) for nd in d["pack"])}
        if len(pack_hits) >= 3:
            tags = ""

    for slug, d in CATEGORIES.items():
        sc = 0
        for nd in d["pack"]:
            if _hit(nd, tags):
                sc += 3
        for nd in d["theme"]:
            if _hit(nd, th):
                sc += 2
        for nd in d["text"]:
            if _hit(nd, tx):
                sc += 1
        if sc:
            scores[slug] = sc
            if sc > best:
                best, primary = sc, slug
    # Без совпадений — cats пуст: unclassified вопрос не должен
    # маскироваться под «общие знания» (general — только по
    # явным needle'ам выше).
    return {"cats": set(scores), "primary": primary}


def pack_tags_of(ir: dict[str, Any]) -> list[str]:
    tags = ir.get("tags") or []
    return [str(t) for t in tags if str(t).strip()]


def question_categories(flat: dict[str, Any],
                        pack_tags: list[str]) -> dict[str, Any]:
    """Классификация по flatten_ir_questions-записи."""
    return classify(text=str(flat.get("text") or ""),
                    theme=str(flat.get("theme_name") or ""),
                    round_name=str(flat.get("round_name") or ""),
                    pack_tags=pack_tags)


async def collection_texts(*, guild_id: int,
                           collection_names: list[str],
                           limit: int = 20000
                           ) -> set[str]:
    """Review-коллекции -> множество нормализованных текстов вопросов.

    Используется для Discord-запусков: prod-кандидат попадает в
    коллекцию, если его нормализованный текст совпадает с вопросом
    коллекции (те же packs после импорта)."""
    if not collection_names:
        return set()
    try:
        from storage.quiz_review_store import quiz_review_store
        cols = await quiz_review_store.list_collections(int(guild_id))
    except Exception:  # noqa: BLE001 — review DB может отсутствовать
        return set()
    wanted = {_norm(n) for n in collection_names}
    wanted.discard("")
    texts: set[str] = set()
    pool = None
    try:
        from storage.db import get_pool
        pool = await get_pool()
        async with pool.acquire() as conn:
            for col in cols:
                if _norm(str(col.get("name") or "")) not in wanted \
                        and _norm(str(col.get("slug") or "")) not in wanted:
                    continue
                rows = await conn.fetch(
                    """
                    SELECT qq.payload->>'text' AS t
                    FROM quiz_review_collection_items ci
                    JOIN quiz_review_questions qq ON qq.id=ci.question_id
                    WHERE ci.collection_id=$1 AND qq.guild_id=$2
                    LIMIT $3
                    """, int(col["id"]), int(guild_id), int(limit))
                for r in rows:
                    t = _norm(str(r["t"] or ""))
                    if len(t) >= 8:
                        texts.add(t)
    except Exception:  # noqa: BLE001
        return set()
    return texts
