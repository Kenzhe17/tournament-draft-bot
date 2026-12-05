# SESSION 21 HANDOFF — Social-Aesthetic Server Makeover

Source of truth: `SOCIAL_AESTHETIC_MASTER_PLAN.md` (approved).
Do NOT redesign server structure. Actual layout/routing/
permissions/asset implementation = SESSION 21 scope. No live
server mutation performed or authorized by SESSION 20.

## 1. Channel contracts (target layout)

| Channel | Content contract |
|---|---|
| `#общение` | Ordinary chat, whoami, weddings, birthdays, Quiz Time, spontaneous events — NO separate entertainment channel |
| `#моменты` | Screenshots + highlights combined; preserve historical content |
| `#команды-бота` | Ordinary slash commands, Blackjack + permitted mini-games, transfers/gifts |
| Purchase/sale responses | Ephemeral only |

## 2. Permanent read-only panels — capability matrix

| Panel | Channel | Implemented entrypoint | Restart-safe | Bound/non-duplicating | SESSION 21 must still assemble |
|---|---|---|---|---|---|
| Information Hub | `#начало` | `services/info_panel.py::sync_info_panel` + `InfoHubPersistentView` (`info:section`), feature `info_panel_enabled` | YES — ui_bindings kind=`info_panel`, PanelPublisher protocol | YES — intent/CAS/reconcile; nonce footer | Panel channel binding to `#начало`; enable flag per guild; section banner assets finalization |
| Role selection | `#роли` | Role-menu views exist in role cogs (verify per-cog) | partial — role menus are message-bound | per-message binding via existing stores | Permanent panel card + binding record; verify no duplicate role panels |
| Profile/Economy/Social/Entertainment | `#мой-мир` | Ephemeral slash views exist (`/profile` etc.) — NOT a permanent panel | n/a | n/a | Assemble 4-section permanent panel or documented ephemeral contract |
| Shop/Collection | `#магазин` | Shop views/cogs exist; purchase flows ephemeral | partial | per-card bindings | Permanent panel entrypoint + binding |
| Squad Hub | `#команды` | `services/squad_service.py` — `ensure_hub_card`, `HUB_KIND="squad_hub"`, PanelPublisher-delegated | YES | YES — proven protocol, 37 PG tests | Channel binding to `#команды`; verify stats renderers final |

Rule: a permanent panel exists ONLY if it has a durable
ui_bindings record + persistent view + restart recovery —
an ephemeral slash view does NOT count.

## 3. Event coexistence contract (#общение)

See QUIZ_TIME_COMPATIBILITY.md §"Shared-channel coexistence".
One incompatible event consumer per channel; answer ownership;
no double rewards; AutoMod/slowmode isolation + restoration.

## 4. Admin Hub (SESSION 19+20) — ready for diagnostics

`/admin hub` ephemeral menu + `/admin hub publish <channel>`
public card (kind=`admin_hub`). Read-only; tier-gated
(owner/admin/organizer); binding-verified callbacks; guild
allowlist; audited. Panel relocation supported with truthful
feedback (idempotent retire/restore — crash-safe). Repair
intents that reconcile cannot resolve stay in unknown/review
until operator reconciliation (`operator_clear_intent` on the
PanelPublisher, or `release_card_repair`/`release_main_repair`
for tournament cards) — there is NO timeout auto-release.
Publish target channel for SESSION 21 = owner choice.

## 5. Open owner decisions (explicit, unresolved)

- Welcome-message destination.
- Economy Control Center integration (see
  ECONOMY_CENTER_RECONCILIATION_PLAN.md).
- Quiz Time integration scope.
- Legacy `squad_hub_state` removal (adopt=owner, B10).
- Dead channel/role bindings cleanup.
- Exact voice and competitive channel inventory.
- Whether `#начало`/`#роли`/`#мой-мир`/`#магазин`/`#команды`
  already exist or must be created (no live mutation done).

## 6. Hard restrictions carried forward

No production merge/deploy/DB writes/live Discord mutations/
balance corrections/migration activation/asset generation/
hidden-feature reactivation/gameplay or econ formula changes/
unapproved econ-center or Quiz Time merges. Migration gate OFF.

---

## SESSION 20C — §12 permanent panel inventory (Social-Aesthetic)

Channel map (target, NOT applied in 20C):

- `#общение`: ordinary chat, whoami, weddings, birthdays, Quiz
  Time, spontaneous events (one incompatible active event/channel).
- `#моменты`: screenshot + highlight channels combined; preserve
  historical messages.
- `#команды-бота`: ordinary commands, permitted mini-games,
  transfers, gifts.
- Purchases/sales always ephemeral. No entertainment channel.

### Permanent read-only panels

| Channel | Panel | Renderer | Slash entry | Binding kind | Publisher | Status |
|---|---|---|---|---|---|---|
| `#начало` | Information Hub | `services/info_panel.py` | `/info publish\|update\|panel` (cogs/info.py) | `info_panel` | `PanelPublisher` via `ui_bindings` CAS | IMPLEMENTED |
| `#роли` | Role selection | `services/social_panels.py` (`role_panel`) | `/admin socialpanels` | `role_panel` | `PanelPublisher` via `ui_bindings` CAS | IMPLEMENTED (S21) — read-only навигация; выдача через существующие flow |
| `#мой-мир` | Player Profile | `services/social_panels.py` (`world_panel`) → `views/profile_hub_view.py` | `/admin socialpanels` | `world_panel` | `PanelPublisher` | IMPLEMENTED (S21) — секции profile/economy/social/entertainment → ephemeral |
| `#мой-мир` | Economy | `views/economy_view.py` + `services/economy_hub.py` | через world_panel | `world_panel` | `PanelPublisher` | IMPLEMENTED (S21) — ephemeral `hub_view` |
| `#мой-мир` | Social | world_panel → profile hub `stats` | через world_panel | `world_panel` | `PanelPublisher` | IMPLEMENTED (S21) — ephemeral |
| `#мой-мир` | Entertainment | `views/games_view.py` | через world_panel | `world_panel` | `PanelPublisher` | IMPLEMENTED (S21) — ephemeral `GamesMainView` |
| `#магазин` | Shop | `services/social_panels.py` (`shop_panel`) → `views/shop2_view.py` | `/admin socialpanels` | `shop_panel` | `PanelPublisher` | IMPLEMENTED (S21) — каталог/кейсы ephemeral; покупки остаются ephemeral по контракту |
| `#магазин` | Collection | `views/inventory2_view.py` | через shop_panel | `shop_panel` | `PanelPublisher` | IMPLEMENTED (S21) — инвентарь/коллекция ephemeral |
| `#команды` | Squad Hub | `services/squad_service.py` | squad commands | `squad_hub` | `_PanelPublisher` (intent_ttl) | IMPLEMENTED |

Admin Hub (`kind=admin_hub`, `services/admin_hub.py`) — compact
read-only ops entry, separate from player panels.

### SESSION 21 dependencies

- Reuse `services/panel_publish.py::PanelPublisher` +
  `storage/ui_bindings_store` for all new permanent panels —
  do NOT create a second publication path.
- New binding kinds needed: `role_panel`, `profile_panel`
  (or one `world_panel` with section routing), `collection_panel`
  if catalog made permanent. Callback authority stays with the
  existing view classes; panels are read-only navigation —
  mutations remain ephemeral/command-gated.
- Competitive mechanics + one-main-message lifecycle unchanged.
- Quiz Time: separate project; integration checkpoint required —
  coexistence contract (one incompatible active event per
  channel, answer ownership, no double rewards, AutoMod
  isolation, slowmode restore, restart recovery) must be
  re-verified at integration, not assumed.
- Migration gate OFF; no channel changes until owner approval.

## Financial result contract (SESSION 20 consumer contract, HEAD 836c93b6)

For unified UI / Cases 2.0 history, consume ONLY confirmed states:

- `purchase_ops_store.set_status_verified(op_id, status, payload)`
  → `str | None`. Returns requested status only on confirmed
  commit; otherwise authoritative actual status or None
  (unconfirmed — PG down/missing). Never treat None/non-matching
  status as success.
- Recovery entry points (`recover_pending`, `_recover_*_op`)
  return/resolve only confirmed terminal statuses
  (done/refunded/failed/review). "charged"/"reserved"/"unknown"/
  "missing" mean still pending — show as in-progress, not final.
- Live purchase/case paths return explicit pending outcomes
  (PurchaseResult pending-message / {"type":"pending"}) when the
  terminal write is unconfirmed — render as "обрабатывается",
  never as success or failure.
- Done-journal entries (`shop_ops_store.record status="done"`)
  exist only after confirmed "done" — safe source for history.
