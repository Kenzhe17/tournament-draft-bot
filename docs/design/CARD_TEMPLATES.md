# r!z3 Card Templates — Social Experience 5.0

Статус: **foundation helpers реализованы** (`response_renderer` family helpers + `utils/design/card_families.py`). Это контракты для SESSION 11–19; массовый редизайн существующих интерфейсов не выполнялся.

## 1. Общие правила

- Четыре семейства: `social`, `utility`, `competitive`, `system`.
- `kind` — семантика (`success|error|warning|info|neutral`); `family` — визуальное семейство.
- `family`/`accent` — семантические маркеры; текущий `DesignView` не задаёт `accent_color`, глобальной цветовой полосы нет.
- Нативный фон Discord; без больших баннеров в повседневных сообщениях.
- Минимум эмодзи: registry `rz_*`/aliases, максимум 1–2 meaningful emoji на карточку.
- `Separator` — 0–2 на компактную карточку, только между смысловыми блоками.
- Мобильная читаемость: ~350–400 px, короткие строки, без плотных таблиц.
- `allowed_mentions` по умолчанию `none`; пинги только где необходимы.
- Отсутствующие данные: `—`/muted placeholder, не пустые блоки и не выдуманные значения.

## 2. Family contracts

### 2.1 `social`

**Семантика**: `BLUSH` semantic accent; атмосферные compact cards с небольшим thumbnail.

| Параметр | Правило |
|---|---|
| Заголовки | Естественные, без ALL CAPS: `welcome to r!z3, enjoy your stay!`, `Предложение руки и сердца`. |
| Отступы/разделители | Title → body → optional footer; 0–1 separator. |
| Эмодзи | `rz_heart`/`rz_sparkle`/`rz_ring`/`rz_cake` только если несут смысл; decorative optional. |
| Кнопки | Только для proposal/interaction: `Принять`/`Отклонить`; иначе без кнопок. |
| Публичность | Публичные события — public card; proposal result — по текущей state machine. |
| Thumbnail | Section+Thumbnail (`social_result(thumbnail=...)`), не MediaGallery banner. |
| Missing data | Если thumbnail недоступен — карточка остаётся текстовой, без пустого блока. |

### 2.2 `utility`

**Семантика**: `MIST`/semantic kind; функциональные карточки без изображений и декора.

| Параметр | Правило |
|---|---|
| Заголовки | Короткие: `Баланс`, `Ежедневная награда`, `Помощь`. |
| Текст | 3–6 строк; `**Label:** value`; footer только если полезен. |
| Эмодзи | `rz_coin`, `rz_wallet`, `rz_time`, `rz_warn` по смыслу; без decorative. |
| Кнопки | ≤5 в ряду; primary action first, secondary/nav second. |
| Публичность | Utility ответы обычно ephemeral/private; public только где уже так. |
| Missing data | `—` для пустых полей; cooldown — `warning`/`info`, не `error`. |

### 2.3 `competitive`

**Семантика**: `SIGNATURE` semantic accent; структурированная статистика и понятные действия.

| Параметр | Правило |
|---|---|
| Заголовки | `BATTLE ROYALE CUP — Регистрация`, `Матч #1`, `Итоги`. |
| Текст | Статусы/команды/карты списками; ID/комнаты — `inline code`. |
| Эмодзи | `rz_trophy`, `rz_match`, `rz_crown`, `rz_kill` только для значимых статусов. |
| Кнопки | Существующие actions сохраняются; disabled → reason hint. |
| Публичность | Public lifecycle там, где уже public; rooms/admin stats — по текущим правам. |
| Missing data | Нет состава/карты — muted placeholder; не раскрывать hidden MM/комнаты всем. |

### 2.4 `system`

**Семантика**: `MIST` + semantic kind; ошибки, подтверждения, предупреждения, ограничения, admin.

| Параметр | Правило |
|---|---|
| Заголовки | `Не удалось выполнить действие`, `Внимание`, `Панель отключена`. |
| Текст | Короткая причина + retry hint если `retryable`; admin_hint только при `include_admin_hint`. |
| Эмодзи | `rz_check`/`rz_cross`/`rz_warn`/`rz_info` по смыслу. |
| Кнопки | Только recovery/navigation actions; confirm для destructive. |
| Публичность | `system_result`/`error_result`/`deactivated_result` default ephemeral. |
| Missing data | Generic error text для неожиданных ошибок; `UiError.code` не показывать игроку. |

## 3. Welcome — final contract

Title:

```text
welcome to r!z3, enjoy your stay!
```

Description:

```text
{user_mention} добро пожаловать ♡
начни с этих каналов:

✿・{info_channel}
✿・{roles_channel}
✿・{chat_channel}
```

Footer:

```text
♡ наше сообщество стало больше — теперь нас {member_count}
```

Rendering: `social_result(title=..., body=..., thumbnail=<small welcome thumb>, footer=...)` или SESSION 07 template equivalent. Реальный `member_count`, compact thumbnail справа, без MediaGallery banner. Не создавать вторую реализацию welcome параллельно SESSION 07.

**BEFORE**: `services/welcome_card.py`/`cv2_templates` banner-first MediaGallery.
**AFTER**: compact social card + thumbnail + exact text contract.

## 4. BEFORE / AFTER примеры

### 4.1 `/economy balance`

**BEFORE**: CV2 renderer, разрозненные emoji.
**AFTER**:

```text
> ### Баланс
────────────────
Наличные: **1 000** rz_coin
В сейфе: **500** rz_wallet
Всего: **1 500** rz_coin

-# Награда дня — `/daily`
```

### 4.2 `/daily`

**AFTER public**:

```text
> ### Ежедневная награда
────────────────
@user

Получено: **500** rz_coin
Серия: **7 дней** rz_streak

**Баланс:** 2 500 rz_coin

-# Следующая награда — <t:...:R>
```

**AFTER private ACK**: ephemeral `utility_result`/`system_result` с тем же `rz_coin`/`rz_streak`, без публичного дубля.

### 4.3 Marriage proposal

**BEFORE**: `proposal.png` banner + text + buttons.
**AFTER**:

```text
[Section]
  > ### Предложение руки и сердца
  @proposer предлагает @target связать свои судьбы на r!z3.
  [Thumbnail: маленький ring/social thumb]
────────────────────────────
Ожидаем решения @target.

[Принять] [Отклонить]
```

State machine `pending/accepted/declined/expired/failed` без изменений.

### 4.4 BR registration

**BEFORE**: `views/br_view.py::public_embed` legacy embed `BATTLE ROYALE CUP | ... | Регистрация`, grey/gold/red hardcoded.
**AFTER**:

```text
> ### BATTLE ROYALE CUP — Регистрация
────────────────
**Формат:** Squad · Команды · Карт: 3
**Участие:** Команд: 4/8

**Составы**
01. **Team Falcon**
┗ player1 ・ player2
02. **Night Owls** ⏳

-# Правила и комнаты — по кнопкам ниже.

[Участвовать] [Мои заявки] [Правила] [Управление]
```

`br_*` custom_id, locks, VAC checks, persistent `BRCardView`, `render_public()` сохраняются.

### 4.5 Error/cooldown

**AFTER**:

```text
> ### Не удалось выполнить действие
────────────────
Награда уже получена сегодня.

-# Следующая попытка — <t:...:R>
```

`kind=warning`/`info` для cooldown, `kind=error` для real errors; `UiError.code` не показывать.

## 5. Scope exclusions — SESSION 10

Не проектировать новые макеты для: Ranked Matchmaking, MM Ready Check, OCR, питомцы, гардероб Free Fire, рамки профиля, цветовая косметика, цветовые роли магазина, отдельная модерация, Coin Flip, Dice Roll, старые неиспользуемые игры.

Сохраняются: Guess Number, High-Low, Roulette, Math Quiz, Cash Cup — только поддержание текущей совместимости, без новых публичных дизайн-макетов.

## 6. Проверки перед implementation SESSION 11+

- Нет скрытого MM/приватных данных в public cards.
- `custom_id`, persistent views, `allowed_mentions`, ephemeral-флаги сохранены.
- `welcome.card` template override и `render_template()` совместимы.
- Thumbnail `attachment://`/local file — проверить на staging; fallback — public URL или текст.
- Все пользовательские строки через `md_escape`/`safe_label`/`truncate`.
- Emoji в buttons/select options через `emoji_component()`, не custom tags в label.
