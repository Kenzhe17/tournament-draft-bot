# I8 — Permanent Panels: статус и rollback-план

Базовая интеграция: `integration/presence-social-i8`.
Перенос утверждённого дизайна: `feat/riz3-approved-design-integration`.

## Что интегрировано

- `ui_panel_bindings` (PostgreSQL) — единый реестр привязок
  «одна каноническая карточка на guild+slot»: CAS `bind`/`deactivate`,
  generation защищает от stale-кнопок (`storage/ui_bindings_store.py`,
  `services/panel_binding_guard.py`).
- `cogs/social_panels.py` — slot `social`: баннер `social.jpg`
  через существующий механизм `attachment://` + `discord.File`
  (файл `assets/social/social.jpg`; без файла art=None, выдуманных
  URL нет), статус первым блоком, «Выбрать статус» →
  `status_message_kwargs`. Публикация только `/socialpanel`.
- `services/social_private_hub.py` — ephemeral-маршруты
  `rz3:hub:v2:{guild}:{surface}:{route}`; defer до PG/Discord
  проверок; fail-closed authorize.
- `services/channel_routing.py` + `services/settings_registry.py` —
  маршрут `social` → `discord.social_channel_id`.
- Persistent views после рестарта: `cog_load` регистрирует view по
  активным привязкам без авто-отправки.

## Проверки I8.4

- Конкурентная публикация: CAS `expected_generation`; проигравший
  удаляет orphan-сообщение (`BindingConflict` → delete).
- Stale generation/кнопки: `panel_binding_guard.is_current` —
  fail-closed при любой ошибке.
- Повторные нажатия: каждый клик заново проверяет привязку и права.
- Рестарт: `cog_load` → `bot.add_view` для активных привязок;
  custom_id содержит guild_id — коллизий между гильдиями нет.
- `social.jpg`: доставляется как локальный файл через
  `attachment://`; edit дозакрепляет баннер только если его нет
  среди вложений. URL не выдумываются.

## Rollback-план

Откат = redeploy предыдущего SHA ветки. **`ui_panel_bindings`
НЕ удалять и НЕ делать DROP**: таблица — общая инфраструктура
постоянных панелей (slot `social` и последующие D8-панели).

- Старый код не знает таблицу — она инертна, данные не трогаются.
- Кнопки панелей после отката кода не диспатчатся (custom_id
  `rz3:hub:v2:*` неизвестен старой версии) — сообщения остаются
  статичными, ошибок нет.
- Повторный деплой возвращает dispatcher; привязки (guild, slot,
  channel, message, generation) остаются валидными — reconcile
  через `/socialpanel`.
- Если панель нужно снять без отката кода: деактивировать привязку
  `ui_bindings_store.deactivate(guild, slot, expected_generation=…)`
  и удалить сообщение — кнопки fail-closed через guard.

## I8.5 — постоянные D8-панели (9 слотов)

Общий протокол как у `social`: одна каноническая карточка на
guild+slot в `ui_panel_bindings`, CAS-bind, persistent views,
публикация только явной командой. Каналы — только настройки
`discord.*_panel_channel_id` (0 → fail-closed).

| slot | содержимое |
|---|---|
| `info` | утверждённый текст «добро пожаловать на наш сервер!» / FAQ(ephemeral) / правила / роли / Ticket deep link на карточку в #боты |
| `roles` | color+notif+booster selects — все disabled; booster role 1207709399016013887 только если есть на guild |
| `profile_hub` | «Мой профиль»/«Статистика» → ephemeral |
| `shop_hub` | «Магазин»/«Кошелёк» → ephemeral (SHOP 2.0 + реальные балансы) |
| `ticket_hub` | третья карточка в #боты; «Создать тикет» → ephemeral, ссылка только на активный bot-authored `ticket_panel` по его binding |
| `ticket_panel` | функциональная карточка тикетов (TicketView → ReasonModal → канал/архив/claim/close/reopen); публикуется только при активированном `cogs/social_tickets` |
| `ratings_{rep,voice,msgs}` | недельные топ-10: REP из reputation_transactions, войс из banner_voice_daily, сообщения из panel_message_daily; пагинация `rz3:rt:{kind}:{page}` (DynamicItem, binding guard) |
| `org` | согласованная OrgPanelView поверх канонической привязки; ACCESS_ROLE_ID=1566949895078940672, проверки при каждом взаимодействии — без переработки механики |

Публикация: `/d8panel <slot>` (admin). Специальная команда
`/d8panel bots` последовательно пересоздаёт три карточки #боты
в порядке Профиль → Магазин → Тикет. Старые сообщения удаляются
только после проверки активной привязки и автора-бота; затем
обновляется существующая Info-карточка, если она опубликована.
Эфемерные входы — через
`services/panel_factories.py` + `social_private_hub` (defer до PG,
authorize на каждом клике). Счётчик сообщений: `on_message` →
батч в памяти → flush в `panel_message_daily` раз в минуту
(только текстовые сообщения участников, без ботов/вебхуков/команд).

Предпросмотр: `tools/d8_panel_preview.py` → `docs/d8_panels_preview.html`
(реальные to_components → HTML mock; PG-карточки — честный fallback).

Тесты: `tests/test_d8_panels.py` (15, real-PG pgserver) +
`tests/test_social_panels.py` (11). Прогон на SHA bb6cf5b8:
61 passed (d8+social+shop2+profile_view).

## Ticket-система (cogs/social_tickets)

Функциональная TicketView остаётся отдельной панелью в канале
маршрута `tickets`; `ticket_hub` в #боты — только входная карточка.
Её приватный ответ проверяет текущую привязку `ticket_panel`,
канал маршрута и автора сообщения перед созданием ссылки.

Активация fail-closed, по guild — требуются ВСЕ:
`discord.ticket_category_id`, `discord.ticket_log_channel_id`,
`discord.ticket_staff_role_ids` (settings runtime) + активная
привязка `ui_panel_bindings` slot `ticket_panel` (публикация
`/d8panel ticket_panel`). Схема `social_tickets`/`social_ticket_events`
ставится `install_schema()` из `sql/social_tickets.sql` (additive).
Без конфигурации сервис не создаётся, кнопки `rz3:ticket:v1:*`
не регистрируются. Соцкарточка `social` несёт одобренный баннер
`assets/social/social.jpg` через `attachment://`.
