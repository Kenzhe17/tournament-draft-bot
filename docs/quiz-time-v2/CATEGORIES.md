# Quiz Time V2 — Category & Collection Selection

Вопрос-уровневая классификация + тематические запуски `/quiz start`.
Только V2; V1 при указании категорий — явная ошибка (fail closed).

## Категории

`anime` Аниме/манхва · `memes` Мемы и интернет · `games` Игры ·
`mobile` Мобильные игры · `music` Музыка · `kz` Казахстан и СНГ ·
`kpop` K-pop · `doramas` Дорамы и корейские сериалы ·
`movies` Фильмы и мультфильмы.

Классификатор `services/quiz_categories.py`: pack tags > theme/round >
текст вопроса; вопрос может иметь несколько категорий, `primary` —
сильнейший сигнал. Это НЕ pack-tags: фильтр применяется к каждому
вопросу после topic-фильтра, до admission.

## Discord

```
/quiz start packs=approved categories=anime count=30
/quiz start categories=anime,memes      # смешанная — балансировка
/quiz start collections=Аниме           # review-коллекция
/quiz categories                        # доступные количества
```

- `categories` — autocomplete с количеством вопросов в approved-
  библиоте (классификация последних V2-ревизий, кэш 120с).
- `collections` — имена review-коллекций Control Center; matching по
  нормализованному тексту вопроса. Пустая/отсутствующая коллекция →
  `PreflightFailed(collection_pool_empty)` — без silent fallback.
- Пустой пул категории → стандартный `empty_playable_plan` с
  диагностикой — подстановки из других категорий НЕТ.
- `packs=` сохранён — pack-based запуск без изменений.

## Балансировка

`selection/core.select(..., balance_groups=True)` при >1 категории:
round-robin по перемешанным внутри групп очередям — большие категории
не доминируют. Group = primary/первый совпавший slug категории.
Random-режим, seeded воспроизводимость, 30-day history, reservations,
cross-pack fingerprint dedup — без изменений.

## Что НЕ менялось

WM-2 answer contract, scoring, AutoMod, session lifecycle, V1 engine.
Smart Answers OFF.

## Mutual exclusion

Тематические запуски подчиняются guild-wide exclusion Quiz Time ×
spontaneous events (`docs/quiz-time-v2/EXCLUSION.md`): активное
событие → `/quiz start` отклоняется ephemeral; квиз (любой,
включая categories/collections) блокирует события на всём
жизненном цикле. Проверка — в `create_session_tx`, покрывает
selection-tx путь.

## Тестовый subset

`qt2_test_subset.py` → `qt2-curate/test_subset.json`: 105 вопросов
(anime 40, memes 20, games 20, music 15, kz 10), playable+media,
fingerprint-dedup, 121 уникальный media-файл, **38.6 MB originals**
(~46 MB с prepared-оценкой). Для prod volume (~66 MB free) — впритык;
импорт только после расширения volume или уменьшения subset.

Selective import executor НЕ реализован — `/api/quiz-review/
import-plan` считает storage для выбранных вопросов; фактический
импорт требует owner approval + deploy.
