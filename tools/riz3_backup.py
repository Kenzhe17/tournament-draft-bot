#!/usr/bin/env python3
"""Offline backup and verification. Never restores into a database or live DATA_DIR."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import uuid


class BackupError(RuntimeError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return {'bytes': path.stat().st_size, 'sha256': h.hexdigest()}


def walk(root):
    if not root.is_dir() or root.is_symlink():
        raise BackupError('expected real directory')
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise BackupError('symlinks are not supported')
        mode = path.stat().st_mode
        if stat.S_ISDIR(mode):
            continue
        if not stat.S_ISREG(mode):
            raise BackupError('non-regular file')
        yield path


def private_dir(parent, prefix):
    return Path(tempfile.mkdtemp(dir=parent, prefix=prefix))


def separate(a, b):
    if a == b or a in b.parents or b in a.parents:
        raise BackupError('source and destination must be disjoint')


def run_checked(argv):
    try:
        subprocess.run(argv, check=True, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=3600)
    except (OSError, subprocess.SubprocessError) as exc:
        raise BackupError('PostgreSQL utility failed; check configuration privately') from exc


def dump_pg(path):
    if not all(os.environ.get(k) for k in ('PGHOST', 'PGDATABASE', 'PGUSER')):
        raise BackupError('explicit PGHOST, PGDATABASE and PGUSER required')
    run_checked(['pg_dump', '--no-password', '--format=custom', '--file', str(path)])


def inspect_pg(path):
    if path.stat().st_size == 0:
        raise BackupError('empty database archive')
    run_checked(['pg_restore', '--list', str(path)])


def files(root):
    return {p.relative_to(root).as_posix(): digest(p) for p in walk(root)}


def directories(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir() and not p.is_symlink())


def write_json(path, payload):
    with path.open('x', encoding='utf-8') as f:
        os.chmod(path, 0o600)
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())


def create(data, output, *, offline=False, source_commit=None):
    if not offline:
        raise BackupError('stop all writers and explicitly acknowledge offline mode')
    if data.is_symlink() or output.is_symlink():
        raise BackupError('symlink root prohibited')
    data, output = data.resolve(strict=True), output.resolve()
    separate(data, output)
    if output.exists():
        raise BackupError('backup destination already exists')
    if not output.parent.is_dir():
        raise BackupError('backup parent must exist')
    if source_commit is not None and not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise BackupError("source commit must be a full Git SHA")
    before = files(data)
    dirs = directories(data)
    temp = private_dir(output.parent, '.riz3-backup-')
    try:
        copy = temp / 'data'
        copy.mkdir(mode=0o700)
        for name in dirs:
            (copy / name).mkdir(mode=0o700, parents=True, exist_ok=True)
        for name in before:
            src, dst = data / name, copy / name
            dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            dst.chmod(0o600)
        if files(copy) != before:
            raise BackupError('data changed during copy')
        dump = temp / 'database.dump'
        dump_pg(dump)
        dump.chmod(0o600)
        inspect_pg(dump)
        if files(data) != before or directories(data) != dirs:
            raise BackupError('data changed during backup')
        manifest = {'version': 1, 'id': str(uuid.uuid4()), 'created_at': now(),
                    'offline_acknowledged': True, 'source_commit': source_commit,
                    'directories': directories(temp), 'files': files(temp)}
        write_json(temp / 'manifest.json', manifest)
        verify(temp)
        if output.exists():
            raise BackupError('destination appeared during backup')
        # mkdir reserves the destination atomically; move files into it.
        # An interrupted publish remains incomplete and cannot verify.
        output.mkdir(mode=0o700)
        for p in sorted(temp.iterdir(), key=lambda p: p.name == 'manifest.json'):
            p.rename(output / p.name)
        return verify(output)
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def verify(root):
    if root.is_symlink():
        raise BackupError('symlink root prohibited')
    found = files(root)
    if 'manifest.json' not in found:
        raise BackupError('manifest missing')
    manifest_path = root / 'manifest.json'
    if manifest_path.stat().st_size > 32 * 1024 * 1024:
        raise BackupError('manifest too large')
    try:
        m = json.loads(manifest_path.read_text(encoding='utf-8'))
        if (m['version'] != 1 or m['offline_acknowledged'] is not True
                or str(uuid.UUID(m['id'])) != m['id']
                or datetime.fromisoformat(m['created_at']).tzinfo is None):
            raise ValueError('invalid metadata')
        expected = m['files']
        if m.get('source_commit') is not None and not re.fullmatch(r'[0-9a-f]{40}', m['source_commit']):
            raise ValueError('invalid revision')
        if m['directories'] != directories(root):
            raise ValueError('directory set mismatch')
        if not isinstance(expected, dict) or 'database.dump' not in expected:
            raise ValueError('missing dump')
        if any(k != 'database.dump' and not k.startswith('data/') for k in expected):
            raise ValueError('unexpected file path')
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise BackupError('invalid manifest') from exc
    del found['manifest.json']
    if found != expected:
        raise BackupError('backup file set or checksum mismatch')
    if not (root / 'data').is_dir():
        raise BackupError('data directory missing')
    inspect_pg(root / 'database.dump')
    return {'backup_id': m['id'], 'created_at': m['created_at'], 'verified_at': now(),
            'source_commit': m.get('source_commit'),
            'file_count': len(found), 'total_bytes': sum(v['bytes'] for v in found.values()),
            'verification': 'checksums_and_archive_list'}


def stage_data(root, destination):
    if root.is_symlink() or destination.is_symlink():
        raise BackupError('symlink root prohibited')
    root, destination = root.resolve(strict=True), destination.resolve()
    separate(root, destination)
    verify(root)
    if destination.exists():
        raise BackupError('restore destination must not exist')
    destination.mkdir(mode=0o700)  # no overwrite, even on concurrent call
    try:
        for name in directories(root / 'data'):
            (destination / name).mkdir(mode=0o700, parents=True, exist_ok=True)
        for src in walk(root / 'data'):
            dst = destination / src.relative_to(root / 'data')
            dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            dst.chmod(0o600)
        if files(destination) != files(root / 'data') or directories(destination) != directories(root / 'data'):
            raise BackupError('staged data mismatch')
        verify(root)
    except BaseException:
        # Do not delete data automatically; partial stage is explicitly invalid.
        raise
    return {'status': 'staged_only', 'file_count': len(files(destination))}


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('create'); c.add_argument('data', type=Path); c.add_argument('output', type=Path); c.add_argument('--writers-stopped', action='store_true'); c.add_argument('--source-commit', required=True)
    v = sub.add_parser('verify'); v.add_argument('backup', type=Path)
    s = sub.add_parser('stage-data'); s.add_argument('backup', type=Path); s.add_argument('destination', type=Path)
    args = p.parse_args()
    try:
        if args.cmd == 'create': out = create(args.data, args.output, offline=args.writers_stopped, source_commit=args.source_commit)
        elif args.cmd == 'verify': out = verify(args.backup)
        else: out = stage_data(args.backup, args.destination)
        print(json.dumps(out, ensure_ascii=False))
    except (BackupError, OSError) as exc:
        # OSError may contain private paths; do not print it.
        p.exit(1, f'{exc if isinstance(exc, BackupError) else "filesystem operation failed"}\n')


if __name__ == '__main__':
    main()
