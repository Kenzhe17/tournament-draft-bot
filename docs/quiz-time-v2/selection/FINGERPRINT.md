# Question Fingerprint Specification — `qt2-fp/2` (Agent 09, hardened)

## Цель

Стабильная идентичность *показываемого контента* вопроса для
history/dedup (anti-repeat identity). Отделена от content/revision
integrity: fingerprint отвечает на вопрос «игрок уже видел ЭТОТ
вопрос?» — а не «идентичен ли IR байт-в-байт».

## Версии и activation policy

- `qt2-fp/2` — активная (`FINGERPRINT_VERSION`). Все новые
  reservations/history/registry пишут её.
- `qt2-fp/1` — legacy, сохранена как `fingerprint_question_v1()`
  ТОЛЬКО для audit/backfill mapping. v1 включала нормализованный
  AnswerSpec и casefold; v2 её supersedes. Новые записи v1 не
  создаются; история под v1 не блокирует v2-кандидатов
  (versioned contour — см. MIGRATION_RECOVERY.md).

**Activation policy (final review)**: `qt2-fp/2` активируется
ТОЛЬКО вместе с runtime wiring — до него ни один live-путь не
вызывает selection store, значит activation = первый реальный
reserve/confirm. До wiring сохраняется только unit/PG верификация.
Никакого dual-write или shadow-режима fingerprint не вводится:
v2 — единственная версия для новых записей; v1-история остаётся
read-only audit. Cross-version dedup (`qt2-fp/1`→`qt2-fp/2`
backfill) — отдельное versioned-решение Agent 00, не часть этой
ветки.

## Оставшиеся identity-неоднозначности (задокументировано)

- **Одинаковый текст вопроса, разная семантика**: два вопроса с
  идентичными phases, но разными `AnswerSpec` (напр. разные
  composite/choices/numeric semantics) имеют ОДИНАКОВЫЙ
  anti-repeat fingerprint — осознанный merge (answers не входят
  в identity). Если семантика ответов должна различать
  «историю», это потребует отдельного content-hash контура —
  выходит за scope anti-repeat.
- **Missing media digests**: без `AssetManifestEntry.sha256`
  fallback `{"a": asset_key, "q": question_key}` source-bound —
  стабилен между ревизиями одного пакета, но reimport в ДРУГОЙ
  пакет даёт новый fingerprint (false-split, консервативно).
  Никогда false-merge.
- **Scenario atoms**: raw markup siq4-сценариев не входит;
  два сценария с идентичными rendered phases склеиваются —
  редкий false-merge, задокументирован.
- **Case**: v2 сохраняет регистр — вопросы, различающиеся
  только capitalisation, считаются разными (консервативно).

## `qt2-fp/2` алгоритм (`fingerprint_question`)

sha256 от canonical JSON:

```json
{"v": "qt2-fp/2",
 "q": [ {"k": "question", "items": [...]},
        {"k": "answer",   "items": [...]},
        {"k": "explanation", "items": [...]} ]}
```

### Что ВХОДИТ (presented content)

- Все `QuestionIR.phases` в каноническом порядке
  (`PHASE_ORDER`); внутри фазы — исходный порядок items.
- Item-level: `kind`, текст (`normalize_text`), media content
  digest, `duration_ms`, `placement`, `wait_for_finish`,
  канонизированный `parallel_group`, `options`.
- `phase.options`/`phase.extra` НЕ входят (несемантичные поля).

### Что НЕ ВХОДИТ (P1 identity continuity)

- **`AnswerSpec` целиком** — kind, aliases (состав и порядок),
  composite, choices, numeric, case_sensitive. Безобидное
  редактирование алиасов (добавление/удаление/переупорядочивание)
  и Smart Answers recompilation НЕ сбрасывают history — игроку
  показывается тот же вопрос. Два вопроса, различающиеся ТОЛЬКО
  answers, — одна anti-repeat identity (осознанно).
- `question_key`, `ordinal`, `cost`, `authors`, `sources`,
  `comments`, `showman_comments`, `round_name`, `theme_name`,
  `status`, `diagnostics`, `scenario_atoms`, метаданные ревизии.

### Нормализация текста (v2)

`unicodedata.normalize("NFKC")` + whitespace collapse. **Case
PRESERVED** — v1 делала casefold; v2 не склеивает вопросы,
различающиеся только регистром (консервативно: false-split лучше
false-merge). Опечатки не склеиваются — никакого fuzzy/AI dedupe.

### Media

- С `AssetManifestEntry.sha256` → content-addressed `{"d": sha256}`:
  одинаковые байты = одинаковая identity независимо от
  asset_key/имени/пакета.
- Без sha256 → source-bound fallback `{"a": asset_key,
  "q": question_key}`: question_key содержит package_key, поэтому
  fallback НЕ может коллидировать между unrelated packs; стабилен
  между ревизиями одного пакета. Документированный false-split
  при reimport в другой пакет — никогда false-merge.
- Порядок media значим; media-only вопросы различаются по
  контенту; наличие/отсутствие media меняет fingerprint.

### Parallel groups

Метки `parallel_group` канонизируются ПО СТРУКТУРЕ внутри фазы:
уникальные метки → `__pg0, __pg1, …` по порядку первого вхождения.
Переименование label'ов в reimport не меняет fingerprint; иное
структурное группирование — меняет.

## Source identity vs content identity

- `question_fingerprint` = anti-repeat identity (ключ
  history/dedup/reservation blocking).
- `source_identity` = `{package_key, question_key, ordinal,
  round_name, theme_name, pack_id, revision_id}` — диагностический
  контекст рядом, НЕ участвует в equality.

## Exact vs near-duplicate — ограничения

- Exact: идентичный presented content (см. выше).
- Near-duplicate НЕ сливаются: отличия в тексте/медиа/порядке/
  explanation, регистре.
- Сознательный merge: alias-only различия, case_sensitive флаг,
  answer kind, метаданные, comment/showman текст, scenario_atoms
  raw markup (две siq4-сценария с одинаковыми фазами склеятся —
  редкий кейс, false-merge принят осознанно и задокументирован).
- Reimport в другой пакет БЕЗ sha256 у media → false-split
  (новый fingerprint) — консервативно, не блокирует.
