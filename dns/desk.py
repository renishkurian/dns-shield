"""
State of each DNS Shield module, for the command desk on the dashboard.

Every module gets a state and one short line of real numbers:
  ok    working
  warn  working, but something needs attention
  down  should be working and is not
  off   switched off or not set up
"""
import json
import subprocess
from datetime import timedelta

from django.db.models import Count, Q, Sum
from django.utils import timezone

from dns.health_alerts import MAX_TIMEOUT_RATIO, MIN_TIMEOUTS, STALE_LIST_DAYS, STATE_KEY

GUARDS = ('dga_protection_enabled', 'cname_uncloaking_enabled', 'rebinding_protection_enabled',
          'https_ech_protection_enabled', 'rate_limiting_enabled')
HEALTH_NAMES = {'lists': 'old blocklists', 'ai': 'AI failing', 'disk': 'low disk space', 'dns': 'slow upstream'}
NO_DATA = ('down', 'no data from the DNS engine')


def _plural(n, word):
    return f'{n:,} {word}' + ('' if n == 1 else 's')


def _uptime(seconds):
    if seconds < 3600:
        return f'{seconds // 60}m'
    if seconds < 86400:
        return f'{seconds // 3600}h {seconds % 3600 // 60}m'
    return f'{seconds // 86400}d {seconds % 86400 // 3600}h'


def _engine(live):
    if not live:
        return NO_DATA
    from dns.shield import is_shield_active
    if not is_shield_active():
        return 'warn', 'answering · blocking is paused'
    return 'ok', f"{live['queries_per_second']:.1f} lookups/s · up {_uptime(live['uptime_seconds'])}"


def _lists(live):
    from blocks.models import Adlist
    from dns.models import SystemSetting
    cutoff = timezone.now() - timedelta(days=STALE_LIST_DAYS)
    n = Adlist.objects.filter(enabled=True).aggregate(
        total=Count('id'), domains=Sum('domain_count'),
        old=Count('id', filter=Q(last_updated=None) | Q(last_updated__lt=cutoff)))
    if not n['total']:
        return 'off', 'no lists switched on'
    if n['old']:
        return 'warn', f"{n['old']} of {_plural(n['total'], 'list')} out of date"
    unique = SystemSetting.objects.filter(key='gravity_unique_count').values_list('value', flat=True).first()
    domains = int(unique) if (unique or '').isdigit() else (n['domains'] or 0)
    return 'ok', f"{_plural(domains, 'domain')} · {_plural(n['total'], 'list')}"


def _rules(live):
    from blocks.models import BlockedDomain, Pattern
    domains = BlockedDomain.objects.filter(enabled=True).count()
    patterns = Pattern.objects.filter(enabled=True).count()
    if not domains + patterns:
        return 'off', 'no rules yet'
    return 'ok', f"{_plural(domains, 'domain')} · {_plural(patterns, 'pattern')}"


def _adblock(live):
    if not live:
        return NO_DATA
    info = live.get('modules_info') or {}
    if not info.get('adblock_engine_enabled'):
        return 'off', 'switched off'
    if not info.get('adblock_active'):
        return 'off', 'no rules loaded'
    return 'ok', f"{_plural(info.get('adblock_rules_count', 0), 'rule')} loaded"


def _guard(live):
    if not live:
        return NO_DATA
    info = live.get('modules_info') or {}
    on = sum(bool(info.get(g)) for g in GUARDS)
    if not on:
        return 'off', 'all checks switched off'
    return ('ok' if on == len(GUARDS) else 'warn'), f'{on} of {len(GUARDS)} checks on'


def _ai(live):
    from dns.ai_service import GATEWAY_PROVIDER, get_ai_config, get_ai_fallback_config
    from dns.models import AIUsageLog
    enabled, provider, _, _ = get_ai_config()
    if not enabled or not provider:
        return 'off', 'switched off'
    rows = AIUsageLog.objects.filter(timestamp__gte=timezone.now() - timedelta(days=7)).exclude(provider='')
    last = rows.order_by('-id').values_list('provider', 'status').first()
    if provider == GATEWAY_PROVIDER:
        rows = rows.filter(provider=GATEWAY_PROVIDER)   # older rows are about the previous AI
        failing = rows.order_by('-id').values_list('status', flat=True).first() not in (None, 'ok')
        return ('down', 'OmniRoute not answering') if failing else ('ok', 'using OmniRoute')
    fallback = 'fallback ready' if get_ai_fallback_config() else 'no fallback'
    if last is None:
        return 'ok', f'ready · {fallback}'
    if last[1] != 'ok':
        return 'down', 'main AI and fallback both failing' if last[0] == 'fallback' else 'main AI failing · no fallback'
    if last[0] == 'fallback':
        return 'warn', 'main AI failing · fallback answering'
    return 'ok', f'answering · {fallback}'


def _resolver(live):
    if not live:
        return NO_DATA
    try:
        active = subprocess.run(['systemctl', 'is-active', 'unbound'],
                                capture_output=True, text=True, timeout=2).stdout.strip() == 'active'
    except Exception:
        active = False
    if not active:
        return 'down', 'Unbound is not running'
    timeouts = live.get('upstream_timeouts', 0)
    many = timeouts >= MIN_TIMEOUTS and timeouts > live.get('queries_total', 0) * MAX_TIMEOUT_RATIO
    return ('warn' if many else 'ok'), f"Unbound · {_plural(timeouts, 'timeout')}"


def _cache(live):
    if not live:
        return NO_DATA
    c = live['cache']
    return 'ok', f"{c['hit_ratio']:.0f}% answered from memory · {_plural(c['size'], 'name')}"


def _devices(live):
    if not live or 'clients' not in live:
        return NO_DATA
    from dns.models import Client
    blocked = Client.objects.filter(is_blocked=True).count()
    return 'ok', f"{len(live['clients'])} online" + (f' · {blocked} blocked' if blocked else '')


def _private_dns(live):
    from dns.models import PrivateDnsName
    names = PrivateDnsName.objects.count()
    online = sum(bool(c.get('private_dns')) for c in (live or {}).get('clients', []))
    if not names and not online:
        return 'off', 'no phones set up'
    return 'ok', f"{_plural(names, 'phone')} set up · {online} online"


def _family(live):
    from dns.models import SafeSearch, ScheduledRule
    engines = SafeSearch.objects.filter(enabled=True).count()
    schedules = ScheduledRule.objects.filter(enabled=True).count()
    if not engines + schedules:
        return 'off', 'not set up'
    return 'ok', f"{engines} safe search · {_plural(schedules, 'schedule')}"


def _health(live):
    from dns.models import SystemSetting
    raw = SystemSetting.objects.filter(key=STATE_KEY).values_list('value', flat=True).first()
    if not raw:
        return 'off', 'first hourly check has not run'
    problems = [HEALTH_NAMES.get(k, k) for k in json.loads(raw).get('alerted') or {}]
    if problems:
        return 'warn', ' · '.join(problems)
    return 'ok', 'no problems in the last check'


MODULES = {
    'engine': _engine, 'lists': _lists, 'rules': _rules, 'adblock': _adblock, 'guard': _guard, 'ai': _ai,
    'resolver': _resolver, 'cache': _cache, 'devices': _devices, 'private_dns': _private_dns,
    'family': _family, 'health': _health,
}


def modules():
    from dns_proxy import runtime_stats
    live = runtime_stats.read()
    out = []
    for key, check in MODULES.items():
        try:
            state, detail = check(live)
        except Exception:
            state, detail = 'down', 'status check failed'
        out.append({'id': key, 'state': state, 'detail': detail})
    return out


def last_ai_run():
    """The newest AI attempt, so the desk can show when the AI has just worked."""
    from dns.models import AIUsageLog
    row = AIUsageLog.objects.exclude(provider='').order_by('-id').first()
    if row is None:
        return None
    return {'id': row.id, 'feature': row.feature, 'ok': row.status == 'ok', 'fallback': row.provider == 'fallback'}
