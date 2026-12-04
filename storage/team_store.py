"""Хранилище команд (Squad Hub 2.0) — PostgreSQL + JSON fallback.

PostgreSQL — источник истины. Критические операции (вступление,
исключение, передача капитанства, расформирование) выполняются
в транзакциях с блокировками строк и advisory-lock на пользователя,
поэтому гарантии держатся без опоры на asyncio.Lock.

Синхронные геттеры работают по кэшу ``_teams``, который обновляется
только после успешной записи в БД.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from config import DATA_DIR, DATABASE_URL
from models.team import Team, TEAM_MAX_MEMBERS
from storage.json_atomic import atomic_write_json

if TYPE_CHECKING:
    import asyncpg

logger = logging.getLogger(__name__)

TEAM_DATA_FILE = DATA_DIR / "teams.json"

# Новые колонки teams (добавлены миграцией squad_schema)
_TEAM_COLS = (
    "team_id, team_name, password, password_hash, captain_id, guild_id, "
    "members, join_mode, recruiting, purpose, description, requirements, "
    "logo_url, created_at, updated_at, status_message_id, "
    "recruitment_channel_id, recruitment_message_id"
)


def membership_error_text(exc: Exception) -> str:
    """Player-facing текст ошибки авторитетного чтения членства.

    ``membership_unknown`` (сбой PostgreSQL) никогда не маскируется
    под «нет команды»; ``membership_conflict`` — явное сообщение о
    дублирующем членстве (разбор — только администратором).
    """
    if getattr(exc, "code", "") == "membership_conflict":
        return ("Обнаружена проблема с данными команды "
                "(дублирующее членство). Обратитесь к "
                "администратору.")
    return "Не удалось проверить членство — попробуйте позже."


class TeamStoreError(Exception):
    """Ошибка операции с командой. ``code`` — машинный код причины."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


class TeamStore:
    """Сохранение и загрузка команд с поддержкой PostgreSQL и JSON fallback."""

    def __init__(self) -> None:
        self._teams: dict[str, Team] = {}  # team_id -> Team
        # Снимок состава/капитана на момент последней успешной
        # операции — защита update_team от перезаписи roster
        # при алиасинге кэш-объектов.
        self._roster: dict[str, tuple[tuple[int, ...], int]] = {}
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._load()

    def _remember(self, team: Team) -> None:
        self._roster[team.team_id] = (
            tuple(team.members), team.captain_id)

    def _forget(self, team_id: str) -> None:
        self._roster.pop(team_id, None)

    @staticmethod
    def _pg_mode() -> bool:
        """PostgreSQL активен? Читаем dbmod.DATABASE_URL динамически —
        тесты подменяют его после импорта модуля."""
        try:
            import storage.db as dbmod
            return bool(dbmod.DATABASE_URL)
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Загрузка / кэш
    # ------------------------------------------------------------------

    def _load(self) -> None:
        """Загрузить все команды из хранилища."""
        if self._pg_mode():
            # PostgreSQL loading is deferred to async context
            self._teams = {}
        else:
            self._load_from_json()

    def _load_from_json(self) -> None:
        """Загрузить команды из JSON файла."""
        if not TEAM_DATA_FILE.exists():
            self._teams = {}
            return

        try:
            with open(TEAM_DATA_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)

            loaded = {}
            for team_id, data in raw.items():
                loaded[team_id] = Team.from_dict(data)

            self._teams = loaded
            for _t in loaded.values():
                self._remember(_t)
            logger.info("Загружено %d команд из JSON", len(self._teams))
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            logger.error("Ошибка загрузки команд из JSON: %s", exc)
            self._teams = {}

    @staticmethod
    def _row_to_team(row) -> Team:
        """asyncpg.Record -> Team (с миграцией legacy-пароля)."""
        data = {k: row[k] for k in row.keys()}
        members = data.get("members") or []
        data["members"] = [int(m) for m in members]
        for k in ("created_at", "updated_at"):
            v = data.get(k)
            if v is not None and hasattr(v, "isoformat"):
                data[k] = v.isoformat()
        for k in ("recruitment_channel_id", "recruitment_message_id",
                  "status_message_id"):
            v = data.get(k)
            data[k] = int(v) if v is not None else None
        req = data.get("requirements")
        if isinstance(req, str):
            try:
                data["requirements"] = json.loads(req)
            except (ValueError, TypeError):
                data["requirements"] = {}
        elif req is None:
            data["requirements"] = {}
        return Team.from_dict(data)

    async def load_from_postgres(self) -> None:
        """Async method to load teams from PostgreSQL after startup."""
        if not self._pg_mode():
            return
        try:
            from storage.db import get_pool
            pool = await get_pool()
            async with pool.acquire() as conn:
                rows = await conn.fetch(f"SELECT {_TEAM_COLS} FROM teams")
                loaded = {}
                migrated = []
                for row in rows:
                    team = self._row_to_team(row)
                    loaded[row["team_id"]] = team
                    # Миграция legacy plaintext-пароля: from_dict
                    # захешировал его — персистим hash и затираем
                    # plaintext в БД (идемпотентно).
                    if row["password"] and not row["password_hash"]:
                        migrated.append(team)
                self._teams = loaded
                for _t in loaded.values():
                    self._remember(_t)
                for team in migrated:
                    try:
                        await self._upsert_pg(conn, team)
                    except Exception as exc:
                        logger.warning(
                            "password migration persist failed "
                            "for %s: %s", team.team_id, exc)
                if migrated:
                    logger.info("Migrated %d legacy team passwords",
                                len(migrated))
                logger.info("Загружено %d команд из PostgreSQL", len(self._teams))
        except Exception as exc:
            logger.error("Ошибка загрузки команд из PostgreSQL: %s", exc)
            self._teams = {}

    def _save(self) -> None:
        """Сохранить все команды в хранилище (JSON-режим)."""
        if not self._pg_mode():
            self._save_to_json()

    def _save_to_json(self) -> None:
        """Сохранить команды в JSON файл."""
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        raw = {team_id: team.to_dict() for team_id, team in self._teams.items()}
        atomic_write_json(TEAM_DATA_FILE, raw)

    # ------------------------------------------------------------------
    # PostgreSQL write helpers
    # ------------------------------------------------------------------

    @staticmethod
    async def _pg() -> "asyncpg.Connection":
        from storage.db import get_pool
        return await get_pool()

    @classmethod
    async def _upsert_pg(cls, conn: "asyncpg.Connection", team: Team) -> None:
        """INSERT/UPDATE строки teams (вызывать внутри транзакции или
        на acquired connection)."""
        import json as _json
        from datetime import datetime

        def _ts(v):
            if isinstance(v, datetime):
                return v
            if isinstance(v, str) and v:
                try:
                    return datetime.fromisoformat(v)
                except ValueError:
                    pass
            return datetime.now()

        await conn.execute(
            f"""
            INSERT INTO teams ({_TEAM_COLS})
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18)
            ON CONFLICT (team_id) DO UPDATE SET
                team_name = EXCLUDED.team_name,
                password = EXCLUDED.password,
                password_hash = EXCLUDED.password_hash,
                captain_id = EXCLUDED.captain_id,
                guild_id = EXCLUDED.guild_id,
                members = EXCLUDED.members,
                join_mode = EXCLUDED.join_mode,
                recruiting = EXCLUDED.recruiting,
                purpose = EXCLUDED.purpose,
                description = EXCLUDED.description,
                requirements = EXCLUDED.requirements,
                logo_url = EXCLUDED.logo_url,
                created_at = EXCLUDED.created_at,
                updated_at = EXCLUDED.updated_at,
                status_message_id = EXCLUDED.status_message_id,
                recruitment_channel_id = EXCLUDED.recruitment_channel_id,
                recruitment_message_id = EXCLUDED.recruitment_message_id
            """,
            team.team_id, team.team_name, team.password,
            team.password_hash, team.captain_id, team.guild_id,
            list(team.members), team.join_mode, team.recruiting,
            team.purpose, team.description,
            _json.dumps(team.requirements or {}), team.logo_url,
            _ts(team.created_at), _ts(team.updated_at),
            team.status_message_id, team.recruitment_channel_id,
            team.recruitment_message_id,
        )

    async def _delete_pg(self, conn: "asyncpg.Connection", team_id: str) -> None:
        await conn.execute("DELETE FROM teams WHERE team_id = $1", team_id)

    # ------------------------------------------------------------------
    # Создание / обновление / удаление
    # ------------------------------------------------------------------

    async def create(self, team: Team) -> Team:
        """Создать новую команду.

        Raises:
            TeamStoreError: ``name_taken`` — название занято,
                ``name_invalid`` — невалидное название,
                ``already_in_team`` — капитан уже в команде.
        """
        from models.team import validate_team_name
        err = validate_team_name(team.team_name)
        if err:
            raise TeamStoreError("name_invalid", err)

        # Быстрый кэш-путь только для JSON-режима: в PG-режиме кэш
        # может содержать ghost-запись и дать ложный already_in_team —
        # авторитетная проверка member_clash выполняется в транзакции
        # ниже по реальной строке teams.
        existing = (None if self._pg_mode()
                    else self.get_by_member(team.captain_id))
        if existing is not None and existing.guild_id == team.guild_id:
            raise TeamStoreError("already_in_team",
                                 "Вы уже состоите в команде этого сервера")

        if self._pg_mode():
            pool = await self._pg()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    # advisory lock на (guild,user): сериализуем создание
                    # и вступление одного пользователя в этом guild
                    await conn.execute(
                        "SELECT pg_advisory_xact_lock("
                        "hashtextextended($1, 0))",
                        f"squad-member:{team.guild_id}:{team.captain_id}",
                    )
                    clash = await conn.fetchval(
                        "SELECT team_id FROM teams WHERE guild_id = $1 "
                        "AND lower(team_name) = lower($2)",
                        team.guild_id, team.team_name,
                    )
                    if clash:
                        raise TeamStoreError(
                            "name_taken",
                            "Команда с таким названием уже существует")
                    member_clash = await conn.fetchval(
                        "SELECT team_id FROM teams WHERE guild_id = $1 "
                        "AND $2 = ANY(members)",
                        team.guild_id, team.captain_id,
                    )
                    if member_clash:
                        raise TeamStoreError(
                            "already_in_team",
                            "Вы уже состоите в команде этого сервера")
                    await self._upsert_pg(conn, team)
        else:
            for t in self._teams.values():
                if (t.guild_id == team.guild_id
                        and t.team_name.lower() == team.team_name.lower()):
                    raise TeamStoreError(
                        "name_taken",
                        "Команда с таким названием уже существует")

        self._teams[team.team_id] = team
        self._remember(team)
        self._save()
        return team

    def get(self, team_id: str) -> Team | None:
        """Получить команду по ID."""
        return self._teams.get(team_id)

    async def refresh_from_db(self, team_id: str) -> Team | None:
        """Refresh team from PostgreSQL database."""
        if self._pg_mode():
            try:
                from storage.db import get_pool
                pool = await get_pool()
                async with pool.acquire() as conn:
                    row = await conn.fetchrow(
                        f"SELECT {_TEAM_COLS} FROM teams WHERE team_id = $1",
                        team_id)
                    if row:
                        team = self._row_to_team(row)
                        self._teams[team_id] = team
                        self._remember(team)
                        return team
            except Exception as exc:
                logger.error("Ошибка загрузки команды из PostgreSQL: %s", exc)
        return self._teams.get(team_id)

    def get_by_guild(self, guild_id: int) -> list[Team]:
        """Получить все команды сервера."""
        return [t for t in self._teams.values() if t.guild_id == guild_id]

    def get_by_name(self, guild_id: int, team_name: str) -> Team | None:
        """Получить команду по названию в сервере (без учёта регистра)."""
        name = (team_name or "").strip().lower()
        for team in self._teams.values():
            if team.guild_id == guild_id and team.team_name.lower() == name:
                return team
        return None

    def get_by_captain(self, captain_id: int) -> Team | None:
        """Получить команду по капитану."""
        for team in self._teams.values():
            if team.captain_id == captain_id:
                return team
        return None

    def get_by_member(self, user_id: int) -> Team | None:
        """Получить команду по члену (по всем серверам)."""
        for team in self._teams.values():
            if user_id in team.members:
                return team
        return None

    def get_by_member_in_guild(self, guild_id: int,
                               user_id: int) -> Team | None:
        """Команда пользователя внутри конкретного сервера.

        ВНИМАНИЕ: читает только in-memory кэш ``_teams`` — может
        расходиться с PostgreSQL (протухший кэш, второй инстанс,
        дублирующее членство). Для пользовательских решений
        («есть ли у меня команда») используйте async
        ``get_membership`` — PostgreSQL там авторитетен.
        """
        for team in self._teams.values():
            if team.guild_id == guild_id and user_id in team.members:
                return team
        return None

    # ------------------------------------------------------------------
    # Авторитетное чтение членства (PostgreSQL = источник истины)
    # ------------------------------------------------------------------

    async def get_membership(self, guild_id: int,
                             user_id: int) -> Team | None:
        """Авторитетная проверка членства: PostgreSQL — источник
        истины (P0-01).

        - Кэш не является доказательством отсутствия команды:
          членство читается из ``teams`` напрямую.
        - Успешное чтение лечит кэш (команда из БД попадает в
          ``_teams``); «призрачные» записи кэша, которых нет в БД,
          вытесняются (только кэш, БД не изменяется).
        - Дублирующее членство (user_id в members >1 команды guild)
          → ``TeamStoreError("membership_conflict")`` — обнаруживается
          явно, разрешение — только владельцем/админом.
        - Ошибка PostgreSQL → ``TeamStoreError("membership_unknown")``:
          вызывающий код ОБЯЗАН показать «не удалось проверить», а не
          «вы не в команде».

        JSON-режим (без PostgreSQL): делегирует синхронному кэшу —
        там кэш и есть источник истины (один процесс).
        """
        if not self._pg_mode():
            return self.get_by_member_in_guild(guild_id, user_id)
        try:
            pool = await self._pg()
            async with pool.acquire() as conn:
                rows = await conn.fetch(
                    f"SELECT {_TEAM_COLS} FROM teams "
                    "WHERE guild_id = $1 AND $2 = ANY(members)",
                    int(guild_id), int(user_id))
        except Exception as exc:
            logger.warning(
                "membership read failed guild=%s user=%s: %s",
                guild_id, user_id, exc)
            raise TeamStoreError(
                "membership_unknown",
                "Не удалось проверить членство в команде") from exc

        team_ids = {r["team_id"] for r in rows}
        if len(team_ids) > 1:
            logger.error(
                "membership conflict guild=%s user=%s teams=%s",
                guild_id, user_id, sorted(team_ids))
            raise TeamStoreError(
                "membership_conflict",
                "Обнаружено дублирующее членство в командах — "
                "требуется разбор администратором")

        if not rows:
            # PG — истина: членства нет. Вытесняем ghost-записи кэша.
            for tid, t in list(self._teams.items()):
                if t.guild_id == guild_id and user_id in t.members:
                    del self._teams[tid]
                    self._forget(tid)
                    logger.warning(
                        "evicted stale cache team %s (guild=%s "
                        "user=%s): no row in PostgreSQL",
                        tid, guild_id, user_id)
            return None

        team = self._row_to_team(rows[0])
        self._teams[team.team_id] = team
        self._remember(team)
        return team

    async def resolve_by_name(self, guild_id: int,
                              team_name: str) -> Team | None:
        """Авторитетный поиск команды по названию (PG)."""
        if not self._pg_mode():
            return self.get_by_name(guild_id, team_name)
        try:
            pool = await self._pg()
            async with pool.acquire() as conn:
                row = await conn.fetchrow(
                    f"SELECT {_TEAM_COLS} FROM teams "
                    "WHERE guild_id = $1 AND lower(team_name) = lower($2)",
                    int(guild_id), (team_name or "").strip())
        except Exception as exc:
            logger.warning("team name read failed guild=%s: %s",
                           guild_id, exc)
            raise TeamStoreError(
                "membership_unknown",
                "Не удалось проверить команду") from exc
        if row is None:
            return None
        team = self._row_to_team(row)
        self._teams[team.team_id] = team
        self._remember(team)
        return team

    async def guild_member_ids(self, guild_id: int) -> set[int]:
        """Авторитетное множество user_id, состоящих в ЛЮБОЙ команде
        guild'а (PostgreSQL = источник истины).

        Используется для исключения «уже в команде» игроков из
        публичных списков (LFG-каталог и т.п.) — in-memory кэш
        ``_teams`` может быть протухшим и не должен определять,
        виден ли игрок как свободный.
        """
        gid = int(guild_id)
        if self._pg_mode():
            try:
                pool = await self._pg()
                async with pool.acquire() as conn:
                    rows = await conn.fetch(
                        "SELECT DISTINCT unnest(members) AS uid "
                        "FROM teams WHERE guild_id = $1", gid)
                return {int(r["uid"]) for r in rows}
            except Exception as exc:
                logger.warning(
                    "guild_member_ids failed guild=%s: %s",
                    gid, exc)
                raise TeamStoreError(
                    "membership_unknown",
                    "Не удалось проверить составы команд") from exc
        return {int(m) for t in self._teams.values()
                if t.guild_id == gid for m in t.members}

    async def get_captain_team(self, captain_id: int,
                               guild_id: int | None = None
                               ) -> Team | None:
        """Авторитетная команда по капитану (аналог get_by_captain,
        но читает PostgreSQL). ``guild_id`` рекомендуется передавать —
        без него капитан может легально вести команды на разных
        серверах; >1 команды в ОДНОМ guild — конфликт.
        """
        if not self._pg_mode():
            team = self.get_by_captain(captain_id)
            if team is None or (guild_id is not None
                                and team.guild_id != guild_id):
                return None
            return team
        try:
            pool = await self._pg()
            async with pool.acquire() as conn:
                if guild_id is None:
                    rows = await conn.fetch(
                        f"SELECT {_TEAM_COLS} FROM teams "
                        "WHERE captain_id = $1", int(captain_id))
                else:
                    rows = await conn.fetch(
                        f"SELECT {_TEAM_COLS} FROM teams "
                        "WHERE captain_id = $1 AND guild_id = $2",
                        int(captain_id), int(guild_id))
        except Exception as exc:
            logger.warning(
                "captain team read failed user=%s guild=%s: %s",
                captain_id, guild_id, exc)
            raise TeamStoreError(
                "membership_unknown",
                "Не удалось проверить команду") from exc

        if len(rows) > 1:
            gids = sorted({int(r["guild_id"]) for r in rows})
            if guild_id is not None or len(gids) == 1:
                logger.error(
                    "captain conflict user=%s guild=%s teams=%s",
                    captain_id, guild_id,
                    [r["team_id"] for r in rows])
                raise TeamStoreError(
                    "membership_conflict",
                    "Обнаружено дублирующее членство — "
                    "требуется разбор администратором")
            # Несколько команд на РАЗНЫХ серверах без guild-фильтра —
            # легально; возвращаем первую (callers должны передавать
            # guild_id, это зафиксировано в handoff).
        if not rows:
            for tid, t in list(self._teams.items()):
                if (t.captain_id == captain_id
                        and (guild_id is None
                             or t.guild_id == guild_id)):
                    del self._teams[tid]
                    self._forget(tid)
            return None
        team = self._row_to_team(rows[0])
        self._teams[team.team_id] = team
        self._remember(team)
        return team

    # ------------------------------------------------------------------
    # Диагностика конфликтов членства (owner/admin only, read-only)
    # ------------------------------------------------------------------

    async def diagnose_membership(self,
                                  guild_id: int | None = None
                                  ) -> dict[str, Any]:
        """Read-only отчёт о конфликтах членства/состава команд.

        Возвращает тот же состав полей, что и
        ``squad_schema._audit_legacy_teams`` (отфильтрованный по
        guild_id, если задан), плюс ``cache_ghosts`` — команды,
        присутствующие в кэше, но отсутствующие в PostgreSQL.
        Ничего не изменяет и не удаляет.
        """
        report: dict[str, Any] = {
            "guild_id": guild_id,
            "pg_available": self._pg_mode(),
            "duplicate_names": [],
            "oversized_teams": [],
            "captain_not_member": [],
            "multi_team_members": [],
            "cache_ghosts": [],
            "cache_only_memberships": [],
            "error": None,
        }
        if not self._pg_mode():
            report["error"] = "postgresql_unavailable"
            return report
        try:
            from storage import squad_schema
            pool = await self._pg()
            async with pool.acquire() as conn:
                audit = await squad_schema._audit_legacy_teams(
                    conn, guild_id=guild_id)
        except Exception as exc:
            logger.warning("membership diagnose failed: %s", exc)
            report["error"] = type(exc).__name__
            return report
        for key in ("duplicate_names", "oversized_teams",
                    "captain_not_member", "multi_team_members"):
            report[key] = audit.get(key, [])

        # Кэш vs PG: ghost-команды и членства, которых нет в БД.
        try:
            pool = await self._pg()
            async with pool.acquire() as conn:
                pg_rows = await conn.fetch(
                    f"SELECT {_TEAM_COLS} FROM teams")
        except Exception as exc:
            logger.warning("diagnose cache-diff fetch failed: %s",
                           exc)
            pg_rows = []
        pg_ids = {r["team_id"] for r in pg_rows}
        for tid, t in self._teams.items():
            if tid not in pg_ids:
                report["cache_ghosts"].append({
                    "team_id": tid, "team_name": t.team_name,
                    "guild_id": int(t.guild_id)})
        pg_member_pairs = {
            (int(r["guild_id"]), int(m))
            for r in pg_rows for m in (r["members"] or [])}
        for tid, t in self._teams.items():
            if tid in pg_ids:
                continue
            for m in t.members:
                if (int(t.guild_id), int(m)) not in pg_member_pairs:
                    report["cache_only_memberships"].append({
                        "team_id": tid, "user_id": int(m),
                        "guild_id": int(t.guild_id)})
        return report

    async def delete(self, team_id: str) -> bool:
        """Удалить команду (legacy API; закрывает приглашения/заявки
        перед удалением — FK без каскада)."""
        if team_id not in self._teams:
            return False
        if self._pg_mode():
            pool = await self._pg()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(
                        "DELETE FROM team_invites WHERE team_id=$1",
                        team_id)
                    await conn.execute(
                        "DELETE FROM team_applications WHERE team_id=$1",
                        team_id)
                    await self._delete_pg(conn, team_id)
        del self._teams[team_id]
        self._forget(team_id)
        self._save()
        return True

    # ------------------------------------------------------------------
    # Обновление метаданных
    # ------------------------------------------------------------------

    async def update_team(self, team: Team,
                          actor_id: int | None = None) -> bool:
        """Обновить метаданные команды (название, описание, настройки
        вступления и т.п.). Изменение состава/капитана через этот
        метод не допускается — используйте атомарные операции.

        ``actor_id`` — при передаче проверяется актуальное
        капитанство под FOR UPDATE в той же транзакции: бывший
        капитан не завершит ранее открытую операцию.

        Returns False, если команда зарегистрирована в активном
        турнире и попытка меняет защищённые поля.
        """
        team.updated_at = _now_iso()
        if self._pg_mode():
            pool = await self._pg()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    # Актуальное состояние строки под блокировкой —
                    # защита от устаревших View и параллельных правок.
                    row = await conn.fetchrow(
                        f"SELECT {_TEAM_COLS} FROM teams "
                        "WHERE team_id = $1 FOR UPDATE", team.team_id)
                    if row is None:
                        return False
                    old = self._row_to_team(row)
                    if (actor_id is not None
                            and old.captain_id != actor_id):
                        raise TeamStoreError(
                            "not_captain",
                            "Только капитан может менять настройки "
                            "команды")
                    if (sorted(old.members) != sorted(team.members)
                            or old.captain_id != team.captain_id):
                        # Восстанавливаем кэш-объект, чтобы мутация
                        # не «протекла» в get().
                        team.members = list(old.members)
                        team.captain_id = old.captain_id
                        raise TeamStoreError(
                            "roster_locked",
                            "Состав и капитан меняются только через "
                            "операции управления командой")
                    # Состав/капитан всегда берём из БД — update_team
                    # не должен затирать параллельные изменения.
                    team.members = list(old.members)
                    team.captain_id = old.captain_id
                    # Привязки публичных карточек меняются только
                    # через set_recruit_card — устаревший объект
                    # команды не должен их затирать.
                    team.status_message_id = old.status_message_id
                    team.recruitment_channel_id = \
                        old.recruitment_channel_id
                    team.recruitment_message_id = \
                        old.recruitment_message_id
                    clash = await conn.fetchval(
                        "SELECT team_id FROM teams WHERE guild_id = $1 "
                        "AND lower(team_name) = lower($2) "
                        "AND team_id <> $3",
                        team.guild_id, team.team_name, team.team_id)
                    if clash:
                        raise TeamStoreError(
                            "name_taken",
                            "Команда с таким названием уже существует")
                    await self._upsert_pg(conn, team)
        else:
            old = self._teams.get(team.team_id)
            if old is None:
                return False
            snap = self._roster.get(team.team_id)
            if (actor_id is not None
                    and (snap[1] if snap else old.captain_id)
                    != actor_id):
                raise TeamStoreError(
                    "not_captain",
                    "Только капитан может менять настройки команды")
            if snap is not None and (
                    tuple(team.members) != snap[0]
                    or team.captain_id != snap[1]):
                team.members = list(snap[0])
                team.captain_id = snap[1]
                raise TeamStoreError(
                    "roster_locked",
                    "Состав и капитан меняются только через "
                    "операции управления командой")
            team.members = list(snap[0]) if snap else list(old.members)
            team.captain_id = snap[1] if snap else old.captain_id
            team.status_message_id = old.status_message_id
            team.recruitment_channel_id = old.recruitment_channel_id
            team.recruitment_message_id = old.recruitment_message_id
            for t in self._teams.values():
                if (t.team_id != team.team_id
                        and t.guild_id == team.guild_id
                        and t.team_name.lower() == team.team_name.lower()):
                    raise TeamStoreError(
                        "name_taken",
                        "Команда с таким названием уже существует")

        self._teams[team.team_id] = team
        self._remember(team)
        self._save()
        return True

    async def set_recruit_card(self, team_id: str,
                               channel_id: int | None,
                               message_id: int | None) -> bool:
        """Обновить ТОЛЬКО привязку публичной карточки команды.

        Отдельный UPDATE двух колонок — не перезаписывает
        параллельные изменения настроек, пароля, состава или
        капитана (в отличие от ``update_team`` с целым объектом).
        Возвращает False, если команда не найдена.
        """
        ok = False
        if self._pg_mode():
            pool = await self._pg()
            async with pool.acquire() as conn:
                res = await conn.execute(
                    "UPDATE teams SET recruitment_channel_id = $2, "
                    "recruitment_message_id = $3, updated_at = now() "
                    "WHERE team_id = $1",
                    team_id, channel_id, message_id)
                ok = res != "UPDATE 0"
        else:
            team = self._teams.get(team_id)
            if team is not None:
                team.recruitment_channel_id = channel_id
                team.recruitment_message_id = message_id
                team.updated_at = _now_iso()
                self._save()
                ok = True
        cached = self._teams.get(team_id)
        if cached is not None:
            cached.recruitment_channel_id = channel_id
            cached.recruitment_message_id = message_id
        return ok

    # ------------------------------------------------------------------
    # Атомарные операции с составом (PostgreSQL)
    # ------------------------------------------------------------------

    @staticmethod
    def _member_lock_key(guild_id: int, user_id: int) -> str:
        return f"squad-member:{guild_id}:{user_id}"

    async def _lock_team_row(self, conn: "asyncpg.Connection",
                             team_id: str):
        return await conn.fetchrow(
            f"SELECT {_TEAM_COLS} FROM teams WHERE team_id = $1 FOR UPDATE",
            team_id)

    async def locked_team_on(self, conn: "asyncpg.Connection",
                             team_id: str, *,
                             guild_id: int | None = None,
                             actor_id: int | None = None) -> Team:
        """Прочитать команду под FOR UPDATE на УЖЕ открытом
        соединении/транзакции (согласованная блокировка для
        регистрации в турнирах).

        Вызывающий код обязан держать транзакцию до фиксации
        регистрации — тогда запись турнира и снимок состава
        атомарны относительно операций Squad Hub. Блокировка
        берётся на teams-строку: все roster-операции Squad Hub
        сериализуются через неё же.
        """
        row = await self._lock_team_row(conn, team_id)
        if row is None or (guild_id is not None
                           and int(row["guild_id"]) != int(guild_id)):
            raise TeamStoreError("team_not_found",
                                 "Команда не найдена")
        team = self._row_to_team(row)
        if actor_id is not None and team.captain_id != actor_id:
            raise TeamStoreError(
                "not_captain",
                "Капитанство команды изменилось — "
                "повторите действие")
        return team

    @asynccontextmanager
    async def team_registration_lock(self, team_id: str,
                                     guild_id: int,
                                     actor_id: int):
        """Контекстный менеджер: держит FOR UPDATE на строке teams,
        пока выполняется регистрация команды в турнире (BR —
        in-memory, Cash Cup использует locked_team_on на conn
        своей транзакции).

        Внутри блока ``yield`` отдаёт АКТУАЛЬНУЮ команду,
        прочитанную под блокировкой — её и нужно фиксировать
        в турнире. При ошибке внутри блока транзакция
        откатывается, блокировка снимается.
        """
        if not self._pg_mode():
            # JSON-режим: best-effort без блокировок.
            team = self._teams.get(team_id)
            if (team is None or team.guild_id != guild_id
                    or team.captain_id != actor_id):
                raise TeamStoreError(
                    "not_captain" if team is not None
                    else "team_not_found",
                    "Команда не найдена или капитанство "
                    "изменилось")
            yield team
            return
        pool = await self._pg()
        async with pool.acquire() as conn:
            async with conn.transaction():
                team = await self.locked_team_on(
                    conn, team_id, guild_id=guild_id,
                    actor_id=actor_id)
                yield team

    async def _team_in_active_tournament(self, guild_id: int,
                                         team_id: str) -> bool:
        """Legacy-вариант для вызовов вне транзакции (best-effort)."""
        from services.squad_service import is_team_in_active_tournament
        return await is_team_in_active_tournament(guild_id, team_id)

    # ------------------------------------------------------------------
    # Fail-closed проверка активных турниров ВНУТРИ транзакции.
    # Не использует вложенных acquire из пула: BR — in-memory,
    # Cash Cup — прямой SQL на том же conn с FOR UPDATE (сериализует
    # с cashcup_store.mutate, который тоже берёт строку FOR UPDATE).
    # ------------------------------------------------------------------

    @staticmethod
    async def _tournament_blocked_on(conn: "asyncpg.Connection",
                                    guild_id: int,
                                    team_id: str) -> str | None:
        """None — команда свободна; str — текст причины блокировки.

        Любая ошибка проверки (кроме отсутствия таблицы cashcup)
        → TeamStoreError("check_failed") — fail-closed: опасная
        операция запрещена до восстановления проверки."""
        # BR — in-memory store, соединений не требует
        try:
            from models.br_tournament import BRTournamentPhase
            from storage.br_store import br_store
            for brt in br_store.all():
                if (brt and not getattr(brt, "is_test", False)
                        and int(getattr(brt, "guild_id", 0))
                        == int(guild_id)
                        and team_id in (brt.registered_teams or [])
                        and brt.phase not in (
                            BRTournamentPhase.COMPLETE,
                            BRTournamentPhase.CANCELLED)):
                    return ("Команда зарегистрирована в активном "
                            "BR-турнире — состав менять нельзя")
        except Exception as exc:
            logger.warning("BR protection check failed: %s", exc)
            raise TeamStoreError(
                "check_failed",
                "Не удалось проверить статус турнира — операция "
                "временно запрещена") from exc

        # Cash Cup — та же БД, запрос на текущем соединении.
        # Намеренно БЕЗ FOR UPDATE: регистрация в CASH CUP
        # (cashcup_store.mutate → change) держит строку
        # cashcup_tournaments FOR UPDATE и затем берёт FOR UPDATE
        # на teams — порядок cashcup→teams. Если бы здесь мы
        # ждали cashcup-строку, держа teams (teams→cashcup),
        # получился бы deadlock. Plain SELECT не блокируется:
        # либо регистрация уже committed и мы её видим, либо она
        # ждёт наш teams-lock и зафиксирует уже новый состав.
        # to_regclass не падает при отсутствии таблицы — прямой
        # SELECT по несуществующей таблице абортировал бы всю
        # транзакцию (InFailedSQLTransaction).
        try:
            exists = await conn.fetchval(
                "SELECT to_regclass('cashcup_tournaments')")
            if not exists:
                return None
            rows = await conn.fetch(
                "SELECT id, state FROM cashcup_tournaments "
                "WHERE guild_id = $1 AND status IN "
                "('registration','running')", guild_id)
        except Exception as exc:
            logger.warning("CashCup protection check failed: %s",
                           exc)
            raise TeamStoreError(
                "check_failed",
                "Не удалось проверить статус турнира — операция "
                "временно запрещена") from exc
        for r in rows:
            raw = r["state"]
            # Повреждённое состояние турнира → fail-closed: опасная
            # операция запрещена, а не пропускается с ошибочной
            # записью (continue здесь был бы fail-open).
            try:
                state = json.loads(raw) if isinstance(raw, str) \
                    else dict(raw)
            except (ValueError, TypeError) as exc:
                logger.warning(
                    "CashCup state corrupt (tournament %s): %s",
                    r["id"], exc)
                raise TeamStoreError(
                    "check_failed",
                    "Состояние турнира повреждено — операция "
                    "временно запрещена") from exc
            if not isinstance(state, dict):
                raise TeamStoreError(
                    "check_failed",
                    "Состояние турнира повреждено — операция "
                    "временно запрещена")
            teams_list = state.get("teams")
            if teams_list is not None and not isinstance(
                    teams_list, list):
                raise TeamStoreError(
                    "check_failed",
                    "Состояние турнира повреждено — операция "
                    "временно запрещена")
            for t in teams_list or []:
                if not isinstance(t, dict):
                    raise TeamStoreError(
                        "check_failed",
                        "Состояние турнира повреждено — операция "
                        "временно запрещена")
                if t.get("br_team_id") == team_id:
                    return ("Команда зарегистрирована в активном "
                            "CASH CUP — состав менять нельзя")
        return None

    @staticmethod
    def _check_requirements(team: Team, *,
                            sr: float | None,
                            lfg: Any) -> str | None:
        """Обязательные требования команды. Возвращает текст ошибки
        или None. SR=None — данных нет."""
        req = team.requirements or {}
        min_sr = req.get("min_sr")
        if min_sr:
            try:
                min_sr_f = float(min_sr)
            except (TypeError, ValueError) as exc:
                # Битые требования — fail-closed, а не «пропустить».
                raise TeamStoreError(
                    "check_failed",
                    "Требования команды повреждены — joining "
                    "временно недоступен") from exc
            if sr is None:
                return (f"Требуется SR от {min_sr} — у вас нет "
                        "данных об SR. Покажите капитану профиль.")
            if sr < min_sr_f:
                return (f"Требуется SR от {min_sr} — ваш SR "
                        f"{sr:.1f}.")
        dev = req.get("device")
        if dev:
            lfg_dev = getattr(lfg, "device", "") if lfg else ""
            if not lfg_dev:
                return ("Требуется устройство "
                        f"{dev} — у вас оно не указано. "
                        "Заполните профиль в Squad Hub → «Ищу "
                        "команду».")
            if lfg_dev != dev:
                return ("Требуется устройство "
                        f"{dev} — у вас {lfg_dev}.")
        role = req.get("role")
        if role:
            lfg_role = getattr(lfg, "play_role", "") if lfg else ""
            if lfg_role and lfg_role != role:
                return (f"Предпочтительная роль: {role} — у вас "
                        f"{lfg_role}.")
        # ff_uid_required: у нас НЕТ персистентного источника
        # подтверждённых Free Fire UID (LfgProfile.ff_uid не
        # существует; verified-UID живёт только внутри
        # состояния конкретного Cash Cup). Подменять его
        # пользовательским текстом нельзя, поэтому настройка
        # скрыта в UI и здесь не проверяется — сохранённый
        # флаг удаляется при следующем сохранении требований.
        return None

    async def join_team(self, team_id: str, user_id: int,
                        guild_id: int, *,
                        via: str = "open",
                        password: str = "",
                        invite_id: int | None = None,
                        application_id: int | None = None,
                        sr: float | None = None,
                        actor_id: int | None = None,
                        ) -> Team:
        """Единый транзакционный механизм вступления (P0.3).

        ``via``: 'open' | 'password' | 'invite' | 'application'.
        ``actor_id`` — кто выполняет операцию. Для
        ``via='application'`` это капитан, принимающий заявку:
        его капитанство проверяется под FOR UPDATE внутри той же
        транзакции (бывший капитан не завершит открытую ранее
        операцию). Для остальных способов actor = вступающий.
        Все проверки — внутри одной транзакции на одном соединении:
        advisory lock пользователя → блокировка строки команды →
        актуальные guild/team → режим вступления → валидность и срок
        приглашения/заявки → полномочия → требования → вместимость →
        отсутствие другого состава → блокировка турниром → UPDATE →
        фиксация invite/application → закрытие остальных заявок/
        приглашений → LFG off → аудит. При любой ошибке — rollback.
        Кэш обновляется только после COMMIT.
        """
        if via not in ("open", "password", "invite", "application"):
            raise TeamStoreError("bad_via", "Неизвестный способ "
                                 "вступления")
        team: Team
        if self._pg_mode():
            pool = await self._pg()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    team = await self._join_tx(
                        conn, team_id, user_id, guild_id,
                        via=via, password=password,
                        invite_id=invite_id,
                        application_id=application_id, sr=sr,
                        actor_id=actor_id)
            # Кэш — только после успешного COMMIT.
            self._teams[team.team_id] = team
            self._remember(team)
            self._save()
            return team
        return await self._join_json(
            team_id, user_id, guild_id, via=via, password=password,
            invite_id=invite_id, application_id=application_id,
            sr=sr, actor_id=actor_id)

    async def _join_json(self, team_id: str, user_id: int,
                         guild_id: int, *, via: str,
                         password: str, invite_id: int | None,
                         application_id: int | None,
                         sr: float | None,
                         actor_id: int | None = None) -> Team:
        """JSON-fallback: best-effort без транзакций (dev-режим)."""
        team = self._teams.get(team_id)
        if team is None or team.guild_id != guild_id:
            raise TeamStoreError("team_not_found", "Команда не найдена")
        if via == "application":
            # JSON-режим: проверка капитана best-effort по кэшу.
            if actor_id is None or not team.is_captain(actor_id):
                raise TeamStoreError(
                    "not_captain",
                    "Только капитан может принимать заявки")
        if via == "open" and (team.join_mode != "open"
                              or not team.recruiting):
            raise TeamStoreError("recruiting_closed",
                                 "Открытое вступление недоступно")
        if via == "password":
            if team.join_mode != "password":
                raise TeamStoreError("recruiting_closed",
                                     "Вход по паролю недоступен")
            if not team.check_password(password):
                raise TeamStoreError("bad_password", "Неверный пароль")
        if via == "application" and (team.join_mode != "applications"
                                     or not team.recruiting):
            raise TeamStoreError("mode_changed",
                                 "Капитан изменил тип вступления")
        if team.is_full():
            raise TeamStoreError("team_full", "Команда заполнена")
        if team.is_member(user_id):
            raise TeamStoreError("already_in_team",
                                 "Вы уже в этой команде")
        for t in self._teams.values():
            if t.guild_id == guild_id and user_id in t.members:
                raise TeamStoreError(
                    "user_in_other_team",
                    "Вы уже состоите в другой команде")
        lfg = None
        try:
            from storage import squad_store as _ss
            import asyncio
            lfg = await _ss.get_lfg(guild_id, user_id)
        except Exception:
            pass
        req_err = self._check_requirements(team, sr=sr, lfg=lfg)
        if req_err:
            raise TeamStoreError("requirements", req_err)
        if await self._team_in_active_tournament(guild_id, team_id):
            raise TeamStoreError(
                "roster_locked",
                "Команда зарегистрирована в активном турнире — "
                "состав менять нельзя")
        team.add_member(user_id)
        team.updated_at = _now_iso()
        self._save_to_json()
        return team

    async def _join_tx(self, conn, team_id: str, user_id: int,
                       guild_id: int, *, via: str, password: str,
                       invite_id: int | None,
                       application_id: int | None,
                       sr: float | None,
                       actor_id: int | None = None) -> Team:
        from storage import squad_store as _ss

        # 1. Advisory lock на (guild,user) — сериализуем все
        #    вступления пользователя в этом сервере.
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
            self._member_lock_key(guild_id, user_id))
        # 2. Блокировка строки команды + актуальность.
        row = await self._lock_team_row(conn, team_id)
        if row is None or int(row["guild_id"]) != int(guild_id):
            raise TeamStoreError("team_not_found", "Команда не найдена")
        team = self._row_to_team(row)
        gid = int(team.guild_id)

        # 3–5. Режим вступления + валидность invite/application.
        if via == "open":
            if team.join_mode != "open" or not team.recruiting:
                raise TeamStoreError(
                    "recruiting_closed",
                    "Открытое вступление в эту команду недоступно")
        elif via == "password":
            # Пароль — самостоятельное согласие капитана: флаг
            # recruiting (публичный набор) для входа по паролю
            # не требуется — иначе legacy-команды с паролем
            # потеряли бы возможность пополнения состава.
            if team.join_mode != "password":
                raise TeamStoreError(
                    "recruiting_closed",
                    "Вход по паролю для этой команды недоступен")
            if not team.check_password(password):
                raise TeamStoreError("bad_password",
                                     "Неверный пароль")
        elif via == "invite":
            if invite_id is None:
                raise TeamStoreError("invite_required",
                                     "Приглашение не указано")
            inv = await _ss.get_invite_on(conn, invite_id)
            if (inv is None or inv.status != "pending"
                    or inv.is_expired
                    or inv.invited_user_id != user_id
                    or inv.team_id != team_id
                    or inv.guild_id != gid):
                raise TeamStoreError(
                    "invite_invalid",
                    "Приглашение недействительно или истекло")
        elif via == "application":
            # Полномочия капитана — под FOR UPDATE на строке
            # команды в ЭТОЙ ЖЕ транзакции: передача капитанства,
            # committed до нас, уже видна; передача, ждущая наш
            # lock, применится после commit — ex-капитан не
            # завершит ранее открытую операцию.
            if actor_id is None or not team.is_captain(actor_id):
                raise TeamStoreError(
                    "not_captain",
                    "Только капитан может принимать заявки")
            if team.join_mode != "applications" or not team.recruiting:
                raise TeamStoreError(
                    "mode_changed",
                    "Капитан изменил тип вступления — "
                    "подайте заявку заново")
            if application_id is None:
                raise TeamStoreError("application_required",
                                     "Заявка не указана")
            app = await _ss.get_application_on(conn, application_id)
            if (app is None or app.status != "pending"
                    or app.is_expired
                    or app.user_id != user_id
                    or app.team_id != team_id
                    or app.guild_id != gid):
                raise TeamStoreError(
                    "application_invalid",
                    "Заявка недействительна или истекла")

        # 6. Вместимость и членство.
        if team.is_full():
            raise TeamStoreError("team_full", "Команда заполнена")
        if user_id in team.members:
            raise TeamStoreError("already_in_team",
                                 "Вы уже в этой команде")
        other = await conn.fetchval(
            "SELECT team_id FROM teams WHERE guild_id = $1 "
            "AND $2 = ANY(members) AND team_id <> $3",
            gid, user_id, team_id)
        if other:
            raise TeamStoreError(
                "user_in_other_team",
                "Вы уже состоите в другой команде")

        # 7. Требования капитана (SR передан снаружи — stats store
        #    использует свой pool; устройство/роль/FF UID — из team_lfg
        #    на этом же соединении).
        lfg = await _ss.get_lfg_on(conn, gid, user_id)
        req_err = self._check_requirements(
            team, sr=sr, lfg=lfg)
        if req_err:
            raise TeamStoreError("requirements", req_err)

        # 8. Блокировка активным турниром (fail-closed).
        reason = await self._tournament_blocked_on(conn, gid, team_id)
        if reason:
            raise TeamStoreError("roster_locked", reason)

        # 9. Добавить участника.
        members = list(team.members) + [user_id]
        await conn.execute(
            "UPDATE teams SET members = $2, updated_at = now() "
            "WHERE team_id = $1", team_id, members)

        # 10–13. Фиксация invite/application + закрытие остальных
        # заявок/приглашений + LFG off + аудит.
        if via == "invite" and invite_id is not None:
            ok = await _ss.resolve_invite_on(
                conn, invite_id, "accepted", require_unexpired=True)
            if not ok:
                raise TeamStoreError(
                    "invite_invalid",
                    "Приглашение уже обработано")
        if via == "application" and application_id is not None:
            ok = await _ss.resolve_application_on(
                conn, application_id, "accepted",
                require_unexpired=True)
            if not ok:
                raise TeamStoreError(
                    "application_invalid",
                    "Заявка уже обработана")
        await _ss.close_user_membership_on(conn, gid, user_id,
                                           "joined_team")
        if team.is_full() or len(members) >= 4:
            await _ss.mark_team_full_applications_on(conn, team_id)
        await _ss.audit_on(
            conn, gid, team_id, user_id, "team_join",
            metadata={"via": via, "invite_id": invite_id,
                      "application_id": application_id})

        # Объект с актуальным составом — кэш обновится после COMMIT.
        team.members = members
        team.updated_at = _now_iso()
        return team

    async def remove_member(self, team_id: str, user_id: int,
                            *, actor_id: int | None = None,
                            guild_id: int | None = None) -> Team:
        """Атомарно исключить/вывести участника (не капитана)."""
        gid = guild_id
        team: Team
        if self._pg_mode():
            pool = await self._pg()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    row = await self._lock_team_row(conn, team_id)
                    if row is None:
                        raise TeamStoreError("team_not_found",
                                             "Команда не найдена")
                    team = self._row_to_team(row)
                    gid = int(team.guild_id)
                    if (actor_id is not None
                            and team.captain_id != actor_id):
                        raise TeamStoreError(
                            "not_captain",
                            "Только капитан может исключать "
                            "участников")
                    if user_id == team.captain_id:
                        raise TeamStoreError(
                            "is_captain",
                            "Капитана нельзя исключить — "
                            "сначала передайте капитанство")
                    if user_id not in team.members:
                        raise TeamStoreError("not_member",
                                             "Игрок не в команде")
                    reason = await self._tournament_blocked_on(
                        conn, gid, team_id)
                    if reason:
                        raise TeamStoreError("roster_locked", reason)
                    members = [m for m in team.members if m != user_id]
                    await conn.execute(
                        "UPDATE teams SET members = $2, updated_at = now() "
                        "WHERE team_id = $1",
                        team_id, members)
                    team.members = members
                    team.updated_at = _now_iso()
            self._teams[team_id] = team
            self._remember(team)
            self._save()
            return team

        team = self._teams.get(team_id)
        if team is None:
            raise TeamStoreError("team_not_found", "Команда не найдена")
        if team.is_captain(user_id):
            raise TeamStoreError(
                "is_captain",
                "Капитана нельзя исключить — сначала передайте "
                "капитанство")
        if not team.remove_member(user_id):
            raise TeamStoreError("not_member", "Игрок не в команде")
        team.updated_at = _now_iso()
        self._save_to_json()
        return team

    async def leave_team(self, team_id: str, user_id: int) -> Team:
        """Участник покидает команду. Капитан должен сначала передать
        капитанство или расформировать команду."""
        team = self._teams.get(team_id)
        if team is not None and team.is_captain(user_id):
            raise TeamStoreError(
                "captain_must_transfer",
                "Капитан не может покинуть команду — передайте "
                "капитанство или расформируйте команду")
        return await self.remove_member(team_id, user_id)

    async def transfer_captain(self, team_id: str, new_captain_id: int,
                               actor_id: int) -> Team:
        """Передать капитанство участнику команды.

        ``actor_id`` — текущий капитан. Новый капитан должен подтвердить
        передачу отдельно (см. services.squad_service.pending_transfers).
        """
        if self._pg_mode():
            pool = await self._pg()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    row = await self._lock_team_row(conn, team_id)
                    if row is None:
                        raise TeamStoreError("team_not_found",
                                             "Команда не найдена")
                    team = self._row_to_team(row)
                    gid = int(team.guild_id)
                    if team.captain_id != actor_id:
                        raise TeamStoreError("not_captain",
                                             "Только капитан может "
                                             "передать капитанство")
                    if new_captain_id not in team.members:
                        raise TeamStoreError("not_member",
                                             "Игрок не в команде")
                    if new_captain_id == team.captain_id:
                        raise TeamStoreError("same_captain",
                                             "Игрок уже капитан")
                    reason = await self._tournament_blocked_on(
                        conn, gid, team_id)
                    if reason:
                        raise TeamStoreError("roster_locked", reason)
                    await conn.execute(
                        "UPDATE teams SET captain_id = $2, "
                        "updated_at = now() WHERE team_id = $1",
                        team_id, new_captain_id)
                    team.captain_id = new_captain_id
                    team.updated_at = _now_iso()
            self._teams[team_id] = team
            self._remember(team)
            self._save()
            return team

        team = self._teams.get(team_id)
        if team is None:
            raise TeamStoreError("team_not_found", "Команда не найдена")
        if team.captain_id != actor_id:
            raise TeamStoreError("not_captain",
                                 "Только капитан может передать капитанство")
        if new_captain_id not in team.members:
            raise TeamStoreError("not_member", "Игрок не в команде")
        if new_captain_id == team.captain_id:
            raise TeamStoreError("same_captain", "Игрок уже капитан")
        team.captain_id = new_captain_id
        team.updated_at = _now_iso()
        self._save_to_json()
        return team

    async def confirm_captain_transfer(self, team_id: str,
                                       new_captain_id: int) -> Team:
        """Новый капитан подтверждает передачу (после запроса старого
        капитана — pending хранится в squad_service)."""
        if self._pg_mode():
            pool = await self._pg()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    row = await self._lock_team_row(conn, team_id)
                    if row is None:
                        raise TeamStoreError("team_not_found",
                                             "Команда не найдена")
                    team = self._row_to_team(row)
                    gid = int(team.guild_id)
                    if new_captain_id not in team.members:
                        raise TeamStoreError("not_member",
                                             "Игрок не в команде")
                    if new_captain_id == team.captain_id:
                        raise TeamStoreError("same_captain",
                                             "Игрок уже капитан")
                    reason = await self._tournament_blocked_on(
                        conn, gid, team_id)
                    if reason:
                        raise TeamStoreError("roster_locked", reason)
                    await conn.execute(
                        "UPDATE teams SET captain_id = $2, "
                        "updated_at = now() WHERE team_id = $1",
                        team_id, new_captain_id)
                    team.captain_id = new_captain_id
                    team.updated_at = _now_iso()
            self._teams[team_id] = team
            self._remember(team)
            self._save()
            return team

        team = self._teams.get(team_id)
        if team is None:
            raise TeamStoreError("team_not_found", "Команда не найдена")
        if new_captain_id not in team.members:
            raise TeamStoreError("not_member", "Игрок не в команде")
        if new_captain_id == team.captain_id:
            raise TeamStoreError("same_captain", "Игрок уже капитан")
        team.captain_id = new_captain_id
        team.updated_at = _now_iso()
        self._save_to_json()
        return team

    async def disband(self, team_id: str, actor_id: int) -> str:
        """Атомарно расформировать команду.

        Возвращает team_name. Закрывает приглашения/заявки/LFG
        через squad_store (вызывается сервисным слоем).
        """
        team: Team
        if self._pg_mode():
            pool = await self._pg()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    row = await self._lock_team_row(conn, team_id)
                    if row is None:
                        raise TeamStoreError("team_not_found",
                                             "Команда не найдена")
                    team = self._row_to_team(row)
                    gid = int(team.guild_id)
                    if team.captain_id != actor_id:
                        raise TeamStoreError(
                            "not_captain",
                            "Только капитан может расформировать "
                            "команду")
                    reason = await self._tournament_blocked_on(
                        conn, gid, team_id)
                    if reason:
                        raise TeamStoreError("roster_locked", reason)
                    await self._delete_team_rows(conn, team_id)
                    name = team.team_name
            self._teams.pop(team_id, None)
            self._forget(team_id)
            self._save()
            return name

        team = self._teams.get(team_id)
        if team is None:
            raise TeamStoreError("team_not_found", "Команда не найдена")
        if team.captain_id != actor_id:
            raise TeamStoreError("not_captain",
                                 "Только капитан может расформировать команду")
        name = team.team_name
        del self._teams[team_id]
        self._forget(team_id)
        self._save_to_json()
        return name

    @staticmethod
    async def _delete_team_rows(conn: "asyncpg.Connection",
                                team_id: str) -> None:
        """Удалить команду и связанные invites/applications в
        текущей транзакции (FK без каскада). История — в team_audit."""
        await conn.execute(
            "DELETE FROM team_invites WHERE team_id = $1", team_id)
        await conn.execute(
            "DELETE FROM team_applications WHERE team_id = $1",
            team_id)
        await conn.execute(
            "DELETE FROM teams WHERE team_id = $1", team_id)

    async def admin_disband(self, team_id: str, guild_id: int,
                            actor_id: int) -> str:
        """Административное расформирование: без проверки капитана,
        но с проверкой guild и fail-closed защитой турниров.
        Возвращает team_name."""
        if self._pg_mode():
            pool = await self._pg()
            async with pool.acquire() as conn:
                async with conn.transaction():
                    row = await self._lock_team_row(conn, team_id)
                    if row is None or int(row["guild_id"]) != int(
                            guild_id):
                        raise TeamStoreError("team_not_found",
                                             "Команда не найдена")
                    team = self._row_to_team(row)
                    gid = int(team.guild_id)
                    reason = await self._tournament_blocked_on(
                        conn, gid, team_id)
                    if reason:
                        raise TeamStoreError("roster_locked", reason)
                    await self._delete_team_rows(conn, team_id)
                    from storage import squad_store as _ss
                    await _ss.audit_on(
                        conn, gid, team_id, actor_id,
                        "admin_disband",
                        metadata={"team_name": team.team_name})
                    name = team.team_name
            self._teams.pop(team_id, None)
            self._forget(team_id)
            self._save()
            return name

        team = self._teams.get(team_id)
        if team is None or team.guild_id != guild_id:
            raise TeamStoreError("team_not_found", "Команда не найдена")
        if await self._team_in_active_tournament(guild_id, team_id):
            raise TeamStoreError(
                "roster_locked",
                "Команда зарегистрирована в активном турнире")
        name = team.team_name
        del self._teams[team_id]
        self._forget(team_id)
        self._save_to_json()
        return name

    @staticmethod
    def _snapshot_matches(snap: dict, team: Team) -> bool:
        """Снимок предпросмотра vs актуальная команда.

        Сравниваем updated_at (parse-aware: naive считается UTC)
        и состав. Поля, которых нет в снимке, не проверяются."""
        snap_updated = str(snap.get("updated_at") or "")
        if snap_updated:
            a = TeamStore._parse_ts(snap_updated)
            b = TeamStore._parse_ts(team.updated_at or "")
            if a is not None and b is not None:
                if a != b:
                    return False
            elif snap_updated[:26] != (team.updated_at or "")[:26]:
                return False
        snap_members = snap.get("members")
        if snap_members is not None and sorted(
                int(m) for m in snap_members) != sorted(team.members):
            return False
        return True

    @staticmethod
    def _parse_ts(value: str):
        """ISO → aware datetime. Naive трактуем как локальное время:
        Team.created_at/updated_at пишутся через datetime.now()
        (naive local), а asyncpg при записи в timestamptz считает
        naive локальным — иначе снапшот и строка БД «разъедутся»."""
        from datetime import datetime
        try:
            v = value.replace("Z", "+00:00")
            dt = datetime.fromisoformat(v)
            if dt.tzinfo is None:
                dt = dt.astimezone()
            return dt
        except (ValueError, TypeError):
            return None

    # ------------------------------------------------------------------
    # Проверенный бэкап перед массовым удалением (P0.6/final)
    # ------------------------------------------------------------------

    _BACKUP_DIR = DATA_DIR / "backups"

    @staticmethod
    def _row_to_plain(row) -> dict:
        """asyncpg Record → JSON-совместимый dict."""
        return {k: (v.isoformat() if isinstance(v, datetime) else v)
                for k, v in dict(row).items()}

    @classmethod
    def _write_verified_backup(cls, guild_id: int,
                               records: list[dict],
                               expected_ids: list[str],
                               actor_id: int) -> Path:
        """Записать и ПРОВЕРИТЬ резервную копию.

        Файл пишется с ограниченными правами (0o600 best-effort),
        перечитывается и сверяется по SHA-256 и составу team_id
        с подтверждённым списком. Любая ошибка → TeamStoreError
        (вызывающий код откатывает удаление).
        """
        cls._BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime(
            "%Y%m%dT%H%M%S%f")
        path = cls._BACKUP_DIR / f"teams_{guild_id}_{ts}_{os.getpid()}.json"
        payload = {
            "guild_id": guild_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "actor_id": actor_id,
            "team_ids": sorted(expected_ids),
            "teams": records,
        }
        raw = json.dumps(payload, ensure_ascii=False,
                         default=str).encode("utf-8")
        try:
            # 0o600 — только владелец процесса; на Windows chmod
            # влияет ограниченно, но best-effort не вредит.
            fd = os.open(path, os.O_WRONLY | os.O_CREAT
                         | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(raw)
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            # Верификация: перечитать файл и сверить хэш +
            # соответствие подтверждённому списку team_id.
            back = path.read_bytes()
            if hashlib.sha256(back).hexdigest() != \
                    hashlib.sha256(raw).hexdigest():
                raise TeamStoreError(
                    "backup_failed",
                    "Резервная копия не прошла проверку целостности")
            parsed = json.loads(back.decode("utf-8"))
            got_ids = sorted(t["team"]["team_id"]
                             for t in parsed.get("teams", []))
            if got_ids != sorted(expected_ids):
                raise TeamStoreError(
                    "backup_failed",
                    "Резервная копия не соответствует "
                    "подтверждённому списку команд")
            return path
        except TeamStoreError:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        except Exception as exc:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            raise TeamStoreError(
                "backup_failed",
                f"Не удалось создать проверенную резервную "
                f"копию: {exc}") from exc

    async def disband_many(self, guild_id: int,
                           snapshots: list[dict],
                           actor_id: int) -> dict:
        """Массовый сброс команд ОДНОЙ транзакцией (P0.6).

        ``snapshots`` — список {"team_id", "updated_at"} из
        предпросмотра. В транзакции каждая команда блокируется
        FOR UPDATE (в порядке team_id — детерминированный порядок
        против deadlock), сверяется с snapshot (updated_at) и с
        защитой турниров. По ЗАБЛОКИРОВАННЫМ строкам формируется
        проверенная резервная копия (teams + invites +
        applications); если её нельзя записать и сверить — вся
        транзакция откатывается, ничего не удаляется. Любое
        расхождение → rollback всей операции.

        Возвращает {"removed": [...], "backup_path": str}:
        removed — {"team_id","team_name","members",
        "recruitment_channel_id","recruitment_message_id"}.
        """
        if not snapshots:
            return {"removed": [], "backup_path": ""}
        if not self._pg_mode():
            raise TeamStoreError(
                "no_pg", "Массовый сброс требует PostgreSQL")
        pool = await self._pg()
        removed: list[dict] = []
        backup_records: list[dict] = []
        expected_ids = [s["team_id"] for s in snapshots]
        backup_path = ""
        async with pool.acquire() as conn:
            async with conn.transaction():
                for snap in sorted(snapshots,
                                   key=lambda s: s["team_id"]):
                    tid = snap["team_id"]
                    row = await self._lock_team_row(conn, tid)
                    if row is None or int(row["guild_id"]) != int(
                            guild_id):
                        raise TeamStoreError(
                            "list_changed",
                            "Состав команд изменился — требуется "
                            "новый предпросмотр")
                    team = self._row_to_team(row)
                    # Сверка с подтверждённым снимком
                    if not self._snapshot_matches(snap, team):
                        raise TeamStoreError(
                            "list_changed",
                            "Команда «%s» изменилась после "
                            "предпросмотра — подтвердите снова"
                            % team.team_name)
                    reason = await self._tournament_blocked_on(
                        conn, guild_id, tid)
                    if reason:
                        raise TeamStoreError(
                            "tournament_started",
                            f"Команда «{team.team_name}» вошла в "
                            "активный турнир — подтвердите снова")
                    # Бэкап из ЗАБЛОКИРОВАННЫХ строк: teams +
                    # связанные invites/applications (FK без
                    # каскада — они тоже будут удалены).
                    inv_rows = await conn.fetch(
                        "SELECT * FROM team_invites "
                        "WHERE team_id = $1", tid)
                    app_rows = await conn.fetch(
                        "SELECT * FROM team_applications "
                        "WHERE team_id = $1", tid)
                    backup_records.append({
                        "team": self._row_to_plain(row),
                        "invites": [self._row_to_plain(r)
                                    for r in inv_rows],
                        "applications": [self._row_to_plain(r)
                                         for r in app_rows],
                    })
                    removed.append({
                        "team_id": tid,
                        "team_name": team.team_name,
                        "members": list(team.members),
                        "recruitment_channel_id":
                            team.recruitment_channel_id,
                        "recruitment_message_id":
                            team.recruitment_message_id,
                    })
                # Проверенный бэкап ДО первого DELETE: невозможность
                # создать/сверить backup → rollback всей операции.
                bp = self._write_verified_backup(
                    guild_id, backup_records, expected_ids,
                    actor_id)
                backup_path = str(bp)
                for item in removed:
                    tid = item["team_id"]
                    await self._delete_team_rows(conn, tid)
                    from storage import squad_store as _ss
                    await _ss.audit_on(
                        conn, guild_id, tid, actor_id,
                        "admin_mass_disband",
                        metadata={"team_name": item["team_name"],
                                  "members": list(item["members"])})
        # После COMMIT — обновить кэш
        for item in removed:
            tid = item["team_id"]
            self._teams.pop(tid, None)
            self._forget(tid)
        self._save()
        return {"removed": removed, "backup_path": backup_path}

    # ------------------------------------------------------------------
    # Legacy-совместимость (BR/cashcup вызывают синхронно)
    # ------------------------------------------------------------------

    def is_member(self, team_id: str, user_id: int) -> bool:
        team = self._teams.get(team_id)
        return bool(team and team.is_member(user_id))

    def is_captain(self, team_id: str, user_id: int) -> bool:
        team = self._teams.get(team_id)
        return bool(team and team.is_captain(user_id))

    # ------------------------------------------------------------------
    # Легаси-методы, сохранённые для обратной совместимости вызовов
    # ------------------------------------------------------------------

    async def _save_to_postgres(self, team: Team) -> None:
        """Legacy: сохранение одной команды (не используется новым кодом)."""
        if not self._pg_mode():
            return
        try:
            pool = await self._pg()
            async with pool.acquire() as conn:
                await self._upsert_pg(conn, team)
        except Exception as exc:
            logger.error("Ошибка сохранения команды в PostgreSQL: %s", exc)

    async def _delete_from_postgres(self, team_id: str) -> None:
        if not self._pg_mode():
            return
        try:
            pool = await self._pg()
            async with pool.acquire() as conn:
                await self._delete_pg(conn, team_id)
        except Exception as exc:
            logger.error("Ошибка удаления команды из PostgreSQL: %s", exc)


# Глобальный экземпляр хранилища
team_store = TeamStore()


def _now_iso() -> str:
    from datetime import datetime
    return datetime.now().isoformat()
