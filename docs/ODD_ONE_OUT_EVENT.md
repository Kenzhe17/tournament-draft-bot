# odd_one_out — «Лишний элемент» (Devin Session 14)

Автономный модуль игры для спонтанных событий r!z3. **Не подключён**
к общему движку: Foundation contract (`EVENT_EXTENSION_CONTRACT.md`)
на момент работы не опубликован — ветка `feat/events-expansion-foundation`
существует, но не содержит контракта и handoff SHA. Все изменения
изолированы в новых файлах; shared engine/schema/infra не тронуты.

## Механика

- 25 секунд, чат-ответы, неограниченные попытки до дедлайна,
  первый правильный побеждает (как `history_kz`: `answer_mode: chat`).
- Публично: критерий сравнения + 4–5 перемешанных объектов
  (текст или emoji). Ответ — название объекта или его номер
  (номер принимается только при `numbered: true`, соответствие
  номер→объект хранится в `config.items`/`answer_position`).
- Slowmode 5 c — по существующему механизму чата (как history_kz).
- Награды — штатный pipeline (coins/XP/REP/item), ровно один
  победитель; нет победителя → штатный no-winner результат.

## Файлы

| Файл | Назначение |
|---|---|
| `services/odd_one_out.py` | Валидация каталога, `make_config` (shuffle + mapping), `correct()` (чистый evaluator), `public_payload`, `active_text`/`final_text` |
| `content/events/odd_one_out.json` | Каталог: 238 проверенных заданий (own-authored, license: proprietary) |
| `tests/test_odd_one_out.py` | 23 unit-теста: каталог, нормализация, shuffle, ответы, emoji, UI-снапшоты |
| `tools/build_odd_one_out_catalog.py` | Генератор каталога из исходных данных (для правок) |

## Каталог

- 238 записей `ooo_0001`–`ooo_0238`, `enabled: true`.
- Категории: science 50, language 35, logic 52, geography 48,
  games 35, everyday 18. Сложности: easy 86, medium 90, hard 62.
- Emoji-заданий: 25 (items — emoji, accepted включает emoji +
  проверенный текстовый алиас-название).
- Каждая запись: `id, category, difficulty, criterion, items[4..5],
  answer_index, answer, accepted[], explanation, numbered,
  enabled, source, source_refs, license`.
- Ответы нормализуются (NFC, casefold, ё→е, только буквы/цифры/
  пробелы); emoji/символы — raw-сравнение без U+FE0F. Никакого
  fuzzy/substring matching.
- Валидатор отклоняет: дубликаты id/вопросов/объектов/алиасов,
  алиас, совпадающий с другим объектом, критерий, содержащий ответ,
  числовой объект/алиас, конфликтующий с номером позиции при
  `numbered: true`, отсутствующее explanation/source.

## Требуемая интеграция (после Foundation SHA)

1. Зарегистрировать `odd_one_out` в едином реестре игр
   (GameSpec: `kind`/`input_mode` = chat_answer, `duration` = 25,
   `slowmode` = 5 s, category «Логика»). Маппинг на существующий
   chat_answer пайплайн — как у `history_kz`.
2. `make_config(entry, rng)` → config; `correct(config, text)` →
   bool для каждого входящего сообщения (серверная проверка,
   игнор ботов/чужих каналов/late edits — на стороне engine).
3. Публичная карточка: `active_text()` → criterion + `items_text()`
   (нумерация только если `numbered`); `final_text()` → answer +
   explanation + фактический статус награды.
4. Каталог: bundled `content/events/odd_one_out.json` +
   PG-копия через `event_content_store` по общему контракту
   (идемпотентный импорт, no-repeat/reservation, feature gate —
   **тип выключен по умолчанию** до rollout).
5. Settings: веса/disabled/категории/сложность — через общий
   settings registry; JSONB hotfix не дублировать.
6. Owner-only ручной запуск (`forcedrop`/autocomplete) — по
   общему лимиту 25 choices: `odd_one_out` добавляется в
   autocomplete-список, старые ID сохраняются.

## Тесты

```
python -m pytest tests/test_odd_one_out.py -x -q   # 23 passed
```

Полный suite/PG/CI не прогонялись: интеграция с engine отсутствует
(foundation не готов), PG-зависимостей у модуля нет по дизайну.

## Источники и права

Все 238 заданий — оригинальные формулировки (general knowledge),
`source: "own-authored"`, `license: "proprietary"`. Медиа-ассетов
нет — игра текстовая/emoji, внешние изображения не используются.

## Known limitations / blockers

- **Foundation contract отсутствует**: SHA не утверждён, PR в
  foundation/integration ветку будет подготовлен после появления
  контракта. До этого — только автономный модуль.
- Семантическая однозначность «лишнего» проверена авторски;
  автоматической проверки «второй правильный ответ» нет —
  рекомендован content-аудит (Session 25) перед включением.
- `numbered=False` задания (числовые наборы) не принимают ответы
  по номеру — номер не отображается.
