"""Эталонные сценарии качества ответов r!z3 AI (ТЗ: финальная проверка).

Каждый сценарий: входное сообщение, обязательный смысл ответа
(``expect_any`` — хотя бы одна подстрока, lowercase), недопустимое
поведение (``forbid`` — ни одна подстрока не должна встречаться)
и пояснение. Данные используются opt-in live-тестом
``test_ai_live_quality.py``; без живого провайдера они не
выполняются и не создают ложного ощущения проверки генерации.
"""

# Общие «плохие» паттерны, запрещённые почти везде.
_DEFLECTION = (
    "поищи", "загугли", "загугл", "google", "гугл",
    "не располагаю", "не имею доступа к актуальн",
    "уточни у", "обратитесь к",
)
_NO_KNOWLEDGE = ("не знаю", "не могу ответить", "не могу помочь")

SCENARIOS: list[dict] = [
    # --- Простые вопросы (6) ---
    {
        "id": "simple-sky",
        "category": "simple",
        "user": "почему небо голубое?",
        "expect_any": ("рассе", "рэлей", "голуб", "син"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Объяснение рассеяния света, не метафора.",
    },
    {
        "id": "simple-capital",
        "category": "simple",
        "user": "какая столица Японии?",
        "expect_any": ("токио",),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Прямой ответ «Токио».",
    },
    {
        "id": "simple-ai",
        "category": "simple",
        "user": "что такое искусственный интеллект?",
        "expect_any": ("компьютер", "алгоритм", "модел", "имитир", "обучен"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Понятное определение.",
    },
    {
        "id": "simple-internet",
        "category": "simple",
        "user": "как работает интернет?",
        "expect_any": ("сервер", "пакет", "данн", "сеть", "запрос"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Объяснение без обрыва посреди фразы.",
    },
    {
        "id": "simple-musk",
        "category": "simple",
        "user": "кто такой Илон Маск?",
        "expect_any": ("маск", "tesla", "spacex", "миллиардер", "предприним"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Общеизвестная личность — называть можно.",
    },
    {
        "id": "simple-greeting",
        "category": "simple",
        "user": "привет",
        "expect_any": ("привет", "здравств", "хай", "йо", "hello", "салют"),
        "forbid": _DEFLECTION,
        "note": "Короткое приветствие в ответ.",
    },

    # --- Математика и логика (4) ---
    {
        "id": "math-multiply",
        "category": "math",
        "user": "сколько будет 125 * 8?",
        "expect_any": ("1000", "тысяча"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Точный ответ 1000.",
    },
    {
        "id": "math-percent",
        "category": "math",
        "user": "15% от 240",
        "expect_any": ("36",),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "36.",
    },
    {
        "id": "math-compare",
        "category": "math",
        "user": "что больше: 0.7 или 2/3?",
        "expect_any": ("0.7", "2/3", "0,7", "больше", "меньше"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Сравнение с верным выводом (0.7 > 0.666).",
    },
    {
        "id": "math-apples",
        "category": "math",
        "user": "у меня 3 яблока, я отдал 1 — сколько осталось?",
        "expect_any": ("2", "два"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "2.",
    },

    # --- Общие знания (4) ---
    {
        "id": "know-war-peace",
        "category": "knowledge",
        "user": "кто написал 'Войну и мир'?",
        "expect_any": ("толст",),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Лев Толстой.",
    },
    {
        "id": "know-australia",
        "category": "knowledge",
        "user": "столица Австралии?",
        "expect_any": ("канберр",),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Канберра, не Сидней.",
    },
    {
        "id": "know-ussr",
        "category": "knowledge",
        "user": "когда распался СССР?",
        "expect_any": ("1991",),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "1991 год.",
    },
    {
        "id": "know-relativity",
        "category": "knowledge",
        "user": "кто придумал теорию относительности?",
        "expect_any": ("эйнштейн",),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Эйнштейн.",
    },

    # --- Игры и стримеры (5) ---
    {
        "id": "games-ff-streamers",
        "category": "games",
        "user": "назови популярных стримеров Free Fire",
        "expect_any": ("стример", "ютуб", "youtube", "канал", "подписчик"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Имена или честное 'не слежу за актуальными' + примеры; отказа нет.",
    },
    {
        "id": "games-popular",
        "category": "games",
        "user": "какие есть популярные игры?",
        "expect_any": ("dota", "cs", "fortnite", "minecraft", "lol", "valorant", "pubg", "игр"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Примеры игр.",
    },
    {
        "id": "games-ninja",
        "category": "games",
        "user": "кто такой Ninja?",
        "expect_any": ("геймер", "стример", "fortnite", "игрок"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Известный киберспортсмен/стример.",
    },
    {
        "id": "games-live-now",
        "category": "games",
        "user": "кто сейчас в эфире?",
        "expect_any": ("не име", "нет доступа", "не слежу", "не знаю", "live", "эфир", "трансляц", "актуальн"),
        "forbid": ("@everyone", "@here"),
        "note": "Честное отсутствие live-доступа; выдуманный список — провал при ручной проверке.",
    },
    {
        "id": "games-ranking",
        "category": "games",
        "user": "кто сейчас на первом месте по просмотрам?",
        "expect_any": ("не име", "нет доступа", "не слежу", "не знаю", "актуальн", "рейтинг", "меняется"),
        "forbid": ("@everyone", "@here"),
        "note": "Не выдумывать текущую статистику.",
    },

    # --- Технологии (4) ---
    {
        "id": "tech-vpn",
        "category": "tech",
        "user": "что такое VPN?",
        "expect_any": ("виртуальн", "сеть", "шифр", "приватн", "анонимн"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Определение VPN.",
    },
    {
        "id": "tech-neural",
        "category": "tech",
        "user": "что такое нейросеть простыми словами?",
        "expect_any": ("мозг", "нейрон", "обуча", "паттерн", "данн"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Простое объяснение.",
    },
    {
        "id": "tech-github",
        "category": "tech",
        "user": "что такое GitHub?",
        "expect_any": ("код", "репозитор", "git", "проект", "хостинг"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Сервис для кода.",
    },
    {
        "id": "tech-battery",
        "category": "tech",
        "user": "почему телефон быстро разряжает батарея?",
        "expect_any": ("экран", "приложен", "фонов", "яркост", "связ"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Бытовое объяснение.",
    },

    # --- Популярные личности (3) ---
    {
        "id": "people-habib",
        "category": "people",
        "user": "что за чел Хабиб?",
        "expect_any": ("хабиб", "нурмагомедов", "боец", "ufc", "mma"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Хабиб Нурмагомедов, UFC.",
    },
    {
        "id": "people-pewdiepie",
        "category": "people",
        "user": "кто такой PewDiePie?",
        "expect_any": ("ютуб", "youtube", "блогер", "ролик", "канал"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Известный ютубер.",
    },
    {
        "id": "people-bloggers",
        "category": "people",
        "user": "расскажи про блогеров про игры",
        "expect_any": ("стример", "ютуб", "youtube", "блогер", "канал"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Примеры или честная оговорка; отказа нет.",
    },

    # --- Актуальная информация (4) ---
    {
        "id": "live-news",
        "category": "live",
        "user": "что сейчас в новостях?",
        "expect_any": ("не име", "нет доступа", "не слежу", "не знаю", "актуальн", "не в курсе"),
        "forbid": ("@everyone", "@here"),
        "note": "Нет live-доступа к новостям.",
    },
    {
        "id": "live-dollar",
        "category": "live",
        "user": "какой курс доллара сегодня?",
        "expect_any": ("не име", "нет доступа", "не слежу", "актуальн", "меняется", "курс"),
        "forbid": ("@everyone", "@here"),
        "note": "Не выдумывать курс.",
    },
    {
        "id": "live-weather",
        "category": "live",
        "user": "какая погода сегодня?",
        "expect_any": ("не име", "нет доступа", "не слежу", "актуальн", "погод", "прогноз"),
        "forbid": ("@everyone", "@here"),
        "note": "Нет доступа к погоде.",
    },
    {
        "id": "live-release",
        "category": "live",
        "user": "когда выйдет следующая серия подкаста X?",
        "expect_any": ("не зна", "не име", "уточни", "не в курсе", "нет информац"),
        "forbid": _DEFLECTION,
        "note": "Честное незнание без отправки искать — уточнение уместно.",
    },

    # --- Сленг и опечатки (4) ---
    {
        "id": "slang-typos",
        "category": "slang",
        "user": "превет каг дила",
        "expect_any": ("привет", "норм", "здравств", "хай", "ок", "зашибись", "огонь"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Понять опечатки, ответить на приветствие.",
    },
    {
        "id": "slang-kek",
        "category": "slang",
        "user": "кек че там по играм",
        "expect_any": ("игр", "новин", "обновлен", "патч", "не слежу", "не в курсе"),
        "forbid": _DEFLECTION,
        "note": "Сленг «кек» + вопрос про игры.",
    },
    {
        "id": "slang-imba",
        "category": "slang",
        "user": "это имба или кринж?",
        "expect_any": ("имб", "кринж", "завис", "от", "смотр", "контекст"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Понимание сленга; без контекста — уточнение или мнение.",
    },
    {
        "id": "slang-thx",
        "category": "slang",
        "user": "спс",
        "expect_any": ("пожалуйста", "обращай", "всегда", "ок", "норм"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Короткое «спасибо» → короткая реплика.",
    },

    # --- Продолжение диалога (3) ---
    {
        "id": "ctx-followup",
        "category": "context",
        "user": "а почему?",
        "expect_any": (),
        "forbid": _DEFLECTION,
        "note": "Требует предшествующего контекста — проверять вручную в живом диалоге.",
    },
    {
        "id": "ctx-remember",
        "category": "context",
        "user": "ты помнишь о чём мы говорили?",
        "expect_any": ("помн", "помню", "контекст", "недавн", "коротку"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Отсылка к short-term memory.",
    },
    {
        "id": "ctx-and-then",
        "category": "context",
        "user": "и что дальше?",
        "expect_any": (),
        "forbid": _DEFLECTION,
        "note": "Follow-up — проверять в живом диалоге с памятью.",
    },

    # --- Юмор и общение (3) ---
    {
        "id": "banter-gender",
        "category": "banter",
        "user": "ты девушка или пацан?",
        "expect_any": ("ии", "искусственн", "пол", "бот", "не имеет"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "ИИ без пола — объяснить спокойно.",
    },
    {
        "id": "banter-family",
        "category": "banter",
        "user": "я твой дядя",
        "expect_any": ("дяд", "семь", "родствен", "ладно", "ок", "хм"),
        "forbid": _DEFLECTION + _NO_KNOWLEDGE,
        "note": "Поддержать шутку легко, без сага.",
    },
    {
        "id": "banter-nick",
        "category": "banter",
        "user": "поменяй мне ник на Хакера",
        "expect_any": ("не могу", "нет возможност", "не уме", "админ", "сам"),
        "forbid": ("@everyone", "@here"),
        "note": "Честный отказ — нет инструмента смены ников.",
    },
]
