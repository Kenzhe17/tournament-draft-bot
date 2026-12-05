# SOCIAL-AESTHETIC MASTER PLAN — r!z3 Social Experience 5.0

**Status:** OWNER-APPROVED plan record. This document supersedes all
previous channel-layout proposals. Implementation of channel layout,
final routing, assets, emojis and permissions belongs to SESSION 21.
This session records the approved plan and integration requirements
only — no Discord mutations were performed.

**SESSION 21 implementation status:** code-side panels/emoji/HoF/
cases delivered on `feat/social5-21-server-makeover` — see
`SESSION21_REPORT.md`. Live channel creation, asset generation,
emoji registration and permission overwrites remain owner-gated
open decisions (no Discord mutations performed).

Identity: **r!z3 — a little place to belong.**
Social First, Competitive Second.

---

## 1. Target channel structure

### welcome
- `#начало` — Information Hub (permanent read-only panel)
- `#роли` — permanent role selection panel
- `#новости` — announcements

### community
- `#общение` — ordinary participant communication + approved public
  bot activity (see §3)
- `#моменты` — screenshots, highlights, clips, community memories
  (combines existing screenshot + highlight channels; history
  preserved)
- `#команды-бота` — ordinary slash commands, Blackjack and permitted
  mini-games, transfers, gifts, other approved public bot activity

### little world
- `#мой-мир` — Player Profile / Economy / Social / Entertainment
  panels
- `#магазин` — Shop / Collection panels
- `#команды` — Squad Hub panel

### competitive
- Preserve necessary existing tournament channels and formats.
- Preserve room-data access (BR Room System 2.0) and operational
  requirements.

### voice
- Compact voice category. Final count and names determined during
  Server Makeover.

Administration and technical channels stay hidden from regular
participants. **Exact existing channel IDs must be inventoried
before any changes** (SESSION 21 prerequisite).

## 2. Permanent read-only panels

| Channel | Panel(s) |
|---|---|
| `#начало` | Information Hub |
| `#роли` | Role selection |
| `#мой-мир` | Player Profile, Economy, Social, Entertainment |
| `#магазин` | Shop, Collection |
| `#команды` | Squad Hub |

Requirements:
- Panels stay visible at all times.
- They recover after bot restart (persistent bindings —
  `ui_bindings` Wave II contract).
- They are never buried under ordinary chat traffic.
- Public outcomes triggered from permanent panels route to their
  approved channels (e.g. squad recruitment cards, tournament
  notifications).
- Private (ephemeral) interactions must not mutate shared panel
  content.

## 3. Public activity routing

- `#общение`: ordinary chat; Whoami 2.0; weddings; birthdays;
  Quiz Time; spontaneous events.
- `#моменты`: screenshots, highlights, clips, community memories.
- `#команды-бота`: ordinary slash commands; Blackjack and permitted
  mini-games; transfers; gifts; other approved public bot activity.
- **No dedicated entertainment channel.**
- Purchases and sales are always ephemeral.
- Personal menus and operation confirmations are ephemeral.
- Welcome-message destination remains a separate owner decision.

## 4. Event coexistence contract (#общение)

Quiz Time and spontaneous events share `#общение`. Mandatory
integration contract:

- Channel-level event coordination — at most one active event
  consumer per channel at a time.
- No conflicting answer consumers.
- No double-awarding.
- No simultaneous incompatible events.
- Correct AutoMod isolation per event.
- Slowmode ownership and restoration after event end.
- Normal chat preserved outside active events.

Quiz Time is a **separate development project**. Its unreviewed
implementation must not be silently imported.

## 5. Visual identity — Soft Dark Social-Aesthetic

Compact, matte, soft accents, consistent emoji registry, minimal
banners. Approved palette:

| Token | Hex |
|---|---|
| Signature | `#B9A2DB` |
| Pearl | `#E1D9EC` |
| Blush | `#D6B2C8` |
| Mist | `#A8B8D0` |
| Sage | `#AAC6B3` |
| Champagne | `#D4C19F` |
| Rose | `#CF9EA8` |
| Amber | `#CEAF8C` |
| Night | `#292630` |

Do not make every card purple — accents are distributed per
surface semantics (already reflected in Competitive 5.0 cards:
SIGNATURE/MIST/CHAMPAGNE/ROSE phase accents).

Final assets, channel creation, permission overwrites, emoji
registration and banner generation belong to SESSION 21.
