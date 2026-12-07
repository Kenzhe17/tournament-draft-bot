# I8 — Permanent Panels: статус и rollback-план

Ветка: `integration/presence-social-i8`.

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
