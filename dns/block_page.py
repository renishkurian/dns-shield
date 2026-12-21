"""
Block page shown when Block Response Mode is `block_page`.

Blocked names resolve to this host; nginx's catch-all server forwards those
requests here with the original Host in X-Blocked-Host. The page explains why
the site was blocked and — if allowed in Settings → DNS — offers "Proceed
anyway", which creates a TemporaryAllow for that one device and domain. The
DNS proxy picks it up within a few seconds.
"""
import ipaddress
import logging
from datetime import timedelta

from django.core import signing
from django.http import HttpResponse, HttpResponseNotAllowed
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

logger = logging.getLogger('dns_proxy')

SIGNING_SALT = 'dns-shield.block-page'
TOKEN_MAX_AGE = 30 * 60
BLOCKED_STATUSES = ('blocked_pattern', 'blocked_domain', 'blocked_list', 'blocked_ai', 'blocked_client')

STATUS_LABELS = {
    'blocked_list': 'a block list',
    'blocked_domain': 'a domain block rule',
    'blocked_pattern': 'a pattern rule',
    'blocked_ai': 'suspicious-domain detection',
    'blocked_client': 'a device restriction',
}


def _setting(key: str, default: str) -> str:
    from dns.models import SystemSetting
    try:
        return SystemSetting.objects.get(key=key).value.strip()
    except SystemSetting.DoesNotExist:
        return default


def proceed_allowed() -> bool:
    return _setting('block_page_allow_proceed', 'true').lower() != 'false'


def proceed_minutes() -> int:
    try:
        return max(1, min(1440, int(_setting('block_page_proceed_minutes', '60'))))
    except ValueError:
        return 60


def _clean_host(raw: str) -> str:
    host = (raw or '').strip().lower().rstrip('.')
    if host.startswith('['):           # [v6]:port
        return host[1:host.find(']')] if ']' in host else ''
    if host.count(':') == 1:
        host = host.split(':', 1)[0]
    return host[:253]


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _client_ip(request) -> str:
    """The browser's address. X-Real-IP is only trusted from nginx on this host —
    daphne listens on the LAN too, and the header would be trivially forged."""
    remote = request.META.get('REMOTE_ADDR', '')
    if remote in ('127.0.0.1', '::1'):
        return request.META.get('HTTP_X_REAL_IP', '').strip() or remote
    return remote


def _parents(host: str):
    labels = host.split('.')
    return ['.'.join(labels[i:]) for i in range(len(labels) - 1)] or [host]


def block_reason(host: str, client_ip: str) -> dict:
    """Best-effort explanation from the query log and gravity lists."""
    from blocks.models import GravityDomain
    from dns.models import QueryLog

    info = {'summary': 'DNS Shield', 'rule': '', 'lists': []}
    since = timezone.now() - timedelta(minutes=15)
    row = (QueryLog.objects
           .filter(domain=host, client_ip=client_ip, status__in=BLOCKED_STATUSES, timestamp__gte=since)
           .order_by('-timestamp').values('status', 'matched_rule').first())
    if row:
        info['summary'] = STATUS_LABELS.get(row['status'], 'DNS Shield')
        info['rule'] = row['matched_rule'] or ''
        status = row['status']
    else:
        status = None
    if status in (None, 'blocked_list'):
        names = sorted(set(GravityDomain.objects.filter(domain__in=_parents(host))
                           .values_list('adlist__name', flat=True)))
        info['lists'] = names
        if names and not row:
            info['summary'] = 'a block list'
    return info


def _active_allow(host: str, client_ip: str):
    from blocks.models import TemporaryAllow
    return (TemporaryAllow.objects
            .filter(client_ip=client_ip, domain__in=_parents(host) + [host], expires_at__gt=timezone.now())
            .order_by('-expires_at').first())


def _back_url(request, host: str) -> str:
    uri = request.META.get('HTTP_X_ORIGINAL_URI', '/') or '/'
    if not uri.startswith('/'):
        uri = '/'
    return f'http://{host}{uri}'


@csrf_exempt
def block_page_view(request):
    if request.method not in ('GET', 'HEAD', 'POST'):
        return HttpResponseNotAllowed(['GET', 'POST'])

    host = _clean_host(request.META.get('HTTP_X_BLOCKED_HOST') or request.get_host())
    client_ip = _client_ip(request)
    ctx = {'host': host, 'client_ip': client_ip, 'minutes': proceed_minutes()}

    if not host or _is_ip(host):
        ctx['state'] = 'info'
        return _render(request, ctx, status=200)

    if request.method == 'POST':
        if 'token' not in request.POST:
            # An app posting to a blocked site, not our "Proceed anyway" form.
            return HttpResponse(status=204)
        return _proceed(request, host, client_ip, ctx)

    allow = _active_allow(host, client_ip)
    if allow:
        # Already allowed — the browser is still using its cached block-page
        # address. Keep retrying until its DNS cache lets go.
        ctx.update(state='waiting', target=_back_url(request, host), expires_at=allow.expires_at)
        return _render(request, ctx)

    ctx['reason'] = block_reason(host, client_ip)
    ctx['state'] = 'blocked'
    ctx['can_proceed'] = proceed_allowed()
    if ctx['can_proceed']:
        ctx['token'] = signing.dumps({'h': host, 'ip': client_ip}, salt=SIGNING_SALT)
        ctx['uri'] = request.META.get('HTTP_X_ORIGINAL_URI', '/')
    return _render(request, ctx)


def _proceed(request, host, client_ip, ctx):
    from blocks.models import TemporaryAllow

    if not proceed_allowed():
        ctx.update(state='blocked', can_proceed=False, reason=block_reason(host, client_ip))
        return _render(request, ctx, status=403)
    try:
        data = signing.loads(request.POST.get('token', ''), salt=SIGNING_SALT, max_age=TOKEN_MAX_AGE)
    except signing.BadSignature:
        data = None
    if not data or data.get('h') != host or data.get('ip') != client_ip:
        ctx.update(state='expired')
        return _render(request, ctx, status=400)

    minutes = proceed_minutes()
    now = timezone.now()
    reason = block_reason(host, client_ip)
    why = reason['rule'] or ', '.join(reason['lists']) or reason['summary']
    TemporaryAllow.objects.filter(client_ip=client_ip, domain=host).delete()
    TemporaryAllow.objects.filter(expires_at__lt=now - timedelta(days=1)).delete()
    allow = TemporaryAllow.objects.create(client_ip=client_ip, domain=host,
                                          expires_at=now + timedelta(minutes=minutes), reason=why[:255])
    logger.info(f"Block page: {client_ip} proceeded to {host} for {minutes} min ({why})")

    uri = request.POST.get('uri', '/')
    if not uri.startswith('/'):
        uri = '/'
    ctx.update(state='waiting', target=f'http://{host}{uri}', expires_at=allow.expires_at, just_allowed=True)
    return _render(request, ctx)


def _render(request, ctx, status=200):
    resp = render(request, 'block_page.html', ctx, status=status)
    resp['Cache-Control'] = 'no-store'
    resp['X-Robots-Tag'] = 'noindex'
    return resp
