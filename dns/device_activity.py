"""Connected time and browsing summary per device, for the Network Map. Read from the query log."""
from collections import Counter
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from dns.domain_category import UNIDENTIFIED, is_public_domain, lookup, site_of
from dns.models import QueryLog

# A device is connected until it makes no lookup for this long. Same limit as ClientSerializer.is_active.
SESSION_GAP = timedelta(minutes=15)
BACKGROUND = {'ads', 'cdn'}   # loaded by other sites, not visited by a person
PAGE_LOAD = timedelta(seconds=10)      # lookups this soon after a site was opened belong to it
SAME_VISIT = timedelta(minutes=30)     # the site seen again within this time is still the same visit
MAX_BUSY_SLOTS = 30                    # a name looked up in more 10-minute slots a day is a background service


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


def visits(ip, since, limit=200) -> list[dict]:
    """
    Best guess at the websites a person opened, newest first. DNS shows only names, so a visit
    is a site's front door (site.com, www.site.com or m.site.com) looked up outside another page load.
    """
    rows = list(QueryLog.objects.filter(client_ip=ip, timestamp__gte=since).order_by('timestamp')
                .values_list('timestamp', 'domain', 'status'))
    names = {domain for _, domain, _ in rows}
    sites = {d: site_of(d) for d in names}
    known = lookup(names | set(sites.values()))
    doors = {
        d for d, site in sites.items()
        if d in (site, f'www.{site}', f'm.{site}') and is_public_domain(d)
        and not {known.get(n, {}).get('category') for n in (d, site)} & (BACKGROUND | {'cloud', 'iot'})
    }
    slots = {}
    for ts, domain, _ in rows:
        if domain in doors:
            slots.setdefault((domain, ts.date()), set()).add(int(ts.timestamp() // 600))

    found, latest = [], {}   # latest: site → its newest visit
    for ts, domain, status in rows:
        blocked = status.startswith('blocked')
        current = found[-1] if found else None
        if current and ts - current['start'] <= PAGE_LOAD:
            if sites[domain] != current['site']:
                current['blocked' if blocked else 'loaded'].add(domain)
            continue
        if blocked or domain not in doors or len(slots[domain, ts.date()]) > MAX_BUSY_SLOTS:
            continue
        site = sites[domain]
        previous = latest.get(site)
        if previous and ts - previous['seen'] <= SAME_VISIT:
            previous['seen'] = ts
            continue
        latest[site] = {'site': site, 'start': ts, 'seen': ts, 'loaded': set(), 'blocked': set()}
        found.append(latest[site])
    return [{
        'site': v['site'], 'start': v['start'], 'blocked': len(v['blocked']),
        'loaded': len(v['loaded'] | v['blocked']),
        'category': known.get(v['site'], {}).get('category'),
    } for v in reversed(found[-limit:])]
