# Patch request 02 — `consumers_pending` для мёртвых feature-флагов

```
Target: S3 services/settings_registry.py — цикл регистрации
  feature.* флагов (~L71-88)
Change:
  Для 5 ключей добавить consumers_pending=True:
    feature.shop_enabled
    feature.ocr_enabled
    feature.pet_enabled
    feature.betting_enabled
    feature.betting_odds_enabled
  Сейчас у них consumers_pending=False (default), хотя runtime
  consumer'ов НЕТ (полный grep в capabilities.md §2): включение
  флага в Control Center не даёт эффекта — P0-02.
  После правки реестр честно показывает «значение хранится,
  consumer pending»; capabilities.py продолжает выдавать
  capability-ключи (UI может показывать disabled+reason).
Reason:
  P0-02 из DEPENDENCIES.md — «флаги с consumers_pending:
  включение без эффекта». Реестр должен отражать реальность
  до появления consumer'ов (сессии 05/06/07).
Tests:
  tests/test_capabilities.py — registered_capabilities()
  по-прежнему возвращает все 10 имён; поведение resolve
  не меняется. Registry describe() покажет pending=True.
Rollback:
  Revert атрибута; значения в admin_config_values не трогаются.
```

## Patch request 03 — feature.minigames_enabled для всех игр

```
Target: cogs/games/{dice_roll,guess_number,high_low,roulette}.py,
  cogs/math_quiz.py, /games list в cogs/tournament.py:1087
Change:
  Добавить тот же peek-check "feature.minigames_enabled",
  что в coin_flip.py:518 и games/blackjack.py:92 —
  единообразное «Этот раздел временно отключён.»
Reason:
  Сейчас флаг проверяется только в coin_flip и blackjack —
  «выключение мини-игр» частичное (capabilities.md §2.2).
Tests:
  Существующие game-тесты + ручной staging-check OFF/ON.
Rollback:
  Revert; поведение возвращается к частичному покрытию.
```

## Patch request 04 — P0-01: read-path team membership (DB-truth)

```
Target: storage/team_store.py (НЕ shared-файл по SHARED_FILES,
  но core storage — согласовать с 08)
Change (на выбор, минимальный вариант):
  Вариант A (рекомендуемый): добавить async
    get_by_member_in_guild_db(guild_id, user_id) -> Team | None
  — SELECT по teams WHERE guild_id=$1 AND $2=ANY(members),
  с _row_to_team; использовать в точках, где решение
  «пользователь в команде?» критично (team_create_view,
  squad_panels join-flow, tournament.py:2754), вместо
  или в дополнение к sync-кэшу. Либо сделать существующие
  sync-геттеры «cache-hint» и добавить await-обёртку
  refresh_membership(guild_id, user_id).
  Вариант B: periodic/invalidate — LISTEN/NOTIFY или TTL-refresh
  _teams (дешевле, но остаётся окно расхождения).
  Вариант C (комплексный): перевести read-path на DB всегда
  (дороже; кэш остаётся для get_by_guild списков).
Reason:
  P0-01 (см. тесты tests/test_team_membership_consistency_pg.py —
  3 сценария воспроизведены): кэш _teams грузится один раз
  (bot.py:413); join_team/create проверяют PG напрямую →
  UI «нет команды» + «вы уже в команде» одновременно;
  дублирующее членство (multi_team_members) возвращает
  произвольную команду; ghost-команды после внешнего delete.
Tests:
  tests/test_team_membership_consistency_pg.py — FAIL до фикса
  (доказывает divergence), PASS после внедрения DB-read-path.
Rollback:
  Revert; кэш-поведение восстанавливается.
```

Дополнительно к PR-04: разовый аудит продовой БД —
`squad_schema._audit_legacy_teams` уже детектирует
`multi_team_members`/`captain_not_member`/`oversized_teams`;
для player `1071029705584689174` нужно выполнить этот отчёт
на проде (read-only) и при наличии multi_team_members —
ручная чистка membership (решение владельца, НЕ автоматом).
