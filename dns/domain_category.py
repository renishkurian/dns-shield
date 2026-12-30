"""Website category + safety score per DNS name, shared by the Query Log and AI Report."""
from __future__ import annotations

from dns.domain_trust import normalize_domain

CATEGORIES = (
    'movies', 'streaming', 'news', 'adult', 'ads', 'shopping', 'electronics', 'social',
    'gaming', 'tech', 'cdn', 'mail', 'education', 'finance', 'search',
    'cloud', 'iot', 'other',
)
BATCH_SIZE = 40  # domains per AI call

# Anyone can publish under these, so the parent says nothing about the subdomain.
SHARED_HOSTS = {
    'github.io', 'gitlab.io', 'blogspot.com', 'wordpress.com', 'pages.dev', 'workers.dev',
    'vercel.app', 'netlify.app', 'web.app', 'firebaseapp.com', 'herokuapp.com', 'duckdns.org',
}
_LOCAL_SUFFIXES = ('.local', '.lan', '.home', '.internal', '.localdomain', '.arpa', '.test')


def is_public_domain(domain: str) -> bool:
    """False for LAN names and reverse lookups: nothing to classify, and not for an AI provider."""
    return '.' in domain and not domain.endswith(_LOCAL_SUFFIXES)


def clean_score(value) -> int | None:
    try:
        return max(0, min(100, int(value)))
    except (TypeError, ValueError, OverflowError):
        return None


def _parents(domain: str) -> list[str]:
    """a.b.example.com → b.example.com, example.com (nearest first)."""
    parts = domain.split('.')
    out = []
    for i in range(1, len(parts) - 1):
        parent = '.'.join(parts[i:])
        if parent in SHARED_HOSTS:
            break
        out.append(parent)
    return out


def site_of(domain: str) -> str:
    """The shortest parent whose category also counts for this name: a.b.shop.co.uk → shop.co.uk"""
    from dns_proxy.matcher import extract_domain_parts
    _, base, suffix = extract_domain_parts(domain)
    site = f'{base}.{suffix}' if base and suffix else domain
    return next((p for p in reversed(_parents(domain)) if p == site or p.endswith('.' + site)), domain)


def _fetch(model, names) -> dict:
    names = list(names)
    rows = {}
    for i in range(0, len(names), 500):
        rows.update((r.domain, r) for r in model.objects.filter(domain__in=names[i:i + 500]))
    return rows


def lookup(domains) -> dict:
    """
    {domain as given: {category, score, confidence, matched}} for names already known.
    A subdomain without its own row uses its nearest known parent's category. The score
    is never inherited: a safe parent does not make every subdomain safe.
    """
    from dns.models import DomainCategory, DomainTrust

    names = {raw: normalize_domain(raw) for raw in domains if isinstance(raw, str)}
    exact = {n for n in names.values() if n}
    cats = _fetch(DomainCategory, exact | {p for n in exact for p in _parents(n)})
    trust = _fetch(DomainTrust, exact)

    out = {}
    for raw, name in names.items():
        own = cats.get(name)
        row = own or next((cats[p] for p in _parents(name) if p in cats), None)
        judged = trust.get(name)
        score = judged.trust_score if judged else (own.score if own else None)
        if row is None and score is None:
            continue
        out[raw] = {
            'category': row.category if row else None,
            'score': score,
            'confidence': row.confidence if row else '',
            'matched': row.domain if row else name,
        }
    return out


def classify(domains, user=None, feature='ai_report') -> tuple[list[dict], str]:
    """Ask the AI for category + score, save them, and return (items, summary)."""
    from dns.ai_service import ask_ai
    from dns.models import DomainCategory

    system_prompt = (
        'You are a web content classifier for DNS browsing reports. '
        'For each DNS domain, reverse it to the most likely website URL and site name, '
        'then tag it with exactly one content category and a safety score. '
        f'Allowed categories: {", ".join(CATEGORIES)}. '
        'Use ads for ad/tracker/analytics domains, cdn for CDNs, cloud for cloud APIs, '
        'adult for pornography, movies for film sites, streaming for video platforms, '
        'shopping for general e-commerce, electronics for gadget and device makers or stores, '
        'tech for software and developer sites, news for news/media, social for social networks. '
        'score is an integer 0-100 for how safe the domain is: 100 = well known and safe, '
        '50 = unsure, 0 = malicious. Judge safety only, not the content category. '
        'Return ONLY raw JSON (no markdown) with keys: '
        'summary (short sentence), items (array of objects with '
        'domain, url, site_name, category, score, confidence as high|medium|low).'
    )
    user_prompt = (
        f'Classify these {len(domains)} unique DNS domains from a home network query log:\n'
        + '\n'.join(f'{i + 1}. {d}' for i, d in enumerate(domains))
    )
    data = ask_ai(
        system_prompt, user_prompt, user=user, feature=feature,
        query=f'{len(domains)} domains', json_kind=dict,
    )
    raw_items = data.get('items')
    if not isinstance(raw_items, list):
        raise ValueError('AI response missing items array')

    wanted = {normalize_domain(d) for d in domains}
    items = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        d = normalize_domain(str(raw.get('domain') or ''))
        if d not in wanted:   # invented or repeated by the AI
            continue
        wanted.discard(d)
        cat = str(raw.get('category') or 'other').strip().lower()
        item = {
            'domain': d,
            'url': (str(raw.get('url') or '').strip() or f'https://{d}')[:512],
            'site_name': (str(raw.get('site_name') or '').strip() or d)[:255],
            'category': cat if cat in CATEGORIES else 'other',
            'score': clean_score(raw.get('score')),
            'confidence': (str(raw.get('confidence') or '').strip().lower() or 'medium')[:16],
            'source': 'ai',
        }
        DomainCategory.objects.update_or_create(
            domain=d, defaults={k: v for k, v in item.items() if k != 'domain'},
        )
        items.append(item)
    return items, str(data.get('summary') or '').strip()


UNIDENTIFIED = 'none'  # filter value for names without a category


def _logged_domains() -> list[str]:
    """Every distinct name in the query log. Jumps through the domain index, not over all rows."""
    from django.db import connection
    from dns.models import QueryLog

    table = connection.ops.quote_name(QueryLog._meta.db_table)
    with connection.cursor() as cur:
        cur.execute(
            f'WITH RECURSIVE names(n) AS (SELECT MIN(domain) FROM {table} UNION ALL '
            f'SELECT (SELECT MIN(domain) FROM {table} WHERE domain > names.n) '
            'FROM names WHERE names.n IS NOT NULL) SELECT n FROM names WHERE n IS NOT NULL'
        )
        return [row[0] for row in cur.fetchall()]


def filter_by_category(qs, category: str):
    """Limit QueryLog rows to one category, matching what the Category column shows."""
    logged = _logged_domains()
    known = lookup(logged)
    wanted = None if category == UNIDENTIFIED else category
    return qs.filter(domain__in=[
        d for d in logged if (known.get(d, {}).get('category') or None) == wanted
    ])


def count_by_category(qs, blocked_statuses) -> list[dict]:
    """[{category, count, blocked}], most lookups first. Same categories as filter_by_category."""
    from django.db.models import Count, Q

    rows = list(qs.order_by().values('domain').annotate(
        count=Count('id'), blocked=Count('id', filter=Q(status__in=blocked_statuses)),
    ))
    known = lookup(r['domain'] for r in rows)
    totals = {}
    for r in rows:
        name = known.get(r['domain'], {}).get('category') or UNIDENTIFIED
        total = totals.setdefault(name, {'category': name, 'count': 0, 'blocked': 0})
        total['count'] += r['count']
        total['blocked'] += r['blocked']
    return sorted(totals.values(), key=lambda t: (-t['count'], t['category']))


AUTO_KEY = 'ai_auto_categories'
IDENTIFY_LOCK = 'query_category_identify'   # shared with the Identify button
AUTO_PAUSE = 'category_auto_pause'
PAUSE_AFTER_FAILURE = 3600
SKIP_UNANSWERED = 7 * 86400


def identify_pending() -> int:
    """
    Ask the AI about one batch of the most used sites without a category, if that is switched on.
    Only site names are sent (shop.com, not user1.cdn.shop.com), never devices or addresses.
    """
    from collections import Counter

    from django.core.cache import cache
    from django.db.models import Count
    from dns.ai_service import get_ai_config
    from dns.models import QueryLog, SystemSetting

    if not SystemSetting.objects.filter(key=AUTO_KEY, value='true').exists():
        return 0
    enabled, provider, _, _ = get_ai_config()
    if not enabled or not provider or cache.get(AUTO_PAUSE):
        return 0

    rows = list(QueryLog.objects.order_by().values_list('domain').annotate(n=Count('id')))
    known = lookup(d for d, _ in rows)
    sites = Counter()
    for domain, n in rows:
        name = normalize_domain(domain)
        if name and is_public_domain(name) and not known.get(domain, {}).get('category'):
            sites[site_of(name)] += n
    skip = cache.get_many([f'category_skip:{s}' for s in sites])
    todo = [s for s, _ in sites.most_common() if f'category_skip:{s}' not in skip][:BATCH_SIZE]
    if not todo or not cache.add(IDENTIFY_LOCK, '1', timeout=300):
        return 0
    try:
        items, _ = classify(todo, feature='query_category')
    except Exception:
        cache.set(AUTO_PAUSE, '1', PAUSE_AFTER_FAILURE)
        raise
    finally:
        cache.delete(IDENTIFY_LOCK)
    # A name the AI leaves out must not hold up the queue.
    answered = {i['domain'] for i in items}
    cache.set_many({f'category_skip:{s}': '1' for s in todo if s not in answered}, SKIP_UNANSWERED)
    return len(items)
