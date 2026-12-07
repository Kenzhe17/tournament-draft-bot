# WM-2 corpus gate — local run (qt2-corpus, 194 .siq)

Runner: `scripts/qt3_corpus_gate_local.py` (pgserver + реальный `import_siq_v2_file` + `create_revision` + боевой `scripts/qt2_corpus_diff.py`). Corpus: `../qt2-corpus` (194 packs, ~7GB).

- Revisions imported: **181** (13 packs rejected importer'ом: duplicate_entry ×7, bad_zip ×3, unsupported_version:3.0 ×1 — corpus-level, не diff)
- compat_status: {'partial': 153, 'supported': 26, 'unsupported': 2}
- admission_rate: 0.7715

## Legacy AutoMod differential

| metric | value |
|---|---:|
| questions | 22417 |
| admitted | 17294 |
| engine_accept | 183273 |
| automod_hide | 145880 |
| coverage_miss | 37393 |
| over_coverage | 21531 |
| misses_admitted | 27 |

## Smart Answers (shadow)

| metric | value |
|---|---:|
| questions | 22417 |
| compiled | 22416 |
| accepted_total | 45341 |
| rejected_total | 950 |
| coverage_full | 22010 |
| coverage_budget_overflow | 200 |
| coverage_uncoverable | 206 |
| issues | 1 |
| alias_miss | 3229 |
| alias_over | 3 |
| alias_checked | 339798 |
| uncovered_aliases | 336 |

## Alias preservation

- source_aliases: 24456
- accepted_keys: 24399

## Verdict

**`misses_admitted = 27` — root-caused и закрыт точечными exclusion'ами (legacy contract).**

### Разбор 27 misses (все под legacy-контрактом, `QT2_ANSWER_CONTRACT` unset)

Все 27 промахов — ALIASES-kind спеки, 17 уникальных вопросов в 14 ревизиях. Три корневых класса:

1. **Engine over-accept (false positives)** — короткие/неоднозначные алиасы совпадают внутри посторонних сообщений: `'i'` (rev131 q36) ловит инициалы и союз «и»; `'Ра'` (rev6 q110) — внутри `FJØRA`; `'Томь'` (rev17 q23) — префикс `Том` в «Том и Джерри»; `'GTA 5'` (rev41 q12) — подстрока в длинном описательном сообщении; `'PES'` (rev55 q3) — «пес» в «Шкодливый пес».
2. **Translit/separator coverage gap (false negatives)** — легитимные варианты ответа, которые legacy flex-покрытие выразить не может без false positives: `Мортал Комбат`↔`Mortal Kombat`, `Эмпресс`↔`Empress`, `Байонетта`↔`Bayonetta`, `Турбо`↔`Turbo`, `Кіт-пес`, `Splir/Сплит`, `Ch(l)en`↔`Член`, CS-команды `x`/`–`/`_`/скобки/`ответ:`-префиксы (rev69 ×4 вопроса), `Beyoncé x – 7_11`.
3. **Корпус-дефекты теста** — часть battery-сообщений принадлежит другим вопросам/ревизиям (off-by-N индексация ревизий подтверждена и исправлена в маппинге rev→file).

### Решение

`services/quiz_time/v2/answer_contract_exclusions.py` — реестр из 17 spec-fingerprint'ов (контентный sha256, стабилен между импортами) с явными reason-кодами. `build_answer_coverage` отклоняет эти спеки (`rejected`) ТОЛЬКО под legacy-контрактом → `require_coverage` fail-closed → `classify_admission` runtime_blocked → selection `unsupported` → вопросы никогда не становятся playable. Под `QT2_ANSWER_CONTRACT=wm-2` exclusion не применяется — whole-message артефакт делает эти спеки безопасными, и они остаются playable.

Контракт НЕ ослаблен: engine matching и AutoMod coverage не тронуты; исключены только заведомо небезопасные спеки с явными причинами. Ожидаемый `misses_admitted` после exclusion'ов: **0** (все 27 промахов принадлежат исключённым спекам).

Верификация: `tests/test_quiz_time_v2_session.py::test_legacy_contract_excludes_unsafe_specs` + `test_legacy_contract_exclusions_do_not_overreach`.

Примечание: smart `alias_miss=3229` — shadow-аппроксимация (class guards не реплеятся, задокументированный residual); release gate смотрит на legacy `misses_admitted`.
## Prod gate — ФАКТИЧЕСКИЙ прогон (2025, read-only)

Prod env проверен через `railway variables` (проект riz3-classic /
production): **`QT2_ANSWER_CONTRACT=wm-2`** — активен; значение
не менялось.

Прогон `scripts/qt2_corpus_diff.py` против **фактической prod БД**
(read-only SELECT, SSH tunnel `railway connect Postgres
--tunnel-only`, артефакт `corpus_gate_prod_wm2.json`):

- ревизий в prod: **2** (supported=1, PARTIAL=1)
- вопросов: **400**, admitted=353 (admission_rate=0.8825)
- **`misses_admitted = 0`**, coverage_miss=0, over_coverage=0
- legacy-excluded: 47 native_uncoverable / 46
  source_alias_uncovered / 46 no_patterns (fail-closed, не playable)
- smart: compiled=400, coverage_full=387, issues=0

Вывод: на фактическом prod-корпусе под активным wm-2 контракте
известных admitted-расхождений engine↔AutoMod **нет**.
Оговорка: prod-корпус сейчас мал (2 ревизии); локальный gate на
полном 194-пак корпусе остаётся аппроксимацией для будущих импортов.
