# SESSION 18 Handoff — Information & Identity

Ветка: `feat/social5-18-information-identity`
База: `integration/social-experience5` @ `0a2128c0`
Worktree: `tdb-social18`

## Что сделано

### 3. Welcome Card (`services/welcome_card.py`)

- Утверждённый контракт: title `welcome to r!z3, enjoy your stay!`,
  author-блок с именем/аватаром, `{mention} добро пожаловать ♡`,
  список каналов `✿・{info}/{roles}/{chat}`, footer с **реальным**
  `member_count` (без +1).
- Компактная social-карточка через `DesignView`/`section_text` —
  без MediaGallery-баннера и без кнопок.
- `assets/social/welcome_thumb.png` — опциональный маленький
  thumbnail справа; при отсутствии — аватар участника, затем текст.
- Каналы через configuration resolver: `INFO_CHANNEL_ID` env /
  `info_store` → `discord.roles_channel_id` /
  `discord.chat_channel_id` (settings_registry + env fallback).
  Невалидные/недоступные ID пропускаются (`_channel_ref` → None).
- Template override `admin_templates['welcome.card']` сохранён.
- Ровно одна реализация: `send_welcome_message()` используется и
  `on_member_join`, и `/welcometest`; конкурирующих listeners нет.

### 4. Information Hub (`services/info_content.py`, `info_renderer.py`,
`cogs/info.py`, `content/info/*`, `assets/info/*`)

- 8 разделов: about, rules, profile, tournaments, teams, economy,
  entertainment, faq (было 7 legacy-ключей).
- Сохранены flows `/info publish|update|status|validate`; добавлен
  `/info panel` (хаб, см. §7).
- `version = sha1(md)[:10]` (+`+nav` при включённой навигации) —
  идемпотентный update без дублей.
- Публичные карточки без внутренних команд/ID/админ-инструкций.

### 5. Help 5.0 (`services/help_guide.py`, `views/help_view.py`)

- 12 разделов, сгруппированных по назначению (не по cog):
  start, profile, community, tournaments, teams, economy, shop,
  games, ranks, rules — member; organizers, content — staff/owner.
- Audience: `member` / `staff` (`is_admin_check`) / `owner`
  (`BOT_OWNER_ID`). Staff-разделы не видны и не раскрываются
  обычным участникам (embed → None, ephemeral «недоступно»).
- Скрытые функции не упоминаются: Ranked MM, OCR, pets, wardrobe,
  удалённая модерация, legacy-игры, скрытые мини-игры, Cash Cup.
- `/help` в `cogs/tournament.py` переведён на `main_embed(user,
  guild)` + `HelpGuideView` (persistent select `info:help` +
  кнопка «Команды персонала» `info:help_staff` — recheck прав в
  callback).
- `/server welcome` продолжает использовать `GuideView` (alias
  `HelpPersistentView`) — серверный гайд сохранён.

### 6. Public Navigation (`services/info_panel.py`)

- Единая карта 8 пользовательских разделов —
  `docs/design/INFORMATION_ARCHITECTURE.md`.
- Хаб-сообщение: `build_hub_view()` — DesignView + persistent
  select `info:section`; карточки разделов получают кнопку
  «Навигация» `info:nav` → ephemeral select → ephemeral карточка.
- ACL не обходится: навигация открывает только публичный контент;
  приватные экраны остаются ephemeral.
- Tournament Hub / Player Hub не заменялись; маршруты будущих
  SESSION 11–17 задокументированы для интегратора.

### 7. Persistent Information Panels

- `sync_info_panel()` — CAS-протокол через `ui_bindings_store`
  (kind=`info_panel`): intent-first upsert → send → bind;
  recreate только при подтверждённом `NotFound`; временные ошибки
  Discord API → статус «повторите позже», новых сообщений нет;
  `force=True` — явное пересоздание.
- Persistent views `InfoNavPersistentView` / `InfoHubPersistentView`
  / `HelpPersistentView` регистрируются в `InfoCog.cog_load` —
  восстановление после рестарта по стабильным custom_id
  (`info:nav`, `info:section`, `info:help`, `info:help_staff`).
- Feature flag `feature.info_panel_enabled` — **default OFF**
  (settings_registry). При OFF: карточки без кнопки, `/info panel`
  возвращает skip-статус.

### 8. Automatic Server Banner (`services/banner/community.py`,
`publisher.py`, `cogs/banner_admin.py`, `storage/banner_store.py`)

- Два стиля: `community` (default) — «r!z3 / more than a game» +
  один реальный показатель (member_count/online), Soft Dark
  palette из `utils/design/colors.py`, заменяемый фон
  (`background=` / `BANNER_COMMUNITY_BG` / `community_bg.png`);
  `classic` — прежний «участник дня».
- `resolve_banner_style()`: param → env `BANNER_STYLE` →
  `banner_settings.style` → `community`.
- Content-hash no-op: `banner_settings.content_hash` +
  `community_content_hash()` (member_count/online/bg mtime) —
  `guild.edit` не вызывается при неизменном контенте
  (статус `unchanged`).
- Pipeline сохранён: voice-scan 60s, daily loop 00:05 Almaty,
  `banner_updates` журнал, `/banner preview|update|status|
  leaderboard|auto` + новый `/banner style`.
- `/banner preview` получил `style` и `synthetic` параметры;
  `tools/banner_community_preview.py` — offline PNG-превью
  (synthetic, без guild/DB).
- Rate limits: рендер через общий `_png_run_native` (admission
  control, ThreadPoolExecutor); Discord API-частота не выросла —
  no-op hash **снижает** число `guild.edit`.
- Ошибки: render fail → `failed` + последний баннер не тронут;
  источник недоступен → метрика опускается (нет ложных нулей).

### 9. Asset Contract

`docs/design/ASSET_REQUIREMENTS.md` — аватар, server banner,
welcome/marriage/birthday thumbnails: назначение, размеры, safe
area, fallback'и.

### 10. Channel & Role Audit

`docs/design/INFORMATION_ARCHITECTURE.md` §4 — read-only
предложение; ничего не применено.

## Новые команды / маршруты / flags

| Что | Где | Примечание |
|-----|-----|-----------|
| `/info panel [force]` | cogs/info.py | admin; за `feature.info_panel_enabled` |
| `/banner style <community\|classic>` | cogs/banner_admin.py | admin; сохраняет в banner_settings |
| `/banner preview style=… synthetic=…` | cogs/banner_admin.py | owner |
| `info:nav`, `info:section` | persistent | info_panel |
| `info:help`, `info:help_staff` | persistent | help 5.0 |
| `feature.info_panel_enabled` | settings_registry | default OFF |
| `discord.roles_channel_id`, `discord.chat_channel_id` | settings_registry | default 0 |
| env `ROLES_CHANNEL_ID`, `CHAT_CHANNEL_ID`, `BANNER_STYLE`, `BANNER_COMMUNITY_BG` | config.py | production-only через env |

## Shared-file patches (для интегратора)

- `config.py` — +`ROLES_CHANNEL_ID`, `CHAT_CHANNEL_ID` env.
- `services/settings_registry.py` — +2 int-ключа
  (`discord.roles_channel_id`, `discord.chat_channel_id`).
- `cogs/tournament.py` — `/help` на Help 5.0; удалены статические
  `_help_category_embed`, `_HELP_OPTIONS`, `GuideView`,
  `HelpGuideView`, `GuideSelectMenu`, `HelpGuideSelectMenu`
  (заменены `views/help_view.py`); `/server welcome` без изменений
  по смыслу (использует alias `GuideView`).
- `storage/banner_store.py` — `banner_updates.style`,
  `banner_settings.content_hash` (+DDL, геттеры/сеттеры).
- `cogs/info.py` — persistent views в `cog_load`, `panel` subcommand.

## Тесты

- Новые: `test_welcome_card.py` (9), `test_help_guide.py` (9),
  `test_banner_community.py` (6), обновлены `test_info_center.py`
  (13), `test_banner_publish.py` (FakeBannerStore +style/hash).
- Полный `pytest tests`: **2558 passed, 7 skipped**.

## Известные ограничения

- `welcome_thumb.png` отсутствует → карточка использует аватар;
  финальный art — по ASSET_REQUIREMENTS.
- `community_bg.png` — synthetic placeholder; финальный фон заменит
  его (cache инвалидируется по mtime).
- `/help` category embeds — классические `discord.Embed` (не V2) —
  сохранён формат старой справки; миграция на V2 — отдельная задача.
- `capabilities_for` async → `_caps()` в help_guide возвращает
  пустой набор; разделы caps не используют. При появлении
  env-зависимых разделов перевести embed-функции на async.
- Production Discord/PG/Railway не трогались; staging/prod разделены
  env'ами + `ALLOWED_GUILD_IDS`.
