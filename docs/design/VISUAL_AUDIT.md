# r!z3 Visual Audit — Social Experience 5.0

Статус: **обновлён под Social First, Competitive Second**. Foundation batch (tokens, emoji resolver, card families, renderer helpers) реализован; массовый редизайн интерфейсов — SESSION 11–19.

## 1. Метод

Проверялись `bot.py`, `cogs/*.py`, `views/*.py`, `services/*.py`, `utils/design/*`, `services/response_renderer.py`, `services/cv2_templates.py`. Аудит описывает визуальное состояние и приоритеты, не меняет игровую логику.

Scope exclusions SESSION 10 (не проектировать новые интерфейсы): Ranked Matchmaking, MM Ready Check, OCR, питомцы, гардероб Free Fire, рамки профиля, цветовая косметика, цветовые роли магазина, отдельная модерация, Coin Flip, Dice Roll, старые неиспользуемые игры. Сохраняются Guess Number, High-Low, Roulette, Math Quiz, Cash Cup только для совместимости.

## 2. Foundation status

Реализовано в foundation batch:

- `utils/design/colors.py` — approved Social 5.0 tokens + legacy aliases.
- `utils/design/emojis.py` — финальный `rz_*` registry (104 ключа), aliases, env prod/staging, validation, fallback, `emoji_component()`.
- `utils/design/card_families.py` — `social|utility|competitive|system` family views.
- `services/response_renderer.py` — `family`/`thumbnail`, `social_result`/`utility_result`/`competitive_result`/`system_result`/`status_result`, serialization thumbnails/emoji.
- `utils/design/components.py` — `btn(..., emoji=...)`, `option(..., emoji=...)`.

Не реализовано (by design): массовая миграция существующих embeds/views, удаление SESSION 10 systems, server identity changes, реальные emoji IDs.

## 3. Общие находки

### 3.1 Цвета

- Hardcoded `discord.Color.from_rgb(69,69,69)`, `gold()`, `red()`, `blue()`, `purple()`, `0x5865F2`, pastel leaderboard colors остаются в legacy paths.
- `utils/design/colors.py` теперь отдаёт Social 5.0 tokens; legacy aliases сохранены, поэтому `colors.*` импорты не ломаются.
- `accent_color` общих карточек намеренно не используется; акцент — через kind/family/title/thumbnail.

### 3.2 Components V2 / renderer

Уже CV2/`DesignView`/`LayoutView`: `/economy balance`, `/daily`, profile, shop2/inventory2, squad hub, Ultimatum, BR results, room card, rep log частично.

Legacy `discord.Embed` + `compose()` остаётся в tournament core, BR public lifecycle, leaderboard, CASH CUP match card, social banner cards, help/games, mini-games.

### 3.3 Баннеры

`MediaGallery` banners остаются в `services/welcome_card.py`, `services/social/*`, `services/rep_log.py`, `services/info_renderer.py`. Final decision: compact thumbnail для welcome/marriage/divorce/birthday/social notifications; welcome не исключение. SESSION 07 template sync обязателен.

## 4. Приоритеты

| Приоритет | Значение |
|---|---|
| `P0` | Блокирует Social 5.0 identity: welcome/social banners, BR public lifecycle, tournament phase embeds, error/status coverage. |
| `P1` | Частые utility/competitive команды: daily/balance/shop/inventory/help/profile/rank/whoami/team/leaderboard/BR results/CASH CUP. |
| `P2` | Важные, но реже используемые или уже частично CV2: Ultimatum polish, room card, match stats, mini-games общего стиля. |
| `P3` | Редкие/admin/legacy fallback; мигрировать при касании после стабилизации SESSION 11–19. |

SESSION 10 exclusions не получают новых приоритетов и не включаются в публичные макеты.

## 5. Аудит по интерфейсам

### 5.1 Social

| Интерфейс | Текущее оформление | Проблемы | Предлагаемое оформление | Приоритет |
|---|---|---|---|---|
| Welcome | `services/welcome_card.py` + `cv2_templates.welcome.card`; banner-first MediaGallery. | Большой баннер; конфликт с compact decision. | `social_result` + thumbnail + exact welcome text contract; sync с SESSION 07. | `P0` |
| Marriage proposal | `build_proposal_view` + `banner_file(BANNER_PROPOSAL)` + buttons. | Banner на всю ширину. | Compact `social` Section+Thumbnail `rz_ring`; те же buttons/state. | `P0` |
| Marriage/divorce | `/player divorce` legacy embed `РАЗВОД | /player divorce`, grey. | ALL CAPS/service title, hardcoded grey. | `system`/`social` compact card `rz_ring`/`rz_cross`. | `P1` |
| Birthdays | `build_birthdays_view` + `birthdays_file()` banner. | Banner + list тяжело. | Compact list + `rz_cake`, пагинация. | `P0` |
| Birthday congrats | `services/social/birthday_congrats.py` banner-first. | Дублирует banner style. | `social` compact card. | `P1` |
| Marriages list | `services/social/marriages.py` banner-first. | Banner для справочного списка. | Compact list + `rz_ring`. | `P1` |
| Rep log | `services/rep_log.py` banner-first public card. | Тяжелее самой команды. | `social`/`utility` compact event card `rz_rep`. | `P1` |
| Info renderer | `services/info_renderer.py` MediaGallery banner. | Banner для коротких справок. | Compact `utility`/`social` cards. | `P1` |

### 5.2 Utility / economy / player

| Интерфейс | Текущее оформление | Проблемы | Предлагаемое оформление | Приоритет |
|---|---|---|---|---|
| `/economy balance` | `render_result` CV2. | Emoji/footer можно унифицировать. | `utility_result` + `rz_coin`/`rz_wallet`. | `P1` |
| `/daily` | Public success + ephemeral ACK через renderer. | Архитектура хорошая; token polish. | `utility_result`/`social_result` + `rz_coin`/`rz_streak`/`rz_time`. | `P1` |
| `/shop` `/inventory` | shop2/inventory2 CV2; старый `shop_view.py` legacy. | Две визуальные системы. | Оставить shop2/inventory2 эталоном; legacy — при касании. | `P1` |
| `/help` `/games` | Legacy embeds/select, серые цвета, category colors. | Пёстрые категории, повторные заголовки. | `utility_result` flat lists; category marker без заливки. | `P1` |
| `/player profile` | CV2 `profile_view` + avatar thumbnail. | Эталон; social identity > rating на главной. | Сохранить layout; проверить, что social fields первичны. | `P2` |
| `/player rank` | Classic embed + rank badge thumbnail. | Legacy embed, ALL CAPS. | `utility_result` + small rank thumbnail. | `P1` |
| `/whoami` | Classic embed + squad field. | Плотный текст, generic grey. | `utility_result`/profile compact. | `P1` |
| `/team` squad hub | Squad hub CV2 + persistent team views. | Уже CV2; accent `0xA83FFF` legacy. | `colors.SIGNATURE`/family tokens; legacy panels при касании. | `P2` |
| `/economy bet` stats | Classic embed. | Смешивает stats/шум. | `utility_result` sections `rz_coin`/`rz_wallet`. | `P1` |
| Errors/cooldowns | `error_result`, `deactivated_result`, ad-hoc `send_message`. | Часть ошибок plain text/legacy. | `system_result`/`status_result` единые templates. | `P0` coverage, `P2` точечно. |

### 5.3 Competitive

| Интерфейс | Текущее оформление | Проблемы | Предлагаемое оформление | Приоритет |
|---|---|---|---|---|
| Tournament phases | `bot.py::update_tournament_message` → `utils/embeds.py` + `compose()`. | Central card legacy; много embeds. | Поэтапный `competitive_result`/`family_view`. | `P0` |
| Setup notify | `views/setup_view.py` notify embed gold. | Случайный gold, ALL CAPS. | `competitive_result`/`system_result` success. | `P1` |
| Draft | `views/draft_view.py` persistent Select + SR enrichment. | Логика хорошая; контейнер legacy. | Сохранить Select/custom_id; обновить текст под competitive. | `P1` |
| Matches/admin stats | `matches_view.py`, `match_stats_view.py` embeds. | Отличаются от tournament hub. | `competitive_result` unified stats. | `P1` |
| Leaderboard `/top` | `leaderboard_view.py` + `build_leaderboard_embed` pastel. | Pastel category colors, classic embed. | `competitive_result` unified accent + medals fallback. | `P1` |
| Room data | `room_view.py` Modal + `room_publisher.py` CV2. | Уже CV2; polish. | Сохранить privacy; `rz_lock`/`inline code`. | `P2` |
| BR lifecycle | `br_view.py` public embed + `BRCardView`; RESULTS/COMPLETE CV2. | Public lifecycle legacy; hardcoded colors. | `competitive_result` public cards; BR results typography. | `P0` |
| BR results | `br_results_view.py` compact CV2. | Уже близко; medal/title polish. | Сохранить snapshot; tokens/typography. | `P1` |
| Ultimatum | `ultimatum_view.py` DesignView `ult2:`. | Хороший reference; token update. | Сохранить mechanics; `colors.*` aliases уже Social 5.0. | `P2` |
| CASH CUP | `cashcup_public_render.py` classic embeds `0x5865F2`, captain pings. | Blurple hardcoded; не CV2; pings. | `competitive_result` match card; mentions только где разрешены. | `P1` |
| Tournament center/hub | Разные CV2/legacy системы. | Нет единого competitive family. | `competitive_result` для статусов, `utility_result` для навигации. | `P1` |

### 5.4 Mini-games / long tail

| Группа | Текущее оформление | Проблемы | Предлагаемое оформление | Приоритет |
|---|---|---|---|---|
| Games menu/help categories | `games_view.py`, `help_view.py` classic embeds. | Серые embed'ы, category colors. | `utility_result` flat list. | `P1` |
| Guess Number/High-Low/Roulette/Math Quiz/CASH CUP | Разрозненные views; CASH CUP render service. | Styles различаются; сохранять совместимость. | Общий `utility`/`competitive` template при касании; без новых макетов для удаляемых. | `P2` |
| Legacy/pets/cases/coin flip/dice/MM/OCR/wardrobe/moderation system | Разные embeds/colors. | SESSION 10 exclusions; не тратить ресурсы. | Только compatibility; без новых публичных дизайн-макетов. | `P3`/excluded |

## 6. BEFORE / AFTER — краткая матрица

| Поверхность | BEFORE | AFTER | Файл-ориентир |
|---|---|---|---|
| Tokens | Assets 2.0 purple palette | Social 5.0 tokens + aliases | `utils/design/colors.py` |
| Emoji | разрозненные `EMOJI_*`/fallbacks | `rz_*` registry + aliases + env prod/staging | `utils/design/emojis.py` |
| Card families | kind-only renderer | `social/utility/competitive/system` helpers | `services/response_renderer.py`, `utils/design/card_families.py` |
| Welcome | banner-first | compact thumbnail + exact text | `services/welcome_card.py`, SESSION 07 sync |
| Marriage/birthday | banners | compact social cards | `services/social/*`, `cogs/tournament.py` |
| BR public | legacy embed | `competitive_result` | `views/br_view.py` |
| BR results | CV2 compact | token/typography polish | `views/br_results_view.py` |
| Leaderboard | pastel embed | `competitive_result` unified | `views/leaderboard_view.py`, `utils/embeds.py` |
| Errors | mixed plain/embed | `system_result`/`error_result` | `services/response_renderer.py` |

## 7. Риски и ограничения

- Persistent views/custom_id/public message lifecycle имеют больший риск, чем текст кнопки.
- `compose()` — временный мост; не расширять как постоянное решение.
- Welcome/social banners могут быть связаны с SESSION 07 — sync обязателен, две реализации недопустимы.
- Скрытый MM, права, feature flags, economy/ELO/SR/XP/REP/ставки — вне scope.
- Реальные emoji IDs отсутствуют; до SESSION 10/catalog — Unicode fallback.
- SESSION 10 exclusions не мигрируются и не получают новых макетов.

## 8. Следующий шаг

Владелец/SESSION 10 утверждает финальный emoji catalog и решения по удаляемым системам; затем SESSION 11–19 выполняют поэтапный редизайн поверх foundation по приоритетам P0→P3.
