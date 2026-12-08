# Quiz Test — `/quiztest` ephemeral preview

Owner/admin-only read-only просмотр реальных вопросов Quiz Time
V3 внутри Discord. Команда: `/quiztest start` с параметрами
`count` (1–50, default 10), `category`, `topic`, `pack`
(`approved`/`all`/ID list), `collection`, `mode`
(`random`/`vote`/`custom`).

## Архитектура

- `cogs/quiz_test.py` — `QuizTestCog`, группа `/quiztest`,
  `start`, роутинг `qt3test:*` interactions, лимиты и sweep.
- `services/quiz_test_preview.py` — snapshot, render, navigation,
  auth, vote-poll preview, pool cache.

## Read-only гарантии

- Никакой `quiz_sessions` row, reservation, exposure-history,
  scoring, XP, AutoMod-правил, slowmode — preview не вызывает
  engine/session/host publish paths.
- Выборка — `host.load_vote_pool` (playable admission + STORED
  asset gate) + `_plan_question`. История 30 дней НЕ применяется:
  владелец видит весь eligible pool.
- In-memory `PreviewSession` per user; TTL 14 мин; лимит
  `MAX_GLOBAL_SESSIONS=10`, 1 preview на пользователя,
  `asyncio.Semaphore(2)` на параллельные library-загрузки,
  фоновый sweep каждые 120 с + lazy-check на каждом interaction.

## Производительность

- `_POOL_CACHE`: `(pool, renderer, media)` кэшируются на 10 мин
  по набору pack_ids (max 4 записи) — повторные превью того же
  scope не перечитывают library. IR/manifests живут в кэше,
  не дублируются на сессию.
- Снапшот хранит только `count` вопросов (≤50), не весь pool.

## Рендер — visual parity

Production-путь без изменений renderer'а:

- `QuizTimeRenderer.compile(plan, media=_PlanMediaResolver)` —
  тот же asset stack, что `start_vote`.
- **CV2**: если `renderer._decide_payload(drafts) == "cv2"`
  (весь media — image/video), карточка = `renderer._cv2_view`
  LayoutView → MediaGallery native players, TextDisplay,
  accent color — идентично боевому сообщению.
- **Classic**: audio и смешанные media → `_classic_embed` +
  attachments — та же ветка, что production fallback. Discord
  рендерит audio-attachment inline-плеером.
- QUESTION: `build_render_plan(merged=True)`; показанные
  подсказки подмешиваются в `plan.items` в исходном порядке.
- ANSWER reveal: как `engine._reveal` + accepted aliases.
- `mode=vote`: ephemeral текст poll UI из реальных eligible
  topics; poll НЕ создаётся.

## Два сообщения, разделённые роли

- **Карточка** — чистый контент вопроса (CV2 LayoutView или
  classic embed), БЕЗ кнопок внутри.
- **Nav-панель** — отдельное ephemeral сообщение: `n/N`,
  тема/pack/rev, кнопки Назад/Ответ/Далее/Рандом/Подсказка/
  Закрыть.

Это осознанно: Discord не даёт менять флаг `IS_COMPONENTS_V2`
на edit — смешанная карточка потребовала бы delete+resend при
каждой смене флейвора.

## Media lifecycle

- `followup.edit_message(card_id, attachments=files or [])`:
  `[]` явно удаляет старые attachments → нет stale media при
  переходе media→text.
- Смена флейвора (cv2↔classic) → `delete_message` + resend —
  одно карточное сообщение, без дублей.
- Multi-draft хвосты (редко, merged обычно 1 draft) — отдельные
  ephemeral.

## Discord-ограничения (честно)

- **Inline audio**: production renderer сам не поддерживает
  audio в CV2 (MediaGallery — только image/video; File component
  download-only). Preview повторяет production: audio идёт
  classic embed + audio attachment, который Discord-клиенты
  играют inline-плеером. Полного parity с «CV2 audio» не
  существует и в бою.
- **Edit CV2**: для edit LayoutView discord.py требует явно
  передавать `content=None`, `embeds=[]`, `attachments=[...]` —
  реализовано.
- **TTL** ~15 мин: ephemeral исчезает, сессия помечается
  expired; кнопки отвечают "запустите заново".
- **Верификация desktop/mobile**: не выполнена — нет живого
  staging-бота; CV2/edit семантика проверена по коду
  discord.py 2.7.1 и renderer internals, не по живому клиенту.

## Авторизация

Каждый `qt3test:*` interaction: session lookup по owner_id →
`user.id == owner` → guild match → owner/admin
(`BOT_OWNER_ID`/`ADMIN_USER_IDS`/`administrator`/`manage_guild`)
→ TTL check → defer → действие.
