"""PostgreSQL: пул соединений и схема presence (изолированная схема)."""

from __future__ import annotations

import logging
from typing import Any

import asyncpg

from .config import SETTINGS

logger = logging.getLogger(__name__)

_pool: asyncpg.Pool | None = None

SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS presence;

CREATE TABLE IF NOT EXISTS presence.users (
    discord_id        text PRIMARY KEY,
    username          text NOT NULL DEFAULT '',
    avatar            text,
    access_token      text NOT NULL,
    refresh_token     text,
    token_expires_at  timestamptz,
    scope             text NOT NULL DEFAULT '',
    template_id       text NOT NULL DEFAULT 'only_you',
    details_override  text,
    state_override    text,
    enabled           boolean NOT NULL DEFAULT true,
    session_token     text,
    session_at        timestamptz,
    next_retry_at     timestamptz,
    fail_count        integer NOT NULL DEFAULT 0,
    last_error        text,
    status            text NOT NULL DEFAULT 'active',
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS presence.oauth_states (
    state           text PRIMARY KEY,
    code_verifier   text NOT NULL,
    template_id     text,
    next_path       text,
    expires_at      timestamptz NOT NULL,
    used            boolean NOT NULL DEFAULT false,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS presence.events (
    id          bigserial PRIMARY KEY,
    discord_id  text,
    template_id text,
    kind        text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS presence_events_kind_idx ON presence.events (kind, created_at);
CREATE INDEX IF NOT EXISTS presence_events_template_idx ON presence.events (template_id);

CREATE TABLE IF NOT EXISTS presence.kv (
    key        text PRIMARY KEY,
    value      jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Связка Discord interaction ↔ OAuth2: link_id выдаётся боту,
-- пользователь проходит OAuth в браузере, бот завершает привязку.
CREATE TABLE IF NOT EXISTS presence.link_sessions (
    link_id          text PRIMARY KEY,
    discord_id       text NOT NULL,
    state            text NOT NULL,
    code_verifier    text NOT NULL,
    status           text NOT NULL DEFAULT 'pending',
    oauth_discord_id text,
    expires_at       timestamptz NOT NULL,
    consumed         boolean NOT NULL DEFAULT false,
    created_at       timestamptz NOT NULL DEFAULT now()
);

-- Hotfix: аккаунт может быть подключён без выбранного шаблона
-- (template_id NULL = «подключён, но ничего не установлено»).
-- Идемпотентная миграция для уже существующей БД.
ALTER TABLE presence.users ALTER COLUMN template_id DROP NOT NULL;

-- Стоимость смены оформлений (REP): персистентная история первой
-- успешной установки и последнего реально установленного шаблона.
ALTER TABLE presence.users
    ADD COLUMN IF NOT EXISTS first_install_used boolean NOT NULL DEFAULT false;
ALTER TABLE presence.users
    ADD COLUMN IF NOT EXISTS last_installed_template_id text;

-- Backfill: «подтверждённая установка» = успешный publish (событие)
-- или живая headless-сессия. REP при миграции не списывается.
UPDATE presence.users u SET first_install_used = true
WHERE NOT u.first_install_used AND (
    u.session_at IS NOT NULL
    OR EXISTS (SELECT 1 FROM presence.events e
               WHERE e.discord_id = u.discord_id AND e.kind = 'publish')
);

-- Последнее установленное оформление — из последнего publish-события;
-- fallback — текущая сессия.
UPDATE presence.users u SET last_installed_template_id = sub.tid
FROM (
    SELECT DISTINCT ON (discord_id) discord_id, template_id AS tid
    FROM presence.events
    WHERE kind = 'publish'
      AND discord_id IS NOT NULL
      AND template_id IS NOT NULL
    ORDER BY discord_id, id DESC
) sub
WHERE u.discord_id = sub.discord_id
  AND u.last_installed_template_id IS NULL;

UPDATE presence.users SET last_installed_template_id = template_id
WHERE last_installed_template_id IS NULL
  AND template_id IS NOT NULL
  AND session_at IS NOT NULL;

-- Per-operation подтверждение установки (REP hardening): publish
-- привязан к уникальному op_id Durable-операции бота. last_installed_
-- template_id НЕ является доказательством — пользователь мог уже
-- переключиться на другое оформление.
CREATE TABLE IF NOT EXISTS presence.install_ops (
    op_id        text PRIMARY KEY,
    discord_id   text NOT NULL,
    template_id  text NOT NULL,
    status       text NOT NULL DEFAULT 'attempted',
    created_at   timestamptz NOT NULL DEFAULT now(),
    confirmed_at timestamptz
);
CREATE INDEX IF NOT EXISTS presence_install_ops_user_idx
    ON presence.install_ops (discord_id, created_at);

-- Пользовательский текст статус-карточки (display-only): правится
-- через Modal на карточке #статусы, не влияет на механику Presence.
-- status_updated_at — время последнего изменения статуса
-- (текст, установка или отключение оформления).
ALTER TABLE presence.users
    ADD COLUMN IF NOT EXISTS status_text text;
ALTER TABLE presence.users
    ADD COLUMN IF NOT EXISTS status_updated_at timestamptz;

-- Стабильный старт elapsed-таймера Rich Presence: heartbeat
-- переиспользует его, иначе Discord обнуляет счётчик каждые ~14 мин.
-- Сбрасывается при disable и при смене установленного шаблона.
ALTER TABLE presence.users
    ADD COLUMN IF NOT EXISTS timer_started_at timestamptz;

-- Online/offline-aware таймер: бот репортит gateway-статус.
-- paused_at — начало текущей оффлайн-паузы (NULL = не на паузе),
-- paused_seconds — сумма завершённых оффлайн-интервалов.
-- Discord start = timer_started_at + paused_seconds + текущая пауза,
-- т.е. минуты копятся только пока пользователь онлайн.
ALTER TABLE presence.users
    ADD COLUMN IF NOT EXISTS paused_seconds bigint NOT NULL DEFAULT 0;
ALTER TABLE presence.users
    ADD COLUMN IF NOT EXISTS paused_at timestamptz;

-- Editor OAuth (Authorization Code + PKCE, scopes identify+guilds).
-- Одноразовые state: pending -> used атомарным UPDATE, TTL 10 минут.
CREATE TABLE IF NOT EXISTS presence.editor_oauth_states (
    state          text PRIMARY KEY,
    code_verifier  text NOT NULL,
    expires_at     timestamptz NOT NULL,
    used           boolean NOT NULL DEFAULT false,
    created_at     timestamptz NOT NULL DEFAULT now()
);

-- OAuth-токены Editor (identify+guilds+sdk.social_layer_presence) —
-- НЕ presence.users: там токены publish-контура /status-flow, контуры
-- разделены, но оба могут публиковать headless-сессии (общий
-- advisory lock presence-publish:{discord_id}).
CREATE TABLE IF NOT EXISTS presence.editor_auth (
    discord_id        text PRIMARY KEY,
    username          text NOT NULL DEFAULT '',
    global_name       text,
    avatar            text,
    access_token      text NOT NULL,
    refresh_token     text,
    token_expires_at  timestamptz,
    scope             text NOT NULL DEFAULT '',
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now()
);

-- Серверные сессии Editor: cookie хранит сырой токен, в БД — sha256.
CREATE TABLE IF NOT EXISTS presence.editor_sessions (
    token_hash  text PRIMARY KEY,
    discord_id  text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL,
    revoked_at  timestamptz
);
CREATE INDEX IF NOT EXISTS presence_editor_sessions_user_idx
    ON presence.editor_sessions (discord_id);

-- Пресеты Editor: до 20 на пользователя (лимит enforced в editor_presets
-- под advisory lock). config jsonb хранит {"config": PresenceConfig,
-- "settings": EditorSettings}. FK на editor_auth: при удалении
-- editor-аккаунта пресеты уходят каскадом — это данные редактора.
CREATE TABLE IF NOT EXISTS presence.editor_presets (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    discord_id  text NOT NULL
        REFERENCES presence.editor_auth (discord_id) ON DELETE CASCADE,
    name        text NOT NULL,
    config      jsonb NOT NULL,
    -- 'private' — только владелец; 'public' — каталог участников.
    -- DEFAULT 'private': существующие записи НЕ становятся публичными.
    visibility  text NOT NULL DEFAULT 'private',
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS presence_editor_presets_user_idx
    ON presence.editor_presets (discord_id);
CREATE INDEX IF NOT EXISTS presence_editor_presets_user_updated_idx
    ON presence.editor_presets (discord_id, updated_at DESC);
-- Для существующих таблиц: колонка + CHECK + индекс (идемпотентно).
ALTER TABLE presence.editor_presets
    ADD COLUMN IF NOT EXISTS visibility text NOT NULL DEFAULT 'private';
ALTER TABLE presence.editor_presets
    DROP CONSTRAINT IF EXISTS editor_presets_visibility_check;
ALTER TABLE presence.editor_presets
    ADD CONSTRAINT editor_presets_visibility_check
    CHECK (visibility IN ('private', 'public'));
CREATE INDEX IF NOT EXISTS presence_editor_presets_public_idx
    ON presence.editor_presets (updated_at DESC)
    WHERE visibility = 'public';

-- Custom Presence Editor: применённая пользователем конфигурация и
-- состояние headless-сессии. config — {"config","settings"} как у
-- пресетов; activity — последний resolved Discord payload (аудит).
-- session_token хранится зашифрованным (Fernet). version растёт при
-- каждой смене config_hash; published_version — что реально ушло в
-- Discord. state: idle|publishing|active|failed|boost_lost|
-- paused_offline. 'boost_lost' — legacy-имя: потеря member-доступа
-- (подтверждённый not_member); буст больше не влияет на доступ.
CREATE TABLE IF NOT EXISTS presence.editor_presence (
    discord_id        text PRIMARY KEY
        REFERENCES presence.editor_auth (discord_id) ON DELETE CASCADE,
    config            jsonb NOT NULL,
    activity          jsonb,
    state             text NOT NULL DEFAULT 'idle'
        CHECK (state IN ('idle','publishing','active','failed',
                         'boost_lost','paused_offline')),
    session_token     text,
    session_at        timestamptz,
    timer_started_at  timestamptz,
    version           bigint NOT NULL DEFAULT 0,
    published_version bigint,
    config_hash       text,
    last_error        text,
    fail_count        integer NOT NULL DEFAULT 0,
    next_retry_at     timestamptz,
    last_boost_check_at timestamptz,
    boost_status      text,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now()
);
-- CHECK constraint расширяем миграцией: 'paused_offline' — пауза
-- по offline-событию presence-state (отличается от 'idle' = явный
-- Stop и 'boost_lost' = потеря member-доступа). Идемпотентно: drop+add.
ALTER TABLE presence.editor_presence
    DROP CONSTRAINT IF EXISTS editor_presence_state_check;
ALTER TABLE presence.editor_presence
    ADD CONSTRAINT editor_presence_state_check
    CHECK (state IN ('idle','publishing','active','failed',
                     'boost_lost','paused_offline'));
-- Источник применения: id публичного пресета, из которого пользователь
-- развернул Custom Presence (usage-статистика каталога «Кастомки»).
ALTER TABLE presence.editor_presence
    ADD COLUMN IF NOT EXISTS source_preset_id uuid;

-- Пользовательские изображения Editor (Large/Small Image).
-- storage_key — плоское случайное имя в image_store (не путь);
-- url — публичный URL, который Discord использует в activity assets.
-- FK на editor_auth: при удалении editor-аккаунта файлы-метаданные
-- уходят каскадом (сами blob'ы чистятся best-effort при delete).
CREATE TABLE IF NOT EXISTS presence.editor_images (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    discord_id   text NOT NULL
        REFERENCES presence.editor_auth (discord_id) ON DELETE CASCADE,
    storage_key  text NOT NULL UNIQUE,
    url          text NOT NULL,
    file_name    text NOT NULL,
    mime_type    text NOT NULL,
    size_bytes   bigint NOT NULL,
    width        integer NOT NULL,
    height       integer NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS presence_editor_images_user_idx
    ON presence.editor_images (discord_id, created_at DESC);

-- Очередь зачистки клонов изображений при неудачном копировании
-- пресета (all-or-nothing rollback из 6.4). Строка появляется,
-- только если немедленный откат (DELETE строки + store.delete)
-- завершился частичным сбоем: worker подбирает due-записи с
-- bounded backoff. image_row_id NULL — blob без строки БД
-- (INSERT editor_images упал, blob уже записан).
-- state: pending | done | failed (terminal после MAX_ATTEMPTS —
-- наблюдаемо через last_error/логи, ручное вмешательство).
-- FK на editor_auth нет намеренно: discord_id — информационный
-- контекст владельца; каскадное удаление аккаунта не должно
-- стирать durable-задачи очистки хранилища.
CREATE TABLE IF NOT EXISTS presence.editor_image_cleanup (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    discord_id    text NOT NULL,
    storage_key   text NOT NULL UNIQUE,
    image_row_id  uuid,
    attempts      integer NOT NULL DEFAULT 0,
    next_retry_at timestamptz NOT NULL DEFAULT now(),
    last_error    text,
    state         text NOT NULL DEFAULT 'pending',
    -- Durable claim/lease (6.5.1): 'processing' + claim_token +
    -- lease_until делают захват атомарным и восстановимым после
    -- падения worker'а. claim_token привязывает finish/retry к
    -- конкретному захвату — устаревший worker не перезапишет
    -- результат нового.
    claim_token   uuid,
    claimed_at    timestamptz,
    lease_until   timestamptz,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS presence_editor_image_cleanup_due_idx
    ON presence.editor_image_cleanup (next_retry_at)
    WHERE state = 'pending';
CREATE INDEX IF NOT EXISTS presence_editor_image_cleanup_lease_idx
    ON presence.editor_image_cleanup (lease_until)
    WHERE state = 'processing';
-- Для существующих таблиц: lease-колонки (идемпотентно).
ALTER TABLE presence.editor_image_cleanup
    ADD COLUMN IF NOT EXISTS claim_token uuid;
ALTER TABLE presence.editor_image_cleanup
    ADD COLUMN IF NOT EXISTS claimed_at timestamptz;
ALTER TABLE presence.editor_image_cleanup
    ADD COLUMN IF NOT EXISTS lease_until timestamptz;

-- Auto-switch Presets: автоматическое применение пресетов по
-- времени/дням в timezone пользователя. rules jsonb — упорядоченный
-- список {preset_id, start, end (минуты), days[0..6]}; порядок
-- массива = приоритет. fallback_preset_id — пресет по умолчанию.
-- active_preset_id — что сейчас применено автоматикой (для UI).
-- manual_override — ручной Apply/Stop приостановил автоматизацию до
-- повторного сохранения настроек.
CREATE TABLE IF NOT EXISTS presence.editor_autoswitch (
    discord_id        text PRIMARY KEY
        REFERENCES presence.editor_auth (discord_id) ON DELETE CASCADE,
    enabled           boolean NOT NULL DEFAULT false,
    timezone          text NOT NULL DEFAULT 'UTC',
    fallback_preset_id uuid,
    rules             jsonb NOT NULL DEFAULT '[]'::jsonb,
    active_preset_id  uuid,
    manual_override   boolean NOT NULL DEFAULT false,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now()
);
"""


# Одноразовая миграция access-модели 6.1: пользователи, припаркованные
# в 'boost_lost' по старой модели (потеря буста), переведены в
# 'paused_offline' — resume-able state из worker due-выборки.
# При следующем тике _access_gate перепроверит member-доступ:
# участник → репаблиш, покинувший сервер → обратно в 'boost_lost',
# check_failed → пауза сохраняется. config/timer_started_at не трогаем.
# Флаг в presence.kv делает миграцию одноразовой и идемпотентной:
# новые 'boost_lost' (реальный not_member) повторно не трогаются.
_ACCESS_V2_MIGRATION_KEY = "editor_access_v2_migrated"


async def _migrate_editor_access_v2() -> None:
    flag = await fetch_val(
        "SELECT value FROM presence.kv WHERE key = $1",
        _ACCESS_V2_MIGRATION_KEY,
    )
    if flag is not None:
        return
    result = await execute(
        """UPDATE presence.editor_presence
           SET state = 'paused_offline',
               last_error = 'offline_paused',
               next_retry_at = NULL,
               updated_at = now()
           WHERE state = 'boost_lost'"""
    )
    await kv_set(_ACCESS_V2_MIGRATION_KEY, True)
    logger.info("editor access v2 migration applied: %s", result)


async def init() -> None:
    global _pool
    if not SETTINGS.database_url:
        raise RuntimeError("DATABASE_URL is not configured")
    # max_size должен вмещать worker semaphore(8) × 2 соединения:
    # lock_conn (advisory lock) + conn внутри publish_user. При 5
    # пул исчерпывался и все publish'и вставали навсегда (deadlock).
    _pool = await asyncpg.create_pool(SETTINGS.database_url, min_size=1, max_size=25)
    async with _pool.acquire() as conn:
        await conn.execute(SCHEMA_SQL)
    await _migrate_editor_access_v2()
    logger.info("presence db schema ready")


async def close() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("db pool is not initialized")
    return _pool


async def fetch_all(query: str, *args: Any) -> list[asyncpg.Record]:
    async with pool().acquire() as conn:
        return await conn.fetch(query, *args)


async def fetch_one(query: str, *args: Any) -> asyncpg.Record | None:
    async with pool().acquire() as conn:
        return await conn.fetchrow(query, *args)


async def fetch_val(query: str, *args: Any) -> Any:
    async with pool().acquire() as conn:
        return await conn.fetchval(query, *args)


async def execute(query: str, *args: Any) -> str:
    async with pool().acquire() as conn:
        return await conn.execute(query, *args)


async def kv_get(key: str, default: Any = None) -> Any:
    import json

    raw = await fetch_val("SELECT value FROM presence.kv WHERE key = $1", key)
    if raw is None:
        return default
    if isinstance(raw, str):
        return json.loads(raw)
    return raw


async def kv_set(key: str, value: Any) -> None:
    import json

    await execute(
        """INSERT INTO presence.kv (key, value, updated_at) VALUES ($1, $2::jsonb, now())
           ON CONFLICT (key) DO UPDATE SET value = $2::jsonb, updated_at = now()""",
        key,
        json.dumps(value),
    )
