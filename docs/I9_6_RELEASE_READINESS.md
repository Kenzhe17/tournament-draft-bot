# I9.6 — Final Visual Integration & Release Readiness

Ветка: `integration/presence-social-i8`. Production deploy, реальные
изменения Discord-сервера и финансовые операции НЕ выполнялись.

## 1. Заморозка утверждённого дизайна

Источник: `riz3_I9_6_approved_visual_handoff.zip` (SHA256SUMS сверен).

| Панель | Иллюстрация | Статус |
|---|---|---|
| Info | `assets/panels/info.webp` (736×414, owner) | ✅ интегрировано — `attachment://` + File при publish |
| Роли | `assets/panels/roles_top.webp` + `roles_bottom.webp` (716×256 ×2, NieR:Automata, owner) | ✅ top/bottom galleries в `build_roles` |
| Социальное | `assets/social/social.jpg` — SHA256 идентичен handoff | ✅ уже было интегрировано (I8), без изменений |
| Организаторы | Годжо — исходный арт НЕ предоставлен | ⛔ **БЛОКЕР**: скачанный кадр с hindustantimes — grayscale, права не подтверждены; композиционный макет НЕ использован как арт. Панель публикуется без изображения |
| FAQ / правила / репутация | без артов | ✅ соответствует |
| Мини-игры | без манга-иллюстраций | ✅ G2.3 без декоративных артов |

Изменений текстов/кнопок/структуры утверждённых панелей нет —
добавлены только медиа-вложения (`PANEL_ART` в `services/d8_panels.py`,
`publish_panel` прикрепляет File при send и только недостающие
attachments при edit). `org` — зафиксированный блокер, не подмена.

`asset_manifest.json`: +3 записи `panels/*` (sha256, источник).

## 2. Unified Final Preview

**`docs/riz3_final_preview.html`** (3.2 MB, самодостаточный — все
изображения data URI). Генератор: `tools/final_preview.py`.

Содержимое:
- Все постоянные D8-панели — **реальные** `to_components()`
  (info/roles с иллюстрациями и заполненными селектами каталога,
  hubs, ratings с demo-строками, org OrgPanelView, social card,
  ticket_panel — честный fail-closed);
- ephemeral-фабрики (bots/*, info/faq, tickets/open) — real или
  fail-closed;
- Presence Social — demo-карточка (внешний сервис недоступен в
  preview; помечено DEMO);
- **20 цветовых оформлений** — точные HEX-градиенты из
  `catalog.json` + иконки + пример «справа от никнейма»;
- **9 дополнительных значков** (3 notif + 6 functional, admin-only
  помечены);
- **15 core-эмодзи** — PNG + ключ + Unicode fallback + карта
  использования;
- **4 мини-игры G2.3/G3** — таблица правил из `game_rules.py`
  (кэфы, лимиты, RTP), реальные PNG-рендеры, оригинальные GIF
  монеты (анимированные data URI);
- Whoami, Quiz Time, магазин/коллекция/кошелёк/рейтинги — DEMO;
- Переключатели **тёмная/светлая тема** и **mobile/desktop**;
- Теги происхождения: REAL / DEMO / FAIL-CLOSED / БЛОКЕР.

## 3. Booster Role Lifecycle

`services/booster_role_lifecycle.py` + `cogs/booster_roles.py`:

- Снимаются **только** managed booster-роли: `GROUP_BOOSTER` ∩
  `discord.role_map` ∩ реально висящие на участнике. Обычные цвета,
  уведомления, функциональные, админские и сторонние роли не
  затрагиваются.
- Двойная перепроверка: свежий `fetch_member` при входе и повторно
  перед `remove_roles` — возврат бустера между проверками → skip.
- Неопределённость (Discord down, fetch fail, roles unknown) →
  ничего не снимаем; иерархия `bot.top_role` проверяется.
- Per-member asyncio lock, rate limit 30 оп/мин + cooldown 5с,
  аудит `data/booster_role_audit.jsonl`.
- `sweep_guild` — восстановление после рестарта/пропущенных событий
  (dry-run по умолчанию); `/boosterstrip dry|apply` — admin,
  ephemeral, без авто-мутаций при старте.
- **Флаг `RIZ3_BOOSTER_STRIP_ENABLED` — выключен по умолчанию**;
  в production не активируется до разрешения владельца.
- Тесты: `tests/test_booster_role_lifecycle.py` — **11/11**
  (only-managed, state-change гонка, fetch failure, dry-run,
  sweep, флаг, unmanaged role).

## 4. Discord Asset Provisioning

`tools/discord_provision.py` — 44 ресурса (29 ролей + 15 эмодзи):

- `--snapshot file.json` — полностью offline dry-run (проверен:
  29 ролей desired, use_existing без дублей, role_map_suggestion,
  конфликты duplicate names, лимиты 250 ролей / 50+50×tier эмодзи,
  boost tier ≥2 для gradient/role icons, иерархия, manage_roles);
- `--live --guild-id` — read-only аудит реального сервера;
- `--apply` — создание через `guild.create_role(color,
  secondary_color, display_icon)` / `create_custom_emoji`;
  **default OFF**, только после разрешения владельца;
- Идемпотентность (use_existing), журнал
  `data/provision_journal.jsonl`, rollback_plan в отчёте.
- Тесты: `tests/test_discord_provision.py` — **8/8**.

Dry-run отчёт (образец, snapshot с 3 ролями/2 эмодзи):
27 create / 2 use_existing ролей; 13 create / 2 use_existing эмодзи;
warnings по tier/permissions — пусто при tier=2+manage_roles.
Реальный отчёт по живому серверу — после owner snapshot/live-прогона.

## 5. Release gate

- **pytest**: финальный прогон на SHA — см. §7 (обновляется по
  завершении). Предыдущий чистый прогон: 4048/7skip/0fail.
- **economy_bridge**: повторно **7/7 passed** на свежей
  `econ_bridge_test` (pgserver + TEST_DATABASE_URL +
  ALLOW_LOCAL_TEST_DB=1) — в CI не skip.
- **React build**: `npm run build` OK (65 modules).
- **Docker**: локального Docker нет → CI. Workflow
  `reconstruction.yml` обновлён: triggers += ветка
  `integration/presence-social-i8` (pytest + panel build +
  docker build/smoke на ubuntu-24.04). Отчёт CI — после push.
- **Миграции**: новых таблиц нет; `install_schema` аддитивен;
  `discord.role_map` — настройка; `RIZ3_BOOSTER_STRIP_ENABLED` —
  env-флаг (default off); ассеты — файлы.
- **Backup/restore**: `tools/riz3_backup.py` (SHA-256 digest,
  pg_dump custom format, verify, offline-only, никогда не
  восстанавливает в live) + `/backups/status` в Control Center —
  без изменений с I8.6.
- **Restart recovery**: `cogs/games/recovery.py`, presence ops
  recovery, nickname ops recovery, booster sweep (dry-run),
  ui_bindings persistent views — покрыто PG-тестами.
- **Совместимость сценариев**: полный pytest — единственный
  авторитетный чек (см. §7).

## 6. Staging readiness

Изолированная среда (НЕ production): отдельный Discord-сервер,
токен, БД. Чеклист:

1. Развернуть SHA → `install_schema` на копии/новой БД.
2. Создать 29 ролей по `catalog.json` (точные HEX, иконки PNG,
   порядок: notification < functional < color < admin выше бота?),
   заполнить `discord.role_map`; `tools/discord_provision.py
   --live` → сверить отчёт.
3. Загрузить 15 эмодзи → `EMOJI_ASSET_*`; проверить 16–20px
   читаемость на светлой/тёмной темах.
4. `/d8panel` все слоты → проверить иллюстрации, селекты ролей,
   взаимоисключение, бустер-гейт, рестарт (кнопки живы).
5. `RIZ3_BOOSTER_STRIP_ENABLED=1` ТОЛЬКО на staging → проверить
   lifecycle; `/boosterstrip dry` перед apply.
6. Gradient/role icons — реальный клиент desktop+mobile; если
   premium_tier < 2 — зафиксировать ограничение, НЕ подменять.
7. Ephemeral-флоу, whoami/quiz/ивенты/турниры/ставки, Control
   Center — полный пользовательский прогон.

## 7. Финальная верификация

Финальный SHA: **`2949d1e6`** (код `57513784` + docs-коммиты;
код идентичен проверенному).

- `pytest tests/`: **4068 passed, 7 skipped, 0 failed** (903s,
  real-PG pgserver). 7 skipped — только `test_economy_bridge_pg.py`
  без `TEST_DATABASE_URL`; на отдельной БД `econ_bridge_test`
  повторно **7/7 passed**.
- `npm run build` (panel): OK — tsc + vite, 65 modules.
- CI: `.github/workflows/reconstruction.yml` triggers += ветка —
  pytest (с TEST_DATABASE_URL → bridge не skip), panel build,
  docker build+smoke исполнятся на GH runner после push.
- economy_bridge: 7/7 (отдельная БД)
- booster lifecycle: 11/11; provisioning: 8/8; role_catalog: 12;
  d8_panels: 17; nickname_change: 18

## 8. Оставшиеся блокеры

1. **Org-иллюстрация (Годжо)** — исходный арт не предоставлен,
   права не подтверждены → панель без изображения.
2. **44 Discord ID** — роли/эмодзи создаются владельцем;
   provisioning tool готов (dry-run/--apply по разрешению).
3. **Staging E2E** — нужна изолированная среда.
4. **CI/Docker** — прогон после push ветки (workflow обновлён).
5. **Booster strip в production** — флаг выключен; включение
   только после staging-проверки и разрешения владельца.
6. **Gradient/role-icon отображение** — зависит от premium_tier;
   проверяется в staging.
