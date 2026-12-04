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

- Заголовки единообразны: `CLASSIC CLASH SQUAD — <этап>`.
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
  заголовки `BATTLE ROYALE CUP — <формат> · <фаза>`, цвета —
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

### Confirmed-NotFound repair (`bot.py`)

- `fetch_message` → `discord.NotFound` ИЛИ `message.edit` →
  `discord.NotFound` = подтверждённое удаление → `_repair_main_card()`:
  `channel.send(view=payload)` → `store.set` с новым `message_id` →
  инвалидация/перезапись `_EDIT_CACHE` по новому ключу.
- Перед edit делается fresh-store re-check: если параллельный repair
  уже переписал `message_id`, локальный объект подтягивает актуальную
  привязку — второй дубликат не создаётся.
- `Timeout`/`HTTPException`(5xx)/`Forbidden` → `return False`,
  **без** `channel.send` — неоднозначная доставка не порождает
  дубликатов.
- Если `store.set` после send падает — отправленное сообщение
  удаляется, привязка не меняется.
- Ultimatum: тот же контракт через `claim_main_message` CAS — при
  гонке двух repair проигравший удаляет свой send.

Доказательство в тестах: `tests/test_update_dedup.py` —
`test_fetch_notfound_repairs_binding` (404→send+persist),
`test_ambiguous_fetch_failure_creates_no_duplicate` (500→no send),
`test_notfound_invalidates_cache` (edit-404→repair+rebinding).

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
Стало:  CLASSIC CLASH SQUAD — Финал
        Финал: Alpha vs Beta `Завершён` ✓ Alpha
        K/D CapA 9/3, A2 4/5, …
```

BR, регистрация:

```
Было:   🏆 BATTLE ROYALE CUP | Solo · Индивидуально | Регистрация
        🏆 Статус: Регистрация открыта ・ Карт: 3 ・ Счётчик: 20/48
Стало:  BATTLE ROYALE CUP — Solo · Индивидуально · Регистрация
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

- `bot.py` — repair-путь в `update_tournament_message` (fresh-store
  re-check + `_repair_main_card`); удалён неиспользуемый
  `_clear_stale_message_id`. Пересечений с SESSION 08 (finance P0)
  нет — файл общий, правки локальны в update-функции.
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
- `_match_kd_line` в bracket-эмбедах показывает K/D всех игроков
  матча (до 8 имён) — может быть длинным на 4×4; оставлено как
  «где уместно», легко ограничить при необходимости.
- Dead-code вычисления `best_avg/best_kills/max_payout` в
  `build_winner_embed` оставлены (не выводятся) — удаление возможно
  отдельным cleanup.
- PG integration (`*_pg.py`) и CI 4/4 на точном HEAD — проверяются
  в пайплайне; локально embedded-PG тесты в общем прогоне прошли.

## 10. Статус

- Ветка запушена, Draft PR — против `integration/social-experience5`.
- Merge/deploy/PG writes/live Discord — НЕ выполнялись.
- Migration gate остаётся OFF.
