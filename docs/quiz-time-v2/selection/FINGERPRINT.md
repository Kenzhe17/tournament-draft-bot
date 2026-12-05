# Question Fingerprint Specification — `qt2-fp/1` (Agent 09)

## Цель

Стабильная идентичность *содержимого* вопроса для history/dedup:
один и тот же фактический вопрос, переимпортированный в другом пакете
или под другой revision, получает один fingerprint; разные вопросы —
разные. Консервативно: лучше false-split (вопрос считается новым),
чем false-merge (два разных вопроса считаются одним → несправедливый
блок history).

## Версия

`FINGERPRINT_VERSION = "qt2-fp/1"`. Версия — часть ключа
`(guild_id, fingerprint_version, fingerprint)` во всех таблицах.
Смена спеки = новая версия; старые записи НЕ переписываются —
backfill/mapping описан в `MIGRATION_RECOVERY.md`.

## Алгоритм (`fingerprint_question`)

sha256 от canonical JSON:

```json
{
  "v": "qt2-fp/1",
  "q": [ {"kind": "question", "items": [...]},
         {"kind": "answer",   "items": [...]} ,
         {"kind": "explanation", "items": [...]} ],
  "answer": {"kind": "aliases", "aliases": ["..."], "composite": [...]},
  "media": [ {"asset_key": "...", "kind": "image", "sha256": "..."} ]
}
```

### Нормализация текста (`_norm_text`)

- `unicodedata.normalize("NFKC", s)`
- `casefold()`
- collapse всех whitespace в один пробел, `strip()`
- Unicode punctuation/symbols НЕ удаляются (консервативно: разный
  текст = разный fingerprint; опечатки не склеиваются — никакого
  fuzzy dedupe на этом этапе)

### Фазы

Все `QuestionIR.phases` в каноническом порядке
(`PHASE_ORDER` = question, answer, explanation; внутри фазы —
исходный порядок items). Для каждой фазы:

- `kind`;
- `items` — упорядоченно; для каждого item:
  - `TEXT`: `{"t": norm(value)}`;
  - media (`IMAGE/AUDIO/VIDEO/HTML`): `{"m": kind, "a": asset_key,
    "d": <content digest>}` — см. ниже;
  - `duration_ms`, `placement`, `wait_for_finish`,
    `parallel_group` включаются (семантика показа влияет на вопрос);
  - `options`/`extra` НЕ включаются (несемантичные/непредсказуемые
    поля; `extra` может содержать произвольные данные пакета).

### Media content digests

- Источник digest — `AssetManifestEntry.sha256` (sha256
  распакованного оригинала, пишет importer/asset pipeline). НЕ
  `archive_path`/`storage_path`/filename — имена файлов не являются
  идентичностью (переносы/переименования не должны менять fingerprint;
  одинаковое имя у разного контента — недопустимый merge).
- Если `sha256` пуст (старые ревизии, asset не загружен): fallback
  `{"a": asset_key, "d": "", "k": kind}` — asset_key стабилен внутри
  ревизии, но может отличаться между ревизиями одного пакета
  (внимание: это source-bound digest, задокументированное
  ограничение — false-split возможен, false-merge нет).
- Порядок media items значим: reordered media → другой fingerprint
  (изменение порядка показа = другой вопрос).
- **Media-only вопросы** (пустой question-text, только картинка):
  fingerprint определяется digest'ом контента — два вопроса с
  одинаковым текстом но разными картинками → разные fingerprints;
  два media-only с разными картинками → разные. Два вопроса,
  различающиеся ТОЛЬКО отсутствием/наличием media при том же тексте,
  → разные (media-массив входит в хэш).

### Answer semantics

Включаются `answer.kind`, нормализованные `aliases`, `composite`
(упорядоченно), `case_sensitive`. `choices`/`numeric` — через свои
канонические поля (`choices`: id/text/correct; `numeric`:
min/max/step/tolerance/unit). **Правильность ответа не является
единственной идентичностью**: два вопроса с одинаковым правильным
ответом, но разным вопросным текстом → разные fingerprints.
Обратное тоже верно: вопрос, у которого поменялись только
wrong-answers/неигровые метаданные → тот же fingerprint (wrong
answers не входят в IR answer spec для playable aliases — это
сознательно: wrong_answers не влияют на показываемый контент
вопроса; ограничение задокументировано).

НЕ включается: `question_key` (source-bound, не content),
`ordinal`, `cost`, `authors`, `sources`, `comments`,
`showman_comments`, `round_name`, `theme_name`, `status`,
`diagnostics`, `scenario_atoms` (raw markup — консервативно:
siq4/scenario-вопросы fingerprint'ятся по фазам; два разных
scenario, дающих одинаковые фазы, склеятся — осознанное
ограничение false-merge, редкий кейс, задокументирован).

## Source identity vs content identity

- `question_fingerprint` = content identity (выше) — ключ
  history/dedup.
- `source_identity` = `{package_key, question_key, ordinal,
  round_name, theme_name, revision_id, pack_id}` — диагностический
  контекст, хранится рядом, НЕ участвует в equality. Используется
  для "exact vs near-duplicate" отчётности и отладки reimport.

## Exact vs near-duplicate — задокументированные ограничения

- Exact (одинаковый fingerprint): байт-в-байт одинаковый
  нормализованный контент фаз + media digests + answer semantics.
- Near-duplicate (НЕ сливаются): отличается один символ в тексте,
  регистр до casefold'а не различается (casefold — часть norm,
  значит регистр НЕ различается — это осознанно: "Париж"/"париж"
  один вопрос), перестановка media, другой asset_key при том же
  sha256 (asset_key не входит в digest-запись → НЕ различаются;
  но asset_key входит в item-level `a` поле… — см. примечание).

Примечание: в item-записи media используется `asset_key` +
content digest; для вопросов внутри одной ревизии asset_key
стабилен. При reimport в другой пакет asset_key может
отличаться → false-split (новый fingerprint). Это консервативно
и задокументировано; устранение — отдельная версия fingerprint
с нормализацией asset_key (замена на digest-only) — Agent 00.

- Никакого fuzzy/AI dedupe: опечатки, переводы, перефразировки —
  разные fingerprints.

## Answer-only equality

Fingerprint не сводится к ответу: `answer` — один из блоков хэша
наряду с вопросным контентом. Два вопроса с одинаковым правильным
ответом и разным вопросом — разные fingerprints → оба могут быть
опубликованы (корректно: это разные вопросы).
