"""Read only operator-published backup metadata, never archive contents."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import uuid


def read_status(path=None, *, now=None):
    path = path if path is not None else os.getenv('BACKUP_STATUS_FILE')
    if not path:
        return {'status': 'not_configured'}
    try:
        # Reject symlink and non-regular files; no archive paths from requests.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise ValueError('not a regular file')
            raw = f.read(8193)
        if len(raw) > 8192:
            raise ValueError('too large')
        d = json.loads(raw)
        bid = str(uuid.UUID(d['backup_id']))
        created = datetime.fromisoformat(d['created_at'])
        verified = datetime.fromisoformat(d['verified_at'])
        now = now or datetime.now(timezone.utc)
        if not created.tzinfo or not verified.tzinfo or not created <= verified <= now:
            raise ValueError('invalid timestamp')
        for field in ('file_count', 'total_bytes'):
            if type(d[field]) is not int or d[field] < 1 or d[field] > 2**53-1:
                raise ValueError('invalid count')
        if d['verification'] != 'checksums_and_archive_list':
            raise ValueError('unknown verification')
        return {'status': 'reported', 'backup_id': bid, 'created_at': created.isoformat(),
                'verified_at': verified.isoformat(), 'file_count': d['file_count'],
                'total_bytes': d['total_bytes'], 'age_seconds': int((now-created).total_seconds()),
                'verification': 'checksums_and_archive_list'}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return {'status': 'unavailable'}
