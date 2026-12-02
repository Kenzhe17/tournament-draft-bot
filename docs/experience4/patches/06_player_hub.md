# SESSION 06 — patch requests для Session 08

Player Hub («Игровой центр»). Все requests additive; rollback —
удаление строк/файлов, без DROP и без изменения существующего
поведения.

## PR-06-1 → S1 `bot.py` — регистрация persistent dispatch + cog

```
Target: bot.py @ setup_hook (после блока ProfileStatsButton ~L399
        и в списке load_extension ~L377)
Change:
  1. В setup_hook, рядом с остальными add_dynamic_items:

       # Player Hub: dispatch по custom_id phub:<section>:<action>
       # (open/claim/menu) — persistent после рестарта.
       try:
           from views.player_hub import PlayerHubButton
           self.add_dynamic_items(PlayerHubButton)
       except Exception as e:
           logger.warning("player hub dynamic items init failed: %s", e)

  2. В списке load_extension:

       await self.load_extension("cogs.player_hub")

Reason:
  Кнопки публичной карточки и ephemeral-разделов имеют custom_id
  ``phub:*`` (utils/design/custom_ids, namespace уже зарегистрирован).
  Без add_dynamic_items dispatch после рестарта не восстановится.
  Cog даёт admin-команды /server player_hub publish|status|repair.
Tests:
  tests/test_player_hub.py — custom_id round-trip через
  build_custom_id/parse_custom_id, dispatch handle_action,
  persistent template views/player_hub.py::PlayerHubButton.
Rollback:
  Удалить два блока; панель остаётся в БД (ui_bindings), но кнопки
  перестают отвечать — флаг feature.player_hub_enabled=false и так
  отключает все callbacks (fail-closed).
```

## PR-06-2 → S3 `services/settings_registry.py` — канал панели

```
Target: services/settings_registry.py @ блок discord.* (~L529,
        рядом с discord.squad_hub_channel_id)
Change: добавить один SettingDef:

  _reg(key="discord.player_hub_channel_id", type="int", default=0,
       module="discord", min=0, permission="discord.manage",
       description="Канал карточки «Игровой центр» (Session 06)")

Reason:
  services/player_hub.resolve_panel_channel читает этот ключ через
  services/discord_cfg.channel_id как fallback-канал публикации
  (явный параметр команды → привязанный канал → эта настройка).
  Без SettingDef peek() вернёт default 0 — не ломает, но канал
  нельзя будет сохранить через Control Center.
Tests:
  tests/test_player_hub.py::test_publish_flag_off_no_side_effects
  (publish без настроенного канала → flag_off до Discord-операций).
Rollback:
  Удалить строку; ключ вернётся в unregistered → channel_id()=0.
```

## Без изменений (подтверждено)

- `services/settings_registry.py` feature-флаг
  `feature.player_hub_enabled` — уже зарегистрирован (Session 04,
  default OFF). Изменений не требуется.
- `utils/design/custom_ids.py` — namespace `phub` уже в
  KNOWN_PREFIXES. Изменений не требуется.
- `storage/ui_bindings_store.py` — generic kind/version store;
  `player_hub` используется как kind без изменений схемы.
- `cogs/groups.py` — server_group не изменяется: вложенная группа
  `phub_group` присоединяется в `PlayerHubCog.cog_load` по паттерну
  br.py/ultimatum.py.
- Reward-логика НЕ дублируется: daily claim идёт через существующий
  `storage/daily_bonus.claim_daily_bonus` (атомарная PG-транзакция),
  баланс/инвентарь/магазин/профиль — через существующие builders.
