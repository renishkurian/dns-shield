"""
Batched rule hit counters.

The resolver used to start a brand-new thread *per blocked query* to run one
UPDATE ... SET hit_count = hit_count + 1. Under an ad-heavy page load that
meant hundreds of short-lived threads all fighting for the SQLite write lock.
Hits are now accumulated in memory and flushed as one transaction every few
seconds.
"""
import logging
import threading
from collections import Counter

logger = logging.getLogger('dns_proxy')

FLUSH_INTERVAL = 10.0

_lock = threading.Lock()
_pattern_hits: Counter = Counter()
_domain_hits: Counter = Counter()
_exclusion_hits: Counter = Counter()
_thread: threading.Thread | None = None
_stop = threading.Event()


def _ensure_started():
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    with _lock:
        if _thread is None or not _thread.is_alive():
            _stop.clear()
            _thread = threading.Thread(target=_run, name='dns-hit-counters', daemon=True)
            _thread.start()


def bump_pattern(pattern_id: int):
    _ensure_started()
    with _lock:
        _pattern_hits[pattern_id] += 1


def bump_domain(domain: str):
    _ensure_started()
    with _lock:
        _domain_hits[domain] += 1


def bump_exclusion(rule_id: int):
    _ensure_started()
    with _lock:
        _exclusion_hits[rule_id] += 1


def _swap():
    global _pattern_hits, _domain_hits, _exclusion_hits
    with _lock:
        p, d, e = _pattern_hits, _domain_hits, _exclusion_hits
        _pattern_hits, _domain_hits, _exclusion_hits = Counter(), Counter(), Counter()
    return p, d, e


def flush():
    pattern_hits, domain_hits, exclusion_hits = _swap()
    if not (pattern_hits or domain_hits or exclusion_hits):
        return
    try:
        from django.db import transaction, close_old_connections
        from django.db.models import F
        from django.utils import timezone
        from blocks.models import Pattern, BlockedDomain
        from dns.models import LogExcludedDomain

        close_old_connections()
        now = timezone.now()
        with transaction.atomic():
            for pid, n in pattern_hits.items():
                Pattern.objects.filter(pk=pid).update(hit_count=F('hit_count') + n)
            for domain, n in domain_hits.items():
                BlockedDomain.objects.filter(domain=domain).update(
                    hit_count=F('hit_count') + n, last_hit=now)
            for rid, n in exclusion_hits.items():
                LogExcludedDomain.objects.filter(pk=rid).update(
                    hit_count=F('hit_count') + n, last_hit=now)
    except Exception as exc:
        logger.warning(f"Hit counter flush failed (dropped {sum(pattern_hits.values()) + sum(domain_hits.values()) + sum(exclusion_hits.values())} hits): {exc}")


def _run():
    while not _stop.wait(FLUSH_INTERVAL):
        flush()
    flush()


def stop():
    _stop.set()
    if _thread is not None:
        _thread.join(timeout=5)
