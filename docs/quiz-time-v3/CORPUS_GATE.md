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

**`misses_admitted = 27` — release criterion (0) НЕ выполнен на полном локальном корпусе.** 27 admitted-вопросов имеют variant-battery сообщения, которые engine принимает, а AutoMod coverage не скрывает. Детальный список — `corpus_misses.json` (run 2, env `QT2_DIFF_MISS_FILE`).
Это ОТДЕЛЬНЫЙ остаточный блокер от channel-isolation (exempt_channels cap — исправлен cd405ba + edb6721b). Список кейсов нужен для точечного разбора: либо расширение coverage-паттернов, либо перевод вопросов в excluded.

Примечание: smart `alias_miss=3229` — shadow-аппроксимация (class guards не реплеятся, задокументированный residual); release gate смотрит на legacy `misses_admitted`.