"""Локальный прогон WM-2 corpus gate на РЕАЛЬНОМ SIQ-корпусе.

``qt2_corpus_diff.py`` требует ``DATABASE_URL`` с ``quiz_v2_revisions``.
Production DB недоступна из этой среды — вместо неё поднимается
временный pgserver, в который импортируются все .siq паки из
``../qt2-corpus`` (тот же SIQ-корпус, что аудирован в
``qt2-corpus-report-final``: 194 пака / 21 892 вопроса) через боевой
``import_siq_v2_file`` + ``QuizTimeV2Store.create_revision``.

Результат — честный differential engine-vs-AutoMod по всему корпусу:
``misses_admitted`` — release criterion. Это локальная аппроксимация
prod gate (те же SIQ-файлы, тот же importer/parser_version); финальный
prod-гейт всё равно требует read-only DATABASE_URL на Railway.

Usage:
    PYTHONPATH=. python scripts/qt3_corpus_gate_local.py \
        --corpus ../qt2-corpus [--limit N]
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import uuid
from pathlib import Path

import pgserver

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import storage.db as dbmod  # noqa: E402
from services.quiz_time.v2 import contracts as C  # noqa: E402
from services.quiz_time.v2.importer import (  # noqa: E402
    import_siq_v2_file, SiqV2ImportError)
from storage.quiz_time_v2_store import QuizTimeV2Store  # noqa: E402


async def _seed_packs(conn, files: list[Path]) -> dict[Path, int]:
    """quiz_packs rows (минимальный набор NOT NULL колонок)."""
    out: dict[Path, int] = {}
    for p in files:
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        pid = await conn.fetchval(
            """
            INSERT INTO quiz_packs
                (guild_id, name, version, package_id, zip_sha256,
                 zip_size, status)
            VALUES (0, $1, 5, $2, $3, $4, 'imported')
            ON CONFLICT (guild_id, zip_sha256) DO UPDATE
                SET name=EXCLUDED.name
            RETURNING id
            """, p.stem[:120], p.stem, digest, p.stat().st_size)
        out[p] = int(pid)
    return out


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default="../qt2-corpus")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--keep", action="store_true",
                    help="не удалять pgdata (диагностика)")
    args = ap.parse_args()

    corpus = Path(args.corpus)
    files = sorted(corpus.glob("*.siq"))
    if args.limit:
        files = files[: args.limit]
    if not files:
        print(f"no .siq in {corpus}", file=sys.stderr)
        return 2
    print(f"corpus: {len(files)} .siq packs")

    pgdata = Path(".qt3-corpus-gate-pgdata")
    srv = pgserver.get_server(str(pgdata))
    uri = srv.get_uri()
    pool = await __import__("asyncpg").create_pool(uri, min_size=2,
                                                    max_size=8)
    dbmod.DATABASE_URL = uri
    dbmod._pool = pool

    v2store = QuizTimeV2Store()

    from storage.quiz_time_store import QuizTimeStore
    legacy = QuizTimeStore()

    async with pool.acquire() as conn:
        # Полная DDL боевых сторов (quiz_sessions FK и пр.) —
        # create_revision ссылается на quiz_sessions.
        await legacy._ensure_ddl(conn)
        # quiz_packs DDL — из боевого store, если его ensure не
        # покрывает; иначе создаём минимальную таблицу сами.
        try:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS quiz_packs (
                    id BIGSERIAL PRIMARY KEY,
                    guild_id BIGINT,
                    name TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 4,
                    package_id TEXT NOT NULL DEFAULT '',
                    language TEXT NOT NULL DEFAULT '',
                    difficulty INTEGER,
                    publisher TEXT NOT NULL DEFAULT '',
                    restriction TEXT NOT NULL DEFAULT '',
                    date TEXT NOT NULL DEFAULT '',
                    authors JSONB NOT NULL DEFAULT '[]'::jsonb,
                    sources JSONB NOT NULL DEFAULT '[]'::jsonb,
                    comments TEXT NOT NULL DEFAULT '',
                    tags JSONB NOT NULL DEFAULT '[]'::jsonb,
                    zip_sha256 TEXT NOT NULL,
                    zip_size BIGINT NOT NULL DEFAULT 0,
                    zip_path TEXT NOT NULL DEFAULT '',
                    media_dir TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'imported',
                    approved_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    UNIQUE (guild_id, zip_sha256)
                )""")
            pack_ids = await _seed_packs(conn, files)
        except Exception:
            raise

    ok = fail = 0
    media_root = Path(".qt3-corpus-gate-media")
    media_root.mkdir(exist_ok=True)
    for i, p in enumerate(files, 1):
        try:
            # media_dir — как prod-импорт (поток на диск, без RAM
            # cap): compat_status максимально близок к production.
            res = import_siq_v2_file(p, media_dir=media_root)
        except SiqV2ImportError as e:
            print(f"[{i}/{len(files)}] {p.name}: IMPORT FAIL {e}")
            fail += 1
            continue
        ir = C.ir_package_to_dict(res.package)
        status = getattr(res.report.status, "value",
                         str(res.report.status))
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        try:
            await v2store.create_revision(
                pack_id=pack_ids[p], ir=ir,
                compat_status=status or "unsupported",
                source_format="siq5",
                source_digest=digest,
                parser_version="siq-importer/1")
            ok += 1
        except Exception as e:  # noqa: BLE001
            print(f"[{i}/{len(files)}] {p.name}: DB FAIL {e}")
            fail += 1
        if i % 25 == 0:
            print(f"  ... {i}/{len(files)} imported")
    print(f"imported={ok} failed={fail}")

    # Прогон differential — переиспользуем боевой скрипт.
    env = dict(os.environ)
    env["DATABASE_URL"] = uri
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
    import subprocess
    rc = subprocess.call(
        [sys.executable, "scripts/qt2_corpus_diff.py"],
        env=env, cwd=str(Path(__file__).resolve().parent.parent))
    print(f"corpus_diff rc={rc}")
    await pool.close()
    if not args.keep:
        import shutil
        for d in (pgdata, media_root):
            try:
                shutil.rmtree(d, ignore_errors=True)
            except Exception:
                pass
    return rc


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
