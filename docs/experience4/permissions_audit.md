# SESSION 02 — Permissions & Roles Security Audit (итоговый отчёт)

**Статус: DONE** (audit-only; код не изменён; live-проверки NOT RUN —
нет разрешения и staging stale, см. ограничения).

- **Branch:** `feat/exp4-02-permissions-audit`
- **Base:** `integration/experience4` @ `2a41d63ea3486f1f4cee5b644e7ef74d03b02268`
  (проверен fetch'ем 2026-12-01; HEAD совпадает с заявленным initial SHA)
- **HEAD:** см. `git rev-parse HEAD` в ветке (docs-only коммит поверх base)
- **Diff к baseline `abe1509c`:** только `.github/workflows/reconstruction.yml`
  (CI-trigger) — код идентичен baseline, аудит применим к production-коду.
- **PR:** открывается с base `integration/experience4`.

## Поставляемые документы

| Файл | Содержание |
|------|------------|
| `docs/experience4/permissions_audit.md` | этот отчёт |
| `docs/experience4/permissions_findings.md` | F-01…F-25: severity, file:line, persona, expected/actual, proposal, regression plan, rollback |
| `docs/experience4/permissions_matrix.md` | action→право→проверка→пробел (commands, views, CC API) + Discord ACL persona-матрица + acceptance tests |
| `docs/experience4/least_privilege_plan.md` | все 49 ролей, per-channel план, bots, owner decisions, рекомендации 03/05/06/07 |

## Метод

1. Прочитаны архитектурные документы `docs/experience4/*` @
   `6aaa00b946c579bc616f02d37cefff80f0ad594d` (SESSION_HANDOFF,
   SHARED_FILES, OWNERSHIP, RELEASE_GATES, DECISIONS,
   DEPENDENCIES, OPEN_PR_DISPOSITION, STAGING_VERIFICATION,
   UI_CONTRACT, BASELINE).
2. Полный read-only аудит кода: `control_center/` (все 9 routers +
   auth/rbac/security), все `cogs/*.py` permission decorators и
   in-body checks, все `views/*.py` interaction_check/custom_id,
   sensitive services (access, vac, br_rooms, mm pool, voice_control,
   admin_actions, room_publisher, tournament_audit).
3. Анализ snapshot `riz3-server-audit-1196165488565289012.json`:
   49 ролей × permissions, 65 объектов × overwrites, bindings.
   Синтетическая ACL-модель для persona-матрицы (скрипт локальный,
   не коммитился; snapshot в Git НЕ попадает).
4. Верификация ключевых findings вручную по file:line
   (`vac.py`, `thread.py`, `room_publisher.py`, `elo.py`,
   `admin_actions.py`, `bot.py`).

## Ключевые результаты

### Подтверждённые проблемы (P0)

- **F-01 (CONFIG-RISK→P0-условный):** 12 ролей с `administrator`,
  из них 10 managed «косметических» (`r!z3`, `Xenon`, `Vetox`,
  `Fibra`, `TempVoice`, `DJ`, `Juniper`, `Stat`, `Wave`, `r!z3 Arcade`)
  + 2 нечитаемые custom (`''`, `឵឵`). Administrator обходит ВСЕ
  channel overwrites → держатели видят PRIVATE/AUDIT/MM pool/
  id-пароль и могут модерировать. **Member assignments неизвестны
  (UNKNOWN) — требуется owner-выгрузка держателей.**
- **F-02 (VULN, P0):** `/admin delete_thread` — ноль проверок прав;
  любой участник удаляет любой тред, включая приватные
  турнирные/journal (`cogs/thread.py:29-51`).
- **F-03 (VULN+CONFIG-RISK, P0-условный):** room credentials
  (ID+пароль) доступны всем участникам: `id-пароль` =
  ROOM_DATA_CHANNEL_ID/BR_TEAM_CHANNEL_ID с @everyone read;
  пароль открытым текстом в карточке; `RoomIdBtn` без
  participant/guild/message-check (в отличие от эталонного
  `BrRoomIdBtn`). До owner-решения — блокер GO по N2.

### P1 (выборка)

- `/vacs` публичный список VAC с reasons (F-04).
- Control Center: `guild_id=0` bypass scoping (F-05);
  `panel.view` читает economy/VAC/moderation/PII/settings values
  (F-06); `/api/health`+docs публичны (F-18).
- `admin_actions.py` исполняет panel-requests без bot-side
  re-auth актора и без `guild_allowed` (F-07).
- Ephemeral-as-authz: 7+ мест мутаций без recheck при revoked
  правах (F-08).
- ORG-1..3 не имеют Discord-доступа к логам/доступу своих каналов
  (F-09) — owner decision.
- Третьи боты/member overwrites — UNKNOWN (F-10).

### P2 — 14 пунктов гигиены (F-12…F-25): prefix guild-check,
`is_org` naming, silent role_manager, кириллический `парол` в
sanitize, dead `betting_view`, legacy `bot/bot.py`, session staleness,
`guilds[0]` fallback и др.

### Что чисто (проверено)

Control Center auth/RBAC в целом (OAuth2+HMAC+CSRF+per-request
grants, owner-only для shop/event-content, secrets не утекают),
MM hidden pools, Voice Control, Access rotation, Ultimatum
DM-пароли, tournament audit sanitize+per-click `_can_view`,
BR room ID button (эталон), CashCup admin/membership, `/mod`
levels+check_target, `/admin server_audit`, `/admin isolate`.

## Acceptance criteria — статус

| Критерий | Статус |
|----------|--------|
| Effective ACL для synthetic personas с конфликтами ролей | ✅ DONE (модель в matrix/plan) |
| Discord role bypass/иерархия отдельно | ✅ DONE (administrator bypass подтверждён) |
| Cross-guild/forged custom_id/stale participant/private links/bot missing perms/missing role/revoked-after-click | ⚠️ частично: код-аудит DONE; live — NOT RUN |
| `/vac`, `/unvac`, BR all-admin, owner-only, Voice Control — без регрессий | ✅ по коду; live NOT RUN |
| Все тесты без production mutation | ✅ — мутаций не было вообще |
| Отчёт: findings severity+file:line+persona+expected/actual+proposal+regression+rollback | ✅ в permissions_findings.md |
| Разделение vuln/config-risk/exception | ✅ |
| Рекомендации для 03/05/06/07 | ✅ в least_privilege_plan.md §5 |
| Все 49 ролей, 65 объектов, все routers, app-команды, sensitive callbacks | ✅ покрыто |
| Proposed least-privilege для сторонних ботов | ⚠️ шаблон дан; инвентарь ботов UNKNOWN |
| Неизвестное → UNKNOWN (не GO) | ✅ соблюдено |

## Live/E2E evidence

**NOT RUN.** Причины: (1) live-тесты запрещены до разрешения;
(2) staging hopeful-purpose deployed commit stale (`3b50191a`,
нужно обновление владельцем); (3) member role assignments и
проверка реальных держателей admin-ролей требуют read-only
доступа к Discord, которого у сессии нет. Все выводы — по коду
и snapshot; где требовались runtime-данные — UNKNOWN.

## Миграции/flags/defaults

Нет — docs-only PR. Новых flags, настроек, миграций не добавлено.
ACL/конфигурация Discord не менялась.

## Rollback

Docs-only: revert коммита удаляет отчёты; на систему не влияет.
Все remediation-пункты имеют собственный rollback в
`permissions_findings.md`/`least_privilege_plan.md`.

## Доказательство отсутствия prod-мутаций

- `git status` в worktree: только новые файлы `docs/experience4/*`.
- Никаких команд, меняющих Discord/ Railway/DB/env/credentials,
  не выполнялось; production token не использовался; snapshot
  читался локально и НЕ коммитится.
- Push/merge/deploy не выполнялись.

## Known limitations

- Member assignments, threads, message history, onboarding,
  runtime settings — вне snapshot → per-user effective ACL
  носит условный характер (UNKNOWN где нужно).
- Control Center panel frontend не аудирован (backend only).
- `cogs/tournament.py` (~3500 строк) — команды каталогизированы
  по decorators + spot-checks; не каждая user-facing команда
  прочитана построчно (экономика/абьюз — вне scope 02).
- Точная Discord-семантика overwrite allow-vs-neutral для
  не-view/connect perms аппроксимирована; на выводы не влияет.

## Зависимости / передача

- **→ 03:** ACL-модель и owner decisions (least_privilege_plan §4);
  private-каналы паттерн зафиксирован; member overwrites —
  инвентаризация read-only.
- **→ 05:** room credentials exposure (F-03) — hub не должен
  расширять; `id-пароль` решение владельца; MM pool видимость
  зависит от F-01.
- **→ 06:** PII/finance reads уже на panel.view (F-06) — не
  расширять; player hub per-user only.
- **→ 07:** приват-админ admin-only; новые панели default OFF +
  channel overwrites паттерн.
- **→ 08:** patch requests список — least_privilege_plan §5;
  F-02/F-04/F-03/F-05/F-06/F-07/F-08/F-14/F-15/F-16 — кандидаты
  на единый hardening PR.

## GO/NO-GO вклад

По RELEASE_GATES: открытые P0-условные пункты (F-01 держатели
admin-ролей, F-03 room credentials) — **NO-GO для production**
до owner-верификации и решения. Код-уязвимости F-02/F-04 —
исправимы patch requests через 08. Данный аудит сам по себе
не блокирует integration — он docs-only.
