"""Генератор bundled-каталога и fixture-медиа ``cartoon_frame``.

Собирает:
- ``content/events/cartoon_frame.json`` — CatalogSpec-совместимый
  каталог (формат как у anime_frame: scene — публичный prompt,
  shot — приватное описание кадра);
- ``content/events/media/cartoon_frame/*.png`` + ``manifest.json``
  — проектные fixture-изображения (placeholder, НЕ реальные
  кадры фильмов; rights/license это фиксируют явно).

Детерминированно: id записей — стабильный sha256, цвета/формы
картинок — от хэша id. Реальные лицензионные кадры остаются
``media_status='pending_license'`` с битыми ссылками — engine
исключает их fail-closed; fixture-записи ``fixture_ready``
позволяют прогнать механику end-to-end в тестовой среде.

Датасет: 60 произведений не-аниме анимации × 2 кадра = 120
заданий. Запуск: python tools/build_cartoon_frame_catalog.py
"""

from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import event_media  # noqa: E402
from services.event_types import cartoon_frame as cf  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "content" / "events" / "cartoon_frame.json"
MEDIA_DIR = ROOT / "content" / "events" / "media" / "cartoon_frame"
MANIFEST_PATH = MEDIA_DIR / "manifest.json"

CONTENT_VERSION = "cartoon_frame-2026-12-01.1"

KIND_RU = {"film": "мультфильм", "series": "мультсериал"}
KIND_CAT = {"film": "Мультфильм", "series": "Мультсериал"}
TECH_RU = {"2d": "2D", "3d": "3D", "stop_motion": "stop-motion",
           "other": "другая техника"}
FMT = {"film": "movie", "series": "tv"}
_SCENE_KIND = {"film": "мультфильма", "series": "мультсериала"}

# (key, answer, extra_aliases, title_en, original_title, kind,
#  technique, country, year, studio, difficulty,
#  frame_desc_1, frame_desc_2, wiki_slugs[, ru_wiki_slug])
WORKS = [
    # ---------------- Disney 2D-классика ----------------
    ("snow-white", "Белоснежка и семь гномов",
     ["Snow White and the Seven Dwarfs"],
     "Snow White and the Seven Dwarfs",
     "Snow White and the Seven Dwarfs",
     "film", "2d", "US", 1937,
     "Walt Disney Productions", "easy",
     "Принцесса в жёлтом платье с чёрными волосами поёт "
     "перед открытым окном, за спиной виднеется лес.",
     "Семь маленьких мужчин в разноцветных одеждах копают "
     "в шахте, один из них спит на земле.",
     ["Snow_White_and_the_Seven_Dwarfs_(1937_film)"],
     "Белоснежка"),
    ("cinderella", "Золушка", ["Cinderella", "Cinderella (1950)"],
     "Cinderella", "Cendrillon",
     "film", "2d", "US", 1950,
     "Walt Disney Productions", "easy",
     "Девушка в голубом платье стоит у камина, вокруг летают "
     "мыши и птицы.",
     "Хрустальный башмачок лежит на подушке, рядом — вечернее "
     "платье и гребешок.",
     ["Cinderella_(1950_disney_film)"], "Золушка_(мультфильм,_1950)"),
    ("sleeping-beauty", "Спящая красавица",
     ["Sleeping Beauty", "La Belle au bois dormant"],
     "Sleeping Beauty", "La Belle au bois dormant",
     "film", "2d", "US", 1959,
     "Walt Disney Productions", "medium",
     "Принцесса в розовом платье колет палец веретеном у "
     "старого веретена.",
     "Три феи дарят младенцу-королеве светящиеся подарки над "
     "колыбелью.",
     ["Sleeping_Beauty_(1959_film)"], "Спящая_красавица_(мультфильм)"),
    ("101-dalmatians", "101 далматинец",
     ["101 Dalmatians", "Сто один далматинец"],
     "101 Dalmatians", "One Hundred and One Dalmatians",
     "film", "2d", "US", 1961,
     "Walt Disney Productions", "easy",
     "Две белые собаки с чёрными пятнами смотрят из окна на "
     "краденого щенка в мешке.",
     "Хор щенков с пятнами идёт по лесной тропе за собакой "
     "поводырем.",
     ["One_Hundred_and_One_Dalmatians_(1961_film)"],
     "Сто_один_далматинец"),
    ("jungle-book", "Книга джунглей",
     ["The Jungle Book"], "The Jungle Book", "The Jungle Book",
     "film", "2d", "US", 1967,
     "Walt Disney Productions", "easy",
     "Мальчик с красным тюрбаном сидит на ветке с обезьяной, "
     "внизу — джунгли и река.",
     "Полосатый тигр с синими полосами наклоняется над "
     "маленьким мальчиком в красной одежде.",
     ["The_Jungle_Book_(1967_film)"], "Книга_джунглей_(мультфильм,_1967)"),
    ("aristocats", "Аристокоты", ["The Aristocats"],
     "The Aristocats", "The Aristocats",
     "film", "2d", "US", 1970,
     "Walt Disney Productions", "medium",
     "Три котёнка — белый, рыжий и чёрный — сидят в вагоне "
     "поезда на крыше Парижа.",
     "Кот-мажордом с усами дирижирует оркестром уличных "
     "музыкантов в Париже.",
     ["The_Aristocats"], "Аристокоты"),
    ("winnie-the-pooh-disney", "Винни-Пух и его друзья",
     ["The Many Adventures of Winnie the Pooh",
      "Winnie the Pooh"],
     "The Many Adventures of Winnie the Pooh",
     "The Many Adventures of Winnie the Pooh",
     "film", "2d", "US", 1977,
     "Walt Disney Productions", "easy",
     "Медвежонок в красной футболке с буквой «П» сидит в "
     "дупле с горшочком мёда.",
     "Ослик с колючим хвостом и поросёнок сидят в камышах у "
     "реки.",
     ["The_Many_Adventures_of_Winnie_the_Pooh"],
     "Винни-Пух_и_его_друзья"),
    ("little-mermaid", "Русалочка",
     ["The Little Mermaid"], "The Little Mermaid",
     "The Little Mermaid",
     "film", "2d", "US", 1989,
     "Walt Disney Productions", "easy",
     "Рыжеволосая девочка с зелёным хвостом держит ракушку "
     "у скалы.",
     "Ведьма с щупальцами и зелёной кожей держит контракт на "
     "светящемся пергаменте.",
     ["The_Little_Mermaid_(1989_film)"], "Русалочка_(мультфильм,_1989)"),
    ("beauty-beast", "Красавица и Чудовище",
     ["Beauty and the Beast"], "Beauty and the Beast",
     "La Belle et la Bête",
     "film", "2d", "US", 1991,
     "Walt Disney Productions", "easy",
     "Девушка в жёлтом платье танцует в бальном зале с "
     "человеком с головой быка.",
     "Человек с головой быка в камзоле и горгоне держит "
     "подсвечник со свечами.",
     ["Beauty_and_the_Beast_(1991_film)"],
     "Красавица_и_Чудовище_(мультфильм,_1991)"),
    ("aladdin", "Аладдин", ["Aladdin", "Алладин"],
     "Aladdin", "Aladdin",
     "film", "2d", "US", 1992,
     "Walt Disney Productions", "easy",
     "Уличный мальчишка в тюрбане держит светящуюся "
     "лампу-джинна с дымом.",
     "Принцесса в бирюзовом наряде стоит у фонтана дворца "
     "из мозаики.",
     ["Aladdin_(1992_disney_film)"], "Алладин_(мультфильм,_1992)"),
    ("lion-king", "Король Лев", ["The Lion King"],
     "The Lion King", "The Lion King",
     "film", "2d", "US", 1994,
     "Walt Disney Productions", "easy",
     "Маленький львёнок стоит на скале и тянется лапой к "
     "светящемуся солнцу над каньоном.",
     "Бабуин-рассказчик сидит на скале с маленьким "
     "львёнком рядом.",
     ["The_Lion_King"], "Король_Лев"),
    ("mulan", "Мулан", ["Mulan"], "Mulan", "Mulan",
     "film", "2d", "US", 1998,
     "Walt Disney Productions", "medium",
     "Девушка-солдат в доспехах с красным плащом сидит на "
     "коне на фоне Великой стены.",
     "Гриб-питомец маленького размера стоит рядом с "
     "воином в форме.",
     ["Mulan_(1998_film)"], "Мулан_(мультфильм,_1998)"),
    # ---------------- Pixar ----------------
    ("toy-story", "История игрушек", ["Toy Story"],
     "Toy Story", "Toy Story",
     "film", "3d", "US", 1995,
     "Pixar Animation Studios", "easy",
     "Ковбой-игрушка с ремнём и шляпой стоит на кровати "
     "перед рождественской ёлкой.",
     "Космический солдат-игрушка с зелёными кнопками "
     "взлетает над комнатой.",
     ["Toy_Story"], "История_игрушек"),
    ("finding-nemo", "В поисках Немо", ["Finding Nemo"],
     "Finding Nemo", "Finding Nemo",
     "film", "3d", "US", 2003,
     "Pixar Animation Studios", "easy",
     "Рыбка-клоун с белыми полосками плавает рядом с "
     "кораллами.",
     "Акула с добрыми глазами улыбается, за ней следует "
     "рыбка с фонариком.",
     ["Finding_Nemo"], "В_поисках_Немо"),
    ("up", "Вверх", ["Up"], "Up", "Up",
     "film", "3d", "US", 2009,
     "Pixar Animation Studios", "medium",
     "Разноцветный дом на воздушных шарах летит над "
     "городом.",
     "Мальчик в красной футболке и большого размера пёс "
     "с ошейником смотрят из окна летящего дома.",
     ["Up_(2009_film)"], "Вверх_(мультфильм)"),
    ("wall-e", "ВАЛЛ-И", ["WALL-E"], "WALL-E", "WALL·E",
     "film", "3d", "US", 2008,
     "Pixar Animation Studios", "medium",
     "Маленький рыжий робот с одной гусеницей катает "
     "мусор на постапокалиптической планете.",
     "Белый робот с красным глазом парит в невесомости "
     "космической станции.",
     ["WALL-E"], "ВАЛЛ-И"),
    ("cars", "Тачки", ["Cars"], "Cars", "Cars",
     "film", "3d", "US", 2006,
     "Pixar Animation Studios", "easy",
     "Красная гоночная машина с глазами смотрит на "
     "трассу в пустыне.",
     "Синий трейлер-автовоз крутит колёса по трассе "
     "Радиатор-Спрингс.",
     ["Cars_(film)"], "Тачки_(мультфильм)"),
    ("frozen", "Холодное сердце", ["Frozen"], "Frozen",
     "Frozen",
     "film", "3d", "US", 2013,
     "Pixar Animation Studios", "easy",
     "Две сестры — блондинка в зелёном и рыжеволосая в "
     "бирюзовом — стоят у ледяного дворца.",
     "Снеговик с морковным носом и угольными глазами "
     "улыбается на снегу.",
     ["Frozen_(2013_film)"], "Холодное_сердце_(мультфильм,_2013)"),
    ("monsters-university", "Университет монстров",
     ["Monsters University"], "Monsters University",
     "Monsters University",
     "film", "3d", "US", 2012,
     "Pixar Animation Studios", "medium",
     "Два монстра — фиолетовый круглый и зелёный с "
     "рогами — сидят в аудитории университета.",
     "Маленький жёлтый монстр с одним глазом машет "
     "лапой из будки.",
     ["Monsters_University"], "Университет_монстров"),
    ("inside-out", "Головоломка", ["Inside Out"], "Inside Out",
     "Inside Out",
     "film", "3d", "US", 2015,
     "Pixar Animation Studios", "easy",
     "Пять цветных существ — синие, красные, жёлтые, "
     "зелёные и фиолетовые — сидят за пультом управления.",
     "Радужные шарики-«островки» памяти на экране "
     "головы девочки.",
     ["Inside_Out_(film)"], "Головоломка_(мультфильм,_2015)"),
    ("toy-story-3", "История игрушек 3", ["Toy Story 3"],
     "Toy Story 3", "Toy Story 3",
     "film", "3d", "US", 2010,
     "Pixar Animation Studios", "easy",
     "Группа игрушек стоит перед гигантским "
     "детским садом-небоскрёбом.",
     "Ковбой-игрушка и космический солдат сидят на "
     "крышке мусорного бака.",
     ["Toy_Story_3"], "История_игрушек_3"),
    ("finding-dory", "В поисках Дори", ["Finding Dory"],
     "Finding Dory", "Finding Dory",
     "film", "3d", "US", 2016,
     "Pixar Animation Studios", "medium",
     "Синяя рыбка с белым пятном на хвосте плывёт через "
     "коралловый риф.",
     "Рыбка-скат с широкими крыльями парит у берега.",
     ["Finding_Dory"], "В_поисках_Дори"),
    ("zootopia", "Зверополис", ["Zootopia"], "Zootopia",
     "Zootopia",
     "film", "3d", "US", 2016,
     "Pixar Animation Studios", "medium",
     "Маленькая крольчиха в полицейской форме стоит "
     "перед огромным городом со зданиями.",
     "Лис в шляпе и пальто с камнем на цепочке сидит "
     "на скамейке.",
     ["Zootopia"], "Зверополис_(мультфильм,_2016)"),
    ("soul", "Душа", ["Soul", "Соул"], "Soul", "Soul",
     "film", "3d", "US", 2020,
     "Pixar Animation Studios", "medium",
     "Учитель музыки с сединой в костюме сидит за "
     "роялем в пустом зале.",
     "Маленький светящийся человечек с искрой внутри "
     "летит по полупрозрачному пространству.",
     ["Soul_(2020_film)"], "Душа_(мультфильм,_2020)"),
    # ---------------- DreamWorks ----------------
    ("shrek", "Шрек", ["Shrek"], "Shrek", "Shrek",
     "film", "3d", "US", 2001,
     "DreamWorks Animation", "easy",
     "Зелёный огр с бочкообразным носом сидит в болоте "
     "рядом с осликом.",
     "Принцесса в башне за высокими стенами замка, "
     "вокруг зелёный дракон.",
     ["Shrek"], "Шрек"),
    ("madagascar", "Мадагаскар", ["Madagascar"],
     "Madagascar", "Madagascar",
     "film", "3d", "US", 2005,
     "DreamWorks Animation", "easy",
     "Зебра в полоску, лев и жираф едут в ящике для "
     "транспортировки животных.",
     "Пингвины выстраиваются в очередь на берегу у "
     "океана.",
     ["Madagascar_(film)"], "Мадагаскар_(мультфильм,_2005)"),
    ("kung-fu-panda", "Кунг-фу Панда", ["Kung Fu Panda"],
     "Kung Fu Panda", "Kung Fu Panda",
     "film", "3d", "US", 2008,
     "DreamWorks Animation", "easy",
     "Большая круглая панда в воинской повязке держит "
     "палочки для еды как мечи.",
     "Тигр-кунг-фуист в стойке на крыше чайной.",
     ["Kung_Fu_Panda_(film)"], "Кунг-фу_Панда_(мультфильм)"),
    ("how-to-train-your-dragon",
     "Как приручить дракона", ["How to Train Your Dragon"],
     "How to Train Your Dragon", "How to Train Your Dragon",
     "film", "3d", "US", 2010,
     "DreamWorks Animation", "medium",
     "Мальчик-викинг с косичками и Беззубик — чёрный "
     "дракон — летят над морем.",
     "Дракон с зелёными глазами светится и выдыхает "
     "огонь над деревней.",
     ["How_to_Train_Your_Dragon_(2010_film)"],
     "Как_приручить_дракона_(мультфильм,_2010)"),
    ("shark-tale", "Месть Зубастика",
     ["Shark Tale", "Месть акулы"], "Shark Tale",
     "Shark Tale",
     "film", "3d", "US", 2004,
     "DreamWorks Animation", "medium",
     "Маленькая серая рыбка-повар в поварском колпаке "
     "подаёт блюдо из водорослей.",
     "Акула-гангстер в шляпе с сигарой стоит у входа "
     "в ресторан.",
     ["Shark_Tale"], "Месть_Зубастика"),
    ("over-the-hedge", "Бунт на ферме",
     ["Over the Hedge"], "Over the Hedge", "Over the Hedge",
     "film", "3d", "US", 2007,
     "DreamWorks Animation", "medium",
     "Ёж, черепаха и енот сидят на грядке перед высокой "
     "изгородью из кустов.",
     "Белка с пушистым хвостом прячется за пнём дерева "
     "рядом с енотом.",
     ["Over_the_Hedge"], "Бунт_на_ферме"),
    ("puss-in-boots", "Кот в сапогах",
     ["Puss in Boots"], "Puss in Boots", "Puss in Boots",
     "film", "3d", "US", 2011,
     "DreamWorks Animation", "medium",
     "Рыжий кот в шляпе с пером и сапогах сидит на "
     "подоконнике с мечом.",
     "Кот в больших сапогах идёт по крыше вдоль жёлтого "
     "луны.",
     ["Puss_in_Boots_(2011_film)"], "Кот_в_сапогах_(мультфильм,_2011)"),
    ("road-to-el-dorado", "Дорога на Эльдорадо",
     ["The Road to El Dorado"], "The Road to El Dorado",
     "The Road to El Dorado",
     "film", "3d", "US", 2000,
     "DreamWorks Animation", "hard",
     "Два авантюриста в сомбреро плывут на плоту по "
     "реке в джунглях.",
     "Золотой город с пирамидами и статуями из "
     "самоцветов на фоне заката.",
     ["The_Road_to_El_Dorado"], "Дорога_на_Эльдорадо"),
    ("prince-of-egypt", "Принц Египта",
     ["The Prince of Egypt"], "The Prince of Egypt",
     "The Prince of Egypt",
     "film", "3d", "US", 1998,
     "DreamWorks Animation", "medium",
     "Маленький фараон в короне и пышном одеянии стоит "
     "на троне из слоновой кости.",
     "Река с текущей водой разделяется, открывая "
     "сухое дно и колонны храма.",
     ["The_Prince_of_Egypt"], "Принц_Египта_(мультфильм)"),
    # ---------------- Анимационные сериалы ----------------
    ("spongebob", "Губка Боб Квадратные Штаны",
     ["SpongeBob SquarePants", "Спанч Боб"],
     "SpongeBob SquarePants", "SpongeBob SquarePants",
     "series", "2d", "US", 1999,
     "Nickelodeon Animation Studio", "easy",
     "Жёлтый квадратный персонаж с круглым носом "
     "вытягивает воск из мела.",
     "Краб в белом колпаке повара держит сковороду с "
     "крабсбургерами на кухне.",
     ["SpongeBob_SquarePants"], "Губка_Боб_Квадратные_Штаны"),
    ("adventure-time", "Время приключений",
     ["Adventure Time"], "Adventure Time", "Adventure Time",
     "series", "2d", "US", 2010,
     "Cartoon Network Studios", "medium",
     "Мальчик с белыми волосами и шляпой лежит на траве "
     "рядом с розовым псом.",
     "Принцесса с пышными розовыми волосами сидит на "
     "земляном холме с короной.",
     ["Adventure_Time"], "Время_приключений_(мультсериал)"),
    ("rick-and-morty", "Рик и Морти",
     ["Rick and Morty"], "Rick and Morty", "Rick and Morty",
     "series", "2d", "US", 2013,
     "Adult Swim", "easy",
     "Маленький мальчик с причёской в штопор и старик "
     "в белом халате сидят в гараже.",
     "Портал-воронка из зелёного света открывается в "
     "комнате.",
     ["Rick_and_Morty"], "Рик_и_Морти"),
    ("family-guy", "Гриффины", ["Family Guy"], "Family Guy",
     "Family Guy",
     "series", "2d", "US", 1999,
     "Fox Animation", "medium",
     "Толстый мужчина в очках и зелёном свитере сидит "
     "в кресле у телевизора.",
     "Рыжеволосая женщина в красном платье танцует на "
     "веранде дома.",
     ["Family_Guy"], "Гриффины"),
    ("futurama", "Футурама", ["Futurama"], "Futurama",
     "Futurama",
     "series", "2d", "US", 1999,
     "Fox Animation", "medium",
     "Повар-робот с одной рукой и antenna-антенной "
     "раздаёт еду.",
     "Человек со сломанной трубкой для курения и "
     "заплывшим лицом сидит за столом.",
     ["Futurama"], "Футурама"),
    ("south-park", "Южный парк", ["South Park"], "South Park",
     "South Park",
     "series", "other", "US", 1997,
     "Comedy Central", "easy",
     "Два мальчика — один в красной куртке, другой в "
     "синем капюшоне — идут по заснеженной улице "
     "маленького городка.",
     "Городок с вывеской и снежными горками на фоне "
     "гор.",
     ["South_Park"], "Южный_парк_(мультсериал)"),
    ("simpsons", "Симпсоны", ["The Simpsons"], "The Simpsons",
     "The Simpsons",
     "series", "2d", "US", 1989,
     "Gracie Films", "easy",
     "Семья жёлтого цвета сидит на диване у телевизора "
     "в гостиной.",
     "Мальчик в красной футболке и с белыми волосами "
     "делает что-то на доске.",
     ["The_Simpsons"], "Симпсоны"),
    ("mlp-fiendship", "Мой маленький пони: Дружба — это "
     "волшебство",
     ["My Little Pony: Friendship Is Magic"],
     "My Little Pony: Friendship Is Magic",
     "My Little Pony: Friendship Is Magic",
     "series", "2d", "US", 2010,
     "Hasbro Studios", "medium",
     "Розовая единорожья кобыла с радужной гривой "
     "стоит на лугу.",
     "Зелёный дракончик с фиолетовыми крыльями летит "
     "над замком.",
     ["My_Little_Pony:_Friendship_Is_Magic"],
     "Мой_маленький_пони:_Дружба_—_это_волшебство"),
    ("phineas-and-ferb", "Финес и Ферб",
     ["Phineas and Ferb"], "Phineas and Ferb",
     "Phineas and Ferb",
     "series", "2d", "US", 2007,
     "Disney Television Animation", "medium",
     "Мальчик с треугольной шапкой и его сводный брат "
     "в зелёном пиджаке строят что-то в саду.",
     "Соседская собака в полосатую полоску сидит на "
     "заборе и смотрит на детей.",
     ["Phineas_and_Ferb"], "Финес_и_Ферб"),
    ("amazing-world-of-gumball",
     "Удивительный мир Гамбола",
     ["The Amazing World of Gumball"],
     "The Amazing World of Gumball",
     "The Amazing World of Gumball",
     "series", "2d", "US", 2010,
     "Cartoon Network Studios", "hard",
     "Синий кот в красном свитере с домиками на "
     "кнопках сидит у окна.",
     "Розовый кролик в фиолетовой кофте стоит рядом "
     "с братом за столом.",
     ["The_Amazing_World_of_Gumball"],
     "Удивительный_мир_Гамбола"),
    # ---------------- Советская/российская ----------------
    ("nu-pogodi", "Ну, погоди!", ["Nu, pogodi!"],
     "Nu, pogodi!", "Ну, погоди!",
     "series", "2d", "RU", 1969,
     "Союзмультфильм", "easy",
     "Волк в клетчатой рубашке и шапке-ушанке крадётся "
     "за зайцем по снегу.",
     "Заяц в свитере едет на самокате по весенней "
     "аллее.",
     ["Nu,_pogodi!"], "Ну,_погоди!"),
    ("crocodile-gena", "Крокодил Гена и его друзья",
     ["Crocodile Gena and His Friends"],
     "Крокодил Гена и его друзья", "Крокодил Гена "
     "и его друзья",
     "film", "2d", "RU", 1969,
     "Союзмультфильм", "medium",
     "Зелёный крокодил в клетчатой рубашке играет на "
     "гармони и поёт.",
     "Человек с галстуком-бабочкой и шляпой в цилиндре "
     "держит зонт у реки.",
     ["Крокодил_Гена_и_его_друзья"], "Крокодил_Гена"),
    ("tryam-zdravstvuyte", "Трям! Здравствуйте!",
     ["Tryam! Zdravstvuyte!"], "Трям! Здравствуйте!",
     "Трям! Здравствуйте!",
     "film", "2d", "RU", 1965,
     "Союзмультфильм", "hard",
     "Мальчик в шапке-ушанке с красным шарфом стоит "
     "рядом с белым медвежонком на льдине.",
     "Тюлень с усами-антеннами плывёт рядом с пингвином "
     "в красном шарфе.",
     ["Трям!_Здравствуйте!"], "Трям!_Здравствуйте"),
    ("kot-leopold", "Кот Леопольд",
     ["Cat Leopold"], "Кот Леопольд", "Кот Леопольд",
     "film", "2d", "RU", 1975,
     "Союзмультфильм", "medium",
     "Серый кот в очках и галстуке сидит в кресле с "
     "книгой, рядом — белый мышонок.",
     "Кот в полосатой рубашке машет лапой из окна "
     "комнаты с книжными полками.",
     ["Кот_Леопольд"], "Кот_Леопольд_(мультфильм)"),
    ("troe-iz-prostokvashino", "Трое из Простоквашино",
     ["The Three from Prostokvashino"],
     "Трое из Простоквашино",
     "Трое из Простоквашино",
     "film", "2d", "RU", 1978,
     "Союзмультфильм", "medium",
     "Пёс Шарик с повязкой на глазу сидит на веранде "
     "деревенского дома.",
     "Кот Матроскин с усами сидит за столом с миской, "
     "рядом ребёнок в тельняшке.",
     ["Трое_из_Простоквашино"], "Трое_из_Простоквашино_(мультфильм)"),
    ("masha-and-the-bear", "Маша и Медведь",
     ["Masha and the Bear"], "Маша и Медведь",
     "Маша и Медведь",
     "series", "3d", "RU", 2007,
     "Animaccord", "easy",
     "Девочка в розовом платье и платке кормит медведя "
     "из ложки кашей.",
     "Медведь в свитере в ёлочных игрушках танцует "
     "вокруг новогодней ёлки.",
     ["Masha_and_the_Bear"], "Маша_и_Медведь"),
    ("fixies", "Фиксики", ["Fixies"], "Фиксики", "Фиксики",
     "series", "3d", "RU", 2010,
     "Rosnano", "medium",
     "Маленький жук-фиксик с гаечным ключом чинит "
     "шестерёнку внутри часов.",
     "Девочка с косичками заглядывает в раскрытые "
     "часы на стене.",
     ["Фиксики_(мультсериал)"], "Фиксики"),
    ("smeshariki", "Смешарики", ["Smeshariki"],
     "Смешарики", "Смешарики",
     "series", "2d", "RU", 2003,
     "Piksar", "easy",
     "Круглый синий ёжик с ушами стоит рядом с "
     "фиолетовым бараном у дерева.",
     "Коричневый медвежонок-кубик едет на велосипеде "
     "по поляне.",
     ["Смешарики"], "Смешарики_(мультсериал)"),
    ("luntik", "Лунтик", ["Luntik"], "Лунтик", "Лунтик",
     "series", "3d", "RU", 2016,
     "Studio 2000", "medium",
     "Маленький пушистый фиолетовый зверёк с "
     "большими ушами сидит в траве.",
     "Фиолетовый зверёк держит жёлтый цветок и "
     "смотрит на него.",
     ["Лунтик_(мультсериал)"], "Лунтик"),
    ("barboshki", "Барбоскины", ["The Barboskini"],
     "Барбоскины", "Барбоскины",
     "series", "3d", "RU", 2016,
     "Yellow, Black and White", "medium",
     "Девочка-подросток с фиолетовыми волосами "
     "сидит за компьютером в комнате.",
     "Мальчик в очках и свитер с геймерским принтом "
     "играет на приставке.",
     ["Барбоскины_(мультсериал)"], "Барбоскины"),
    ("belka-i-strelka", "Белка и Стрелка",
     ["Belka and Strelka"], "Белка и Стрелка",
     "Белка и Стрелка",
     "series", "3d", "RU", 2010,
     "Союзмультфильм", "hard",
     "Белка в космическом шлеме и рыжая собака в "
     "скафандре сидят в капсуле.",
     "Две собаки в скафандрах смотрят в иллюминатор "
     "космического корабля.",
     ["Белка_и_Стрелка_(мультсериал,_2010)"],
     "Белка_и_Стрелка_(мультсериал)"),
    # ---------------- Европа и прочее ----------------
    ("wallace-and-gromit", "Уоллес и Громит: Неверные "
     "штаны",
     ["Wallace & Gromit: The Wrong Trousers",
      "Wallace and Gromit"],
     "Wallace & Gromit: The Wrong Trousers",
     "Wallace & Gromit: The Wrong Trousers",
     "film", "stop_motion", "GB", 1993,
     "Aardman Animations", "hard",
     "Изобретатель в свитере и клетчатой рубашке с пёсом "
     "в вязаном шарфе сидят за столом.",
     "Пёс в полосатых штанах стоит на крыше поезда, "
     "вокруг поля английской деревни.",
     ["Wallace_&_Gromit:_The_Wrong_Trousers",
      "Wallace_and_Gromit"], "Уоллес_и_Громит"),
    ("chicken-run", "Куриный побег", ["Chicken Run"],
     "Chicken Run", "Chicken Run",
     "film", "stop_motion", "GB", 2000,
     "Aardman Animations / DreamWorks", "medium",
     "Курица в клетчатой куртке и шляпе бежит через "
     "фермерский двор.",
     "Курятник с разбитым забором и курами внутри, "
     "на фоне горы сыра.",
     ["Chicken_Run"], "Куриный_побег"),
    ("shaun-the-sheep", "Овечка Шон", ["Shaun the Sheep "
     "Movie", "Shaun the Sheep"], "Shaun the Sheep Movie",
     "Shaun the Sheep Movie",
     "film", "stop_motion", "GB", 2015,
     "Aardman Animations", "medium",
     "Белая овца в красной куртке сидит за столом с "
     "хозяином-фермером.",
     "Овца в шляпе стоит на заборе рядом с дрессированным "
     "пуделем.",
     ["Shaun_the_Sheep_Movie"], "Овечка_Шон"),
    ("asterix-gaulois", "Астерикс и Обеликс",
     ["Asterix the Gaul", "Astérix le Gaulois"],
     "Astérix le Gaulois", "Astérix le Gaulois",
     "film", "2d", "FR", 1967,
     "Dov FilmStudio", "hard",
     "Маленький воин в крылатом шлеме и огромный "
     "дружинник с менгиром на спине идут по лесу.",
     "Деревня из деревянных домиков с круглыми крышами "
     "на холме.",
     ["Astérix_le_Gaulois", "Asterix_the_Gaul"],
     "Астерикс_и_Обеликс_(мультфильм,_1967)"),
    ("lego-movie", "Лего. Фильм", ["The Lego Movie"],
     "The Lego Movie", "The Lego Movie",
     "film", "3d", "DK", 2014,
     "Warner Animation Group / Village Roadshow", "easy",
     "Кирпичик-минифигурка с круглой головой в "
     "костюме строителя стоит в городе из кубиков.",
     "Минифигурка с гитарой и блестящим костюмом "
     "выступает на сцене из кубиков.",
     ["The_Lego_Movie"], "Лего._Фильм"),
    ("ivan-tsarevich", "Иван Царевич и Серый Волк",
     ["Ivan Tsarevich and the Grey Wolf"],
     "Иван Царевич и Серый Волк",
     "Иван Царевич и Серый Волк",
     "film", "3d", "RU", 2011,
     "Мельница", "medium",
     "Молодой царь в шапке с камнями и кафтане держит "
     "лук на коне.",
     "Серый волк с добрыми глазами бежит по лесной "
     "тропе рядом с девушкой в кокошнике.",
     ["Иван_Царевич_и_Серый_Волк"], "Иван_Царевич_и_Серый_Волк"),
]


def stable_id(work_key: str, frame_key: str) -> str:
    h = hashlib.sha256(
        f"{cf.normalize(work_key)}|{cf.normalize(frame_key)}"
        .encode("utf-8")).hexdigest()
    return "cf_" + h[:16]


def _category(kind: str, tech: str) -> str:
    return f"{KIND_CAT[kind]} · {TECH_RU[tech]}"


def _scene(kind: str, year: int) -> str:
    return f"Кадр из {_SCENE_KIND[kind]} · {year}"


def _explanation(kind: str, year: int, studio: str) -> str:
    return (f"{KIND_CAT[kind]} {year} г., {studio} — не-аниме "
            "анимация.")


def _source_refs(slugs: list[str], ru_slug: str) -> list[str]:
    refs = [f"wikipedia:en:{s}" for s in slugs]
    if ru_slug:
        refs.append(f"wikipedia:ru:{ru_slug}")
    return refs


def build_entries() -> list[dict]:
    out: list[dict] = []
    for w in WORKS:
        (key, answer, acc, title_en, orig, kind, tech, country,
         year, studio, diff, f1, f2, slugs, *rest) = w
        ru_slug = rest[0] if rest else ""
        for idx, shot in enumerate((f1, f2), start=1):
            asset_id = f"cf_art_{key}_{idx - 1}"
            out.append({
                "id": stable_id(key, f"frame{idx}"),
                "work_id": key,
                "answer": answer,
                "accepted": [answer] + list(acc),
                "scene": _scene(kind, year),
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
                "category": _category(kind, tech),
                "non_anime": True,
                "source_refs": _source_refs(slugs, ru_slug),
                "explanation": _explanation(kind, year, studio),
                "enabled": True,
                "media_status": "fixture_ready",
                "asset": {"asset_id": asset_id,
                          "kind": "fixture_png"},
                "media": {"frame": asset_id},
            })
    return out


def _fixture_png(seed: str) -> bytes:
    """Детерминированный проектный placeholder-кадр.

    320×180 PNG: градиентный фон + фигуры, цвет/раскладка —
    от sha256(seed). Честно помечен как fixture в manifest —
    НЕ реальный кадр произведения."""
    from PIL import Image, ImageDraw
    h = hashlib.sha256(f"cf-fixture|{seed}".encode()).digest()
    wpx, hpx = 320, 180
    r0, g0, b0 = h[0], h[1] % 200 + 30, h[2]
    img = Image.new("RGB", (wpx, hpx))
    draw = ImageDraw.Draw(img)
    # градиентный фон 4-пиксельными полосами
    for y in range(hpx):
        t = y / hpx
        row = tuple(int(c * (1 - t) + d * t)
                    for c, d in ((r0, 20), (g0, 30), (b0, 60)))
        for x in range(0, wpx, 4):
            draw.rectangle([x, y, min(x + 4, wpx), y + 1],
                           fill=row)
    # несколько детерминированных фигур — «абстрактный кадр»
    for i in range(3 + h[3] % 3):
        b1, b2, b3 = (h[(4 + i * 7) % 32], h[(5 + i * 7) % 32],
                      h[(6 + i * 7) % 32])
        cx = 30 + (b1 % (wpx - 60))
        cy = 25 + (b2 % (hpx - 50))
        rad = 12 + b3 % 34
        col = (255 - r0, 255 - g0, min(255, b0 + 60))
        draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad],
                     fill=col)
    # «горизонт» — полоса внизу
    draw.rectangle([0, hpx - 24, wpx, hpx],
                   fill=(max(0, r0 - 60), max(0, g0 - 60),
                         max(0, b0 - 20)))
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def main() -> int:
    entries = build_entries()
    catalog = {
        "schema_version": 1,
        "content_version": CONTENT_VERSION,
        "game": "cartoon_frame",
        "locale": "ru",
        "media_policy": "fail_closed_pending",
        "source_note": (
            "Metadata-only staging catalog + project fixture "
            "frames. Реальные кадры НЕ загружены — fixture-"
            "изображения являются placeholder'ами для "
            "прогона механики; лицензионные кадры добавятся "
            "как media_status='licensed_frame' после "
            "подтверждения прав."),
        "entries": entries,
    }
    errors = cf.validate_catalog(catalog)
    if errors:
        print("CATALOG VALIDATION ERRORS:")
        for er in errors[:50]:
            print(" -", er)
        return 1

    # ---- fixture media ----
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    files: dict[str, bytes] = {}
    rights: dict[str, dict[str, str]] = {}
    for e in entries:
        aid = e["asset"]["asset_id"]
        files[aid] = _fixture_png(e["id"])
        rights[aid] = {
            "mime": "image/png",
            "source": "project-original fixture generator "
                      "(tools/build_cartoon_frame_catalog.py)",
            "license": "project-original placeholder — "
                       "NOT the actual film frame",
            "owner": "r!z3 events",
        }
    # shot_index хранится в записи? у нас его нет — используем id
    built = event_media.build_manifest("cartoon_frame", files,
                                       rights)
    manifest = built["manifest"]
    written = 0
    for aid, meta in manifest["assets"].items():
        fname = meta["file"]
        out = MEDIA_DIR / fname
        if not out.exists():
            out.write_bytes(files[aid])
            written += 1
    MANIFEST_PATH.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")

    CATALOG_PATH.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    works = {e["work_id"] for e in entries}
    print(f"catalog: {len(entries)} entries, {len(works)} works")
    print(f"media: {len(manifest['assets'])} assets "
          f"({written} new files) -> {MEDIA_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
