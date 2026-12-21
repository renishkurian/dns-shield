"""
SQLite connection tuning for a busy, two-process (proxy + web) deployment.

Applied to every new DB connection via Django's `connection_created` signal:

* WAL journal — readers (dashboard, query log page) no longer block the proxy's
  log writer and vice versa. The default rollback journal made every stats
  query wait behind each insert batch ("database is locked").
* synchronous=NORMAL — safe with WAL, avoids an fsync on every commit.
* Larger page cache, in-memory temp tables and memory-mapped reads.

The proxy runs as root and the web UI as www-data, so the -wal/-shm side
files get the database file's own group and permissions. Without that, the other
process would get "attempt to write a readonly database".
"""
import logging
import os

from django.db.backends.signals import connection_created

logger = logging.getLogger(__name__)

PRAGMAS = (
    'PRAGMA synchronous=NORMAL',
    'PRAGMA busy_timeout=20000',
    'PRAGMA cache_size=-32000',       # ~32 MB page cache per connection
    'PRAGMA temp_store=MEMORY',
    'PRAGMA mmap_size=268435456',     # 256 MB memory-mapped reads
)


def _fix_side_file_perms(db_path: str):
    try:
        db = os.stat(db_path)
    except OSError:
        return
    mode = db.st_mode & 0o666
    for suffix in ('-wal', '-shm'):
        path = f'{db_path}{suffix}'
        try:
            st = os.stat(path)
            if os.geteuid() not in (0, st.st_uid):
                continue
            if st.st_gid != db.st_gid:
                os.chown(path, -1, db.st_gid)
            if st.st_mode & 0o777 != mode:
                os.chmod(path, mode)
        except OSError:
            pass


def _tune(sender, connection, **kwargs):
    if connection.vendor != 'sqlite':
        return
    cur = connection.connection.cursor()
    try:
        try:
            cur.execute('PRAGMA journal_mode=WAL')
        except Exception as exc:  # e.g. locked by another process mid-switch
            logger.debug(f'Could not enable WAL yet: {exc}')
        for pragma in PRAGMAS:
            try:
                cur.execute(pragma)
            except Exception as exc:
                logger.debug(f'{pragma} failed: {exc}')
    finally:
        cur.close()
    db_path = str(connection.settings_dict.get('NAME') or '')
    if db_path and db_path != ':memory:' and not db_path.startswith('file:'):
        _fix_side_file_perms(db_path)


def install():
    connection_created.connect(_tune, dispatch_uid='dns_shield_sqlite_tuning')
