# SESSION 13 — Squad Hub 3.0: HANDOFF

**Branch:** `feat/social5-13-squad-hub`
**Base:** `integration/social-experience5` @ `6417697353b9464c7b591b1b45414edc3397936a`
(synchronized after Wave II closure + freeze record; PR #103)
**Scope:** squads as social identities on top of existing
PG-authoritative team mechanics. No second team system, no team
economy/levels/achievements, no new capacity rules.

---

## 1. Что изменено в этой сессии (hardening pass)

| Область | Изменение |
|---------|-----------|
| CAS snapshot | Все переходы `ui_bindings` (kind=`squad_hub`) выполняются с `expected_version` из согласованного `_hub_snapshot()` — Wave II `snapshot()` + consistency check (item.version ≤ kind_version, latest ∈ items). CAS-конфликт → re-read/reconcile, никогда unconditional overwrite. Per-guild `asyncio.Lock` — только coalescing; корректность независимых издателей (и процессов) — на CAS. |
| Unknown delivery | Reconcile сканирует `channel.history(limit=None, after=snowflake(intent.ts))` — авторитетная проверка отсутствия nonce, а не «последние 50». Лимит скана 500 сообщений / таймаут 30с. Forbidden/timeout/неполный скан/кэш-мисс канала → `unknown`: intent сохраняется, дублирующая публикация блокируется. |
| Proof of ownership | Сообщение принимается только если `author.id == bot.user.id` AND guild совпадает AND channel совпадает AND nonce в тексте. Скопированный nonce в чужом сообщении привязку не создаёт. |
| NotFound vs Forbidden | `_fetch_hub_message` → tri-state `found`/`not_found`/`unknown`. Только подтверждённый NotFound (сообщение ИЛИ канал через `fetch_channel`) разрешает замену привязки и републикацию. Forbidden/HTTPException/таймаут → unknown: привязка сохраняется, ensure/refresh/restore/adopt — fail closed. |
| Confirm protocol | `_confirm_hub_publish` — отдельный CAS-цикл после send (версия могла уйти за время send): published+intent-removal CAS'ом; обнаруженный чужой published → наш send удаляется как доказанный дубль; persistent store failure → intent помечается `unknown` для последующего reconcile. |
| Persistent callbacks | Отправляемая карточка использует те же `hub_buttons()` (Button-классы с callback), что и `SquadHubView` — auto-registration discord.py даёт рабочие кнопки в сессии; `_register_hub_view` явно регистрирует `SquadHubView` для adopted/reconciled/restored сообщений (один раз на message_id, `_HUB_VIEW_BOUND`). Глобальная регистрация в `cog setup` покрывает dispatch по custom_id; дублирующих DynamicItem нет. Все 5 hub-callbacks проверяют `interaction.guild`. |
| Визуальный redesign | `render_hub_card` — Social-Aesthetic compact card: `♡ find your people` / `## squad hub` / `Найди своих. Играй вместе.` / Separator / счётчики `Команды · Ведут набор · Ищут команду` (реальные PG-счётчики) / Separator / 5 действий / muted-футер `-# squad hub · <nonce>` (минимум технического шума, reconcile сохранён). Registry-эмодзи (`rz_heart/group/bell/search` + unicode fallbacks), `colors.SIGNATURE`. Без новых emoji-ключей. |
| Emoji pass | `squad_panels.py` (`_btn` + `emoji_component`), `team_recruit_view.py` (3 persistent кнопки + invite DM), `squad_hub_view.py` (5 hub-кнопок + `hub_menu_view`). Только существующие registry-ключи: search, sparkle, chat, group, invite, check, cross, draft, lock, settings. |

### Integration residuals (Wave III pass)

| Residual | Реализация |
|----------|-----------|
| Intent timestamps | Payload intent'а: `ts` — исходное время создания, `updated_at` — время последнего перехода, оба сохраняются при pending→unknown→recovery. `_mark_intent_unknown` мёржит payload, не сбрасывая `ts`. |
| Nonce-фехтинг | Все переходы intent'а проверяют фактическую идентичность (channel_id + nonce из snapshot-items) поверх `expected_version` CAS: `_confirm_hub_publish` снимает intent только при совпадении nonce; при чужом nonce → `'orphan'` (msg удаляется, привязкой не становится); `_mark_intent_unknown` — no-op при mismatch, при пустом слоте восстанавливает unknown-маркер со своим nonce. `_reconcile_intent` работает с тем intent'ом, что прочитан в snapshot — version CAS отклоняет конкурентную перезапись. |
| TTL ≠ авторизация send | Доказанное отсутствие nonce больше НЕ снимает intent сразу: первый проход ставит `recovery=True` + `updated_at=now` (state=unknown, nonce/ts сохранены) и блокирует send на `_HUB_INTENT_TTL`; только recovery старше TTL → `_clear_intent` → publish. `blocked` планирует `_schedule_hub_ensure_retry` — отложенный coalesced re-ensure (ensure на старте больше не позовут, карточка публикуется сама по истечении окна). При живом published-binding recovery-окно пропускается (publish-путь недостижим). Свежий pending <TTL — блокирует как раньше. |
| Ambiguous delivery | Неполный скан/Forbidden/timeout/кэш-мисс → `unknown`, intent сохраняется, publish блокируется (без изменений, покрыто тестами). |
| Orphan callbacks | `hub_message_is_bound(guild, channel, message)` — True только для текущей published-привязки. Все 5 hub-кнопок проходят `_require_bound_card`: orphan/устаревшая/неподтверждённая карточка → ephemeral-отказ; ephemeral `hub_menu_view` (личное управление) освобождён. Confirm `'failed'`/`'orphan'` → дубль удаляется или остаётся inert до reconcile — «живой» привязки без binding нет. |
| Shared publication regressions | `tests/test_response_renderer.py` — `test_bindings_snapshot_consistent_items_version`, `test_bindings_payload_transition_fields` (рядом с SESSION 11 binding-тестами): snapshot-целостность items+version, per-item payload переходов, CAS fencing. |

Файлы: `services/squad_service.py`, `views/squad_hub_view.py`,
`views/squad_panels.py`, `views/team_recruit_view.py`,
`tests/test_squad_hub_bindings_pg.py`, этот документ.
`storage/ui_bindings_store.py` — integrator-owned, НЕ менялся
(используется новый Wave II `snapshot()` API).
Shared-файлы (`bot.py`, `storage/db.py`, `settings_registry.py`,
`response_renderer.py`, `cogs/tournament.py`) не трогались.

---

## 2. Новые интерфейсы

### `services/squad_service.py`

- `HUB_KIND = "squad_hub"` — kind привязки.
- `render_hub_card(stats, nonce="")` — nonce в muted-футере
  `-# squad hub · <nonce>`; кнопки — `hub_buttons()`.
- `ensure_hub_card(bot, guild)` — lock(coalescing) →
  `_ensure_hub_card(bot, guild)` — CAS-loop (≤4 попыток):
  snapshot → intent? (fresh pending <120с → None; иначе
  reconcile) → published? (tri-state fetch) → legacy adopt →
  publish.
- `_hub_snapshot(guild_id) -> (items, version) | None` —
  согласованная пара через `snapshot()`+`get()`+consistency
  check; None → fail closed.
- `_resolve_hub_channel(guild, channel_id)` →
  `('ok',ch)|('gone',None)|('unknown',None)` — кэш-промах
  разрешается авторитетным `fetch_channel`.
- `_fetch_hub_message(guild, binding)` →
  `(msg,'found')|(None,'not_found')|(None,'unknown')`.
- `_reconcile_intent(guild, intent, bot, *, expected_version,
  published=None)` → `('published',msg)|('absent',None)|
  ('unknown',None)|('blocked',None)|('conflict',None)`;
  скан `history(limit=None, after=ts-snowflake)`, cap
  `_HUB_SCAN_LIMIT=500`, timeout `_HUB_RECONCILE_TIMEOUT=30с`;
  `'blocked'` — recovery-окно идёт.
- `_confirm_hub_publish(guild, channel, msg_id, nonce)` →
  `('bound',None)|('duplicate',other_msg)|('orphan',None)|
  ('failed',None)`; nonce-фехтинг intent'а.
- `_adopt_legacy_hub_state(guild, bot, *, expected_version)` →
  `('adopted',msg)|('none'|'dead'|'unknown'|'conflict',None)`;
  усыновляет только author==bot сообщения.
- `_mark_intent_unknown` (nonce-fenced, сохраняет `ts`,
  пишет `updated_at`), `_clear_intent`, `_register_hub_view`,
  `_find_intent`, `_intent_nonce`, `_hub_message_proven`,
  `_snowflake_after`, `_bot_user_id`, `hub_message_is_bound`,
  `_schedule_hub_ensure_retry` (+ `_HUB_ENSURE_TASKS`/
  `_HUB_ENSURE_CTX`).
- `_do_hub_refresh` / `restore_hub_views` — snapshot + tri-state.

### `storage/team_store.py`

- `TeamStore.guild_member_ids(guild_id) -> set[int]` —
  PG `SELECT DISTINCT unnest(members)`; PG-сбой →
  `TeamStoreError("membership_unknown")` (fail-closed).

---

## 3. Инварианты членства (без изменений)

- PG — единственный авторитет: `get_membership` /
  `resolve_by_name` / `get_captain_team` / `guild_member_ids`.
- Advisory-lock + `FOR UPDATE` транзакции для всех roster-операций;
  atomic accept invite/application; `_captain_gate_on`;
  `_tournament_blocked_on` + `locked_team_on` snapshots;
  `diagnose_membership` — read-only диагностика; никакого
  PG→JSON fallback при сбое (fail-closed `membership_unknown`).

## 4. Recruitment state machine / LFG / invites / tournament

Без изменений по механике (см. предыдущую версию handoff):
`join_mode` open/applications/closed/password; одна привязанная
карточка на команду; PR #57 contract (настройка канала → bind
новой → delete старой); LFG 72ч TTL + deactivate при join;
invite 24ч / application 48ч TTL; squad membership ≠ tournament
roster (snapshot boundary сохранён).

## 5. Profile / Whoami совместимость

- `services/profile_hub.py` — team summary через
  `team_store.get_membership` (PG-авторитет, Wave I сохранён).
- `services/whoami.py::_whoami_squad_line` — та же строка
  членства + активный LFG (Wave II сохранён).
- Никаких вторых profile/statistics store; social privacy
  контракты не менялись.

## 6. Visual contract — before/after

**Before (Session 12):**

```
[Container accent=#a83fff]
  ## r!z3 | SQUAD HUB
  Найди команду. Собери состав. Играй вместе.
  **Всего команд:** 12   **Ведут набор:** 5   **Ищут команду:** 3
  -# squad-hub:a1b2c3d4e5f6
  [Найти команду] [Создать команду] [Ищу команду] [Моя команда] [Приглашения]
```

**After (Session 13):**

```
[Container accent=#b9a2db]            ← colors.SIGNATURE
  ❤️ find your people
  ## squad hub
  Найди своих. Играй вместе.
  ─────────────────────────────
  👪 **Команды:** 12
  🔔 **Ведут набор:** 5
  🔍 **Ищут команду:** 3
  -# squad hub · a1b2c3d4e5f6        ← muted ref, не баннер
  [🔍 Найти команду] [✨ Создать] [💬 Ищу команду] [👪 Моя команда] [📩 Приглашения]
```

(Synthetic component dump — unicode fallbacks; при загруженных
`rz_*` emoji подставляются custom-теги через `rz_em`/
`emoji_component`.)

Прочие squad-поверхности (каталог, LFG, приглашения, заявки,
карточка команды, рекрутинговая карточка, invite DM) уже
используют `DesignView`/`CardBuilder`/`muted()`/`fmt_sr` —
добавлены registry-эмодзи на primary actions; fabricated stats,
баннеры и новые механики не вводились.

## 7. Shared-file changes

Нет. `bot.py` (startup: `restore_hub_views` + `ensure_hub_card`),
`storage/db.py`, `settings_registry.py`, `response_renderer.py`,
`cogs/tournament.py` — не трогались. `ui_bindings_store.py` —
только потребление нового `snapshot()` API (integrator-owned).

## 8. Regression evidence

`tests/test_squad_hub_bindings_pg.py` — **37 passed** (real
pgserver), включая кейсы Session 13 hardening и Wave III
residuals:

- two independent publishers без lock (stale snapshots) → 1 send;
- publisher awaiting send while fresh pending intent exists →
  блокировка (recovery не обгоняет send);
- unknown delivery, сообщение старше последних 50 → глубокий
  скан находит, bind без republish;
- Forbidden при fetch bound-сообщения → binding сохранён,
  републикации нет;
- Forbidden при history scan → intent сохранён, publish
  заблокирован;
- channel cache miss → `fetch_channel` авторитетно находит;
- channel gone (NotFound) → republish в настроенный канал;
- CAS conflict при confirm → duplicate detection, наш send
  удалён;
- racing send vs concurrent published → дубль удалён,
  возвращено авторитетное;
- legacy adopt CAS dedup (2 издателя) и adopt-vs-intent race;
- restart after send before binding commit (stale pending +
  ghost) → reconcile bind, send=0;
- copied nonce в чужом сообщении и сообщении другого guild →
  отклонены;
- persistent view зарегистрирован для published/reconciled/
  adopted сообщений;
- visual contract: header/title/desc/counters/5 действий/
  unicode-fallback эмодзи/muted nonce;
- `guild_member_ids`: authoritative, atomic join tracking,
  PG-unavailable → `membership_unknown`.
- Residuals: `ts`/`updated_at` сохранены при pending→unknown;
  `_mark_intent_unknown` fenced по nonce (foreign no-op);
  confirm `'orphan'` при перехваченном intent'е и `'bound'`
  без снятия чужого intent'а; recovery-gate — stale pending
  с доказанным отсутствием блокирует send до TTL, затем
  публикует; recovery пропускается при живом published;
  `hub_message_is_bound` + `_require_bound_card` — orphan
  карточка получает ephemeral-отказ, ephemeral-меню работает.

- `tests/test_response_renderer.py` — **+2 shared publication
  regressions** (`snapshot` items+version consistency,
  payload transition fields + CAS fencing) рядом с
  SESSION 11 binding-тестами; файл **36 passed**.
- Squad/team suite (`test_squad_hub_pg`, `test_squad_compact_ui_30`,
  `test_squad_ui_21`, `test_ui_bindings_pg`, `test_team_panel_hotfix`,
  `test_team_membership_consistency_pg`, `test_guild_isolation`) —
  **139 passed**; focused run после residuals —
  **195 passed** (hub bindings + renderer + squad/team).
- Полный `pytest tests/` — **2799 passed, 7 skipped**
  (13m43s) на exact HEAD после residuals pass и merge
  `64176973` (integration base).

Тесты, ошибочно ожидавшие автоперепубликацию после неполного
nonce-скана, обновлены: неполный/неудачный скан теперь —
`unknown` state с сохранением intent (fail closed).

## 9. Known limitations

- `squad_hub_state` (legacy) не пишется сервисом; adopt-path
  читает его одноразово. Удаление — только явным решением.
- Reconcile: cap 500 сообщений после intent.ts — при более
  глубокой истории и редкой потере pending-intent теоретически
  возможно `unknown` → карточка не публикуется до ручного
  вмешательства (fail closed, безопасное направление).
- Recovery-gate: после доказанного отсутствия nonce повторная
  публикация откладывается на `_HUB_INTENT_TTL` (одно
  recovery-окно) — осознанная цена за защиту от send
  «в полёте» исходного издателя.
- `history(after=snowflake)` опирается на серверную фильтрацию
  по snowflake; `intent.ts` пишется до send — окно покрывает
  все возможные доставки этого intent'а.
- `_PENDING_TRANSFERS`/`_PENDING_EXITS`/`_UI_STATE` — per-process.
- Два одновременно живых published-биндинга (теоретический
  остаток после экзотических сбоев confirm) — `_binding_items`
  берёт новейший; старое сообщение может остаться видимым
  дублем до ручной чистки.
- Live Discord/staging E2E — NOT RUN.
