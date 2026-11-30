# word_chain_ru.json — источники и лицензия

## Источник

- Набор данных: OpenRussian Russian Dictionary Data
- Репозиторий: <https://github.com/Badestrand/russian-dictionary>
- Файл: `nouns.csv`
- Зафиксированный коммит: `50e210c4803237779cb562bc1abcea529066031c`
- Сайт проекта: <https://en.openrussian.org/>

## Лицензия

Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0).
Полный текст лицензии: <https://creativecommons.org/licenses/by-sa/4.0/legalcode>

## Атрибуция

OpenRussian.org dictionary data, Badestrand/russian-dictionary
(fork of jenh/russian-dictionary), CC BY-SA 4.0.

## Отбор

Каталог `word_chain_ru.json` — производная выборка: существительные в
именительном падеже единственного числа, нормализованные `ё → е`,
частотный порядок исходного `nouns.csv`, 5000 записей. Из выборки
исключены грубая нецензурная лексика, секс/проституция, наркотики,
терроризм/нацизм, самоубийство и откровенно маргинальные значения
(точный список — `BLOCKED_WORDS` в `tools/build_word_chain_catalog.py`).
Сложность назначена по частотному рангу; категории — эвристика по
английским глоссам, fallback — «Нейтральные существительные».

Генератор: `tools/build_word_chain_catalog.py`.
