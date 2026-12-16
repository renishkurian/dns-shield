"""
SQLite maintenance: WAL checkpoint, VACUUM, ANALYZE.

Used by the System Health "Optimize database" button and by
`manage.py db_maintenance`. Query-log retention deletes rows but SQLite never
gives those pages back to the filesystem by itself; VACUUM rewrites the file
compactly (and with fresh indexes, which also makes range scans faster).
"""
import logging
import os
import time

logger = logging.getLogger(__name__)


def run_maintenance(vacuum: bool = True) -> dict:
    from django.conf import settings
    from django.db import connection

    db_path = str(settings.DATABASES['default']['NAME'])
    size_before = os.path.getsize(db_path)
    started = time.monotonic()
    with connection.cursor() as cur:
        cur.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        if vacuum:
            cur.execute('VACUUM')
        cur.execute('ANALYZE')
        cur.execute('PRAGMA optimize')
        cur.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    size_after = os.path.getsize(db_path)
    result = {
        'ok': True,
        'size_before_mb': round(size_before / 1e6, 1),
        'size_after_mb': round(size_after / 1e6, 1),
        'reclaimed_mb': round((size_before - size_after) / 1e6, 1),
        'seconds': round(time.monotonic() - started, 1),
    }
    logger.info('DB maintenance done: %s', result)
    return result
