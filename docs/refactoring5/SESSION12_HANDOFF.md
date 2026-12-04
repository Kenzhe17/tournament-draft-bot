# SESSION 12 Handoff — Player Experience 4.0

Ветка `feat/social5-12-player-experience`, worktree
`tournament-draft-bot-s12`, база `integration/social-experience5`
@ `0a2128c0`.

Концепция: **Social First, Competitive Second** — профиль это
личность участника, а не таблица статы. Единая точка входа —
**Profile Hub** (`/player profile` теперь открывает хаб).

## Что сделано

### Новые модули

| Файл | Назначение |
|---|---|
| `services/profile_hub.py` | Сбор данных хаба: соцкарточка + история (Classic `match_history` + Ultimatum `ult_elo_history` + BR-участие) + коллекция (policy-фильтр) + FF-кэш. Все чтения через существующие сторы; каждый источник в `_safe()` — сбой источника не ломает профиль. |
| `views/profile_hub_view.py` | CV2 `ProfileHubView` (in-memory LayoutView): 6 разделов, select-навигация, пагинация, FF modal. |
| `views/top_view.py` | CV2 `TopView`: `/top` — компактные страницы по 5 критериям (ELO/уровень/монеты/репутация/Ультиматум), топ-10, маркер своей строки. |
| `storage/ff_links_store.py` | JSON-привязка `guild:user → {ff_uid, region, info, stats, fetched_at}` + кэш API-снапшотов. Атомарная запись через `atomic_write_json`. |
| `tests/test_profile_hub.py` | 18 тестов (см. ниже). |

### Profile Hub — разделы

1. **Основное** — аватар (Section+Thumbnail), имя, тег r!z3,
   описание, ДР, супруг(а), команда, «на сервере с <t:…:f>»,
   приглашения (rep_invites), компактный блок ранг·уровень·ELO·SR,
   репутация.
2. **Статистика** — ELO(+дельта), XP/уровень с 10-сегментным
   прогресс-баром, матчи/победы/поражения/WR, K/D/AVG, SR, финалы,
   серии, Ультиматум Соло.
3. **История** — единая лента по убыванию даты: Classic-матчи
   (тип, команды, K/D, ELO-дельта), Ultimatum Соло/Дуо, BR-места.
   Пагинация по 8, страницы клампятся, пустое состояние явное.
4. **Free Fire** — привязанный UID/регион, ник, CS/BR ранги,
   BR-игры/победы/KD из кэша, возраст снапшота. Кнопки владельца:
   Обновить (те же 6ч cooldown'ы, что `/ff info|stats`),
   Сменить UID (modal), Отвязать.
5. **Коллекция** — только `collection_policy.item_allowed` предметы;
   экипированные первыми; иконки `shop_{basic|premium|elite|special}`
   из Emoji Registry; пагинация по 12.
6. **Настройки** — read-only сводка редактируемых полей +
   подсказка `/player set bio|birthday` (кулдаун 7 дней сохранён).
   Доступна только владельцу профиля.

### Авторизация и приватность

- Публичные разделы (main/stats/history/ff/collection) видны всем.
- `settings` и все FF-действия — только `interaction.user.id ==
  profile.user_id`; проверка на каждом callback **и** повторно
  в `FFLinkModal.on_submit`.
- Навигация хаба доступна любому смотрящему публичных разделов
  (как раньше `/player profile @user`); `/top`-навигация — только
  автору сообщения (поведение старого view сохранено).
- Просмотр профиля **не создаёт** `player_stats` — только `get()`;
  `_default_stats` используется без записи (кроме явной записи
  ника member'а — существующее поведение `collect_profile_data`).
- FF-снапшот не содержит токенов/ключей — только публичные поля API.

### `/top`

`TopView`: select-критерий (5 метрик) + пагинация, топ-10 на
страницу, `🥇🥈🥉` + стабильная нумерация, маркер `▸` у своей
строки, дедупликация по `user_id` заложена в источниках
(SQL `ORDER BY …, user_id ASC`), пустые категории → явное
сообщение. Категория `ult_elo` — глобальная таблица
`ult_elo_ratings` (как в прежнем `/top`; guild-фильтра в источнике
нет — задокументированное ограничение).

### Зал славы

`services/hall_of_fame/*` уже CV2 (Container + категория-select +
баннер); записи компактные (~3–5 на категорию), все исторические
рекорды сохранены, правок не потребовалось.

### Совместимость

- `/player profile [@user]` — та же команда, теперь открывает хаб.
- `/player history`, `/player rank`, `/player set bio|birthday`,
  `/ff info|stats|ban|banner|wishlist`, `/booyah` — без изменений.
- Старые embed-view `UniversalLeaderboardView`/`HistoryView` файлы
  не тронуты (остались для возможных legacy-вызовов).
- `/profile` root-команда **не регистрировалась** — предложение
  интегратору ниже.

## Shared-file изменения (минимальный patch)

- `cogs/tournament.py`: `/player profile` → `build_profile_hub`;
  `/top` → `build_top_view`; 1 строка help-текста.
  Больше shared-файлов (`bot.py`, `groups.py`, `settings_registry.py`,
  renderer) **не изменялись**.
- `utils/ranks.py`: добавлены `RANK_TIER_EMOJI_KEYS` +
  `rank_emoji_key()` — только presentation; формулы/пороги
  `RANKS`/`rank_for_level` не тронуты, исторические результаты
  не пересчитываются.

## Данные и контракты

- `ff_links.json` в `DATA_DIR` — новый JSON-store (как прочие
  JSON-хранилища; PG-миграция не требуется, gate не тронут).
- История читает: `match_history` (PG), `ult_elo_history` (PG),
  `br_store.get_history_by_guild` (JSON, in-memory history).
- `collect_profile_data` — единственный источник соцполей
  (profile_card.py не менялся).
- Инвентарь: `inventory_store.get_player_inventory` (JSON) +
  `shop_store.get_item` + `collection_policy.item_allowed`.

## Тесты

- Новых: `tests/test_profile_hub.py` — **18 passed**.
  Покрыто: rank_* ключи, ff_links roundtrip + guild isolation +
  snapshot_age, merge/pagination/empty/br-записи истории,
  policy-фильтр коллекции (frames/pets отсекаются, unknown → deny),
  ff_snapshot_summary (stale/nickname/KD), все текстовые блоки
  разделов, owner-only FF-кнопки, TopView render/empty/disabled.
- Полный прогон: **2551 passed, 7 skipped** (~13 мин), HEAD
  `0a2128c0` + изменения сессии.

### Synthetic fixtures — примеры экранов

**Основное:**
```
## Kenzhe · тег r!z3

Играю в CS и BR.
🎂 14.03.2001
💍 Aruzhan
👪 Wolves
🟢 на сервере с <t:1717200000:f>

🔱 **Heroic** · Ур. 63 · **1 874 ELO** · 4.2 SR

🌟 Репутация: **128** · 📩 Приглашения: **12** · подтверждено **9**
```

**История:**
```
✅ Финал · <t:1704844800:d> · Wolves vs Eagles · 8/3 K/D · ELO +24
❌ Ультиматум · Соло · <t:1704931200:d> · ELO −18
✅ Battle Royale · <t:1705089600:d> · #1 · место #1
```

**Free Fire (владелец):**
```
UID `512345678` · регион RU
Ник: **KenzheFF**
CS: Грандмастер VI · BR: Алмаз I
BR игр: 342 · побед: 41 · K/D: 1.56
<# обновлено <t:1700000000:R> · данные устарели
[Обновить] [Сменить UID] [Отвязать]
```

**Коллекция:** `shop_*` иконки редкости + имя + «· экипировано»,
экипированные первыми; frames/pets/wardrobe/color_roles не
отображаются (fail-closed policy).

**Настройки (owner-only):** описание/ДР + подсказка команд
`/player set`.

**/top:** `## Топ по ELO` — `🥇 **Ace** — **2 000 ELO** · _10 побед ·
20 матчей_`, `… ▸` у своей строки, `Страница 1/3`, select критерия.

## Команды и callbacks

- `/player profile [@user]` — хаб (main).
- `/top` — новый TopView.
- Component custom_ids: `phub:{gid}:{uid}:{section}:{page}`,
  `phub:{gid}:{uid}:nav`, `phub:{gid}:{uid}:ff{link|refresh|unlink}`,
  `top:{gid}:{uid}:{category}:{page}`, `top:{gid}:{uid}:cat`.
  Все in-memory (timeout=None) — после рестарта бота кнопки
  перестают работать до повторного вызова команды (как HOF).
- `FFLinkModal` — `ff_uid` (5–15 цифр) + `region` (enum регионов).

## Ограничения / известные проблемы

1. `/profile` short command не добавлена — **нужно решение
   интегратора** (риск конфликта root-команд; предлагаемый патч:
   `@app_commands.command(name="profile")` → `build_profile_hub`,
   либо alias в `player_group`).
2. FF-UID привязка живёт в JSON (`ff_links.json`), не в PG —
   при масштабировании/репликации бота потребуется перенос
   (миграционный gate не трогали по ТЗ).
3. BR-история — best-effort: место игрока определяется по
   `results_snapshot[].name` (solo-формат); в командных форматах
   без совпадения имени место не показывается (запись о
   участии остаётся).
4. Ultimatum-лидерборд глобален (нет guild_id в `ult_elo_ratings`)
   — поведение унаследовано от старого `/top`.
5. Имена в ult_elo-лидерборде — `ID <discord_id>` (таблица не
   хранит имён); можно улучшить резолвом через guild.members —
   отложено.
6. `/player history` (старый embed) и хаб-история сосуществуют —
   старый оставлен для совместимости; единый источник данных
   `match_history` + ult + BR только в хабе.
7. Хаб не кэширует собранные данные между открытием разделов —
   `collect_hub_data` вызывается один раз при build; разделы
   history/collection догружаются лениво при первом входе.
8. `views/profile_view.py` (старый CV2) и `ProfileStatsButton`
   (`profstats:`) не тронуты — persistent-кнопка в старых
   сообщениях продолжает работать.

## Для интегратора

- Если нужна `/profile`: добавить root-команду, дублирующую
  `/player profile` без аргумента (только свой профиль),
  `ephemeral=False`, `view=build_profile_hub(guild, interaction.user,
  invoker_id=interaction.user.id)`. Никаких конфликтов с
  `player_group` нет — имя `profile` свободно в ROOT_GROUPS?
  **Проверить**: `player_group.name == "player"`, подкоманда
  `profile` — root `/profile` не занят (в `/help` есть категория,
  но команды нет).
- Feature flag для хаба не вводился (профиль — замена существующей
  команды, не новый feature); при желании A/B — флаг
  `feature.player_hub_enabled` уже существует в renderer,
  но хаб его не проверяет (по ТЗ флаги default OFF — здесь
  изменение поведения существующей команды, не новый функционал).
- Новых env/PG-миграций/permissions не требуется.
- `ff_links.json` — добавить в backup-список DATA_DIR при желании.

## Файлы

Изменены: `cogs/tournament.py`, `utils/ranks.py`.
Созданы: `services/profile_hub.py`, `views/profile_hub_view.py`,
`views/top_view.py`, `storage/ff_links_store.py`,
`tests/test_profile_hub.py`, `docs/refactoring5/SESSION12_HANDOFF.md`.
