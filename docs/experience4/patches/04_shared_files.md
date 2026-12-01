# SESSION 04 — patch requests для Session 08

Формат по SHARED_FILES.md. Все requests additive; rollback — удаление
ключей/файлов, без DROP.

## PR-04-1 → S3 `services/settings_registry.py`

```
Target: S3 services/settings_registry.py (после блока feature.* ~L89)
Change: добавить три SettingDef (имена утверждены в renderer_handoff.md §4):
  _reg(key="feature.tournament_hub_enabled", type="bool", default=False,
       module="feature", permission="feature_flags.manage",
       description="Турнирный хаб (Experience 4.0, Session 05)")
  _reg(key="feature.player_hub_enabled", type="bool", default=False,
       module="feature", permission="feature_flags.manage",
       description="Игровой хаб игрока (Experience 4.0, Session 06)")
  _reg(key="feature.info_panel_enabled", type="bool", default=False,
       module="feature", permission="feature_flags.manage",
       description="Информационные панели (Experience 4.0, Session 07)")
Reason: F-1 default OFF; без SettingDef panel_enabled() fail-closed → False.
Tests: tests/test_response_renderer.py::test_panel_enabled_unknown_key_fail_closed
Rollback: удалить три строки; флаги вернутся в unregistered → False.
```

## PR-04-2 → S5 `storage/db.py` — НЕ ТРЕБУЕТСЯ

Bindings store использует существующую таблицу `bot_settings`
(ключ `ui_bindings`, JSON). Новых таблиц/колонок нет — patch request
не нужен. Если 08 решит перейти на `ui_message_bindings` таблицу —
это отдельный additive patch; текущий store заизолирован.

## PR-04-3 → S1 `bot.py` — информационный, без кода

Renderer не требует регистрации views/cogs: это библиотека + сервис.
Dispatcher для `hub:`/`phub:`/`info:`/`cfg:` custom_id добавят
05/06/07 через свои patch requests (S1) — единый `parse_custom_id`
helper уже в `utils/design/custom_ids.py`.

## PR-04-4 → S6 `utils/design/meta.py`, `adapter.py` — без изменений

04 владеет S6 единолично; изменений не потребовалось — существующие
`compose`/`smart_view`/`wrap_all_commands` покрывают мигрированные
ответы.
