# SESSION 11 Handoff — Competitive 5.0

Визуальная и UX-переработка существующей соревновательной системы
(Classic r!z3 4×4, Battle Royale, Ultimatum) в рамках Social-Aesthetic
дизайн-системы. Механики, state machines, формулы и финансовые
контракты не изменялись.

- Репозиторий: `Kenzhe17/tournament-draft-bot`
- База: `integration/social-experience5` @ `5e3ada76`
- Ветка: `feat/social5-11-competitive`
- Worktree: `C:\Users\2006k\Downloads\tdb-social11`
- Diff: 11 файлов, ~+460/−160 строк; новый файл `tests/test_competitive_ui.py`.

---

## 1. Инвентарь существующих состояний и реальных данных

### Classic Clash Squad (`utils/embeds.py`, `Tournament`)

Фазы (`TournamentPhase`): `SETUP`/`RULES_VOTING` → `DRAFT` →
`QUALIFIERS` → `SEMIFINALS` → `FINAL` → `COMPLETE`.

Реальные поля, используемые в карточках:

- Участники: `players_pool` (RANDOM/BALANCED_SR) или `circle1..4`
  (ELO/SKILL), `player_user_ids`, `team_names`, `captains`.
- Матчи: `qualifier_matches`, `semifinal_matches`, `final_teams`,
  `winner_team_index`, `final_pending_winner`, `semifinal_pending_winners`.
- Статистика: `temp_match_stats[match_id][player] = {kills, deaths}` —
  единственные реальные показатели матча. Счёта, урона, ассистов,
  ADR в модели нет и не добавлялось.
- Комнаты: `qualifier_rooms`/`semifinal_rooms`/`final_room` — только
  статусный суффикс «Ожидаются данные», без credentials в публичной
  карточке.
- Финал: `betting_results` (фактические выплаты), ELO/SR/XP — только
  через существующие авторитетные расчёты.

### Battle Royale (`views/br_view.py`, `BRTournament`)

Фазы: `REGISTRATION` → `DRAFT` → `PLAYING`/`COLLECT` →
`RESULTS` → `COMPLETE` (+`CANCELLED`).

Реальные данные: слоты/команды (`teams`, `players`), `map_count`,
`get_map_sequence()`, `map_status(i)` (filled/…), `schedule_lines()`,
`registration_counter()`, `calculate_final_results()` (места/очки/
киллы по картам — существующая модель). BR Room System 2.0 не
тронут: «Данные» — единственная кнопка публикации, новые сообщения
комнат остаются существующим исключением.

### Ultimatum (`views/ultimatum_view.py`, `cogs/ultimatum.py`)

Статусы: `REGISTRATION` → `IN_PROGRESS` → `COMPLETED`/`CANCELLED`.
Форматы Solo/Duo, Swiss pairing, W-L grouping — без изменений.
Реальные данные: `UltEntrant.wins/losses/final_place/place_group`,
`UltMatch.status`, `champion_entrant_id`.

---

## 2. Что изменено (UI only)

### Classic (`utils/embeds.py`)

- Заголовки единообразны и компактны: `битва отрядов · <фаза>`
  (регистрация/драфт/отбор/полуфинал/финал/победитель).
- Цвета фаз — токены дизайн-системы (`design_colors.MIST/SIGNATURE/
  CHAMPAGNE`) вместо `dark_purple/gold` и т.п.
- Setup: добавлены «Формат: Classic Clash Squad» и фактический
  счётчик регистрации `N/size` (без искусственных значений).
- Draft: добавлен компактный список доступных игроков (до 12 + «+N»).
- Bracket-фазы: строки матчей `**Команда A** vs **Команда B**` +
  статус `Завершён/Ожидается` + `_winner_mark` (✓ + Signature) для
  победителя + реальный K/D-суффикс из `temp_match_stats`.
- Pending-состояния (`final_pending_winner`) показывают
  `⏳ Победитель ожидает подтверждения` — промежуточное состояние
  визуально отличено от подтверждённого.
- Winner-карточка: только реальные данные — победитель, капитан,
  состав, списки команд, итоги K/D турнира, Best K/D. Удалены
  неподтверждённые «Best AVG»/«Max Kills»/«Лудик» из описания
  (вычисления оставлены, но не выводятся).

### Battle Royale (`views/br_view.py`)

- `public_embed()` — та же единая карточка на весь жизненный цикл;
  заголовки `battle royale · <формат> · <фаза>`, цвета —
  SIGNATURE/MIST/ROSE/CHAMPAGNE.
- Шапка registration/play/playing: `**Статус:**`, `**Карт:**`,
  `**Участие:**` (фактический `registration_counter()`), секции
  `**Составы**`/`**Расписание**`/`**Участники**`. Разделитель `・`
  убран из шапки — счётчики на отдельных строках.
- `final_embed()` — champagne-акцент, `rz_em('crown')` у победителя;
  RESULTS/COMPLETE по-прежнему идут через `build_public_results_layout`
  (CV2), поведение пагинации «По картам» не менялось.

### Ultimatum (`views/ultimatum_view.py`, `cogs/ultimatum.py`,
`ultimatum/store.py`)

- Основная карточка (`build_registration_view`) теперь покрывает весь
  жизненный цикл: формат, счётчик участников, статус, правило,
  чемпиона (COMPLETED), счётчик и до 5 активных матчей
  (`W-L` по фактическим `wins/losses`), итоговую таблицу с местами.
- `_announce_final` больше НЕ публикует отдельное публичное сообщение
  с результатами — финал редактирует основную карточку через
  `refresh_registration()` (Single Message Lifecycle). DM
  организатору сохранён.
- `refresh_registration()` получил тот же repair-контракт, что и
  Classic: fetch → NotFound → `channel.send` + CAS
  `claim_main_message()` (новый метод store, UPDATE … WHERE
  message_id=expected); при проигранном CAS дубликат удаляется.
- Статусы матчей локализованы (`match_status_label`).

### Прочие views

`match_stats_view.py`, `matches_view.py`, `setup_view.py` — только
замена `from_rgb(69,69,69)`/`Color.gold()` на токены
`design_colors.SIGNATURE` в ephemeral/admin-карточках.

---

## 3. Single Message Lifecycle — контракт и доказательства

Контракт: один `message_id` от создания до финальной карточки;
редактирование того же сообщения; никаких новых публичных embeds
на переходах фаз.

**Classic/BR** — без изменений архитектуры: `TournamentBot.
update_tournament_message()` (`bot.py:703`) рендерит
`build_embed_for_phase` + `build_view_for_tournament`, подписывает
контент (`_message_signature`) и делает `message.edit` только при
реальном изменении. `_EDIT_CACHE` ключуется по
`guild:channel:tournament_id:message_id` — два турнира в одном канале
не делят кэш. BR использует тот же паттерн через `BRCardView`.

**Ultimatum** — `message_id` пишется один раз при создании
(`cogs/ultimatum.py:252`) и далее только редактируется;
`bracket_message_id` — существующее отдельное сообщение сетки
(создаётся один раз, обновляется через CAS `claim_bracket_message`)
— сохранено как раньше. Публичные room-уведомления и duo-invite
fallback — существующие исключения, не расширялись.

**Restart-safety**: все привязки персистятся в store
(`json_store` для Classic, `ult2_tournaments.message_id` для Ult);
после рестарта карточка подтягивается по сохранённому id.

**Stale-edit protection**: per-message `_edit_lock`, свежая проверка
`store.get(guild, channel)` перед edit (чужой/новый турнир в канале →
пропуск/перепривязка), `confirmed_missing`-флаг, idempotent
подтверждения результатов (`processed_elo_matches`,
`earnings_awarded`, bet settlements) — не трогались.

### Confirmed-NotFound repair (`bot.py`) — см. §11.2

Актуальный протокол: repair-intent claim в store ДО Discord send,
CAS binding confirmation, reconciliation для unknown delivery.
Timeout/5xx/Forbidden → `False` без новых сообщений; подтверждённый
404 (fetch или edit) → `_repair_main_card()`.

Доказательство в тестах: `tests/test_update_dedup.py` —
`test_fetch_notfound_repairs_binding`,
`test_ambiguous_fetch_failure_creates_no_duplicate`,
`test_notfound_invalidates_cache`, `TestRepairProtocol`
(timeout→unknown, CAS-loss→orphan delete, fresh-claim→no send).

---

## 4. Real Match Data Only — подтверждение

- Убраны из winner-карточки: Best AVG, Max Kills-строка, «Лудик»
  (макс. выплата), любые счёта `X:Y`, DMG/Damage/Assists/ADR.
- K/D отображается как `kills/deaths` из `temp_match_stats`
  (`_kd_text`, `_match_kd_line`, `_winner_mark`) — нулевые смерти
  обрабатываются естественно (показывается `k/0`).
- Best K/D выбирается по реальному отношению kills/deaths
  (deaths=0 → kills) — существующая формула, не менялась.
- BR/Ult используют только свои фактические поля (места, очки,
  киллы по картам; W-L, места). Ничего не переносилось между
  форматами.

Проверка: `test_competitive_ui.py` явно запрещает строки
`DMG/Damage/Assists/ADR/7:5/Best AVG/Лудик` в embed-описаниях.

---

## 5. Синтетические превью (before → after)

Classic, финал (фрагмент):

```
Было:   🏆 ТУРНИРНАЯ СЕТКА — ФИНАЛ   |   «Победитель: Team 1»
Стало:  битва отрядов · финал
        Финал: Alpha vs Beta `Завершён` ✓ Alpha
        Alpha: CapA 9/3 · A2 4/5
        Beta: CapB 2/7 · B2 6/4
```

BR, регистрация:

```
Было:   🏆 BATTLE ROYALE CUP | Solo · Индивидуально | Регистрация
        🏆 Статус: Регистрация открыта ・ Карт: 3 ・ Счётчик: 20/48
Стало:  battle royale · Solo · Индивидуально · регистрация
        Статус: Регистрация открыта
        Карт: 3
        Участие: Участников: 20/48
        Составы
        01. P0 …
```

Ultimatum, завершение (теперь — та же карточка):

```
УЛЬТИМАТУМ — СОЛО #…        (CHAMPAGNE accent)
Формат: Соло · 1×1
Участников: 8/8
Статус: Завершён
Чемпион: Champion
Матчи: 7/7 завершено
Игроки
• #1 Champion (7:0 · 1 место)
• #2 Runner (5:2 · 2 место)
```

---

## 6. Паритет механик

Не изменялись: draft patterns, SR-balancing, порядок пиков,
регистрационные правила и конфликты, ELO/SR/XP/награды/match
history/архивы, подтверждение результатов (идемпотентность),
betting engine (`place_bet_atomic`, `bet_market_state`,
`bet_settlements`, динамические коэффициенты), BR Room System 2.0,
VAC fail-closed, параллельные BR-турниры, Ultimatum duo-consent и
квалификация, турнирный журнал, safe mentions, notify cooldown.

Единственное поведенческое (не UI) изменение: `_announce_final`
Ultimatum редактирует основную карточку вместо публикации нового
публичного сообщения — прямое требование Single Message Lifecycle;
финальная таблица полностью покрыта `build_registration_view`.

## 7. Shared-file patches (для SESSION 08)

- `bot.py` — authoritative re-read + tournament-level lock +
  intent-first `_repair_main_card`/`_reconcile_repair` в
  `update_tournament_message`. Пересечений с SESSION 08 (finance
  P0) нет — правки локальны в update-функции.
- `services/message_repair.py` (новый) — общий repair-intent
  протокол (claim freshness, payload dump/hash, history-scan).
  Скоординировано с контрактами Wave II binding; второй
  publication framework не создавался.
- `storage/json_store.py`, `models/tournament.py` — persisted
  `card_repair` state + CAS-методы (`begin/commit/release/
  mark_unknown`), сериализация в `to_dict`/`from_dict`.
- `ultimatum/__init__.py`, `ultimatum/store.py` — колонка
  `repair_state` (IF NOT EXISTS, gate OFF) + CAS-методы.
- `utils/embeds.py` — presentation-only + 2 defensive getattr для
  тестовых double.
- `views/br_view.py` — presentation-only (`public_embed`,
  `final_embed` текст/цвета; `build_public_results_layout` не тронут).
- `views/ultimatum_view.py`, `cogs/ultimatum.py`,
  `ultimatum/store.py` — карточка жизненного цикла + repair CAS.
- `views/{match_stats,matches,setup}_view.py` — только цвета.
- `tests/test_br_maps.py`, `tests/test_update_dedup.py` —
  обновлены ожидания под новый компактный формат и repair-контракт.

## 8. Regression evidence

- `tests/test_competitive_ui.py` (новый, 5 тестов): компактные
  заголовки, реальный счётчик регистрации, K/D-only в матчах,
  запрет score/DMG/assists/ADR, BR-токены, Ultimatum lifecycle card.
- `tests/test_update_dedup.py`: +2 теста (fetch-404 repair,
  ambiguous-failure no-duplicate), обновлён edit-404 → repair.
- `tests/test_br_maps.py`: обновлены форматные assertions под новый
  компактный заголовок/секции; весь файл зелёный (45 тестов).
- Полный прогон `pytest tests -q` на финальном HEAD:
  **2759 passed, 7 skipped, 0 failed** (~13.5 мин, включая
  embedded-PG `*_pg.py` тесты settlement/reward/betting).
  Промежуточный прогон до фиксов: 2751 passed / 8 failed
  (BR-формат + defensive getattr) — все исправлены.
- Реальные PG-тесты settlement/reward/betting не затрагивались
  (код путей не менялся); существующие `*_pg.py` в общем прогоне.

Маппинг на required-список §17: same-message_id/dedup/restart/
NotFound-repair/timeout-no-dup/stale-callback — `test_update_dedup`,
`test_restart_resilience`, `test_tournament_completion`,
`test_ui_bindings_pg`; registration/draft/bracket/result/final —
`test_tournament_completion`, `test_phase2`, `test_draft_pick_perf`;
real K/D + no-forbidden-fields — `test_competitive_ui`;
per-map ephemeral — `test_br_maps`, `test_room_modal_hotfix`;
duplicate winner/ELO-SR-XP parity — `test_tournament_completion`,
betting lifecycle — существующие bet-тесты; BR rooms/parallel/VAC —
`test_br_rooms`, `test_room_publish`, `test_br_admin_access`;
Ult Solo/Duo — `test_ultimatum*`; journal/notify/persistent views/
emoji fallback/migration gate — существующие тесты, не тронуты.

## 9. Known limitations

- Скриншоты не сделаны (нет live-окружения) — даны синтетические
  превью текстового содержимого.
- Repair при `store.set`-сбое удаляет replacement — при повторном
  сбое store карточка останется отсутствующей до следующего
  успешного цикла (логируется warning).
- Если `channel.send` при repair стабильно падает (Forbidden),
  `message_id` сохраняется старым и repair повторяется на каждом
  апдейте — rate ограничен частотой апдейтов; осознанно: не
  обнуляем привязку, чтобы recovery оставался возможным.
- `_match_kd_block` группирует K/D по командам (строка на команду);
  длинные имена игроков всё ещё могут сделать строку широкой —
  детальная статистика остаётся в приватной навигации.
- Dead-code вычисления `best_avg/best_kills/max_payout` в
  `build_winner_embed` оставлены (не выводятся) — удаление возможно
  отдельным cleanup.
- PG integration (`*_pg.py`) и CI 4/4 на точном HEAD — проверяются
  в пайплайне; локально embedded-PG тесты в общем прогоне прошли.

## 10. Статус

- Ветка запушена, Draft PR — против `integration/social-experience5`.
- Merge/deploy/PG writes/live Discord — НЕ выполнялись.
- Migration gate остаётся OFF.

---

## 11. Hardening addendum (post-91c3a52d)

### P0.1 — Authoritative tournament state (`bot.py`)

- `update_tournament_message` делает authoritative re-read
  `storage.json_store.store.get(guild, channel)` ДО рендера и
  повторно внутри tournament-level lock (`guild:channel:tournament_id`,
  не зависит от `message_id`).
- `store.get → None` (турнир удалён/отменён) → `return False`,
  восстановление не выполняется. Другой `id` в канале → пропуск
  (`return True`), запоздалый edit не откатывает новый турнир.
- Объект заменяется на authoritative (`tournament = fresh`) —
  рендерится актуальная фаза, а не stale snapshot; при смене
  `message_id` repair'ом `_EDIT_CACHE` инвалидируется.

### P0.2 — Repair intent/claim protocol (`services/message_repair.py`,
`storage/json_store.py`, `models/tournament.py`)

- `Tournament.card_repair` — persisted repair-state (to_dict/
  from_dict), методы store: `get_card_repair`, `begin_card_repair`
  (CAS-claim до send), `commit_card_repair` (CAS binding
  `expected_message_id → new`), `release_card_repair`,
  `mark_card_repair_unknown`.
- Порядок: confirmed NotFound → существующий intent?
  (`claim_is_fresh` → busy → False) → `_reconcile_repair`
  (known orphan fetch / history-scan по payload hash) →
  `begin_card_repair` ДО `channel.send` → send →
  `commit_card_repair` CAS.
- Send timeout/5xx → `mark_card_repair_unknown`, без retry;
  4xx → `release_card_repair`. Commit-исключение → unknown с
  `known_message_id` (replacement НЕ удаляется — binding мог
  закоммититься). CAS проигран → настоящий orphan удаляется
  best-effort, binding не перезаписывается.
- Reconciliation никогда не делает blind retry; unknown delivery
  разрешается через `find_replacement_message` (text dump + hash).

### P0.3 — Ultimatum repair (`views/ultimatum_view.py`,
`ultimatum/store.py`, `ultimatum/__init__.py`)

- `refresh_registration` переписан на тот же протокол: repair
  ownership резервируется в `ult2_tournaments.repair_state`
  (новая колонка, CREATE TABLE IF NOT EXISTS — gate OFF, без
  ALTER) ДО `channel.send`; `claim_main_message`/commit CAS,
  stale-object re-read, duplicate delete только при доказанном
  проигрыше claim. Финал остаётся в исходной карточке —
  дополнительных публичных сообщений нет.

### P1 — Match status + compact UI

- Per-match состояние: подтверждённый победитель матча показывается
  независимо от соседних матчей фазы (убран `is_completed`-гейт по
  фазе). `Завершён` / `Подтверждение` (⏳ pending) / `Ожидается` —
  различимы в qualifiers/semifinals/final.
- K/D теперь team-grouped (`_match_kd_block`): `Alpha: CapA 9/3 ·
  A2 4/5` построчно по командам вместо одной строки из 8 имён;
  статистика вне ростеров не теряется («Прочие:»).
- Заголовки — компактные lowercase: `битва отрядов · регистрация ·
  открыто`, `· драфт`, `· отбор`, `· полуфинал`, `· финал`,
  `· победитель`; BR: `battle royale · <формат> · <фаза>`.
- 32-player: qualifier-embed проверен на ≤4096 (тест).

### Draft Logic Freeze — gate

`tests/test_draft_freeze.py`: полный детерминированный драфт для
8/16/32 — последовательность (circle, captain_pos) сверяется с
PICK_ORDERS-эталоном, составы captain+3 пика без потерь. Драфт-код
не изменялся — тест является regression-страховкой.

### Новые/обновлённые тесты

- `test_update_dedup.py`: fake `storage.json_store.store` (get/
  repair-протокол), +3 теста — send-timeout→unknown без retry,
  CAS-loss→orphan delete, fresh-claim→no send.
- `test_phase2.py`: stub `js.store` для authoritative re-read.
- `test_competitive_ui.py`: +2 теста (mixed semifinal states,
  32-player limit), обновлены title-assertions.
- `test_draft_freeze.py` (новый): 8/16/32 parity.

Полный прогон — см. статус CI/локальный результат в §12.

## 12. Финальный статус hardening

- Локальный полный прогон `pytest tests -q`: **2775 passed,
  7 skipped, 0 failed** (~13.7 мин, включая embedded-PG).
- Новые тесты: `test_draft_freeze.py` (3 параметра 8/16/32),
  `TestRepairProtocol` (3), semifinal-mixed + 32-player render.
- Обновлены assertions: `test_phase2.py`, `test_update_dedup.py`,
  `test_competitive_ui.py`, `test_br_publish.py` (lowercase titles).
