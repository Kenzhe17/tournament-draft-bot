"""PostgreSQL-хранилище Discord-представлений журнала турниров.

Таблица ``tournament_journal`` — по одной записи на:
- основную карточку журнала турнира (kind='tournament',
  match_key IS NULL);
- карточку матча в ветке журнала (kind='match',
  match_key='phase:index').

Хранит ID опубликованных Discord-сообщений/ветки, статус
синхронизации и номер журнала. Записи создаются лениво
(CREATE TABLE IF NOT EXISTS) — существующая история аудита
не затрагивается. Ошибки БД пробрасываются сервису журнала,
который решает retry — «успех» без записи не имитируется.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

_DDL = """
CREATE TABLE IF NOT EXISTS tournament_journal (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    channel_id BIGINT NOT NULL,
    tournament_id TEXT NOT NULL,
    journal_no INTEGER,
    kind TEXT NOT NULL DEFAULT 'tournament',
    match_key TEXT,
    audit_channel_id BIGINT,
    audit_message_id BIGINT,
    thread_id BIGINT,
    result_message_id BIGINT,
    summary_message_id BIGINT,
    status TEXT NOT NULL DEFAULT 'active',
    sync_status TEXT NOT NULL DEFAULT 'pending',
    last_error TEXT,
    next_attempt_at TIMESTAMPTZ,
    retry_count INTEGER NOT NULL DEFAULT 0,
    pending_components TEXT NOT NULL DEFAULT '',
    defect_recovered_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

# Колонки для устойчивой очереди восстановления (retry_wait).
# ADD COLUMN IF NOT EXISTS — обратно совместимо со старыми БД.
_MIGRATIONS = (
    "ALTER TABLE tournament_journal "
    "ADD COLUMN IF NOT EXISTS next_attempt_at TIMESTAMPTZ",
    "ALTER TABLE tournament_journal "
    "ADD COLUMN IF NOT EXISTS retry_count INTEGER NOT NULL DEFAULT 0",
    # Компоненты карточки, для которых send уже вызывался,
    # но id сообщения ещё не подтверждён в БД. При рестате
    # такая запись обязана искать существующее сообщение
    # в истории, а не отправлять новое вслепую.
    "ALTER TABLE tournament_journal "
    "ADD COLUMN IF NOT EXISTS pending_components "
    "TEXT NOT NULL DEFAULT ''",
    # Одноразовый маркер контролируемого восстановления
    # defect-exhausted записей: бюджет попыток выдаётся
    # ровно один раз на запись, рестарты его не продлевают.
    "ALTER TABLE tournament_journal "
    "ADD COLUMN IF NOT EXISTS defect_recovered_at TIMESTAMPTZ",
)

_INDEXES = (
    # Одна основная карточка на турнир.
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_journal_main "
    "ON tournament_journal (tournament_id) "
    "WHERE kind = 'tournament'",
    # Одна карточка на матч внутри турнира.
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_journal_match "
    "ON tournament_journal (tournament_id, match_key) "
    "WHERE kind = 'match'",
    # Уникальный номер журнала внутри гильдии — защита от
    # гонки при одновременном создании двух турниров.
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_journal_no "
    "ON tournament_journal (guild_id, journal_no) "
    "WHERE kind = 'tournament' AND journal_no IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_journal_sync "
    "ON tournament_journal (sync_status) "
    "WHERE sync_status <> 'synced'",
    "CREATE INDEX IF NOT EXISTS idx_journal_guild "
    "ON tournament_journal (guild_id, tournament_id)",
)

_table_ready = False


async def ensure_table(conn) -> None:
    """Создать таблицу и индексы один раз на процесс."""
    global _table_ready
    if _table_ready:
        return
    await conn.execute(_DDL)
    for stmt in _MIGRATIONS:
        await conn.execute(stmt)
    for stmt in _INDEXES:
        await conn.execute(stmt)
    _table_ready = True


def _row_to_dict(row) -> dict[str, Any]:
    return {k: row[k] for k in row.keys()}


# ---------------------------------------------------------------------------
# Чтение
# ---------------------------------------------------------------------------


async def get_main(tournament_id: str) -> dict[str, Any] | None:
    """Основная запись журнала турнира."""
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        row = await conn.fetchrow(
            "SELECT * FROM tournament_journal "
            "WHERE tournament_id = $1 AND kind = 'tournament'",
            str(tournament_id),
        )
        return _row_to_dict(row) if row else None


async def get_match(tournament_id: str, match_key: str) -> dict[str, Any] | None:
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        row = await conn.fetchrow(
            "SELECT * FROM tournament_journal "
            "WHERE tournament_id = $1 AND kind = 'match' "
            "AND match_key = $2",
            str(tournament_id), str(match_key),
        )
        return _row_to_dict(row) if row else None


async def list_matches(tournament_id: str) -> list[dict[str, Any]]:
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        rows = await conn.fetch(
            "SELECT * FROM tournament_journal "
            "WHERE tournament_id = $1 AND kind = 'match' "
            "ORDER BY match_key",
            str(tournament_id),
        )
        return [_row_to_dict(r) for r in rows]


async def list_pending(limit: int = 100) -> list[dict[str, Any]]:
    """Записи, требующие (пере)публикации — для recovery.

    Статусы:
    - ``pending`` / ``partial`` — всегда;
    - ``retry_wait`` — только когда ``next_attempt_at`` наступил
      (или не задан); ``retry_count`` ограничивает цикл;
    - ``processing`` — только «зависшие» (обновлялись давно —
      процесс умер посреди flush);
    - ``error`` — постоянные ошибки, автоматический retry
      не выполняется (ручное вмешательство);
    - ``synced`` — никогда.
    """
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        rows = await conn.fetch(
            """
            SELECT * FROM tournament_journal
            WHERE sync_status <> 'error' AND (
                sync_status IN ('pending', 'partial')
                OR (sync_status = 'retry_wait'
                    AND retry_count < 10
                    AND (next_attempt_at IS NULL
                         OR next_attempt_at <= now()))
                OR (sync_status = 'processing'
                    AND updated_at < now() - interval '15 minutes')
                OR (sync_status IN ('pending', 'partial', 'synced')
                    AND (audit_message_id IS NULL
                         OR (kind = 'tournament' AND thread_id IS NULL)
                         OR (kind = 'tournament'
                             AND thread_id IS NOT NULL
                             AND summary_message_id IS NULL)))
            )
            ORDER BY updated_at ASC LIMIT $1
            """,
            limit,
        )
        return [_row_to_dict(r) for r in rows]


async def list_deferred_retries() -> list[dict[str, Any]]:
    """retry_wait-записи основных карточек с next_attempt_at
    в будущем.

    ``list_pending`` возвращает только «созревшие» записи —
    отложенные retry после рестарта иначе теряются из очереди.
    Этот метод отдаёт их вместе со временем попытки, чтобы
    worker поставил их в кучу с правильной задержкой.
    Карточки матчей отдельных строк не требуют: их обрабатывает
    flush турнира.
    """
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        rows = await conn.fetch(
            """
            SELECT tournament_id, next_attempt_at, retry_count
            FROM tournament_journal
            WHERE kind = 'tournament'
              AND sync_status = 'retry_wait'
              AND retry_count < 10
              AND next_attempt_at IS NOT NULL
              AND next_attempt_at > now()
            """,
        )
        return [_row_to_dict(r) for r in rows]


async def list_exhausted_retries() -> list[dict[str, Any]]:
    """retry_wait-записи основных карточек с исчерпанным лимитом.

    ``list_pending`` и ``list_deferred_retries`` отфильтровывают
    ``retry_count >= 10`` — без этого метода такие записи
    остались бы в retry_wait навсегда. Возвращаем их, чтобы
    сервис перевёл в 'error' либо выполнил контролируемое
    восстановление (см. reset_retry).
    """
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        rows = await conn.fetch(
            """
            SELECT id, tournament_id, retry_count, last_error
            FROM tournament_journal
            WHERE kind = 'tournament'
              AND sync_status = 'retry_wait'
              AND retry_count >= 10
            ORDER BY id
            """,
        )
        return [_row_to_dict(r) for r in rows]


async def reset_retry(entry_id: int, *,
                      delay_seconds: float = 0.0) -> None:
    """Контролируемое восстановление записи: сбросить счётчик
    попыток и вернуть в retry_wait с новой попыткой.

    Точечная операция (по id) — массовый сброс запрещён
    на уровне сервиса: вызывается только для записей,
    исчерпавших лимит из-за известного дефекта rate-limit.
    """
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        await conn.execute(
            """
            UPDATE tournament_journal SET
                sync_status = 'retry_wait',
                next_attempt_at = now() + make_interval(
                    secs => $2::double precision),
                retry_count = 0,
                updated_at = now()
            WHERE id = $1
            """,
            entry_id, float(delay_seconds),
        )


async def exhaust_over_limit() -> int:
    """Перевести retry_wait с исчерпанным лимитом попыток
    в 'error' — записи не удаляются, причина сохраняется
    в last_error. Возвращает число переведённых записей.
    """
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        result = await conn.execute(
            """
            UPDATE tournament_journal SET
                sync_status = 'error',
                last_error = 'retry exhausted after '
                    || retry_count || ' attempts: '
                    || COALESCE(last_error, ''),
                next_attempt_at = NULL,
                updated_at = now()
            WHERE kind = 'tournament'
              AND sync_status = 'retry_wait'
              AND retry_count >= 10
            """,
        )
        try:
            return int(str(result).rsplit(" ", 1)[-1])
        except (TypeError, ValueError):
            return 0


async def recover_defect_exhausted() -> list[dict[str, Any]]:
    """Сбросить retry_count только для записей, исчерпавших
    попытки из-за дефектов, исправленных данным hotfix'ом.

    Сигнатуры last_error:
    - 'too many requests' / 'discord 429' / 'rate limit' /
      'retry limit: ... too many' — дефект Retry-After
      (терялся/занижался → попытки сгорали на ограниченном
      bucket);
    - 'inconclusive' — дефект поиска карточки (scan 100
      сообщений не находил summary/match → вечный retry).

    Записи с другими причинами (permanent, 'main card publish
    failed' и т.п.) не трогаем. Возвращает восстановленные
    записи для постановки в очередь.
    """
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        rows = await conn.fetch(
            """
            UPDATE tournament_journal SET
                sync_status = 'retry_wait',
                next_attempt_at = now(),
                retry_count = 0,
                defect_recovered_at = now(),
                updated_at = now()
            WHERE kind = 'tournament'
              AND sync_status = 'retry_wait'
              AND retry_count >= 10
              AND defect_recovered_at IS NULL
              AND (last_error ILIKE '%too many requests%'
                   OR last_error ILIKE '%discord 429%'
                   OR last_error ILIKE '%rate limit%'
                   OR last_error ILIKE '%retry limit:%too many%'
                   OR last_error ILIKE '%inconclusive%')
            RETURNING id, tournament_id
            """,
        )
        return [_row_to_dict(r) for r in rows]


async def journal_count(guild_id: int) -> int:
    """Количество журналов гильдии — для номера «ЖУРНАЛ #N»."""
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        return await conn.fetchval(
            "SELECT count(*) FROM tournament_journal "
            "WHERE guild_id = $1 AND kind = 'tournament'",
            guild_id,
        )


# ---------------------------------------------------------------------------
# Запись
# ---------------------------------------------------------------------------


async def upsert_main(
    *,
    guild_id: int,
    channel_id: int,
    tournament_id: str,
) -> dict[str, Any]:
    """Получить или создать основную запись журнала.

    Номер журнала присваивается один раз (count+1 на момент
    первой вставки). Возвращает запись.
    """
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        row = await conn.fetchrow(
            "SELECT * FROM tournament_journal "
            "WHERE tournament_id = $1 AND kind = 'tournament'",
            str(tournament_id),
        )
        if row:
            return _row_to_dict(row)
        # Гонка journal_no: два flush разных турниров одного
        # гильдии могут одновременно прочитать count+1.
        # Advisory xact-lock по guild_id сериализует присвоение
        # номера; уникальный индекс idx_journal_no — последний
        # рубеж (при конфликте — retry снаружи через flush).
        async with conn.transaction():
            await conn.execute(
                "SELECT pg_advisory_xact_lock("
                "hashtext('tournament_journal:' || $1::text))",
                str(guild_id),
            )
            # MAX+1, а не COUNT+1: после удаления промежуточных
            # записей count может дать уже занятый номер.
            # Advisory lock выше сериализует параллельные
            # транзакции, уникальный индекс — последний рубеж.
            no = await conn.fetchval(
                "SELECT COALESCE(MAX(journal_no), 0) + 1 "
                "FROM tournament_journal "
                "WHERE guild_id = $1 AND kind = 'tournament'",
                guild_id,
            )
            row = await conn.fetchrow(
                """
                INSERT INTO tournament_journal
                    (guild_id, channel_id, tournament_id, journal_no,
                     kind, sync_status)
                VALUES ($1,$2,$3,$4,'tournament','pending')
                ON CONFLICT (tournament_id) WHERE kind = 'tournament'
                DO UPDATE SET updated_at = now()
                RETURNING *
                """,
                guild_id, channel_id, str(tournament_id), no,
            )
        return _row_to_dict(row)


async def upsert_match(
    *,
    guild_id: int,
    channel_id: int,
    tournament_id: str,
    match_key: str,
) -> dict[str, Any]:
    """Получить или создать запись карточки матча."""
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        row = await conn.fetchrow(
            """
            INSERT INTO tournament_journal
                (guild_id, channel_id, tournament_id, kind,
                 match_key, sync_status)
            VALUES ($1,$2,$3,'match',$4,'pending')
            ON CONFLICT (tournament_id, match_key)
                WHERE kind = 'match'
            DO UPDATE SET updated_at = now()
            RETURNING *
            """,
            guild_id, channel_id, str(tournament_id),
            str(match_key),
        )
        return _row_to_dict(row)


async def update_ids(
    entry_id: int,
    *,
    audit_channel_id: int | None = None,
    audit_message_id: int | None = None,
    thread_id: int | None = None,
    result_message_id: int | None = None,
    summary_message_id: int | None = None,
    status: str | None = None,
    sync_status: str = "synced",
    last_error: str | None = None,
) -> None:
    """Обновить ID сообщений и статус синхронизации записи."""
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        await conn.execute(
            """
            UPDATE tournament_journal SET
                audit_channel_id = COALESCE($2, audit_channel_id),
                audit_message_id = COALESCE($3, audit_message_id),
                thread_id = COALESCE($4, thread_id),
                result_message_id = COALESCE($5, result_message_id),
                summary_message_id = COALESCE($6, summary_message_id),
                status = COALESCE($7, status),
                sync_status = $8,
                last_error = $9,
                next_attempt_at = CASE WHEN $8 = 'retry_wait'
                    THEN next_attempt_at ELSE NULL END,
                retry_count = CASE WHEN $8 IN
                    ('synced', 'pending', 'partial')
                    THEN 0 ELSE retry_count END,
                updated_at = now()
            WHERE id = $1
            """,
            entry_id,
            audit_channel_id, audit_message_id, thread_id,
            result_message_id, summary_message_id, status,
            sync_status, last_error,
        )


async def set_sync(entry_id: int, sync_status: str,
                   last_error: str | None = None) -> None:
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        await conn.execute(
            "UPDATE tournament_journal SET sync_status = $2, "
            "last_error = $3, updated_at = now() WHERE id = $1",
            entry_id, sync_status, last_error,
        )


async def set_retry(entry_id: int, delay_seconds: float,
                    last_error: str | None = None,
                    attempts_floor: int | None = None) -> None:
    """Временная ошибка: статус retry_wait + время следующей
    попытки.

    retry_count — источник истины для бюджета попыток.
    ``attempts_floor`` — известный сервису максимум попыток
    ДО текущего инкремента (in-memory счётчик может быть
    больше PG после PG-outage). Атомарно:
    ``retry_count = GREATEST(текущее_в_БД, floor) + 1`` —
    устаревший снимок get_main не может занизить счётчик,
    а параллельная запись с бóльшим значением не затирается.
    """
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        await conn.execute(
            """
            UPDATE tournament_journal SET
                sync_status = 'retry_wait',
                last_error = $2,
                next_attempt_at = now() + make_interval(
                    secs => $3::double precision),
                retry_count = CASE WHEN $4::int IS NULL
                    THEN retry_count + 1
                    ELSE GREATEST(retry_count, $4) + 1 END,
                updated_at = now()
            WHERE id = $1
            """,
            entry_id, last_error, float(delay_seconds),
            attempts_floor,
        )


async def set_error(entry_id: int, last_error: str,
                    attempts: int | None = None) -> None:
    """Переход в 'error' с сохранением финального счётчика
    попыток: ``retry_count = GREATEST(текущее, attempts)``.

    Без этого запись, исчерпавшая бюджет по in-memory
    счётчику (PG отставал), в БД сохранила бы заниженный
    retry_count — и после рестарта получила бы лишние
    попытки.
    """
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        await conn.execute(
            """
            UPDATE tournament_journal SET
                sync_status = 'error',
                last_error = $2,
                next_attempt_at = NULL,
                retry_count = CASE WHEN $3::int IS NULL
                    THEN retry_count
                    ELSE GREATEST(retry_count, $3) END,
                updated_at = now()
            WHERE id = $1
            """,
            entry_id, (last_error or "")[:400], attempts,
        )


async def mark_send_pending(entry_id: int, component: str) -> None:
    """Отметить, что Discord-send компонента уже вызывался,
    но его message_id ещё не сохранён.

    Вызывается НЕПОСРЕДСТВЕННО перед channel.send: если процесс
    упадёт между send и записью id (или Discord создаст
    сообщение, а ответ потеряется), при следующем flush
    запись найдёт существующую карточку в истории вместо
    создания дубля.
    """
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        await conn.execute(
            """
            UPDATE tournament_journal SET
                pending_components = CASE
                    WHEN pending_components IS NULL
                         OR pending_components = '' THEN $2
                    WHEN position(',' || $2 || ',' in
                         ',' || pending_components || ',') > 0
                        THEN pending_components
                    ELSE pending_components || ',' || $2
                END,
                updated_at = now()
            WHERE id = $1
            """,
            entry_id, str(component),
        )


async def clear_send_pending(entry_id: int, component: str) -> None:
    """Снять отметку send-pending для компонента.

    Вызывается когда message_id подтверждён в БД либо когда
    Discord гарантированно НЕ создал сообщение (429/403/404).
    """
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        await conn.execute(
            """
            UPDATE tournament_journal SET
                pending_components = trim(both ',' from replace(
                    ',' || pending_components || ',',
                    ',' || $2 || ',', ',')),
                updated_at = now()
            WHERE id = $1
            """,
            entry_id, str(component),
        )


async def set_processing(entry_id: int) -> None:
    """Отметить запись как обрабатываемую worker'ом."""
    from storage.db import get_pool
    pool = await get_pool()
    async with pool.acquire() as conn:
        await ensure_table(conn)
        await conn.execute(
            "UPDATE tournament_journal SET sync_status = 'processing', "
            "updated_at = now() WHERE id = $1 "
            "AND sync_status <> 'synced'",
            entry_id,
        )
