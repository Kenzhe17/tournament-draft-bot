# Experience 4.0 — Least Privilege Plan (Session 02)

Дата: 2026-12-01. Ветка `feat/exp4-02-permissions-audit`.
Base `integration/experience4` @ `2a41d63e`. Snapshot:
`riz3-server-audit-1196165488565289012.json` (guild
`1196165488565289012`).

**Принцип:** план НЕ применяется этой сессией. Любые изменения ACL —
через владельца/03 после owner decisions. Откат каждого пункта —
обратное изменение role permissions / channel overwrite в Discord UI
(без миграций БД, мгновенно, без кода).

---

## 1. Per-role анализ (все 49 ролей)

Формат: current → required → candidate removals → blast radius →
tests → rollback. «UNKNOWN holders» — member assignments вне snapshot.

### 1.1 Роли с `administrator` (12) — приоритет P0

| # | pos | role_id | name | managed | current perms | required (hypothesis) | candidate action |
|---|-----|---------|------|---------|---------------|------------------------|------------------|
| 1 | 48 | 1418740743723421757 | `''` (нечитаемое имя) | no | 51 perms (все) | UNKNOWN — вероятно legacy/тестовая админка | **Owner: идентифицировать read-only.** Если мёртвая — снять роль у держателей + удалить/переименовать; если живая админка — переименовать, сузить до нужного набора |
| 2 | 47 | 1454531896305254614 | `឵឵` | no | administrator only | UNKNOWN — возможно временная админка «Khmer»-роли (одноимённая managed `឵឵` на pos 11 — voice-only) | Owner: идентифицировать. Если дубликат/временная — отозвать administrator |
| 3 | 46 | 1554431369117962301 | `r!z3` | yes | administrator | роль-идентичность (цветная), не админ-функция | Снять administrator → оставить цвет/hoist. Проверить, что managed-интеграция не сбрасывает perms |
| 4 | 45 | 1570049843978567722 | `r!z3 Arcade` | yes | administrator | то же | то же |
| 5 | 44 | 1563599235864076300 | `Xenon` | yes | administrator | то же | то же |
| 6 | 43 | 1563600863002501352 | `Vetox` | yes | administrator | то же | то же |
| 7 | 41 | 1563227889913045026 | `․ Fibra ‧` | yes | administrator + 8 | voice/connect базовые | administrator → убрать; оставить connect/speak |
| 8 | 40 | 1556605689915248641 | `․ TempVoice ‧` | yes | administrator + 15 | temp-voice доступ (connect к temp-каналам) | **Owner decision (F-11):** если роль выдаётся боту temp-voice для управления каналами — оставить manage_channels НО убрать administrator; если пользовательская — убрать administrator, оставить connect/create-invite; убрать бессмысленные deny-overwrites на каналах |
| 9 | 39 | 1561677675599233038 | `․ DJ ‧` | yes | administrator + 13 | connect/speak | убрать administrator + manage_guild/manage_roles/manage_messages/view_audit_log |
| 10 | 38 | 1269153444904702016 | `․ Juniper ‧` | yes | administrator + 21 | connect/speak | убрать administrator + ban/kick/manage_*/mention_everyone |
| 11 | 37 | 1199406266783637668 | `․ Stat ‧` | yes | administrator + 10 | connect/embed | убрать administrator + manage_channels/manage_roles/bypass_slowmode/view_audit_log |
| 12 | 36 | 1562769244142440498 | `․ Wave ‧` | yes | administrator + 19 | connect/speak/priority_speaker | убрать administrator + manage_*/mute_members/set_voice_channel_status |

**Blast radius снятия administrator:** участники этих ролей потеряют
доступ ко ВСЕМ private-каналам (PRIVATE, AUDIT, MM pool, id-пароль
останется read т.к. public, приват-админ), модерационным командам,
управлению каналами/ролями. Если кто-то из держателей — реальный
админ, нужен другой admin-механизм (owner или отдельная admin-роль
с явным набором perms, НЕ administrator).

**Tests:** synthetic persona matrix (уже в permissions_matrix.md);
live на staging guild — проверить, что temp-voice/role-бот
интеграции продолжают работать после снятия administrator
(особенно TempVoice — F-11).
**Rollback:** вернуть `administrator` в role settings — мгновенно,
без кода.

### 1.2 Managed не-admin роли

| pos | role_id | name | current | required | action |
|-----|---------|------|---------|----------|--------|
| 42 | 1571186305059000403 | `Railway Agent` | 7 perms (send/read/threads/react/attach) | интеграция Railway deploy-уведомлений? | Owner: подтвердить необходимость; если бот-нотификатор — perms достаточны, оставить |
| 11 | 1207709399016013887 | `឵឵` | connect+speak | доступ в приватные voice (Say/Girls/r!z3/r!z3) | **оставить — эталон least-privilege роли**; НЕ путать с admin `឵឵` (pos 47) |

### 1.3 Роли маркеры/конфиг (0 perms — сила только в overwrites/app-checks)

| pos | role_id | name | использование | action |
|-----|---------|------|---------------|--------|
| 34 | 1569740403522142258 | `ORG-1` | overwrite на `├🎯︱4v4-01` (избыточен) + `is_org` app-checks | Оставить; overwrite можно убрать (избыточен) — необязательно |
| 33 | 1569740435838992446 | `ORG-2` | `├🎯︱4v4-02` + app-checks | то же |
| 32 | 1569740427668758698 | `ORG-3` | `├🎯︱4v4-03` + app-checks | то же |
| 3 | 1566949895078940672 | `доступ орг` | read на `├🔒・доступ`, `├📊・логи` (=ORG_ROLE_ID/ACCESS_ROLE_ID в config) | **Ключевая staff-роль Discord-уровня.** Решить: достаточно ли ей 2 каналов? ORG-1..3 не имеют доступа к логам (F-09) — owner decision |
| 2 | 1574120699797446868 | `доступ без-руин` | read на `├🏅・без-руин` | Оставить; доступ к «без-руин» не менять без политики владельца |
| 1 | 1575888148955791370 | `участники кб` | нет overwrites; вероятно app-level (кб-турнир) | UNKNOWN использование → owner confirm |
| 5 | 1564923985454571560 | `Уведомлять о Турнирах` | =NOTIFICATION_ROLE_ID; пинги | Оставить; mentionable=false — ок |
| 4 | 1214057209881690201 | `․ Bots ‧` | **0 overwrites, 0 использование** | Owner: либо удалить, либо применить как deny/allow target для бот-каналов (F-10) |

### 1.4 Цветные/self-assign роли (~20 шт., 0 perms)

`․ creww/Say/giirl/boy/r!z3/Lime/Ruby/Moonlight/Eclipse/Aurora/
Solstice/Azure/Sakura/Moon/Fryer/Onyx/Ivory/Noelle/Spruce/Yule/
Lumière/Aurelia/Charm/Sky/Violet ‧` и managed `឵឵`(pos 11).

- Current: 0 perms; используются как channel overwrite allow на
  приватных voice (`Say`→👑Say, `giirl`→🎀Girls, `r!z3`→⚔️r!z3,
  `឵឵`→все три) — **корректный least-privilege паттерн**.
- Action: **оставить без изменений**. Это образец того, как должны
  выглядеть «закрытые» роли.
- Замечание: часть из них может выдаваться self-service через
  бота ролей — perms=0, безопасно.

### 1.5 `@everyone`

Current (14 perms): add_reactions, attach_files, connect,
create_instant_invite, embed_links, external_emojis,
external_stickers, read_message_history, read_messages,
send_messages, send_voice_messages, speak, stream,
use_embedded_activities.

- Required: базовый набор для community-сервера — адекватен.
- Candidate removals (опционально, owner decision):
  `create_instant_invite` (если инвайты не нужны),
  `use_embedded_activities`.
- НЕ трогать: read/send/connect — иначе сломаются все публичные
  каналы и temp-voice.
- Overwrite-уровень уже ограничивает private каналы — @everyone
  perms здесь не критичны.

---

## 2. Per-channel план (65 объектов)

### 2.1 Подтверждённые проблемы

| Канал | Проблема | План | Откат |
|-------|----------|------|-------|
| `└🔑︱id-пароль` (ROOM_DATA/BR_TEAM) | @everyone read → пароли/ID всех комнат публичны (F-03) | **Owner decision:** (a) закрыть канал — deny @everyone view + allow `доступ орг`/ORG-N/участникам; (b) убрать пароль из карточки → ephemeral кнопка; (c) признать public-by-design | вернуть overwrite |
| `├🔒・доступ`, `├📊・логи` | доступны только `доступ орг` + 1 member | F-09: решить, нужен ли доступ ORG-1..3 к логам их каналов | overwrite |
| Temp voice ×10 (q, хиджи, wizard, Www, asq, nt, Minecraft, Перекинуть, Создать, Спатьки) | @everyone `connect=true` на персональных комнатах; TempVoice deny-view бессмысленен | Owner: решить, должны ли temp-каналы быть joinable всеми (by design voice-сервер?) или member-allowlist как `Only k<3` | overwrite |
| `╭──・🎧 𝐕𝐎𝐈𝐂𝐄𝐒` category | TempVoice deny read на всю категорию — мёртвый overwrite при administrator | убрать после снятия administrator у TempVoice | overwrite |
| `╭──・💬 𝐌𝐀𝐈𝐍`, `╭──・🏆 𝐓𝐎𝐔𝐑𝐍𝐀𝐌𝐄𝐍𝐓` categories | нет @everyone overwrite вообще | инфо: наследование не используется (дети имеют свои) — можно добавить явный deny/allow для ясности, необязательно | — |

### 2.2 Корректные private-каналы (не трогать)

- AUDIT категория + 6 лог-каналов: deny @everyone, no allows →
  admin-only. Корректно.
- PRIVATE категория (данные-cup/ульт, составы, скрины, ranked-cs-1/2
  MM pool, 4x4, тест*, старые-скрины, 🕐4x4): deny @everyone,
  no allows → admin-only через administrator-bypass. Корректно
  ПОСЛЕ снятия administrator у не-админов (F-01) — сейчас
  любой держатель cosmetic-admin видит MM pool.
- `приват-админ`: deny @everyone → admin-only. Корректно.
- Приватные voice (Say/Girls/r!z3): color-role + `឵឵` + member
  allowlist — образцовый паттерн.
- `Only k<3`: member-allowlist connect — образцовый паттерн.

### 2.3 Избыточное/шум

- ORG-1..3 overwrites на 4v4-каналах — избыточны (права уже у
  @everyone). Можно убрать для чистоты; не критично.
- `мьют` overwrite продублирован на всех 65 каналах — единообразно,
  но при создании новых каналов бот должен копировать паттерн
  (MM pool `resting_overwrites` — проверить при 05/08).

---

## 3. Bots — proposed least-privilege sets

Боты в snapshot не идентифицированы (member data отсутствует).
Из кода: бот сам (TournamentBot), `Railway Agent` (интеграция),
вероятные сторонние: temp-voice бот (managed TempVoice role?),
role-bot (`․` managed roles), возможно MEE6/Dyno-подобные.

| Бот | Proposed perms | Обоснование |
|-----|----------------|-------------|
| TournamentBot (этот) | administrator ИЛИ точный набор: manage_channels (temp/MM pools), manage_roles (выдача ролей), manage_messages (mod), view_audit_log, send/read везде включая private, manage_threads, move_members, mute/deafen (voice_control), mention_everyone (пинги оргов), create_instant_invite, embed_links, attach_files, external_emojis, use_app_commands | Текущий уровень не проверялся; альтернатива — administrator для бота допустима (бот доверенный), но для least-privilege можно сузить после инвентаризации всех `manage_*` вызовов |
| Railway Agent | текущие 7 — достаточно | уведомления |
| Temp-voice/role integrations | ТОЛЬКО их функция: manage_channels для temp-voice; БЕЗ administrator | Критично: managed-роли с administrator (F-01) — вероятно выставлены интеграцией или вручную; сузить |
| Прочие боты | read/send в public + свои каналы; БЕЗ administrator, БЕЗ доступа к private | owner review |

---

## 4. Список для owner decision (сводка)

1. **F-01:** выгрузить держателей 12 admin-ролей; решить судьбу
   каждой (особенно 2 нечитаемые и TempVoice — F-11).
2. **F-03:** политика room-паролей — public-by-design или
   закрыть `id-пароль`/убрать пароль из карточки.
3. **F-09:** нужен ли ORG-1..3 Discord-доступ к `логи`/`доступ`/
   `составы` их каналов.
4. **F-10:** инвентарь ботов и member-overwrite allowlist'ов.
5. **F-11:** temp-voice каналы — joinable всеми или restricted.
6. `Bots` role — использовать или удалить.
7. `участники кб`, `доступ без-руин` — подтвердить назначение.
8. @everyone `create_instant_invite` — оставить или убрать.

## 5. Рекомендации для сессий 03/05/06/07

- **03 (layout plan):** строить план на этом ACL; новые private
  каналы — паттерн «deny @everyone + explicit allow roles»;
  закрытые категории не должны полагаться на administrator-bypass
  (после F-01 его не будет у рядовых). Member overwrites —
  инвентаризировать read-only с владельцем.
- **05 (tournament hub):** НЕ выводить room passwords/IDs в hub
  до решения F-03; hub read-модели должны уважать guild+channel
  ACL; `id-пароль` — если закроют, hub не должен кэшировать его
  содержимое в публичные сообщения.
- **06 (player hub):** профильные данные (birthday/spouse/earnings)
  уже читаются panel.view (F-06) — hub не должен расширять
  экспозицию; player actions — только свои данные, per-user checks.
- **07 (welcome/info/help):** новые инфо-панели — в публичные
  каналы; `приват-админ` — только staff; onboarding не должен
  выдавать роли с permissions (только marker-roles).
- **08 (integration):** patch requests из findings:
  F-02 (delete_thread check), F-04 (/vacs gate), F-03
  (RoomIdBtn checks), F-05/F-06/F-07 (panel+actions hardening),
  F-08 (callback rechecks), F-14 (role_manager loud-fail),
  F-15 (cyrillic парол в sanitize), F-16 (betting_view removal).

## 6. Критерии приёмки этого плана

- [x] Все 49 ролей классифицированы (12 admin, 2 managed non-admin,
      8 marker/config, ~21 cosmetic, @everyone, Railway Agent).
- [x] Все 65 объектов покрыты per-channel анализом.
- [x] Per-role: current→required→removals→blast radius→tests→rollback.
- [x] Owner decision list — 8 пунктов.
- [ ] Применение — НЕ в этой сессии (audit-only); live-верификация
      держателей ролей — после разрешения владельца.
