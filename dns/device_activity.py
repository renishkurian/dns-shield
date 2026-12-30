"""Connected time and browsing summary per device, for the Network Map. Read from the query log."""
from collections import Counter
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from dns.domain_category import UNIDENTIFIED, is_public_domain, lookup
from dns.models import QueryLog

# A device is connected until it makes no lookup for this long. Same limit as ClientSerializer.is_active.
SESSION_GAP = timedelta(minutes=15)
BACKGROUND = {'ads', 'cdn'}   # loaded by other sites, not visited by a person


def _session_start(ip, now):
    start = prev = now
    rows = QueryLog.objects.filter(client_ip=ip).order_by('-timestamp').values_list('timestamp', flat=True)
    for ts in rows.iterator(chunk_size=500):
        if prev - ts > SESSION_GAP:
            break
        start = prev = ts
    return start


def sessions(now=None) -> dict:
    """{ip: when the current session began} for every device connected now."""
    now = now or timezone.now()
    ips = (QueryLog.objects.filter(timestamp__gte=now - SESSION_GAP, timestamp__lte=now)
           .order_by().values_list('client_ip', flat=True).distinct())
    return {ip: _session_start(ip, now) for ip in ips if ip != '::1' and not ip.startswith('127.')}


def _site(domain):
    """www.shop.co.uk → shop.co.uk"""
    from dns_proxy.matcher import extract_domain_parts
    _, base, suffix = extract_domain_parts(domain)
    return f'{base}.{suffix}' if base and suffix else domain


def _recent(qs, limit=40):
    """Latest lookups. A, AAAA and HTTPS lookups of one name in a row become one line."""
    lines = []
    for r in qs.order_by('-timestamp').values('timestamp', 'domain', 'status')[:limit * 5]:
        blocked = r['status'].startswith('blocked')
        last = lines[-1] if lines else None
        if last and (last['domain'], last['blocked']) == (r['domain'], blocked):
            last['count'] += 1
            continue
        if len(lines) == limit:
            break
        lines.append({'timestamp': r['timestamp'], 'domain': r['domain'], 'blocked': blocked, 'count': 1})
    return lines


def activity(ip, since) -> dict:
    qs = QueryLog.objects.filter(client_ip=ip, timestamp__gte=since)
    rows = list(qs.order_by().values('domain').annotate(
        count=Count('id'), blocked=Count('id', filter=Q(status__startswith='blocked'))))
    known = lookup(r['domain'] for r in rows)

    categories, sites, site_categories = Counter(), Counter(), {}
    for r in rows:
        category = known.get(r['domain'], {}).get('category') or UNIDENTIFIED
        categories[category] += r['count']
        allowed = r['count'] - r['blocked']
        if allowed and category not in BACKGROUND and is_public_domain(r['domain']):
            site = _site(r['domain'])
            sites[site] += allowed
            site_categories.setdefault(site, Counter())[category] += allowed
    return {
        'total': sum(r['count'] for r in rows),
        'blocked': sum(r['blocked'] for r in rows),
        'categories': [{'category': c, 'count': n} for c, n in categories.most_common()],
        'sites': [{'site': s, 'count': n, 'category': site_categories[s].most_common(1)[0][0]}
                  for s, n in sites.most_common(8)],
        'recent': _recent(qs),
    }
