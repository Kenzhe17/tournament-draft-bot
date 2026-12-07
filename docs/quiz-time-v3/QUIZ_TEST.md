# Quiz Test — `/quiztest` ephemeral preview

Owner/admin-only read-only просмотр реальных вопросов Quiz Time
V3 внутри Discord. Команда: `/quiztest start` с параметрами
`count` (1–50, default 10), `category`, `topic`, `pack`
(`approved`/`all`/ID list), `collection`, `mode`
(`random`/`vote`/`custom`).

## Архитектура

- `cogs/quiz_test.py` — `QuizTestCog`, группа `/quiztest`,
  команда `start`, роутинг `qt3test:*` component interactions.
- `services/quiz_test_preview.py` — snapshot, render, navigation,
  auth, vote-poll preview.

## Read-only гарантии

- Никакой `quiz_sessions` row, reservation, exposure-history,
  scoring, XP, AutoMod-правил, slowmode — preview не вызывает
  engine/session/host publish paths вообще.
- Выборка — `host.load_vote_pool` (playable admission + STORED
  asset gate, тот же что vote-mode) + `_plan_question` (playable
  admission, stages, hints, `public_question`). История 30 дней
  НЕ применяется — владелец видит весь eligible pool (это
  preview, не игра).
- In-memory `PreviewSession` per user; TTL 14 мин (Discord
  ephemeral живёт ~15 мин).
- Каждый component interaction проверяет: session существует,
  `user.id == owner`, guild совпадает, owner/admin
  (`BOT_OWNER_ID`, `ADMIN_USER_IDS`, `administrator`,
  `manage_guild`).

## Рендер

Production-путь: `QuizTimeRenderer.compile(plan, media=resolver)`
с тем же asset stack, что `start_vote` (`AssetStore` →
`compositions_from_entries` → `AssetResolver` →
`_PlanMediaResolver`), затем `_classic_embed` + `_fresh_files`.

- QUESTION: `build_render_plan(q, QUESTION, merged=True)`;
  показанные подсказки подмешиваются в `plan.items` в исходном
  порядке документа (deferred `publish_after_ms` items).
- ANSWER reveal: `build_render_plan(q, ANSWER, merged=True)` +
  items ANSWER/EXPLANATION фаз + accepted aliases — как
  `engine._reveal`.
- `mode=vote`: отдельное ephemeral сообщение с текстом poll UI
  (`vote.render_poll_text`), рендеренным из реальных eligible
  topics снапшота. Реальный poll НЕ создаётся.

## Discord-ограничения (честно)

- **CV2 component-gallery не воспроизводится**: ephemeral
  превью использует classic embed+attachments ветку renderer'а
  (легальный production fallback). Layout/кнопки ответа внутри
  карточки не показываются — вместо них наши nav-кнопки.
- **Audio/video**: Discord ephemeral attachments играют
  inline для image/GIF/video; audio-файлы приходят как
  вложения (не inline player).
- **Edit-in-place**: discord.py 2.7 `edit_original_response`
  принимает `attachments=[File]` — карточка переиспользует
  ОДНО ephemeral сообщение включая media. Редкие multi-draft
  хвосты уходят отдельными ephemeral сообщениями.
- **TTL**: через ~15 мин ephemeral сообщение и сессия истекают;
  кнопки отвечают "превью истекло".
- Лимит: 50 вопросов на снапшот, 1 активный preview на
  пользователя.

## Известные ограничения

- `collection` фильтр — по имени review-коллекции (read-only
  `QuizReviewStore`); не найденная коллекция → пустой результат.
- `category` — substring match по-русски без учёта регистра.
