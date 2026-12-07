# V3 Content Discovery — Dorama / K-pop / Mobile / Free Fire

Реальный контент, не реклассификация. Источники: публичные
каталоги SIQ-пакетов — firepacks.net JSON API (1,252 пакета,
полный скан) и sibrowser.ru (`?q=` поиск + `/tags`, ~33 пакета
по keyword-запросам). Скрипт: `scripts/qt3_content_discovery.py`
(stages: catalog → download → validate).

## Результат

Скачано и провалидировано offline через `import_siq_v2_file`
(+ taxonomy classify): **33 пакета OK, 2 отклонены importer'ом**
(`duplicate_entry` — то же поведение, что в production),
**5,121 вопросов** в `data/qt3_content_discovery/packs/`.

Артефакты: `catalog.jsonl` (весь firepacks-каталог),
`candidates.jsonl`, `manifest*.jsonl`, `validation.json`,
`packs/*.siq`, `media/` (extracted media для валидации).

## Topic hits в новом контенте (raw classifier, до playable)

| Топик | Hits |
|---|---:|
| dorama_* (frame/actor/plot/characters/soundtrack) | ~478 |
| kpop_* (group/idol/song/mv/fandom) | ~522 |
| mobile_* (icon/other/brawlstars/pubgmobile) | ~504 |
| free_fire | **0** |

Ключевые паки:
- `sib_24071` — 180 `mobile_icon` вопросов (один пак = весь
  mobile-icon топик production-библиотеки ×8).
- `fp_13691` / `sib_20723` — «K-POP», 83 вопроса, идентичные
  счётчики → вероятный дубль одного пакета на двух каталогах
  (дедуп по fingerprint при импорте).
- `sib_24064` — дорамы: 35 frame / 18 actor / 29 plot.
- `sib_25086` — kpop_song 62 + dorama_soundtrack 21.
- `sib_23019` — kpop_mv 40.
- `sib_19897`, `sib_24327`, `sib_23944`, `sib_25536` — смешанные
  dorama/kpop/mobile/brand.
- Brawl Stars: `fp_13322`, `fp_15733`, `sib_20278`, `sib_23273`
  → 138 `brawlstars` hits.
- MLBB (Mobile Legends): `sib_21277`, `sib_23034` →
  `mobile_other`.

## Честные оговорки

- Hits — raw classifier по IR, НЕ playable-отфильтрованные и НЕ
  unique-playable. Реальные цифры после playable admission +
  fingerprint dedup будут ниже (ориентир: production library
  даёт ~55–65% playable rate).
- **Free Fire: 0** — ни один из двух каталогов не содержит
  dedicated FF-паков (поиск: free fire/freefire/фри файр/garena/
  ff lite — пусто). FF-контент нужно писать или искать в других
  источниках.
- `sib_20997` — download 504, не добран (можно повторить).
- Импорт в production НЕ выполнялся — паки лежат локально,
  ждут owner-решения (Review Center import или `/quiz import`).

## Что это меняет в vote topics

Production library (topic_audit.json, ranked by available):
dorama_* ~700 available суммарно, kpop_song 262 / kpop_mv 58,
но kpop_idol 9 / kpop_group 0 / kpop_fandom 0, mobile_icon 23 /
mobile_other 23 / freefire 3 / pubgmobile 0.

После импорта кандидатов mobile/gaming-топики станут реально
играбельными (mobile_icon ~200+ raw hits), kpop_idol/group/fandom
получат первые десятки вопросов, dorama удвоится.
