"""
Gravity update system — replaces Pi-hole gravity.
Fetches adlists, parses domains, bulk-inserts to GravityDomain,
and broadcasts progress to admin WebSocket clients.
"""
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx
from asgiref.sync import sync_to_async
from channels.layers import get_channel_layer

logger = logging.getLogger(__name__)

_gravity_running = False

# A download smaller than this share of the current list is treated as broken.
MIN_SIZE_RATIO = 0.2


def _filters_dir() -> Path:
    from django.conf import settings as dj_settings
    d = Path(dj_settings.BASE_DIR) / 'gravity_filters'
    d.mkdir(parents=True, exist_ok=True)
    return d


_EXCEPTION_HOST = re.compile(r'^@@\|\|([a-z0-9.-]+)\^', re.IGNORECASE)


def special_rules(text: str) -> list:
    """
    The ABP rules parse_list() cannot express: @@ exceptions, $modifiers, regexes.

    Only these go to the native adblock engine. Feeding it whole lists cost over
    1 GB of memory and many seconds per rule reload, to repeat what the gravity
    index already does. The engine only reports an exception when a block rule
    matches too, so each exception is paired with one.
    """
    rules = []
    lines = [line.strip() for line in text.splitlines()]
    if not any(line.startswith(('||', '@@')) for line in lines):
        return rules  # hosts or plain-domain list
    for line in lines:
        if not line or line[0] in '!#[' or '##' in line or '#@#' in line or '#?#' in line:
            continue
        if line.startswith('||') and line.endswith('^') and '/' not in line:
            continue
        if ' ' in line or parse_list(line):
            continue
        rules.append(line)
        exception = _EXCEPTION_HOST.match(line)
        if exception:
            rules.append(f'||{exception.group(1)}^')
    return rules


def _save_adlist_filter_file(adlist_id: int, raw_text: str):
    """Write a list's special rules where dns_proxy.matcher.reload() looks for them."""
    path = _filters_dir() / f'adlist_{adlist_id}.txt'
    rules = special_rules(raw_text)
    if rules:
        path.write_text('\n'.join(rules))
    else:
        path.unlink(missing_ok=True)


def _save_domains(adlist, domains: set):
    """
    Make the stored domains match `domains`, writing only the differences.
    Raises ValueError, changing nothing, if the download looks broken.
    """
    from blocks.models import GravityDomain
    from django.db import transaction
    from django.utils import timezone as dj_timezone

    rows = GravityDomain.objects.filter(adlist=adlist)
    current = set(rows.values_list('domain', flat=True).iterator(chunk_size=20000))
    if not domains:
        raise ValueError('No domains found in the download; kept the current list.')
    if len(current) >= 1000 and len(domains) < len(current) * MIN_SIZE_RATIO:
        raise ValueError(
            f'The download has only {len(domains):,} domains, down from {len(current):,}; '
            'kept the current list.'
        )
    removed = list(current - domains)
    added = domains - current
    # One transaction per list: readers never see it half-updated.
    with transaction.atomic():
        for i in range(0, len(removed), 500):
            rows.filter(domain__in=removed[i:i + 500]).delete()
        GravityDomain.objects.bulk_create(
            (GravityDomain(domain=d, adlist=adlist) for d in added),
            batch_size=10000,
            ignore_conflicts=True,
        )
        adlist.domain_count = len(domains)
        adlist.last_updated = dj_timezone.now()
        adlist.last_error = ''
        adlist.save(update_fields=['domain_count', 'last_updated', 'last_error'])


def _prune_stale_filter_files(live_adlist_ids: set):
    """Remove filter files for adlists that were disabled or deleted since the
    last gravity run, so a disabled adlist's rules actually stop applying."""
    d = _filters_dir()
    for fpath in d.glob('adlist_*.txt'):
        try:
            adlist_id = int(fpath.stem.split('_', 1)[1])
        except (IndexError, ValueError):
            continue
        if adlist_id not in live_adlist_ids:
            try:
                fpath.unlink()
            except OSError:
                pass


async def broadcast(message: str, level: str = 'info'):
    """Send a message to all admin WebSocket clients watching the gravity update."""
    try:
        channel_layer = get_channel_layer()
        if channel_layer is None:
            return
        await channel_layer.group_send('gravity', {
            'type': 'gravity_output',
            'data': {
                'message': message,
                'level': level,
                'timestamp': datetime.now(timezone.utc).isoformat(),
            }
        })
    except Exception as exc:
        logger.warning(f"Gravity broadcast error: {exc}")


_PLAIN_DOMAIN = re.compile(r'^[\w.-]+$')


def parse_list(text: str) -> set:
    """Parse an adlist (hosts format, ABP, or plain domains)."""
    domains = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#') or line.startswith('!'):
            continue
        # Hosts format: 0.0.0.0 domain.com or 127.0.0.1 domain.com
        if line.startswith(('0.0.0.0 ', '127.0.0.1 ')):
            parts = line.split()
            if len(parts) >= 2 and parts[1] not in ('localhost', '0.0.0.0', '127.0.0.1', '::1'):
                domains.add(parts[1].lower())
        # ABP format: ||domain.com^
        elif line.startswith('||') and line.endswith('^'):
            d = line[2:-1].lower()
            if '/' not in d and d:
                domains.add(d)
        # Plain domain
        elif '.' in line and _PLAIN_DOMAIN.match(line):
            domains.add(line.lower())
    return domains


async def run_gravity_update():
    global _gravity_running
    if _gravity_running:
        await broadcast("Gravity update already running.", level='warning')
        return

    _gravity_running = True
    try:
        from blocks.models import Adlist, GravityDomain

        adlists = await sync_to_async(list)(Adlist.objects.filter(enabled=True))
        await broadcast(f"Starting gravity update for {len(adlists)} lists...", level='info')

        total_domains = 0
        for adlist in adlists:
            await broadcast(f"Fetching {adlist.name}: {adlist.url}")
            try:
                async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
                    r = await client.get(adlist.url)
                    r.raise_for_status()
                domains = parse_list(r.text)

                await broadcast(f"  Parsed {len(domains):,} domains from {adlist.name}")

                await sync_to_async(_save_domains)(adlist, domains)
                await sync_to_async(_save_adlist_filter_file)(adlist.id, r.text)
                total_domains += len(domains)
                await broadcast(f"  ✓ {adlist.name}: {len(domains):,} domains", level='success')

            except Exception as exc:
                error_msg = str(exc)
                logger.error(f"Error fetching {adlist.url}: {error_msg}")
                await sync_to_async(lambda: setattr(adlist, 'last_error', error_msg) or adlist.save(update_fields=['last_error']))()
                await broadcast(f"  ✗ {adlist.name}: {error_msg}", level='error')

        # 1.5 Drop filter files for adlists that were deleted entirely (disabled-
        # but-still-present adlists keep their file on disk; matcher.reload()
        # already skips loading any file whose adlist isn't currently enabled).
        live_ids = await sync_to_async(lambda: set(Adlist.objects.values_list('id', flat=True)))()
        await sync_to_async(_prune_stale_filter_files)(live_ids)

        # 2. Calculate and store global uniqueness
        from dns.models import SystemSetting
        
        all_unique_count = await sync_to_async(GravityDomain.objects.values('domain').distinct().count)()
        await sync_to_async(SystemSetting.objects.update_or_create)(
            key='gravity_unique_count',
            defaults={'value': str(all_unique_count), 'description': 'Total unique domains in gravity cache'}
        )

        # 3. Reload matcher cache
        # Signal the DNS proxy process (it polls the reload token). This used to
        # call matcher.reload() here, which only rebuilt the *web* process's
        # copy — the running proxy kept the old gravity set until restart.
        from dns_proxy.matcher import request_reload
        await sync_to_async(request_reload)()
        await broadcast(
            f"Gravity update complete. {total_domains:,} total fetched, {all_unique_count:,} unique domains loaded. DNS proxy reload signalled.",
            level='success'
        )

    except Exception as exc:
        logger.exception(f"Gravity update failed: {exc}")
        await broadcast(f"Gravity update failed: {exc}", level='error')
        from dns.alerts import notify_event
        await notify_event('gravity_fail', f"Gravity update failed: {str(exc)}")
    finally:
        _gravity_running = False
