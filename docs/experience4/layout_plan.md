# SESSION 03 — Discord Layout Plan (r!z3, guild 1196165488565289012)

**Статус: DRAFT** — план и декларативный manifest; реализация мутаций
выполняется только вручную владельцем/будущей сессией после approval.
Никаких live-изменений Discord в этой сессии.

- Ветка: `feat/exp4-03-server-redesign`
- Base: `integration/experience4` @ `2a41d63ea3486f1f4cee5b644e7ef74d03b02268`
- Snapshot: `riz3-server-audit-1196165488565289012.json`,
  2026-12-01 12:33:27 UTC (1893 members cached, 65 объектов, 49 ролей,
  65 explicit overwrites). **Snapshot не коммитится**; manifest содержит
  только ID/имена/хэши ACL.
- Архитектурные документы: `docs/experience4/*` @ `6aaa00b9` (PR #78).

Связанные файлы: `docs/experience4/layout_manifest.json` —
декларативная карта всех 65 объектов (KEEP/RENAME/MOVE/SKIP/UNKNOWN,
status PROPOSED/BLOCKED, зависимости, риски, rollback).

---

## 1. Что это и чего здесь нет

Этот PR содержит **только план**: BEFORE/AFTER-описание, manifest,
мокапы sidebar для 4 персон, dry-run алгоритм (описание, не инструмент),
owner decisions и rollback runbook. Здесь **нет** кода бота, mutation
tool и live-операций. Предлагаемые названия — предложения, не
утверждённые имена.

## 2. Данные и ограничения snapshot'а

- ACL в snapshot — **explicit overwrites**, не effective permissions.
  Effective-матрица «роль/участник → allow/deny» не вычислялась и не
  может быть вычислена без полного списка members (1893) и наследования
  category→channel. Все MOVE-операции поэтому по умолчанию BLOCKED до
  dry-run diff (см. §8).
- Runtime-настройки бота могут переопределять env-привязки
  (`services/settings_registry.py`: `discord.*`, `services/settings_service.py`
  PG NOTIFY+poll). Snapshot отражает env-конфиг на момент аудита.
- Snapshot не содержит: threads, forum-посты, историю сообщений, темы,
  назначения ролей участникам, webhook'и, invites. Тестовые guild
  `1568311292329074798` и staging не затрагивались.

## 3. Инвентарь привязок (binding inventory)

Все привязки — по ID (snowflake), rename безопасен; MOVE требует
проверки, что привязка не зависит от parent/категории.

### 3.1 Env / config-привязки (`config.py`), подтверждённые snapshot'ом

| Config key | Channel ID | Объект | Действие в плане |
|---|---|---|---|
| `WELCOME_CHANNEL_ID` | 1569098034325889144 | 💜・приветствия (ex-welcome) | RENAME only |
| `NOTIFICATION_CHANNEL_ID` | 1200125075156910181 | 💬・общение (ex-чат) | RENAME only |
| `ROOM_OPEN_NOTIFY_CHANNEL_ID` | 1200125075156910181 | то же | RENAME only |
| `ROOM_DATA_CHANNEL_ID` | 1561683314480255057 | 🔑・данные-комнаты | RENAME only |
| `BR_TEAM_CHANNEL_ID` | 1561683314480255057 | то же | RENAME only |
| `TOURNAMENT_AUDIT_CHANNEL_ID` | 1571226820593061980 | 📊・логи | KEEP (+MOVE-кандидат BLOCKED) |
| `MOD_LOG_CHANNEL_ID` | 1564607469500498031 | mute-log (AUDIT) | KEEP |
| `BR_DATA_CHANNEL_ID` | 1563195265395982466 | данные-cup (ТЕХНИЧЕСКОЕ) | KEEP/BLOCKED |
| `BR_ROOM_CHANNEL_ID` | 1563195265395982466 | то же | KEEP/BLOCKED |
| `ULT_ROOM_CHANNEL_ID` | 1567585136957063229 | данные-ульти | KEEP |
| `REP_LOG_CHANNEL_ID` | 1570352606742577202 | ⭐・репутация | MOVE BLOCKED |
| `MATCH_FOUND_CHANNEL_ID` | 1549809898643001484 | **NOT FOUND** в snapshot | warning — проверить env |
| `PET_HUNGER_CHANNEL_ID` | null | — | не задан |
| `INFO_CHANNEL_ID` | null | — | не задан → info_store/name-fallback |
| `GAMES_CHANNEL_ID` | null | — | не задан |
| `MM_MATCH_CHANNEL_POOL` | 1569282744909824061, 1569282781270245417 | ranked-cs-1/2 | KEEP hidden |
| `TOURNAMENT_CHANNELS` | 1569430369122525204, 1569746505638613103, 1569746541659299900 | ⚔️・4v4-01/02/03 | RENAME only |
| `ACCESS_ROTATION_CHANNEL_ID` | не в списке аудита | вероятно 1573700340417699890 | **проверить env до rename** |

### 3.2 Runtime DB settings (`discord.*` в settings_service)

| Key | Назначение | Комментарий |
|---|---|---|
| `discord.tournament_channels` | список каналов турниров | дублирует env; проверить равенство |
| `discord.notification_channel_id` | уведомления | = 1200125075156910181 |
| `discord.rep_log_channel_id` | rep-логи | = 1570352606742577202 |
| `discord.welcome_channel_id` | welcome | = 1569098034325889144 |
| `discord.squad_hub_channel_id` | Squad Hub панель | **ID неизвестен** — вероятно `составы` 1563826579061215332; проверить в Control Center |
| `discord.recruitment_channel_id` | карточки рекрутинга | **ID неизвестен**; хранится также в `team_store` per-team (`recruitment_channel_id/message_id`) — MOVE панели требует перепривязки |
| `discord.log_channel_id` | mod-журнал | moderation_service conf |
| moderation `reports_channel_id` | жалобы | moderation_service conf |

### 3.3 Name-based lookups в коде (критично для rename)

| Место | Что ищет | Риск |
|---|---|---|
| `cogs/info.py:31,65-66` | `_CHANNEL_NAME_CANDIDATES = ("info","информация","инфо","📌・info")` — fallback, если `INFO_CHANNEL_ID`/`info_store` пусты | Текущее имя `┌📢・информация` **уже не совпадает** → fallback фактически мёртв; переименование в `📌・начало` не ухудшает. Если хотим рабочий fallback — patch request в 07 добавить алиас (не в этом PR). |
| `config.py:70` + `services/access_rotation.py:944` | `ACCESS_CHANNEL_NAMES = ("доступ-ротация","access-rotation","access_rotation")` — fallback при `ACCESS_ROTATION_CHANNEL_ID=0` | Аналогично: `├☘️・доступ-ротация` уже не exact-match. Работает только ID-binding → **обязательно подтвердить env `ACCESS_ROTATION_CHANNEL_ID` до rename**. |
| `services/moderation_service.py:284` | `discord.utils.get(guild.text_channels, name="mod-logs"/"mod-reports")` — при отсутствии configured ID | Если `/mod setup` перезапустят без ID — создастся **новый** канал с именем `mod-logs`/`mod-reports`. Не переименовывать существующие логи в эти имена; при миграции AUDIT→ЖУРНАЛЫ не называть каналы `mod-logs`. |
| `utils/permissions.py:20,48,72,92` | роль по имени `"org"` | В гильдии нет роли `org` (есть `доступ орг`, ORG-1/2/3 по ID) — fallback уже неактивен; переименование ролей не входит в scope. |
| `services/moderation_service.py:260-262` | роли `MODERATOR`/`HEAD MODERATOR` по имени | Ролей с такими именами в snapshot нет — `/mod setup` создаёт их при первом запуске. Не создавать автоматически. |

**Вывод:** критичных name-based зависимостей на целевые имена нет;
все рабочие привязки — по ID. Два fallback'а (info, access) уже
сломанены текущими именами и остаются сломанными — это фиксируется
как известное ограничение, не регрессия.

### 3.4 TempVoice / динамические войсы — UNKNOWN

- В репозитории **нет** join-to-create механизма: `cogs/voice_control.py`
  + `services/voice_control.py` — это модерационная панель `/voice`
  (mute/kick/speaker-mode), не temp-voice. `VOICE_CONTROL_ENABLED`
  env-gated, по умолчанию выключен.
- Роль `1956605689915248641 ৎ TempVoice` фигурирует в overwrites
  каналов `Создать/Перекинуть/настроить` и всех 8 эфемерных войсов —
  признак **внешнего** temp-voice бота, привязка, вероятно, по ID
  каналов или категории.
- **Решение:** каналы `➕・Создать комнату`, `🔄・Перекинуть`,
  `⚙️・настроить` и категория `✦ ГОЛОСОВЫЕ` — rename категории
  допустим (не трогает children), но rename самих трёх каналов и
  любой MOVE — **BLOCKED** до подтверждения владельцем, какой
  системой они управляются. Эфемерные войсы (q, хиджи, wizard, Www,
  Only k<3, asq, nt, Minecraft) — **никогда не трогать**.

## 4. BEFORE / AFTER — сводка по категориям

```
BEFORE (position order)                     AFTER (proposal)
─────────────────────────────               ─────────────────────────────
🎙 Discord Server r!z3                       🎙 Discord Server r!z3      KEEP
╭──・👋 𝐖𝐄𝐋𝐂𝐎𝐌𝐄                              ✦ ИНФОРМАЦИЯ               RENAME
╭──・💬 𝐌𝐀𝐈𝐍                                ✦ СООБЩЕСТВО               RENAME
╭──・🏆 𝐓𝐎𝐔𝐑𝐍𝐀𝐌𝐄𝐍𝐓                          ✦ БИТВА ОТРЯДОВ            RENAME
╭──・🔒  𝐏𝐑𝐈𝐕𝐀𝐓𝐄                             ✦ ПРИВАТНЫЕ                RENAME
╭──・🎧  𝐕𝐎𝐈𝐂𝐄𝐒                               ✦ ГОЛОСОВЫЕ                RENAME
╭──・📝𝗔𝗨𝗗𝗜𝗧                                 ✦ ЖУРНАЛЫ                  RENAME
╭──・💤 𝐀𝐅𝐊                                   ✦ AFK                      KEEP (BLOCKED)
приват                                        ✦ ТЕХНИЧЕСКОЕ              RENAME
```

- Имена категорий теряют `╭──・` и жирные Unicode-символы
  (`𝐖𝐄𝐋𝐂𝐎𝐌𝐄` — Mathematical Bold, плохо читается в некоторых клиентах).
- Порядок категорий (position) не меняется — только имена.
- Альтернативный **минимальный вариант** (если владелец не хочет
  делить турниры): оставить `✦ БИТВА ОТРЯДОВ` единой категорией,
  переименовать `кб-турнир` → `🏆・кб-турнир` без MOVE. Все
  BLOCKED-операции с BR сводятся к нулю. Этот вариант — fallback
  по умолчанию, если owner decision №1 = «нет».

### 4.1 Предлагаемое дерево AFTER (PROPOSED, до approval)

```
🎙 Discord Server r!z3
└── 🔊 discord.gg/r!z3                                    KEEP

✦ ИНФОРМАЦИЯ                                  (ex-WELCOME)
├── 📌・начало                  1468250268041871525  RENAME  ← хост Info/Player Hub
├── 📢・новости                 1561758935105671294  RENAME  (type=news сохранён)
├── ☘️・доступ                   1573700340417699890  RENAME  (ACCESS_ROTATION_CHANNEL_ID)
├── 💜・приветствия             1569098034325889144  RENAME  (WELCOME_CHANNEL_ID)
├── 🎭・роли                    1563621362919276605  RENAME  (убрать ├)
├── 🔔・уведомления             1564923809541398568  RENAME
├── 📁・файлы                   1242489553189732373  RENAME
└── ⭐・репутация               1570352606742577202  MOVE→СООБЩЕСТВО? BLOCKED (REP_LOG)

✦ СООБЩЕСТВО                                  (ex-MAIN)
├── 💬・общение                1200125075156910181  RENAME  (NOTIFICATION+ROOM_OPEN_NOTIFY)
├── 🤖・команды-бота           1551167853741219880  RENAME? BLOCKED (ex-мусорка, owner confirm)
├── 🎮・мини-игры              1561707634938351728  RENAME
├── 📸・скриншоты              1514677029159567604  RENAME  (forum сохранён)
├── 🎬・хайлайты               1563582271187976333  RENAME
└── 🎧・музыка                 1250974603162026024  RENAME

✦ БИТВА ОТРЯДОВ                               (ex-TOURNAMENT)
├── 🏆・кб-турнир              1564609388700766268  RENAME; MOVE→BR cat? BLOCKED
├── 👑・составы                1563826579061215332  KEEP    (Squad Hub candidate)
├── 🏅・без-руин               1574120547841740820  KEEP    (закрытый формат)
├── ⚔️・4v4-01                  1569430369122525204  RENAME  (ORG-1)
├── ⚔️・4v4-02                  1569746505638613103  RENAME  (ORG-2)
├── ⚔️・4v4-03                  1569746541659299900  RENAME  (ORG-3)
├── 📊・логи                    1571226820593061980  KEEP    (TOURNAMENT_AUDIT; MOVE→ЖУРНАЛЫ?)
├── 🔒・доступ                  1569744160276226068  KEEP    (закрытый)
└── 🔑・данные-комнаты         1561683314480255057  RENAME  (ROOM_DATA+BR_TEAM)

✦ ПРИВАТНЫЕ                                   (ex-PRIVATE)
├── 👑 | Say                    1280484483853713489  KEEP
├── ⚔️ | r!z3                   1575106820597358704  KEEP
├── 🎀 | Girls                  1270838879498272868  KEEP
└── 🔰 | Перекинуть             1575514732302172344  KEEP/BLOCKED (TempVoice?)

✦ ГОЛОСОВЫЕ                                   (ex-VOICES)
├── 🔰 | Создать                 1556605951602204672  KEEP/BLOCKED (TempVoice?)
├── ⚙️・настроить               1556605952944513075  KEEP/BLOCKED
├── q, хиджи, wizard, Www, Only k<3, asq, nt, Minecraft   KEEP (эфемерные)

✦ ЖУРНАЛЫ                                     (ex-AUDIT) — все 6 каналов KEEP
✦ ТЕХНИЧЕСКОЕ                                 (ex-приват)
├── 🔑・данные-cup             1563195265395982466  KEEP/BLOCKED (BR_DATA+BR_ROOM)
├── 🔑・данные-ульти           1567585136957063229  KEEP    (ULT_ROOM)
├── старые-скрины              1268526303510925322  KEEP    (archive-кандидат)
├── тест / тест2 / тест3       …               KEEP/BLOCKED (owner: archive?)
├── 🟣・ranked-cs-1/2          …               KEEP    (MM pool, hidden)
├── 🕐・4x4                    1567605946493042782  KEEP    (UNKNOWN)
├── 🏆・скрины                 1573763179257798869  KEEP
└── приват-админ               1576270874313760879  KEEP    (MOVE-кандидат?)

✦ AFK                                         KEEP целиком (BLOCKED до проверки AFK settings)
└── 🌙 | Спатьки               1264982519560933436  KEEP    (system AFK voice)
```

Полная пообъектная карта (65 шт., включая ACL-хэши и статус каждой
операции) — `layout_manifest.json`.

## 5. Мокапы sidebar (видимость по персонам)

Мокапы — текстовое представление; реальная видимость определяется
explicit overwrites + ролями. Скрытые объекты (ТЕХНИЧЕСКОЕ, MM pool,
данные комнат, приват-админ, закрытые войсы) не показываются тем, у
кого нет overwrite.

### 5.1 Новичок (нет ролей, только @everyone)

```
🎙 Discord Server r!z3
✦ ИНФОРМАЦИЯ
  📌・начало          ← приветствие, правила, первый турнир
  📢・новости
  ☘️・доступ          ← подать заявку на доступ
  💜・приветствия
  🎭・роли
  🔔・уведомления
✦ СООБЩЕСТВО
  💬・общение
  🎮・мини-игры
  📸・скриншоты
  🎬・хайлайты
  🎧・музыка
✦ БИТВА ОТРЯДОВ       ← виден, но турнирные каналы 4v4 могут быть закрыты
✦ ПРИВАТНЫЕ           ← категория видна, каналы закрыты overwrites
✦ ГОЛОСОВЫЕ
  (эфемерные войсы — по мерам TempVoice-бота)
```

### 5.2 Обычный игрок (+роли участника, TempVoice)

```
+ ✦ БИТВА ОТРЯДОВ: ⚔️・4v4-01/02/03 по ORG-роли, 👑・составы,
  🔑・данные-комнаты (свой пароль), 📊・логи — нет
+ ✦ ГОЛОСОВЫЕ: ➕ Создать комнату, 🔄 Переместить, ⚙️ настроить
+ ✦ AFK: 🌙 Спатьки
```

### 5.3 Организатор (+ORG / ORG-1/2/3)

```
+ 🔒・доступ (турнирный), 📊・логи, все ⚔️・4v4-XX своих ORG
+ доступ к модалкам /tournament, BR, Cash Cup (по флагам)
− ТЕХНИЧЕСКОЕ, приват-админ, MM pool, данные-cup/ульти — закрыты
```

### 5.4 Администратор (@everyone + admin perm / owner)

```
+ всё: ✦ ТЕХНИЧЕСКОЕ, приват-админ, ✦ ЖУРНАЛЫ, ✦ AFK,
  тест-каналы, ⭐・репутация (rep-лог), 🎙 invite-канал
```

## 6. Маршрут новичка (целевая навигация)

```
join → 💜・приветствия (welcome card, CV2)
     → 🎭・роли (выбор ролей)
     → ☘️・доступ (заявка, access rotation)
     → 📌・начало (Player Hub: профиль/статы/первый турнир)
     → 💬・общение / 🎮・мини-игры
```

- **Player Hub (06)** — панель-сообщение в `📌・начало` (или
  `💬・общение` — решение 05/06/07; минимум новых каналов).
- **Tournament Hub (05)** — карточка в `📌・начало` рядом с info
  или pinned в `⚔️・4v4-01`? Рекомендация: единая карточка в
  `📌・начало` + ссылки на конкретные `⚔️・4v4-XX`; не плодить
  отдельный канал «турниры».
- **Info Hub (07)** — `📌・начало` остаётся INFO_CHANNEL_ID-кандидатом;
  публикация через `/info` без изменений логики.
- Существующий TempVoice сохранить как есть; функции не дублировать.

## 7. Dry-run алгоритм (описание, без инструмента)

Mutation tool **не создаётся** — план безопаснее исполняется вручную
владельцем или отдельной будущей сессией по manifest. Если позже
понадобится автоматизация, алгоритм:

1. **Snapshot fresh**: read-only fetch guild channels/roles; сравнить
   с `layout_manifest.json` по `id` — drift (name/parent/type/ACL-hash
   изменились) → **abort**, отчёт drift-списка.
2. **Pre-checks**: для каждой операции проверить config bindings
   (§3.1) и runtime settings (§3.2); UNKNOWN/BLOCKED пропускать.
3. **RENAME**: `channel.edit(name=new)` — порядок: сначала каналы,
   потом категории (чтобы sidebar не «прыгал»). Rate-limit aware
   (429/Retry-After), sequential, лог каждой операции.
4. **MOVE**: только после effective-ACL diff (ниже); `edit(category=…)`
   с `sync_permissions=False` — **никогда не sync**.
5. **Effective ACL diff** (для MOVE): вычислить allow/deny матрицу
   «role/member → perms» до и после для каждого overwrite-target;
   move разрешён только при идентичной матрице. Member-overwrite
   каналы (⭐・репутация, 🔒・доступ) — отдельная проверка.
6. **Idempotency**: повторный dry-run по уже применённым операциям —
   no-op (name/parent совпадают → skip).
7. **Partial failure**: журнал операций; rollback = обратные edit
   в обратном порядке (см. §10). Ни одна операция не delete/type-change.

## 8. Риски и что нельзя трогать

- **65 explicit overwrites** — ни одна операция не меняет
  `permission_overwrites`, `type`, `nsfw`, `slowmode`, `rate_limit`,
  `topic`, `bitrate`, `user_limit`, forum tags, thread-политику,
  позиции category/role. Move — единственный способ неявно изменить
  effective ACL (через наследование category overwrites) → §7.5.
- **`permissions_synced=false`** почти везде → у каналов собственные
  overwrites; перенос между категориями с разными category-overwrites
  изменит effective perms — поэтому MOVE почти всё BLOCKED.
- **news/forum типы**: `📢・новости` (news), `📸・скриншоты` (forum) —
  type не меняем; forum теги/посты не трогаем.
- **member overwrites**: ⭐・репутация (1), 🔒・доступ (1),
  эфемерные войсы (много) — персона-данные, в manifest только счётчики.
- **Hidden**: MM pool (ranked-cs-1/2), данные-cup/ульти/комнаты,
  тест-каналы, приват-админ — остаются скрытыми; в мокапах показаны
  только админской персоне.
- **`MATCH_FOUND_CHANNEL_ID` → 1549809898643001484 NOT FOUND** —
  проверить env; вероятно устаревшая привязка (legacy MM). Не чинить
  в этом PR — зафиксировать владельцу.
- **`BR_ROLE_ID`, `ULT_ROLE_ID` → NOT FOUND** — роли удалены/изменены;
  бот должен обрабатывать missing role (проверить 02/01 отчёты).

## 9. Решения владельца (owner decisions)

| # | Вопрос | Варианты | Блокирует |
|---|---|---|---|
| 1 | Выносить ли BR в отдельную категорию `✦ BATTLE ROYALE`? | Да (create cat + move кб-турнир, возможно данные-cup) / Нет (минимальный вариант) | MOVE 1564609388700766268, возможно 1563195265395982466 |
| 2 | `мусорка` → `🤖・команды-бота`? | Rename / KEEP мусорка | RENAME 1551167853741219880 |
| 3 | Перенос `⭐・репутация` в ✦ СООБЩЕСТВО? | MOVE после ACL-diff / KEEP в ИНФОРМАЦИИ | MOVE 1570352606742577202 |
| 4 | Перенос `📊・логи` и `приват-админ` в ✦ ЖУРНАЛЫ/ТЕХНИЧЕСКОЕ? | MOVE после ACL-diff / KEEP | MOVE 1571226820593061980, 1576270874313760879 |
| 5 | AFK категория: оставить/переименовать/архивировать? | KEEP / RENAME / archive (отдельное одобрение) | любые ops на 1264982453781790760 |
| 6 | `тест`, `тест2`, `тест3`, `старые-скрины`, `4x4`, `скрины` (техн.) — архивировать? | archive / keep / delete (delete не предлагается) | статусы UNKNOWN/BLOCKED |
| 7 | Кто управляет `Создать/Перекинуть/настроить` войсами (TempVoice)? | подтвердить механизм → тогда rename/MOVE | все ops в ✦ ГОЛОСОВЫЕ |
| 8 | Подтвердить env: `ACCESS_ROTATION_CHANNEL_ID`, `INFO_CHANNEL_ID`, `GAMES_CHANNEL_ID`, `MATCH_FOUND_CHANNEL_ID`, `squad_hub_channel_id`, `recruitment_channel_id` | значения → обновить manifest | финализация §3 |
| 9 | Рекомендации по баннеру/иконке/ролям/уведомлениям/welcome в фирменном стиле — отдельный follow-up? | да/нет | cosmetic scope |
| 10 | `Спатьки` — переименовать? (AFK target проверить) | rename / keep | 1264982519560933436 |

## 10. Rollback runbook

- **Rename**: `channel.edit(name=old_name)` — мгновенно, без последствий
  для сообщений/привязок (ID не меняется).
- **Move**: `channel.edit(category=old_category_id)` + проверка, что
  effective ACL вернулась (повторный §7.5 diff).
- **Create category (BR)**: если создана и не нужна — owner решает;
  агент не удаляет. Каналы возвращаются move'ом обратно.
- **Partial failure**: каждая операция независима; журнал manifest
  фиксирует applied-статус; повторный запуск dry-run продолжает
  с незавершённых. 403 (нет прав) → стоп, эскалация; 429 →
  Retry-After; 404 (канал удалён между snapshot и apply) →
  re-snapshot, abort.
- **Никаких DROP/удалений**: rollback не требует миграций БД —
  все привязки по ID, rename/move не трогают БД.

## 11. Зависимости от других сессий

- **01 (config)**: `resolve_capabilities`, consumer-map `feature.*`,
  инвентарь env-флагов — нужен для подтверждения §3.1/§3.2 и
  статусов UNKNOWN (MATCH_FOUND, BR_ROLE, ULT_ROLE missing).
- **02 (permissions)**: матрица прав — нужна для оценки MOVE
  (кто реально видит канал до/после) и для решения №4.
- **04 (renderer)**: не блокирует план; мокапы — текстовые, не CV2.
- **05 (Tournament Hub)**: размещение hub-карточки (📌・начало vs
  ⚔️・4v4-01) — зависимость, решение при реализации.
- **06 (Player Hub)**: размещение player hub — то же.
- **07 (Welcome/Info)**: `📌・начало` как INFO_CHANNEL_ID-кандидат;
  name-fallback alias — возможный patch request.
- **08**: интеграция; никаких shared-file правок в этом PR
  (docs-only).

## 12. Критерии приёмки → статус

| Критерий | Статус |
|---|---|
| 100% операций привязаны к ID | PASS — manifest по snowflake ID |
| zero deletions, no type changes | PASS — в manifest нет delete/type ops |
| no ACL widen | PASS — overwrite'ы не изменяются; MOVE только после diff |
| preserve bindings/message links/history | PASS — rename/move не трогают сообщения |
| drift/unknown ACL blocks move | PASS — все MOVE = BLOCKED до §7.5 |
| 403/429/partial rollback runbook | PASS — §10 |
| no prod write | PASS — только docs |
| raw ACL не в PR | PASS — только хэши и счётчики |
| snapshot не закоммичен | PASS — manifest без member IDs/сырья |

## 13. Ограничения и NOT RUN

- Effective-permission матрица не вычислялась (нет members в
  snapshot) — все MOVE остаются BLOCKED.
- Runtime DB settings не читались — §3.2 частично UNKNOWN.
- Threads/forum-посты не инвентаризированы.
- TempVoice-механизм не идентифицирован в коде — BLOCKED.
- Никаких тестов кода (docs-only PR); CI применим только к
  нетронутому коду — ожидается зелёный baseline.
