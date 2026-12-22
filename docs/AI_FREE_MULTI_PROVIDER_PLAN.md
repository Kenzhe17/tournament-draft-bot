# AI FREE Multi-Provider Plan — r!z3 minimal

Дата исследования: 2026-12-22. Бюджет: строго $0. Без платных fallback,
без привязки карт, без автоматических списаний.

## 1. Аудит текущей AI-интеграции

Файлы: `ai_chat/` (`config.py`, `provider.py`, `handler.py`,
`personality.py`, `rate_limiter.py`), `cogs/ai_chat.py`.

Что уже есть и переиспользуется:

- **Провайдер**: `OpenAICompatibleProvider` — один POST
  `/chat/completions` (OpenAI-совместимый формат), Bearer-ключ,
  таймаут `AI_TIMEOUT`, 1 retry на сетевые ошибки и retryable-статусы.
  Поддерживает `groq` / `openai` / `openai_compatible` через
  `AI_BASE_URL` — этого достаточно для всех кандидатов ниже
  (у Gemini, OpenRouter, NVIDIA, Cloudflare есть OpenAI-compatible
  endpoint).
- **Ошибки**: 429 → `AIRateLimitError` (молчим), 401/403 → `AIAuthError`,
  400 → `AIProviderError`, 408/409/5xx → `AIUnavailableError`
  (retryable). Тексты ошибок редактируют API-ключ.
- **Rate limiter** (`AIRateLimiter`): per-user cooldown 5s,
  per-server 3s, duplicate-window 15s, max_concurrent 2,
  `daily_limit` — глобальный счётчик за UTC-сутки, **in-memory**
  (сбрасывается при рестарте).
- **Память**: per-user deque последних `AI_MEMORY_MESSAGES` (10)
  сообщений, in-memory.
- **Промпт**: единый `SYSTEM_PROMPT` + `build_user_content`
  (memory, reply_context, random_member). Независим от провайдера.
- **Активация**: mention/reply, `guild_allowed`, без slash-команд.
- **Чего нет**: multi-provider, persistence дневного счётчика,
  учёт per-provider квот, failover.

## 2. Сравнение бесплатных провайдеров

Проверено по официальным источникам (декабрь 2026). Лимиты
пересматриваются провайдерами — перед реализацией перепроверить.

### Groq — ✅ текущий, остаётся в цепочке

- Доки: https://console.groq.com/docs/rate-limits
- Free plan, без карты. Лимиты **per model, per organization**:
  - `openai/gpt-oss-120b`, `openai/gpt-oss-20b`,
    `qwen/qwen3.8-27b`: **10 RPM / 100 RPD / 8K TPM / 200K TPD**
    каждый.
  - Whisper и prompt-guard модели — не подходят.
- Ключевое: лимиты считаются **на модель**, а не на аккаунт —
  ротация между 3 chat-моделями даёт до ~300 RPD легально
  (это не мультиаккаунтинг, а разные модели одного тарифа).
- OpenAI-compatible endpoint: `https://api.groq.com/openai/v1`.
- ToS: free tier для разработки/прототипирования; боты допустимы,
  явных запретов на Discord-бота не найдено. Данные могут
  использоваться для улучшения сервисов (проверить privacy policy).

### Google Gemini API (AI Studio) — ✅ сильнейший кандидат

- Доки: https://aistudio.google.com/docs/rate-limits
- Free tier, без карты, API-ключ из AI Studio.
- Лимиты **per project, per model**; RPD сбрасывается в полночь
  по Pacific Time. Точные числа Google не публикует в markdown —
  показываются в AI Studio → Limits после входа.
- По независимым проверкам страницы Limits (декабрь 2026):
  - `gemini-3.5-flash-lite` / `gemini-3.1-flash-lite`:
    ~**15 RPM / ~500 RPD**;
  - Gemma 4 семейство: ~**30 RPM / ~14 400 RPD** (но ~16K TPM —
    длинные промпты упрутся в токены);
  - флагманские Gemini: ~5 RPM / ~20 RPD — слабо.
- OpenAI-compatible endpoint:
  `https://generativelanguage.googleapis.com/v1beta/openai/`.
- Риск: free tier позиционируется для прототипирования; для
  production-приложений Google рекомендует paid tier. Формально
  API работает, ToS-нарушения для умеренного бота не зафиксированы,
  но это «серая зона» — см. раздел 6.

### OpenRouter — ✅ небольшой, но стабильный вклад

- Доки: https://openrouter.ai/docs/api_reference/limits,
  https://openrouter.ai/pricing
- `:free` модели: **20 RPM / 50 RPD** суммарно на аккаунт
  (<$10 купленных кредитов; $10+ → 1000 RPD, но это платно —
  исключено). Счётчик за UTC-сутки, 429 с `X-RateLimit-Reset`.
- Часть 429 приходит **от провайдеров за моделями** (free-роутинг
  перегружен) — failover между `:free` моделями OpenRouter
  частично лечит это.
- OpenAI-compatible: `https://openrouter.ai/api/v1`.
- Есть endpoint `/api/v1/auth/key` для проверки остатка квоты.
- Требует аккаунт; данные могут идти провайдерам модели.

### NVIDIA NIM (build.nvidia.com) — ⚠️ потенциально большой, но без RPD

- Доки: https://build.nvidia.com (FAQ), https://docs.api.nvidia.com
- Бесплатно для prototyping, **без карты**, нужна верификация
  телефона. ~**40 RPM** на большинство моделей, per-token
  биллинга нет.
- **Дневной лимит не опубликован** — по отзывам на форуме NVIDIA
  встречается «10,000 requests/day» в UI, но официально
  подтверждён только RPM. Лимит «designed for evaluation and
  prototyping», production не гарантирован.
- OpenAI-compatible: `https://integrate.api.nvidia.com/v1`.
- Вывод: включать в цепочку **после** подтверждённых провайдеров;
  реальный дневной вклад неизвестен до теста.

### Cloudflare Workers AI — ⚠️ технически бесплатно, качество под вопросом

- Доки: https://developers.cloudflare.com/workers-ai/platform/pricing/
- Free allocation **10,000 Neurons/день** (reset 00:00 UTC),
  ~300 RPM на text generation. Neurons — compute-единицы,
  не токены: маленькие модели (granite-4.0-h-micro и т.п.)
  стоят ~0.7–3.4 neurons/запрос → теоретически тысячи ответов/день.
- OpenAI-compatible endpoint через AI Gateway / REST.
- Проблема: доступные free-модели слабые (granite, llama-small) —
  для «характера r!z3» (юмор, сарказм, RU/KZ) качество заметно
  ниже Groq/Gemini. Годится как последний fallback, не как
  основной.
- Требует аккаунт Cloudflare + Workers (бесплатный план).

### Проверены и ОТКЛОНЕНЫ

| Провайдер | Причина |
|---|---|
| **Mistral (Studio/La Plateforme)** | Free API упразднён: ключи Free-плана получают HTTP 402; нужен pay-as-you-go (карта). Docs: https://docs.mistral.ai/admin/billing-usage/usage-limits/ |
| **Cerebras** | Только $5 trial-кредит на 30 дней **после привязки карты**; постоянного free tier нет. https://inference-docs.cerebras.ai/support/rate-limits |
| **GitHub Models** | Сервис закрыт 2026-07-30. https://docs.github.com/en/github-models/about-github-models |
| **Hugging Face Inference Providers** | Free-аккаунтам кредиты не начисляются ($0.10/month убрали 2026-10); нужен prepaid. Старый serverless API — «few hundred req/hour», но без гарантий и deprecated-путь. |
| **OpenRouter $10→1000 RPD** | Требует покупки кредитов — нарушает $0. |

## 3. Реальные суммарные квоты (потолок в сутки)

Лимиты **per model** у Groq и Gemini суммируются по моделям;
у OpenRouter `:free` — единый счётчик на все free-модели.

### Подтверждённые лимиты (см. Приложение A — Этап 0)

| Провайдер | Модель | RPM | TPM/RPD | RPD | Источник |
|---|---|---|---|---|---|
| Groq | `openai/gpt-oss-120b` | 10 | 8K TPM / 200K TPD | 100 | console.groq.com/docs/rate-limits + live headers |
| Groq | `openai/gpt-oss-20b` | 10 | 8K TPM / 200K TPD | 100 | то же |
| Groq | `qwen/qwen3.8-27b` | 10 | 8K TPM / 200K TPD | 100 | то же |
| Gemini | `gemini-*-flash-lite` | ~15 | ~250K TPM | ~500 | AI Studio Limits (per-project) |
| Gemini | Gemma 4 семейство | ~30 | ~16K TPM | ~14 400 | AI Studio Limits (per-project) |
| OpenRouter | все `:free` (15 шт.) | 20 | — | **50 суммарно** | openrouter.ai/docs/api_reference/limits |
| NVIDIA NIM | большинство моделей | ~40 | нет per-token | **не опубликован** | build.nvidia.com FAQ |
| Cloudflare | text-gen модели | ~300 | 10K neurons/день | зависит от модели | developers.cloudflare.com/workers-ai/platform/pricing |

### Ключевая поправка: TPD у Groq

Реальный запрос r!z3 ≈ **~2–2.5K input tokens** (system prompt
~1K + память 10 сообщений ~0.5–1K + сообщение) + ~150–300
output. При TPD=200K на модель это даёт **~70–90 запросов/день
на модель**, а не 100 — токенный лимит связывает раньше RPD.

→ Groq итого: 3 модели × ~70–90 ≈ **~210–270 RPD**.

### Сценарии суточной ёмкости

Допущения: ~2.2K токенов на запрос; ошибки/ретраи ≈ +15%;
«успешный ответ» = ответ дошёл до Discord.

| Сценарий | Состав | Расчёт | Итого/сутки |
|---|---|---|---|
| **Консервативный** | Groq 3 модели (~240) + Gemini flash-lite (~400 с учётом TPM/ошибок) + OpenRouter (50) | 240+400+50 | **~690** |
| **Реалистичный** | + Gemma 4 (~500–1500 практических при 16K TPM и неравномерной нагрузке) + NVIDIA (~200–500?, скрытый кап) | 690+700+300 | **~1400–1700** |
| **Оптимистичный** | + Cloudflare (~500–1500 дешёвых ответов, качество ниже) + NVIDIA без дневного капа | 1700+1000+2000 | **~3000+** |

Между консервативным и реалистичным — разница в основном
Gemma 4 и NVIDIA: оба с неподтверждёнными дневными потолками.

## 4. Предлагаемая архитектура

Не переписывать `ai_chat/`, а добавить слой диспетчера:

```
AIChatHandler
   │  (как сейчас: mention/reply, prompt, memory, personality)
   ▼
AIProviderChain  ← новый модуль ai_chat/chain.py
   │  ordered list of ProviderSlot
   ▼
ProviderSlot × N  ← ai_chat/provider_slot.py
   ├─ OpenAICompatibleProvider (существующий)
   ├─ state: healthy | cooldown_until | daily_exhausted
   └─ local counters: requests_today, successes_today
   ▼
PersistedQuotaStore ← ai_chat/quota_store.py
   └─ JSON на volume DATA_DIR (/app/data/ai_quota.json)
      { "date_utc": "...", "global_success": N,
        "providers": { "groq": {"used": N, "models": {...}}, ... } }
```

Принципы:

- **Тот же интерфейс**: каждый слот — `AIProvider` с
  `generate(system, user, max_tokens)`. Формат запроса/ответа
  не меняется → personality, memory, language detection,
  clean_response работают без правок.
- **Конфиг через env**: `AI_PROVIDERS` — ordered CSV слотов
  вида `name:provider:model:base_url_env:api_key_env`
  (или плоские `AI_PROVIDER_2_*` — выбрать при реализации).
  Текущие `AI_PROVIDER/AI_API_KEY/AI_MODEL` остаются как
  slot #1 для обратной совместимости.
- **Failover**: при `AIUnavailableError`/`AIRateLimitError`/
  `AIResponseError` → пометить слот cooldown
  (`Retry-After`/`X-RateLimit-Reset` если есть, иначе
  экспоненциальный backoff 60s→15m), перейти к следующему
  слоту в той же цепочке **для этого запроса**.
- **Модельная ротация внутри провайдера**: для Groq слот
  может содержать список моделей (`gpt-oss-120b`,
  `gpt-oss-20b`, `qwen3.8-27b`) — лимиты per-model,
  выбираем первую не-exhausted. Это легально: один аккаунт,
  разные модели тарифа.
- **Учёт квот**: локальный счётчик на провайдера/модель
  + реакция на 429. Глобальный счётчик **успешных** ответов
  за UTC-сутки, `AI_DAILY_LIMIT=1000` (или `AI_GLOBAL_DAILY_LIMIT`).
- **Persistence**: `ai_quota.json` на существующем volume
  `/app/data` — переживает редеплои (in-memory сбрасывался).
  Запись атомарная (tmp+rename), без секретов.
- **Все исчерпаны** → нейтральная реплика «притормозил»
  (как сейчас `error_replies`) или молчание; повторные
  одинаковые запросы не дёргают провайдеров (duplicate-window
  уже есть).

## 5. Схема переключения

```
request → chain.pick():
  1. skip slots with cooldown_until > now или daily exhausted
  2. внутри слота pick model: first with local_used < est_limit
     (оценки лимитов — конфиг, уточняется по 429)
  3. generate()
     ├─ success → successes++, return
     ├─ 429    → mark slot/model exhausted_until=reset,
     │           local_used = limit, try next slot (тот же запрос)
     ├─ 5xx/timeout → cooldown 60s, try next slot
     └─ 400/401   → disable slot до рестарта (config error),
                    log warning, try next slot
  4. all failed → AIUnavailableError → handler: нейтральный
     reply или тишина (как сейчас)
```

Характер общения сохраняется: system prompt, память, лимиты
текста и mention-санитизация не зависят от провайдера.
Auto-language detection — в `personality.py`, тоже не зависит.

## 6. Ограничения и риски

- **ToS free-тарифов**: Groq/Gemini/OpenRouter free — для
  разработки и прототипирования. Умеренный Discord-бот обычно
  не преследуется, но формально production-нагрузка может
  нарушать условия Gemini free tier. Держать fallback-цепочку
  и не abuse'ить — основной риск именно здесь.
- **Скрытые лимиты**: NVIDIA не публикует RPD; у OpenRouter
  free-роутинг сам по себе отдаёт 429 от downstream-провайдеров
  (это не наш лимит — failover между `:free` моделями помогает).
- **Качество моделей разное**: Groq qwen/gpt-oss и Gemini
  flash-lite — хороши для RU/KZ banter; OpenRouter `:free`
  (обычно deepseek/llama-micro) — средне; Cloudflare granite —
  слабо. Порядок цепочки = по приоритету качества.
- **TPM, не только RPD**: 8K TPM у Groq, ~16K у Gemma —
  при длинной памяти (10 сообщений) промпт ~1–2K токенов;
  короткие ответы 300 chars. RPD — главный лимит, TPM
  контролируется max_tokens и длиной памяти.
- **429 ≠ конец дня**: per-minute лимиты восстанавливаются
  за минуту — cooldown должен быть коротким для RPM-429
  и длинным для RPD-429. Различать по `X-RateLimit-Reset`/
  `Retry-After` и телу ошибки (`free-models-per-day` и т.п.).
- **Секреты**: ключи только в Railway Variables; в
  `ai_quota.json` — только счётчики.
- **Один аккаунт на провайдера**: ротация моделей/провайдеров
  — ок; несколько аккаунтов одного провайдера для обхода —
  запрещено и не планируется.

## 7. Оценка достижимости 1000 ответов/сутки при $0

**Вывод после Этап 0: достижимо, но только в реалистичном
сценарии и без запаса** (см. расчёт в разделе 3).

- **Консервативный (~690/сутки)**: Groq ~240 (связан TPD=200K
  на модель, не RPD) + Gemini flash-lite ~400 + OpenRouter 50
  — **не дотягивает до 1000**.
- **Реалистичный (~1400–1700/сутки)**: + Gemma 4 (если её
  ~14.4K RPD подтвердится в AI Studio и 16K TPM позволит
  ~500–1500 практических ответов) + NVIDIA NIM (скрытый
  дневной кап, оценка 200–500). **Цель достигается**.
- **Оптимистичный (~3000+)**: если у NVIDIA нет дневного
  капа и/или Cloudflare-нейроны покрывают ~1000+ ответов —
  запас большой, но качество части ответов просядет.

Критические неизвестные, которые решают всё:

1. Фактический RPD/TPM flash-lite и Gemma **в вашем
   Google-проекте** — видно только в AI Studio → Limits.
2. Скрытый дневной лимит NVIDIA NIM — в FAQ только RPM.
3. Реальный расход neurons Cloudflare на наш промпт
   (~2K input tokens) — может быть в 3–5 раз выше, чем
   у «коротких ответов» из чужих замеров.

Рекомендация: проектировать `AI_GLOBAL_DAILY_LIMIT=1000`
как потолок **успешных** ответов; при исчерпании всей
цепочки — вежливый отказ, а не платный fallback.

## 8. Пошаговый план реализации

1. **Этап 0 — разведка** (без кода): зарегистрировать ключи
   Gemini (AI Studio), OpenRouter, NVIDIA (phone verify);
   в AI Studio / дашбордах зафиксировать фактические RPD
   по моделям; прогнать 1–2 ручных запроса к каждому
   OpenAI-compatible endpoint (`curl /chat/completions`).
2. **Этап 1 — quota store**: `ai_chat/quota_store.py`,
   JSON на `/app/data`, атомарная запись, тесты.
   Env: `AI_QUOTA_FILE` (default `/app/data/ai_quota.json`).
3. **Этап 2 — provider slot + chain**: `ai_chat/chain.py`,
   `ProviderSlot` с per-model счётчиками и cooldown;
   `AIProviderChain.generate()` с failover. Текущий
   `get_provider()` → slot #1 (обратная совместимость).
4. **Этап 3 — env-конфиг цепочки**: `AI_SLOTS` CSV;
   маппинг provider→endpoint для `gemini`, `openrouter`,
   `nvidia`, `cloudflare` в `get_provider()`.
5. **Этап 4 — handler integration**: `AIChatHandler`
   использует chain вместо одиночного provider;
   `is_active` = есть хотя бы один живой слот.
   Глобальный дневной лимит успешных ответов — в handler
   или chain (решить: считать до отправки в Discord,
   успех = ответ сгенерирован).
6. **Этап 5 — тесты**: unit (failover, cooldown, quota
   persist, reset UTC), интеграционные с fake providers,
   ci_minimal_check обновить при новых модулях.
7. **Этап 6 — deploy**: Railway Variables (ключи,
   `AI_SLOTS`, `AI_GLOBAL_DAILY_LIMIT=1000`), деплой,
   наблюдение за `ai_quota.json` и логами 24–48ч.

## 9. Переменные окружения (план)

Существующие (без изменений):
`AI_ENABLED`, `AI_PROVIDER`, `AI_API_KEY`, `AI_MODEL`,
`AI_BASE_URL`, `AI_MAX_*`, `AI_*_COOLDOWN`, `AI_MAX_CONCURRENT`,
`AI_TIMEOUT`, `AI_DAILY_LIMIT`, `AI_DUPLICATE_WINDOW`,
`AI_TEMPERATURE`, `AI_REASONING_*`, `AI_ERROR_REPLIES`,
`AI_MEMORY_MESSAGES`.

Новые:

| Var | Default | Назначение |
|---|---|---|
| `AI_SLOTS` | пусто (=только slot #1 из `AI_*`) | CSV слотов: `groq:qwen3.8-27b,gpt-oss-120b,...;gemini:flash-lite;openrouter:free-mix;nvidia:...` — точный формат при реализации |
| `AI_GLOBAL_DAILY_LIMIT` | `1000` | потолок успешных ответов/сутки (UTC) |
| `AI_QUOTA_FILE` | `/app/data/ai_quota.json` | persistence счётчиков |
| `AI_PROVIDER_2_API_KEY`, `AI_PROVIDER_2_MODEL`, ... | — | альтернатива плоскому `AI_SLOTS`: per-slot ключи (выбрать одно) |
| `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `NVIDIA_API_KEY`, `CF_API_TOKEN` | — | ключи новых провайдеров |

Все ключи — только Railway Variables, в репо не коммитить.

## 10. План тестирования

- Unit: chain failover (429→next, 5xx→cooldown, 400→disable),
  per-model rotation, global daily cap, quota JSON
  save/load/reset по UTC-дате, atomic write.
- Contract: `AIProvider.generate()` signature не меняется;
  `cogs/ai_chat.py` без правок или минимальные.
- Manual (до deploy): `curl` к каждому endpoint с тестовым
  ключом — проверить OpenAI-compatible формат ответа.
- Staging/production: деплой с `AI_ENABLED=1`,
  наблюдать `ai_chat`/`chain` логи; искусственно исчерпать
  младший провайдер (OpenRouter 50) и убедиться в failover.
- Discord: mention/reply → ответ; память 10 сообщений
  работает независимо от того, какой провайдер ответил.
- Нагрузочный (осторожный): ~20–30 запросов подряд разных
  пользователей — проверить RPM-cooldown и отсутствие
  шторма 429.

## Вывод

**Да, 1000 ответов в сутки при бюджете $0 обеспечить можно** —
через цепочку Groq (до ~300) + Gemini free (до ~500–2000
практических) + OpenRouter (50) + опционально NVIDIA/Cloudflare
как буфер. Жёстких блокеров нет: все endpoint'ы
OpenAI-compatible, ключи бесплатны и без карт (кроме
отклонённых Mistral/Cerebras).

**Но**: запас тонкий — реалистичный сценарий ~1400–1700/сутки
достигается только если подтвердятся квоты Gemini Gemma/flash-lite
и у NVIDIA есть дневной запас. Консервативная оценка ~690/сутки
ниже цели. Точную цифру даст только замер реальных квот
в дашбордах (см. Приложение A — действия пользователя).

---

## Приложение A. Этап 0 — результаты read-only аудита (2026-12-22)

### A.1 Groq — проверено живым ключом (production `AI_API_KEY`)

- `GET /openai/v1/models` с боевым ключом: **11 моделей**,
  все три chat-модели доступны: `qwen/qwen3.8-27b`,
  `openai/gpt-oss-120b`, `openai/gpt-oss-20b`.
  Дополнительно есть `allam-2-7b` (арабская, не в free-таблице).
- Тестовый `chat/completions` (1 запрос, 5 токенов) — **OK**,
  ответ получен. Заголовки ответа подтвердили лимиты:
  `x-ratelimit-limit-requests: 100`, `x-ratelimit-limit-tokens: 8000`,
  `remaining-requests: 99` после одного вызова — счётчик
  соответствует дневному RPD=100.
- RPD по официальной таблице: 100/день **на модель**;
  RPM 10, TPM 8K, **TPD 200K на модель** — см. поправку в §3:
  при ~2.2K токенов/запрос реально ~70–90 запросов/день/модель.
- Ротация моделей: лимиты per-model per-org — переключение
  между моделями в рамках одного free-тарифа не является
  обходом; зафиксировано в условиях.

### A.2 Gemini — квоты подтверждены в AI Studio (2026-12-22)

- Подтверждено: free tier per-project **per-model**, RPD reset
  в полночь Pacific; точные числа — только в AI Studio → Limits.
- **Фактические лимиты из AI Studio:**
  - `gemini-3.1-flash-lite`: 15 RPM / 250K TPM / **500 RPD**
  - `gemini-3.5-flash-lite`: 15 RPM / 250K TPM / **500 RPD**
  - `gemma-4-31b-it`: 30 RPM / 16K TPM / **14 400 RPD**
  - `gemini-2.5-flash-lite`: **20 RPD** (устаревшая, не использовать)
  - `gemma-3-27b-it`: отсутствует в каталоге (не использовать)
- Model IDs подтверждены документацией: `gemini-3.5-flash-lite`,
  `gemini-3.1-flash-lite` (GA), `gemma-4-31b-it` (gemma.ai).
  Внимание: `gemma-4-31b-it` — thinking-модель, может потреблять
  `max_completion_tokens` на reasoning → пустой content; держать
  последней в цепочке.
- OpenAI-compatible endpoint:
  `https://generativelanguage.googleapis.com/v1beta/openai/`.
- Рекомендуемый `AI_GEMINI_RPD=450` — применяется **к каждой**
  модели отдельно (per-model group).

### A.3 OpenRouter — проверено живым каталогом

- `GET /api/v1/models` (публично, без ключа): **489 моделей,
  15 с суффиксом `:free`** — актуальный список:
  `z-ai/glm-5.3:free`, `nvidia/nemotron-3-ultra-550b-a55b:free`,
  `nvidia/nemotron-3.5-super-vl:free`, `nvidia/nemotron-3.5-lightning:free`,
  `google/gemma-4-31b-it:free`, `google/gemma-4-26b-a4b-it:free`,
  `liquid/lfm-3-1.7b:free`, `particle-ai/particle-1:free`,
  `prime-intellect/intellect-4:free`, `recursive/flint-v1.1:free`,
  `scaledown/toolcall(-fast):free`, `~z-ai/glm-latest:free`,
  `~recursive/flint-latest:free`,
  `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`.
- Квота: **50 запросов/сутки суммарно на все `:free` модели**
  (20 RPM), UTC-день; не зависит от количества ключей.
- Часть 429 — от downstream-провайдеров free-моделей;
  ротация между `:free` моделями частично помогает.

### A.4 NVIDIA NIM — только официальная документация

- FAQ build.nvidia.com (прочитан напрямую): «free tier runs on
  rate limits — up to 40 requests per minute (RPM) for most
  models, with no per-token billing». **Дневной лимит не
  опубликован**; в UI дашборда пользователь видит свой лимит.
- Требуется бесплатный NVIDIA Developer Program + верификация
  телефона; карта не нужна.
- OpenAI-compatible: `https://integrate.api.nvidia.com/v1`.

### A.5 Cloudflare Workers AI — документация + оценка

- Free allocation: **10,000 Neurons/день**, reset 00:00 UTC,
  text-gen ~300 RPM. После исчерпания — HTTP 429 (error 3036).
- Стоимость запроса в neurons зависит от модели и размера
  промпта. Чужие замеры: ~0.7–3.4 neurons за короткий ответ
  на micro-моделях; наш промпт ~2K input tokens → оценка
  **~5–20 neurons/запрос** → ~500–2000 ответов/сутки.
- Качество free-моделей (granite и т.п.) для характерного
  banter r!z3 — ниже Groq/Gemini; только последний fallback.

### A.6 Что нужно от пользователя для точных цифр

Без этих действий остаются «оценки», не «замеры»:

1. **Google AI Studio** (aistudio.google.com): создать проект
   и API-ключ; открыть страницу Limits — переписать фактические
   RPM/TPM/RPD для `gemini-*-flash-lite` и Gemma 4.
2. **Groq Console** (console.groq.com → Limits): сверить
   per-model RPD/TPD — у нас уже есть подтверждение 100/200K,
   но полезно увидеть, что квота не расходуется другими
   использованиями ключа.
3. **OpenRouter** (openrouter.ai/keys): создать ключ;
   `GET /api/v1/auth/key` покажет `free_model_daily_requests`.
4. **NVIDIA** (build.nvidia.com): зарегистрироваться,
   пройти phone verification, посмотреть лимит в правом
   верхнем углу дашборда и проверить, есть ли дневной кап
   (потестировать ~50–100 запросов, если нужно).
5. **Cloudflare** (dash.cloudflare.com → Workers AI):
   включить Workers AI на free-плане; сделать 2–3 тестовых
   запроса и прочитать `cf-ai-neurons` из ответа — точный
   расход на наш промпт.

Ключи присылать в чат не нужно — достаточно цифр лимитов
или добавить их в Railway Variables самостоятельно.
