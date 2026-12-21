"""
Async-safe DNS query logger using a background write queue.
DNS proxy threads enqueue log entries; a dedicated thread drains the queue
and writes to SQLite in batches, keeping DNS resolution <2ms latency.
"""
import threading
import queue
import logging
import time
from datetime import datetime, timezone

logger = logging.getLogger('dns_proxy')

_queue: queue.Queue = queue.Queue(maxsize=50000)
_worker_thread: threading.Thread | None = None
_stop_event = threading.Event()
_start_lock = threading.Lock()

BATCH_SIZE = 500
FLUSH_INTERVAL = 2.0  # seconds


_FIELDS = ('domain', 'client_ip', 'status', 'query_type', 'matched_rule',
           'response_time_ms', 'resolved_ip', 'resolved_by', 'dnssec_status', 'ttl', 'timestamp')
_INSERT_SQL = None
_dropped = 0
_last_drop_warning = 0.0


def _insert_sql(QueryLog):
    global _INSERT_SQL
    if _INSERT_SQL is None:
        table = QueryLog._meta.db_table
        cols = ', '.join(f'"{QueryLog._meta.get_field(f).column}"' for f in _FIELDS)
        _INSERT_SQL = f'INSERT INTO "{table}" ({cols}) VALUES ({", ".join("?" * len(_FIELDS))})'
    return _INSERT_SQL


def _fmt_ts(epoch: float) -> str:
    # Django's SQLite format for an aware UTC datetime (USE_TZ=True).
    return datetime.fromtimestamp(epoch, timezone.utc).strftime('%Y-%m-%d %H:%M:%S.%f')


def _worker():
    """Background thread — drain queue and batch-write to DB."""
    import django
    django.setup()
    from dns.models import QueryLog

    batch = []
    while not _stop_event.is_set():
        try:
            entry = _queue.get(timeout=FLUSH_INTERVAL)
            batch.append(entry)
            # Drain whatever is already waiting without blocking, so a burst is
            # written as one transaction instead of many tiny ones.
            while len(batch) < BATCH_SIZE:
                try:
                    batch.append(_queue.get_nowait())
                except queue.Empty:
                    break
            if len(batch) >= BATCH_SIZE:
                batch = _flush_or_keep(QueryLog, batch)
        except queue.Empty:
            if batch:
                batch = _flush_or_keep(QueryLog, batch)

    # Final flush on shutdown
    while not _queue.empty():
        try:
            batch.append(_queue.get_nowait())
        except queue.Empty:
            break
    if batch:
        _flush(QueryLog, batch)


MAX_RETAINED = 20000  # entries kept in memory while the DB is busy


def _flush_or_keep(QueryLog, batch):
    """Write batch; if the DB is temporarily locked (e.g. a gravity update is
    rewriting the adlist table) keep it and retry on the next cycle instead of
    dropping it. Returns the batch still pending (empty on success)."""
    if _flush(QueryLog, batch):
        return []
    if len(batch) > MAX_RETAINED:
        logger.error(f"QueryLog: DB unavailable, dropping {len(batch)} entries")
        return []
    _stop_event.wait(1.0)
    return batch


def _flush(QueryLog, batch) -> bool:
    from django.db import close_old_connections, OperationalError
    close_old_connections()
    try:
        # Raw executemany: building a Django model instance per row cost more
        # CPU than the insert itself at high query rates.
        from django.db import connection, transaction
        rows = [row[:-1] + (_fmt_ts(row[-1]),) for row in batch]
        with transaction.atomic():
            with connection.cursor() as cur:
                cur.executemany(_insert_sql(QueryLog).replace('?', '%s'), rows)
    except OperationalError as exc:
        logger.warning(f"QueryLog flush deferred ({len(batch)} entries): {exc}")
        return False
    except Exception as exc:
        logger.error(f"QueryLog flush error ({len(batch)} entries dropped): {exc}")
        return True

    # Phase 24: alert on malware/threat hits in the batch (one alert per domain+client)
    threats = {(row[0], row[1]) for row in batch if row[2] == 'blocked_ai'}
    if threats:
        from dns.alerts import send_event
        for domain, client in threats:
            msg = f"Threat detected! Blocked {domain} from {client} via AI Heuristics."
            try:
                send_event('malware_hit', msg, {'domain': domain, 'client': client})
            except Exception as exc:
                logger.warning(f"Threat alert failed: {exc}")
    return True


def start():
    global _worker_thread
    with _start_lock:
        if _worker_thread is not None and _worker_thread.is_alive():
            return
        _stop_event.clear()
        _worker_thread = threading.Thread(target=_worker, name='dns-logger', daemon=True)
        _worker_thread.start()
    logger.info("DNS logger worker started")


def stop():
    _stop_event.set()
    if _worker_thread:
        _worker_thread.join(timeout=5)


def log_query(domain: str, client_ip: str, status: str, query_type: str,
              matched_rule: str = '', response_time_ms: float = 0,
              resolved_ip: str | None = None, resolved_by: str = '',
              dnssec_status: str = 'N/A', ttl: int = 0, check_exclusions: bool = True):
    """Enqueue a query log entry (non-blocking)."""
    if check_exclusions:
        from dns_proxy.log_exclusions import is_domain_log_excluded
        if is_domain_log_excluded(domain):
            return
    # Started lazily so in-process resolvers (e.g. the web DoH endpoint) also
    # get their entries written instead of filling the queue forever.
    if _worker_thread is None or not _worker_thread.is_alive():
        start()
    try:
        _queue.put_nowait((domain, client_ip, status, query_type, matched_rule or '',
                           response_time_ms, resolved_ip, resolved_by or '', dnssec_status, ttl,
                           time.time()))
    except queue.Full:
        global _dropped, _last_drop_warning
        _dropped += 1
        now = time.monotonic()
        if now - _last_drop_warning > 30:   # one line per 30s, not one per query
            _last_drop_warning = now
            logger.warning(f"QueryLog queue full — {_dropped} entries dropped so far")
