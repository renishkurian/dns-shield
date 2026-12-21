"""
Hourly self-checks that raise an alert when DNS Shield quietly stops doing its job.

Each problem alerts once when it starts and again every REPEAT_DAYS while it
lasts. State is kept in one SystemSetting row so restarts don't re-alert.
"""
import json
import logging
import shutil
import time
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

STATE_KEY = 'health_alert_state'
REPEAT_DAYS = 7
STALE_LIST_DAYS = 3
AI_FAILURES_IN_A_ROW = 3
MIN_FREE_DISK_PERCENT = 10
MIN_TIMEOUTS = 20
MAX_TIMEOUT_RATIO = 0.02


def _check_lists(state):
    from blocks.models import Adlist
    cutoff = timezone.now() - timedelta(days=STALE_LIST_DAYS)
    stale = [a.name for a in Adlist.objects.filter(enabled=True).order_by('name')
             if a.last_updated is None or a.last_updated < cutoff]
    if stale:
        return (f'{len(stale)} blocklist(s) have not updated for over {STALE_LIST_DAYS} days: '
                f'{", ".join(stale)}. See the Lists page for the error.')


def _check_ai(state):
    from dns.models import AIUsageLog
    since = timezone.now() - timedelta(days=7)
    rows = AIUsageLog.objects.filter(timestamp__gte=since).exclude(provider='').order_by('-id')
    main = list(rows.exclude(provider='fallback').values_list('status', flat=True)[:AI_FAILURES_IN_A_ROW])
    if len(main) < AI_FAILURES_IN_A_ROW or 'ok' in main:
        return None
    fallback = rows.filter(provider='fallback').values_list('status', flat=True).first()
    ending = 'The fallback AI is answering instead.' if fallback == 'ok' else 'AI features are not working.'
    return f'The main AI provider failed its last {AI_FAILURES_IN_A_ROW} requests. {ending}'


def _check_disk(state):
    usage = shutil.disk_usage(settings.BASE_DIR)
    percent = usage.free * 100 / usage.total
    if percent < MIN_FREE_DISK_PERCENT:
        return f'Disk space is low: {percent:.0f}% free ({usage.free / 1e9:.1f} GB).'


def _check_dns(state):
    from dns_proxy import runtime_stats
    stats = runtime_stats.read()
    if stats is None:
        return 'The DNS engine is not reporting. It may be stopped.'
    now = {'started_at': stats.get('started_at'), 'queries': stats.get('queries_total', 0),
           'timeouts': stats.get('upstream_timeouts', 0)}
    before = state.get('dns_counters') or {}
    state['dns_counters'] = now
    if before.get('started_at') != now['started_at']:
        before = {}   # the proxy restarted, so its counters began again at zero
    timeouts = now['timeouts'] - before.get('timeouts', 0)
    queries = now['queries'] - before.get('queries', 0)
    if timeouts >= MIN_TIMEOUTS and timeouts > queries * MAX_TIMEOUT_RATIO:
        return f'The upstream DNS server timed out {timeouts} times in {queries} recent queries.'


CHECKS = {'lists': _check_lists, 'ai': _check_ai, 'disk': _check_disk, 'dns': _check_dns}


def run_health_checks():
    from dns.alerts import send_event
    from dns.models import SystemSetting

    raw = SystemSetting.objects.filter(key=STATE_KEY).values_list('value', flat=True).first()
    try:
        state = json.loads(raw) if raw else {}
    except ValueError:
        state = {}
    alerted = state.setdefault('alerted', {})

    for name, check in CHECKS.items():
        try:
            message = check(state)
        except Exception:
            logger.exception('Health check %s failed', name)
            continue
        if not message:
            alerted.pop(name, None)
        elif time.time() - alerted.get(name, 0) >= REPEAT_DAYS * 86400:
            alerted[name] = time.time()
            send_event('system_health', message, {'check': name})

    SystemSetting.objects.update_or_create(
        key=STATE_KEY,
        defaults={'value': json.dumps(state), 'description': 'Health alerts already sent'},
    )
