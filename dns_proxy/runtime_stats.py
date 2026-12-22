"""
Live DNS engine metrics, published by the proxy process and read by the web UI.

The proxy and the web UI are separate processes. The proxy writes a small
snapshot to the shared Django cache (Redis) every few seconds; the web side
reads it for System Health and the modules panel. This also lets the web
process show module status without building its own copy of the full matcher
(gravity index + adblock engine).
"""
import logging
import os
import threading
import time
from collections import deque

logger = logging.getLogger('dns_proxy')

CACHE_KEY = 'dns_proxy_runtime_stats'
PUBLISH_INTERVAL = 10.0
STALE_AFTER = 60

_started_at = time.time()
_queries_total = 0
_qps_samples: deque = deque(maxlen=7)  # (monotonic, queries_total) over ~60s


def count_query():
    """Called once per resolved query. A plain += is approximate under heavy
    thread contention, which is fine for a rate display and costs nothing."""
    global _queries_total
    _queries_total += 1


def _has_uvloop() -> bool:
    from dns_proxy import server
    return server.uvloop is not None


def _rss_mb() -> float | None:
    try:
        with open('/proc/self/statm') as f:
            pages = int(f.read().split()[1])
        return round(pages * os.sysconf('SC_PAGE_SIZE') / 1048576, 1)
    except Exception:
        return None


def snapshot(matcher=None) -> dict:
    from dns_proxy import cache, dns_logger, forwarder, presence, proxy

    now_mono = time.monotonic()
    _qps_samples.append((now_mono, _queries_total))
    qps = 0.0
    if len(_qps_samples) >= 2:
        (t0, q0), (t1, q1) = _qps_samples[0], _qps_samples[-1]
        if t1 > t0:
            qps = round((q1 - q0) / (t1 - t0), 2)

    clients = presence.active()
    if getattr(matcher, 'anonymize_client_ip_enabled', False):
        clients = presence.masked(clients, proxy._anonymized_ip_cached)

    data = {
        'published_at': time.time(),
        'started_at': _started_at,
        'uptime_seconds': int(time.time() - _started_at),
        'pid': os.getpid(),
        'rss_mb': _rss_mb(),
        'threads': threading.active_count(),
        'queries_total': _queries_total,
        'queries_per_second': qps,
        'upstream_timeouts': forwarder.upstream_timeouts,
        'cache': cache.get_cache().stats(),
        'prefetch': dict(proxy.prefetch_stats),
        'log_queue_depth': dns_logger._queue.qsize(),
        'live_feed_queue_depth': proxy._broadcast_queue.qsize(),
        'live_feed': dict(proxy.broadcast_stats),
        'server': proxy.get_server().stats() if proxy.get_server() else {},
        'clients': clients,
        'event_loop': 'uvloop' if _has_uvloop() else 'asyncio',
    }
    if matcher is not None:
        try:
            data['gravity_domains'] = len(matcher.gravity)
            data['adblock_rules'] = getattr(matcher, 'adblock_rules_count', 0)
            data['modules_info'] = matcher.get_modules_info()
        except Exception as exc:
            logger.debug(f"runtime stats: matcher info failed: {exc}")
    return data


def publish(matcher=None):
    try:
        from django.core.cache import cache as django_cache
        django_cache.set(CACHE_KEY, snapshot(matcher), STALE_AFTER)
    except Exception as exc:
        logger.debug(f"runtime stats publish failed: {exc}")


def read() -> dict | None:
    """Latest snapshot from the proxy, or None if it isn't publishing."""
    try:
        from django.core.cache import cache as django_cache
        data = django_cache.get(CACHE_KEY)
    except Exception:
        return None
    if not data or time.time() - data.get('published_at', 0) > STALE_AFTER:
        return None
    return data
