"""
Which devices are using DNS Shield right now.

The proxy notes each client's latest lookup in memory (one dict write per
query). The list goes out with runtime_stats, so the web UI reads it from Redis
without scanning the query log, and is copied to Client.last_seen every few
minutes so the device pages know who is really online.
"""
import logging
import time

logger = logging.getLogger('dns_proxy')

ACTIVE_WINDOW = 300        # seconds since the last lookup that still count as "now"
SAVE_INTERVAL = 300.0      # how often last_seen is written; must stay below the 15 min online window
NEW_DEVICE_WINDOW = 600    # a device with no older lookups than this is shown as new
MAX_TRACKED = 2000         # spoofed UDP sources must not grow this without limit

_seen: dict[str, list] = {}   # ip -> [last plain lookup, last DNS-over-TLS lookup]
_tls_open: dict[str, int] = {}


def mark(ip: str, secure: bool = False):
    entry = _seen.get(ip)
    if entry is None:
        if len(_seen) >= MAX_TRACKED:
            return
        entry = _seen.setdefault(ip, [0.0, 0.0])
    entry[1 if secure else 0] = time.time()


def tls_opened(ip: str):
    _tls_open[ip] = _tls_open.get(ip, 0) + 1


def tls_closed(ip: str):
    left = _tls_open.get(ip, 0) - 1
    if left > 0:
        _tls_open[ip] = left
    else:
        _tls_open.pop(ip, None)


def _is_loopback(ip: str) -> bool:
    return ip.startswith('127.') or ip == '::1'


def active(now: float | None = None) -> list[dict]:
    """Devices seen within ACTIVE_WINDOW, newest lookup first. Forgets older ones."""
    now = time.time() if now is None else now
    tls_open = _tls_open.copy()
    devices = []
    for ip, (plain, secure) in _seen.copy().items():
        last = max(plain, secure)
        if now - last > ACTIVE_WINDOW:
            _seen.pop(ip, None)
            continue
        if _is_loopback(ip):
            continue
        connections = tls_open.get(ip, 0)
        devices.append({
            'ip': ip,
            'last_query': last,
            'private_dns': connections > 0 or secure > plain,
            'connections': connections,
        })
    devices.sort(key=lambda d: d['last_query'], reverse=True)
    return devices


def masked(devices: list[dict], anonymize) -> list[dict]:
    """Merge devices whose addresses become the same once anonymized."""
    merged = {}
    for d in devices:
        ip = anonymize(d['ip'])
        kept = merged.setdefault(ip, {**d, 'ip': ip, 'connections': 0, 'private_dns': False})
        kept['connections'] += d['connections']
        kept['private_dns'] = kept['private_dns'] or d['private_dns']
    return list(merged.values())


def save_last_seen():
    """Copy the latest lookup times to the known clients."""
    try:
        from datetime import datetime, timezone
        from django.db import transaction
        from dns.models import Client
        latest = {d['ip']: d['last_query'] for d in active()}
        with transaction.atomic():
            for ip in Client.objects.filter(ip__in=list(latest)).values_list('ip', flat=True):
                Client.objects.filter(ip=ip).update(
                    last_seen=datetime.fromtimestamp(latest[ip], tz=timezone.utc))
    except Exception as exc:
        logger.warning(f"presence: could not save last_seen: {exc}")
