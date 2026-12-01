# Patch request 01 — расширить `/admin server_audit` проверкой bindings

```
Target: cogs/server_audit.py + services/server_audit.py
  (оба НЕ в SHARED_FILES-реестре, но являются shared по факту —
   используются owner-only диагностикой; изменение только additive)
Change:
  1. В services/server_audit.py добавить опциональную секцию
     "binding_diagnostics" в build_server_snapshot() ИЛИ новый
     helper build_binding_report(guild) -> dict, который вызывает
     services.binding_diagnostics.diagnose_bindings(guild,
     fetch=True, specs=BINDING_SPECS).
  2. В cogs/server_audit.py добавить подкоманду
     /admin server_audit bindings (или флаг), которая после
     существующих owner/guild проверок (audit_allowed) и defer
     вызывает diagnose_bindings и отправляет JSON-файл так же,
     как основной снапшот (тот же ephemeral file-паттерн,
     MAX_REPORT_BYTES cap, read-only).
  3. Сохранить все существующие гарантии: allowlist-only,
     fail-closed audit_allowed, без message history/secrets.
Reason:
  Текущий снапшот покрывает только CHANNEL/ROLE_CONFIG_KEYS —
  15+ bindings (ACCESS_ROTATION_CHANNEL_ID, ACCESS_ROLE_ID,
  VOICE_CONTROL_*, CASHCUP_*, все discord.* PG-настройки)
  не проверяются. binding_diagnostics различает
  missing/forbidden/unknown — «нет ресурса» не смешивается
  с «не удалось проверить» (429/timeout → unknown).
Tests:
  tests/test_binding_diagnostics.py (11 тестов: статусы,
  wrong_type, forbidden, timeout→unknown, кэш, fetch=False,
  отсутствие write-методов). Дополнительно — сериализация
  diagnose_bindings в report_json_bytes.
Rollback:
  Удалить подкоманду/секцию; services/binding_diagnostics.py
  остаётся безвредным read-only модулем.
```

Примечание: `services/binding_diagnostics.py` уже добавлен в этой
ветке (`feat/exp4-01-config-integrity`) — patch нужен только для
точек вызова в cogs/server_audit.py.
