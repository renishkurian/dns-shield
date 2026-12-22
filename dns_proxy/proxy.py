"""
DNS proxy core — DNSShieldResolver + broadcast to WebSocket channel layer.
Uses dnslib's synchronous server with a thread pool for concurrency.
"""
import os
import time
import threading
import logging
import asyncio
import ipaddress
import queue
import socket
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import dnslib
from dnslib.server import BaseResolver

from dns_proxy import cache, dns_logger, forwarder, hit_counters, presence, private_names, runtime_stats, wire
from dns_proxy.local_dns import get_local_dns
from dns_proxy.log_exclusions import is_domain_log_excluded

logger = logging.getLogger('dns_proxy')



def is_shield_active() -> bool:
    # Imported lazily: dns.shield needs a configured Django app registry.
    from dns.shield import is_shield_active as _active
    return _active()


def peek_shield_active() -> bool:
    from dns.shield import peek_shield_active as _peek
    return _peek()


# Canary domains to disable DoH and Apple iCloud Private Relay, forcing local DNS proxy usage
CANARY_DOMAINS = {
    'use-application-dns.net',      # Firefox DoH canary
    'mask.icloud.com',              # Apple iCloud Private Relay canary
    'mask-h2.icloud.com',           # Apple iCloud Private Relay canary (HTTP/2)
}

_BLOCKED_STATUSES = ('blocked_pattern', 'blocked_domain', 'blocked_list', 'blocked_ai', 'blocked_client')

# ─── Per-client rate limiting ────────────────────────────────────────────────
# Sliding window kept as a deque per client: O(1) amortised per query instead
# of rebuilding a list of up to `limit` timestamps on every lookup.

RATE_LIMIT = 300
RATE_WINDOW_SEC = 5.0

_rate_limiter: dict[str, deque] = {}
_rate_limiter_lock = threading.Lock()
_rate_limiter_last_sweep = 0.0


def _check_rate_limit(client_ip: str, limit: int = RATE_LIMIT, window_sec: float = RATE_WINDOW_SEC) -> bool:
    """Return True if request is allowed, False if client rate limit exceeded.
    The host itself (loopback) is never limited: it can't be a flood or
    amplification source, and local tools/benchmarks would otherwise trip it."""
    global _rate_limiter_last_sweep
    if client_ip.startswith('127.') or client_ip == '::1':
        return True
    now = time.monotonic()
    cutoff = now - window_sec
    with _rate_limiter_lock:
        dq = _rate_limiter.get(client_ip)
        if dq is None:
            dq = _rate_limiter[client_ip] = deque()
        while dq and dq[0] <= cutoff:
            dq.popleft()
        allowed = len(dq) < limit
        if allowed:
            dq.append(now)
        # Drop idle clients once a minute so the dict can't grow forever.
        if now - _rate_limiter_last_sweep > 60:
            _rate_limiter_last_sweep = now
            for ip in [ip for ip, q in _rate_limiter.items() if not q or q[-1] <= cutoff]:
                del _rate_limiter[ip]
        return allowed


# Block-page answers are short-lived so that, after "Proceed anyway", the
# browser's DNS cache lets go of the block-page address within seconds.
BLOCK_PAGE_TTL = 10


def _block_reply(request: dnslib.DNSRecord, mode: str, matcher=None) -> dnslib.DNSRecord:
    """Build the reply for a blocked query: nxdomain | refused | null_ip | custom_ip | block_page."""
    reply = request.reply()
    if mode == 'block_page':
        # A → the block-page web server; everything else (AAAA, HTTPS/SVCB…)
        # NODATA so clients fall back to IPv4 and can't pick up ECH/alt hints.
        ip = getattr(matcher, 'block_page_ip', '')
        if ip and request.q.qtype == dnslib.QTYPE.A:
            reply.add_answer(dnslib.RR(request.q.qname, dnslib.QTYPE.A, ttl=BLOCK_PAGE_TTL,
                                       rdata=dnslib.A(ip)))
        elif not ip:
            reply.header.rcode = dnslib.RCODE.NXDOMAIN
    elif mode == 'refused':
        reply.header.rcode = dnslib.RCODE.REFUSED
    elif mode in ('null_ip', 'custom_ip'):
        ip_v4 = getattr(matcher, 'block_ip_v4', '0.0.0.0') if mode == 'custom_ip' else '0.0.0.0'
        ip_v6 = getattr(matcher, 'block_ip_v6', '::') if mode == 'custom_ip' else '::'
        qtype = request.q.qtype
        if qtype == dnslib.QTYPE.A:
            reply.add_answer(dnslib.RR(request.q.qname, dnslib.QTYPE.A, ttl=60,
                                       rdata=dnslib.A(ip_v4)))
        elif qtype == dnslib.QTYPE.AAAA:
            reply.add_answer(dnslib.RR(request.q.qname, dnslib.QTYPE.AAAA, ttl=60,
                                       rdata=dnslib.AAAA(ip_v6)))
        # other types: NOERROR / NODATA
    else:
        reply.header.rcode = dnslib.RCODE.NXDOMAIN
    return reply


def _forward(matcher, request: dnslib.DNSRecord, up_host: str, up_port: int):
    """
    Forward a request upstream, taking into account any additional upstream
    servers and the fallback/fastest mode configured in Settings → DNS.
    Tor-routed clients (up_host == TOR_DNS_HOST) always go straight through
    the single Tor resolver, bypassing the extra-server list.
    """
    extra = getattr(matcher, 'upstream_extra_servers', None)
    if up_host == TOR_DNS_HOST or not extra:
        return forwarder.forward(request, up_host, up_port)
    servers = [(up_host, up_port)] + list(extra)
    mode = getattr(matcher, 'upstream_mode', 'fallback')
    return forwarder.forward_multi(request, servers, mode=mode)


def _contains_bogus_ip(reply: dnslib.DNSRecord, bogus_ips: set) -> bool:
    """True if any A/AAAA answer in reply matches a configured bogus-NXDOMAIN IP
    (commonly used by hijacking ISP resolvers to intercept NXDOMAIN answers)."""
    if not bogus_ips:
        return False
    for rr in reply.rr:
        if rr.rtype in (dnslib.QTYPE.A, dnslib.QTYPE.AAAA) and str(rr.rdata) in bogus_ips:
            return True
    return False


@lru_cache(maxsize=4096)
def _anonymized_ip_cached(client_ip: str) -> str:
    try:
        ip_obj = ipaddress.ip_address(client_ip)
        if ip_obj.version == 4:
            parts = client_ip.split('.')
            parts[-1] = '0'
            return '.'.join(parts)
        # IPv6: zero out the low 64 bits (interface identifier)
        packed = bytearray(ip_obj.packed)
        for i in range(8, 16):
            packed[i] = 0
        return str(ipaddress.ip_address(bytes(packed)))
    except ValueError:
        return client_ip


def _anonymized_ip(client_ip: str, enabled: bool) -> str:
    """Mask the last IPv4 octet / IPv6 interface identifier for logging when enabled."""
    if not enabled:
        return client_ip
    return _anonymized_ip_cached(client_ip)


def _is_private_answer(reply: dnslib.DNSRecord) -> str | None:
    """Return the first private/loopback/link-local/reserved A/AAAA in reply, else None."""
    for rr in reply.rr:
        if rr.rtype in (dnslib.QTYPE.A, dnslib.QTYPE.AAAA):
            ip_str = str(rr.rdata).strip()
            try:
                ip_obj = ipaddress.ip_address(ip_str)
            except ValueError:
                continue
            if (ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local
                    or ip_obj.is_reserved or ip_obj.is_unspecified):
                return ip_str
    return None


def _emit(domain, log_ip, status, qtype, matched_rule='', elapsed=0.0,
          resolved_ip=None, resolved_by='', dnssec_status='N/A', ttl=0):
    """Write one query to the DB log queue and the live WebSocket feed.

    The log-exclusion check runs once here (it used to run twice per query,
    once in the DB logger and once in the broadcaster, double-counting hits).
    """
    if is_domain_log_excluded(domain):
        return
    dns_logger.log_query(domain, log_ip, status, qtype,
                         matched_rule=matched_rule, response_time_ms=elapsed,
                         resolved_ip=resolved_ip, resolved_by=resolved_by,
                         dnssec_status=dnssec_status, ttl=ttl, check_exclusions=False)
    _broadcast(domain, log_ip, status, qtype, matched_rule, elapsed,
               resolved_ip=resolved_ip, resolved_by=resolved_by,
               dnssec_status=dnssec_status, ttl=ttl)


class DNSShieldResolver(BaseResolver):
    def __init__(self, matcher, upstream_host: str, upstream_port: int):
        self.matcher = matcher
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port

    # ── helpers ──────────────────────────────────────────────────────────────

    def _blocked(self, request, mode=None):
        return _block_reply(request, mode or getattr(self.matcher, 'block_mode', 'nxdomain'), matcher=self.matcher)

    def _hit(self, module_key: str):
        inc = getattr(self.matcher, 'increment_module_hit', None)
        if inc:
            inc(module_key)

    def _inspect_reply(self, reply: dnslib.DNSRecord, group_id):
        """
        Post-upstream inspection shared by live queries and cache prefetch.
        Returns (module, status, reason, resolved_by) when the answer must be
        blocked, else None.
        """
        m = self.matcher
        if reply.header.rcode != dnslib.RCODE.NOERROR or not reply.rr:
            return None

        # CNAME Uncloaking — catch cloaked 3rd-party trackers behind a CNAME chain
        if getattr(m, 'cname_uncloaking_enabled', True):
            for rr in reply.rr:
                if rr.rtype != dnslib.QTYPE.CNAME:
                    continue
                target = str(rr.rdata).rstrip('.').lower()
                if not target or m.is_allowed(target, group_id=group_id):
                    continue
                verdict = m.adblock_verdict(target) if getattr(m, 'adblock_engine_enabled', True) else None
                if verdict and verdict[0] == 'exception':
                    continue
                reason = None
                if m.in_gravity(target):
                    reason = f"CNAME (Gravity) -> {target}"
                elif (d_match := m.match_domain(target, group_id=group_id)):
                    reason = f"CNAME (Domain: {d_match}) -> {target}"
                elif (p_match := m.match_pattern(target, group_id=group_id)):
                    reason = f"CNAME (Pattern: {p_match[1]}) -> {target}"
                elif verdict and verdict[0] == 'block':
                    reason = f"CNAME (Adblock: {verdict[1]}) -> {target}"
                if reason:
                    return 'cname', 'blocked_list', reason, 'Blocked (CNAME Uncloaking)'

        # DNS Rebinding Protection — public names resolving to private addresses
        if getattr(m, 'rebinding_protection_enabled', True):
            leaked_ip = _is_private_answer(reply)
            if leaked_ip:
                return ('rebinding', 'blocked_domain', f"DNS Rebinding: Private IP ({leaked_ip})",
                        'Blocked (DNS Rebinding)')
        return None

    # ── fast path ────────────────────────────────────────────────────────────

    def fast_resolve(self, data: bytes, client_ip: str):
        """
        Answer straight from the cache using raw wire bytes — no dnslib parse,
        no rule evaluation (the cache only holds answers/verdicts that already
        passed rule evaluation for this client's group, and it is cleared on
        every rules reload).

        Returns (reply_bytes or None, parsed Query or None, rate_state) where
        rate_state is None (not checked), 'ok' or 'limited'. A None reply
        means "use the full resolver" (pass rate_state on to it).
        """
        q = wire.parse_query(data)
        if q is None:
            return None, None, None
        m = self.matcher
        if (m.access_allowed_clients or m.access_disallowed_clients) and not m.is_client_allowed(client_ip):
            return None, q, None
        # Runs on the event loop: read the snapshot only, never the DB
        # (StateRefresher keeps it current from a background thread).
        clients = _client_state_value
        if clients.loaded_at == 0.0:
            return None, q, None
        if client_ip in clients.blocked or client_ip in clients.bypass:
            return None, q, None
        if m.disable_ipv6_enabled and q.qtype == 28:
            return None, q, None
        if not peek_shield_active():
            return None, q, None
        rate_state = None
        if m.rate_limiting_enabled:
            # Counted once here; the full resolver is told the outcome so a
            # cache miss isn't counted twice.
            rate_state = 'ok' if _check_rate_limit(client_ip) else 'limited'
            if rate_state == 'limited':
                return None, q, rate_state

        if clients.temp_allow and _temp_allow_match(clients, client_ip, q.qname[:-1]):
            return None, q, rate_state
        group_id = clients.groups.get(client_ip)
        hit = cache.get_cache().get_wire(q, group_id)
        if hit is None:
            return None, q, rate_state
        reply, entry, remaining, orig_ttl = hit

        runtime_stats.count_query()
        domain = q.qname[:-1]
        qtype = dnslib.QTYPE.get(q.qtype, str(q.qtype))
        log_ip = _anonymized_ip(client_ip, m.anonymize_client_ip_enabled)
        meta = entry.meta
        if entry.kind == cache.ANSWER:
            _emit(domain, log_ip, 'allowed', qtype, '', 0.0,
                  resolved_ip=meta.get('resolved_ip'), resolved_by='Cache', ttl=int(remaining))
            if orig_ttl >= PREFETCH_MIN_TTL and remaining <= max(2.0, orig_ttl * PREFETCH_WINDOW_FRACTION):
                try:
                    _maybe_prefetch(self, dnslib.DNSRecord.parse(data), group_id,
                                    *self._upstream(client_ip, clients), remaining, orig_ttl)
                except Exception:
                    pass
        else:
            if meta.get('module'):
                self._hit(meta['module'])
            if meta.get('pattern_id') is not None:
                hit_counters.bump_pattern(meta['pattern_id'])
            if meta.get('domain_rule'):
                hit_counters.bump_domain(meta['domain_rule'])
            _emit(domain, log_ip, meta['status'], qtype, meta['rule'], 0.0, resolved_by=meta['resolved_by'])
        return reply, q, rate_state

    def _upstream(self, client_ip, clients):
        if client_ip in clients.tor:
            return TOR_DNS_HOST, TOR_DNS_PORT
        return self.upstream_host, self.upstream_port

    def slow_resolve(self, data: bytes, client_ip: str, rate_state: str | None = None, protocol: str = 'udp',
                     udp_size: int | None = None) -> bytes | None:
        """Full resolver path on raw bytes; returns the packed reply (or None to drop)."""
        try:
            request = dnslib.DNSRecord.parse(data)
        except Exception:
            # Malformed: answer FORMERR if we can at least echo the id.
            if len(data) >= 12:
                return data[:2] + b'\x80\x01' + b'\x00' * 8
            return None
        handler = _Handler(client_ip, rate_state)
        try:
            reply = self.resolve(request, handler)
        except Exception as exc:
            logger.error(f"Resolver error for {request.q.qname}: {exc}")
            reply = request.reply()
            reply.header.rcode = dnslib.RCODE.SERVFAIL
        packed = reply.pack()
        if protocol == 'udp':
            if udp_size is None:
                udp_size = 512
                for rr in request.ar:
                    if rr.rtype == dnslib.QTYPE.OPT:
                        udp_size = max(512, rr.rclass)
            packed = wire.truncate_for_udp(packed, udp_size)
        return packed

    # ── main entry point ─────────────────────────────────────────────────────

    def resolve(self, request: dnslib.DNSRecord, handler) -> dnslib.DNSRecord:
        dns_cache = cache.get_cache()
        m = self.matcher
        runtime_stats.count_query()

        start = time.monotonic()
        domain = str(request.q.qname).rstrip('.')
        domain_lower = domain.lower()
        qtype = dnslib.QTYPE.get(request.q.qtype, str(request.q.qtype))
        client_ip = handler.client_address[0]
        log_ip = _anonymized_ip(client_ip, getattr(m, 'anonymize_client_ip_enabled', False))
        clients = _client_state()
        if client_ip in clients.tor:
            up_host, up_port = TOR_DNS_HOST, TOR_DNS_PORT
        else:
            up_host, up_port = self.upstream_host, self.upstream_port

        def ms():
            return (time.monotonic() - start) * 1000

        def blocked(module, status, rule, resolved_by, pattern_id=None, domain_rule=None, group=None, mode=None):
            if module:
                self._hit(module)
            _emit(domain, log_ip, status, qtype, rule, ms(), resolved_by=resolved_by)
            reply = self._blocked(request, mode)
            # Remember the decision: repeats are answered by the fast path
            # without evaluating any rules (cleared on every rules reload).
            dns_cache.put_verdict(request, reply, group, {
                'status': status, 'rule': rule, 'resolved_by': resolved_by, 'module': module,
                'pattern_id': pattern_id, 'domain_rule': domain_rule,
            })
            return reply

        def refused(status, rule, resolved_by, rcode=dnslib.RCODE.REFUSED):
            _emit(domain, log_ip, status, qtype, rule, ms(), resolved_by=resolved_by)
            reply = request.reply()
            reply.header.rcode = rcode
            return reply

        def forwarded(reply, resolved_by, rule='', status='allowed'):
            _emit(domain, log_ip, status, qtype, rule, ms(),
                  resolved_ip=_extract_ip(reply), resolved_by=resolved_by,
                  dnssec_status=_get_dnssec_status(reply), ttl=_get_min_ttl(reply))
            return reply

        # -0.01 Access control — allowed/disallowed client CIDR lists
        if hasattr(m, 'is_client_allowed') and not m.is_client_allowed(client_ip):
            return refused('blocked_client', 'Client not in allowed access list', 'Blocked (Access Control)')

        # 0.00 Rate Limit Guard — flood & amplification attack protection
        rate_state = getattr(handler, 'rate_state', None)
        if getattr(m, 'rate_limiting_enabled', True) and (
                rate_state == 'limited' or (rate_state is None and not _check_rate_limit(client_ip))):
            self._hit('rate_limit')
            return refused('blocked_client', f'Rate Limit Exceeded (>{RATE_LIMIT} queries/{RATE_WINDOW_SEC:g}s)',
                           'Blocked (Rate Limit)')

        # 0.005 Disable IPv6 — respond NODATA to AAAA queries
        if getattr(m, 'disable_ipv6_enabled', False) and request.q.qtype == dnslib.QTYPE.AAAA:
            _emit(domain, log_ip, 'allowed', qtype, 'IPv6 disabled', ms(), resolved_by='Blocked (IPv6 Disabled)')
            return request.reply()  # NOERROR, no answers

        # 0. Global shield off / 0.04 per-client bypass — forward everything
        shield_on = is_shield_active()
        if not shield_on or client_ip in clients.bypass:
            label = 'Shield Off' if not shield_on else 'Client Bypass'
            reply = _forward(m, request, up_host, up_port)
            return forwarded(reply, f"{up_host} ({label})",
                             rule='' if not shield_on else 'Client shield bypass')

        # 0.05 Full client ban — block all DNS for this IP
        if client_ip in clients.blocked:
            return refused('blocked_client', 'Client blocked', 'Blocked (Client)', rcode=dnslib.RCODE.NXDOMAIN)

        # 0.06 Local DNS / CNAME (authoritative for configured names)
        local = get_local_dns().resolve(request)
        if local is not None:
            reply, resolved_ip, source = local
            ttl = _get_min_ttl(reply) if reply.rr else 0
            _emit(domain, log_ip, 'allowed', qtype, source, ms(),
                  resolved_ip=resolved_ip, resolved_by=source, ttl=ttl)
            return reply

        # 0.07 Canary domains (prevent DoH and Apple iCloud Private Relay bypass)
        if getattr(m, 'canary_blocking_enabled', True) and domain_lower in CANARY_DOMAINS:
            # Always NXDOMAIN: browsers and iCloud only stand down on a negative
            # answer, so an IP (null_ip / custom_ip / block_page) would defeat it.
            return blocked('canary', 'blocked_domain', 'Canary (DoH/iCloud Bypass)', 'Blocked (Canary)',
                           group=clients.groups.get(client_ip), mode='nxdomain')

        # 0.08 "Proceed anyway" from the block page — a per-device, time-limited
        # exception. Never cached: the cache is shared by every client in a group.
        temp_rule = _temp_allow_match(clients, client_ip, domain_lower)
        if temp_rule:
            reply = _forward(m, request, up_host, up_port)
            return forwarded(reply, 'Allowed (Block page: proceed)', rule=f'Temporary allow: {temp_rule}')

        # 0.1 Resolve identity (group) — from the in-memory client map, no DB hit
        group_id = clients.groups.get(client_ip)

        # Rule evaluation runs before the cache, so a reply cached for one group
        # can never leak to a client whose group blocks that name.
        allowlisted = m.is_allowed(domain, group_id=group_id)
        adlist_exception = None
        if not allowlisted:
            verdict = m.adblock_verdict(domain) if getattr(m, 'adblock_engine_enabled', True) else None
            if verdict and verdict[0] == 'exception':
                # 1.5 Adlist exception (@@ rule inside a fetched ad list)
                adlist_exception = verdict[1]
            else:
                # 2. Pattern match
                pattern_match = m.match_pattern(domain, group_id=group_id)
                if pattern_match:
                    pid, pname = pattern_match
                    hit_counters.bump_pattern(pid)
                    return blocked(None, 'blocked_pattern', pname, 'Blocked (Pattern)',
                                   pattern_id=pid, group=group_id)

                # 3. Domain blocklist
                domain_match = m.match_domain(domain, group_id=group_id)
                if domain_match:
                    hit_counters.bump_domain(domain_match)
                    return blocked(None, 'blocked_domain', domain_match, 'Blocked (Domain)',
                                   domain_rule=domain_match, group=group_id)

                # 4. Gravity (adlists)
                if m.in_gravity(domain):
                    return blocked(None, 'blocked_list', '', 'Blocked (Gravity)', group=group_id)

                # 4.5 AI Heuristic (DGA)
                if getattr(m, 'dga_protection_enabled', True) and m.is_dga(domain):
                    return blocked('dga', 'blocked_ai', 'AI: High Entropy (DGA)', 'Blocked (AI)', group=group_id)

                # 4.6 Native Adblock engine match
                if verdict and verdict[0] == 'block':
                    return blocked('adblock', 'blocked_list', f"Adblock: {verdict[1]}", 'Blocked (Adblock)',
                                   group=group_id)

        # 4.9 Answer cache (keyed per group)
        cached_resp, remaining, orig_ttl = dns_cache.get_with_ttl(request, group_id)
        if cached_resp is not None:
            ttl = _get_min_ttl(cached_resp)
            _emit(domain, log_ip, 'allowed', qtype, '', ms(),
                  resolved_ip=_extract_ip(cached_resp), resolved_by='Cache', ttl=ttl)
            _maybe_prefetch(self, request, group_id, up_host, up_port, remaining, orig_ttl)
            return cached_resp

        # 5. Forward to upstream
        reply = _forward(m, request, up_host, up_port)

        if allowlisted or adlist_exception:
            # Admin allowlist / adlist @@ exception: no post-inspection.
            if allowlisted:
                forwarded(reply, up_host)
            else:
                forwarded(reply, 'Allowed (Adlist Exception)', rule=adlist_exception)
            dns_cache.put(request, reply, group_id)
            return reply

        # 5.01 Upstream outage protection — serve a stale cached answer instead of SERVFAIL
        if reply.header.rcode == dnslib.RCODE.SERVFAIL:
            stale_resp, _is_stale = dns_cache.get_stale(request, group_id)
            if stale_resp is not None:
                _emit(domain, log_ip, 'allowed', qtype, '', ms(),
                      resolved_ip=_extract_ip(stale_resp),
                      resolved_by='Cache (stale — upstream unreachable)', ttl=_get_min_ttl(stale_resp))
                return stale_resp

        # 5.02 Bogus-NXDOMAIN — treat known ISP-hijack sinkhole IPs as NXDOMAIN
        bogus_ips = getattr(m, 'bogus_nxdomain_ips', None)
        if bogus_ips and reply.header.rcode == dnslib.RCODE.NOERROR and _contains_bogus_ip(reply, bogus_ips):
            return refused('nxdomain', 'Bogus NXDOMAIN (ISP hijack IP)', 'Blocked (Bogus NXDOMAIN)',
                           rcode=dnslib.RCODE.NXDOMAIN)

        # 5.1 CNAME uncloaking / 5.2 DNS rebinding protection
        inspection = self._inspect_reply(reply, group_id)
        if inspection:
            module, status, reason, resolved_by = inspection
            self._hit(module)
            _emit(domain, log_ip, status, qtype, reason, ms(), resolved_by=resolved_by, ttl=0)
            blocked_reply = self._blocked(request)
            dns_cache.put_verdict(request, blocked_reply, group_id, {
                'status': status, 'rule': reason, 'resolved_by': resolved_by, 'module': module,
                'pattern_id': None, 'domain_rule': None,
            }, ttl=max(30, min(300, _get_min_ttl(reply) or 300)))
            return blocked_reply

        # 5.3 HTTPS (Type 65) / SVCB (Type 64) ECH Evasion Protection
        if request.q.qtype in (64, 65) and getattr(m, 'https_ech_protection_enabled', True):
            self._hit('https_ech')
            forwarded(reply, f"{up_host} (ECH Guard)", rule='ECH Guard')
            dns_cache.put(request, reply, group_id)
            return reply

        status = 'nxdomain' if reply.header.rcode == dnslib.RCODE.NXDOMAIN else 'allowed'
        forwarded(reply, up_host, status=status)
        # Cache both positive and negative (NXDOMAIN) answers; DNSCache.put()
        # applies the configured min/max/negative TTL rules and ignores
        # anything else (SERVFAIL, REFUSED, truncated).
        dns_cache.put(request, reply, group_id)
        return reply


class _Handler:
    __slots__ = ('client_address', 'rate_state')

    def __init__(self, client_ip, rate_state=None):
        self.client_address = (client_ip, 0)
        self.rate_state = rate_state


# ─── Cache prefetch ──────────────────────────────────────────────────────────
# Popular names are refreshed in the background shortly before they expire, so
# clients keep getting instant cache hits instead of paying a full upstream
# round-trip every TTL.

PREFETCH_MIN_TTL = 30          # don't bother for very short-lived records
PREFETCH_WINDOW_FRACTION = 0.1  # refresh once <10% of the TTL remains
_prefetch_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='dns-prefetch')
_prefetch_inflight: set = set()
_prefetch_lock = threading.Lock()
prefetch_stats = {'scheduled': 0, 'refreshed': 0, 'evicted': 0}


def _maybe_prefetch(resolver: 'DNSShieldResolver', request, group_id, up_host, up_port,
                    remaining: float, orig_ttl: int):
    if not getattr(resolver.matcher, 'cache_prefetch_enabled', True):
        return
    if orig_ttl < PREFETCH_MIN_TTL or remaining > max(2.0, orig_ttl * PREFETCH_WINDOW_FRACTION):
        return
    key = (str(request.q.qname).lower(), request.q.qtype, group_id)
    with _prefetch_lock:
        if key in _prefetch_inflight or len(_prefetch_inflight) > 256:
            return
        _prefetch_inflight.add(key)
    prefetch_stats['scheduled'] += 1
    # Copy the request: dnslib records are mutable and the caller keeps using it.
    req_copy = dnslib.DNSRecord.parse(request.pack())

    def _run():
        try:
            reply = _forward(resolver.matcher, req_copy, up_host, up_port)
            if reply.header.rcode == dnslib.RCODE.SERVFAIL:
                return
            if resolver._inspect_reply(reply, group_id):
                cache.get_cache().evict(req_copy, group_id)
                prefetch_stats['evicted'] += 1
                return
            cache.get_cache().put(req_copy, reply, group_id)
            prefetch_stats['refreshed'] += 1
        except Exception as exc:
            logger.debug(f"Prefetch failed for {key[0]}: {exc}")
        finally:
            with _prefetch_lock:
                _prefetch_inflight.discard(key)

    try:
        _prefetch_pool.submit(_run)
    except RuntimeError:  # pool shut down
        with _prefetch_lock:
            _prefetch_inflight.discard(key)


TOR_DNS_HOST = '127.0.0.1'
TOR_DNS_PORT = 9053


# ─── Client state (ban / bypass / Tor / group) ──────────────────────────────
# One query every few seconds builds every per-client lookup the resolver
# needs. Previously each non-cached query ran 1–3 ORM queries just to find the
# client's group, and three separate 5-second caches each hit the DB.

CLIENT_STATE_TTL = 5.0


class _ClientState:
    __slots__ = ('blocked', 'bypass', 'tor', 'groups', 'temp_allow', 'loaded_at')

    def __init__(self, blocked=frozenset(), bypass=frozenset(), tor=frozenset(), groups=None, loaded_at=0.0,
                 temp_allow=None):
        self.blocked = blocked
        self.bypass = bypass
        self.tor = tor
        self.groups = groups or {}
        # client_ip → {domain: expires_at (epoch seconds)}
        self.temp_allow = temp_allow or {}
        self.loaded_at = loaded_at

    def copy(self, loaded_at):
        return _ClientState(self.blocked, self.bypass, self.tor, self.groups, loaded_at, self.temp_allow)


def _temp_allow_match(clients: '_ClientState', client_ip: str, domain: str) -> str | None:
    """Return the temporarily-allowed domain covering `domain` for this client
    (exact host or a parent of it), or None."""
    entries = clients.temp_allow.get(client_ip)
    if not entries:
        return None
    now = time.time()
    name = domain.lower().rstrip('.')
    while name:
        exp = entries.get(name)
        if exp is not None and exp > now:
            return name
        dot = name.find('.')
        if dot < 0:
            return None
        name = name[dot + 1:]
    return None


_client_state_value = _ClientState()
_client_state_lock = threading.Lock()


def _load_client_state() -> _ClientState:
    from dns.models import Client
    blocked, bypass, tor, groups = set(), set(), set(), {}
    rows = Client.objects.values_list('ip', 'is_blocked', 'shield_bypass', 'route_via_tor',
                                      'user__profile__group_id')
    for ip, is_blocked, is_bypass, via_tor, group_id in rows:
        if is_blocked:
            blocked.add(ip)
        if is_bypass:
            bypass.add(ip)
        if via_tor:
            tor.add(ip)
        if group_id is not None:
            groups[ip] = group_id
    temp_allow = {}
    try:
        from django.utils import timezone
        from blocks.models import TemporaryAllow
        for ip, dom, exp in TemporaryAllow.objects.filter(expires_at__gt=timezone.now()).values_list(
                'client_ip', 'domain', 'expires_at'):
            temp_allow.setdefault(ip, {})[dom] = exp.timestamp()
    except Exception as exc:  # table missing before migrate, etc.
        logger.debug(f"temporary allows not loaded: {exc}")
    return _ClientState(frozenset(blocked), frozenset(bypass), frozenset(tor), groups, time.monotonic(),
                        temp_allow)


def _client_state() -> _ClientState:
    """Return the current client map, refreshing it at most every CLIENT_STATE_TTL seconds.

    Only one thread refreshes; the others keep answering from the previous
    snapshot instead of queueing behind the DB.
    """
    global _client_state_value
    st = _client_state_value
    if time.monotonic() - st.loaded_at < CLIENT_STATE_TTL:
        return st
    first_load = st.loaded_at == 0.0
    if not _client_state_lock.acquire(blocking=first_load):
        return st
    try:
        st = _client_state_value
        if time.monotonic() - st.loaded_at < CLIENT_STATE_TTL:
            return st
        try:
            st = _load_client_state()
        except Exception as exc:
            logger.error(f"Failed to refresh client state: {exc}")
            # Keep serving the old snapshot; retry after another TTL.
            st = st.copy(time.monotonic())
        _client_state_value = st
        return st
    finally:
        _client_state_lock.release()


class StateRefresher:
    """Background thread that keeps the client map and shield state fresh, so
    the event-loop fast path only ever reads in-memory snapshots."""

    def __init__(self, interval: float = 2.0):
        self.interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name='dns-state-refresh', daemon=True)

    def start(self):
        self._refresh()
        self._thread.start()
        return self

    def _refresh(self):
        try:
            from django.db import close_old_connections
            close_old_connections()
            _client_state()
            is_shield_active()
            private_names.refresh()
        except Exception as exc:
            logger.debug(f"state refresh failed: {exc}")

    def _run(self):
        while not self._stop.wait(self.interval):
            self._refresh()

    def stop(self):
        self._stop.set()


def invalidate_client_state():
    global _client_state_value
    st = _client_state_value
    _client_state_value = st.copy(0.0 if st.loaded_at == 0.0 else 1e-9)


def _is_client_blocked(client_ip: str) -> bool:
    return client_ip in _client_state().blocked


def _is_client_bypassed(client_ip: str) -> bool:
    return client_ip in _client_state().bypass


def _is_client_tor_routed(client_ip: str) -> bool:
    return client_ip in _client_state().tor


def _upstream_for_client(client_ip: str, host: str, port: int) -> tuple[str, int]:
    """Return Tor DNSPort when client is flagged; otherwise the normal upstream."""
    if _is_client_tor_routed(client_ip):
        return TOR_DNS_HOST, TOR_DNS_PORT
    return host, port


def _resolve_identity(client_ip: str) -> int | None:
    """Map client IP to a block-group ID (via its user's profile)."""
    return _client_state().groups.get(client_ip)


def _extract_ip(reply: dnslib.DNSRecord) -> str | None:
    for rr in reply.rr:
        if rr.rtype in (dnslib.QTYPE.A, dnslib.QTYPE.AAAA):
            return str(rr.rdata)
    return None


def _get_min_ttl(reply: dnslib.DNSRecord) -> int:
    ttls = [rr.ttl for rr in reply.rr if rr.ttl > 0]
    return min(ttls) if ttls else 0


def _get_dnssec_status(reply: dnslib.DNSRecord) -> str:
    """Very basic DNSSEC detection — checking for AD bit or DO bit presence isn't enough,
    but we look if the record has any RRSIG or DNSKEY types in additional records."""
    ad_bit = reply.header.ad
    if ad_bit:
        return 'SECURE'
    # Fallback to checking for signatures
    for rr in reply.auth + reply.ar:
        if rr.rtype in (dnslib.QTYPE.RRSIG, dnslib.QTYPE.DNSKEY, dnslib.QTYPE.DS):
            return 'INSECURE'  # Present but not validated by us
    return 'N/A'


# ─── Live feed broadcaster ───────────────────────────────────────────────────
# Resolver threads only enqueue; one background thread with its own event loop
# talks to Redis. Previously every query ran async_to_sync(group_send) inline
# (spinning up a loop per call) — and a NameError on `client_ip` meant every
# broadcast silently failed, so the live query feed never received anything.

_broadcast_queue: queue.Queue = queue.Queue(maxsize=2000)
_broadcast_thread: threading.Thread | None = None
_broadcast_thread_lock = threading.Lock()

BROADCAST_INTERVAL = 0.25    # seconds between pushes to the live feed
BROADCAST_MAX_EVENTS = 50    # per push (~200 events/s is more than a browser can show)
broadcast_stats = {'sent': 0, 'skipped': 0}


def _broadcast_worker():
    # A plain daemon thread owning one event loop. Events are pushed to Redis
    # in batches: one group_send per query cost ~100 µs of GIL time and capped
    # the whole server at ~2k queries/s. Under heavy load the feed shows the
    # newest events and skips the rest (it's a live view; the DB log is
    # complete).
    from channels.layers import get_channel_layer
    channel_layer = get_channel_layer()
    if channel_layer is None:
        return
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    while True:
        first = _broadcast_queue.get()
        if first is None:
            break
        time.sleep(BROADCAST_INTERVAL)
        events = [first]
        while True:
            try:
                ev = _broadcast_queue.get_nowait()
            except queue.Empty:
                break
            if ev is None:
                break
            events.append(ev)
        if len(events) > BROADCAST_MAX_EVENTS:
            broadcast_stats['skipped'] += len(events) - BROADCAST_MAX_EVENTS
            events = events[-BROADCAST_MAX_EVENTS:]
        try:
            loop.run_until_complete(
                channel_layer.group_send('query_log', {'type': 'query_batch', 'events': events}))
            broadcast_stats['sent'] += len(events)
        except Exception as exc:
            logger.debug(f"Live feed broadcast failed: {exc}")
            time.sleep(1)
    loop.close()


def _ensure_broadcaster():
    global _broadcast_thread
    if _broadcast_thread is not None and _broadcast_thread.is_alive():
        return
    with _broadcast_thread_lock:
        if _broadcast_thread is None or not _broadcast_thread.is_alive():
            _broadcast_thread = threading.Thread(target=_broadcast_worker, name='dns-broadcast', daemon=True)
            _broadcast_thread.start()


def _broadcast(domain, log_ip, status, qtype, matched_rule, elapsed,
               resolved_ip=None, resolved_by='', dnssec_status='N/A', ttl=0):
    """Fire-and-forget broadcast to WebSocket channel layer (non-blocking)."""
    _ensure_broadcaster()
    try:
        _broadcast_queue.put_nowait({
            'domain': domain,
            'client_ip': log_ip,
            'status': status,
            'query_type': qtype,
            'matched_rule': matched_rule,
            'response_time_ms': round(elapsed, 2),
            'resolved_ip': resolved_ip,
            'resolved_by': resolved_by,
            'dnssec_status': dnssec_status,
            'ttl': ttl,
            'timestamp': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        })
    except queue.Full:
        broadcast_stats['skipped'] += 1  # live feed is best-effort; never slow down DNS for it


# Back-compat shims (hit counters are now batched in dns_proxy.hit_counters)
def _increment_pattern_hit(pattern_id: int):
    hit_counters.bump_pattern(pattern_id)


def _increment_domain_hit(domain: str):
    hit_counters.bump_domain(domain)


# ─── DNS-over-TLS (DoT) server — RFC 7858 ───────────────────────────────────

import ssl
import struct

DOT_PORT = 853
DOT_IDLE_TIMEOUT = 60.0      # phones reuse one connection; each new one costs a TLS handshake
DOT_MAX_CONNECTIONS = 512
DOT_CERT_CHECK_SECONDS = 3600
RELAY_HOST, RELAY_PORT = '127.0.0.1', 8853   # a tunnel from a public server ends here
RELAY_HANDSHAKE_TIMEOUT = 10.0


def _from_home(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return addr.is_private or addr.is_loopback


def _without_block_page(reply: bytes | None, page_ip: str) -> bytes | None:
    """The block page lives on the home network. A phone elsewhere would wait
    for it to time out, so give it 0.0.0.0, which fails at once."""
    if not reply or not page_ip or ':' in page_ip:
        return reply
    tail = b'\x00\x04' + socket.inet_aton(page_ip)
    if (reply[6:8] == b'\x00\x01' and reply.endswith(tail)
            and int.from_bytes(reply[-10:-6], 'big') <= BLOCK_PAGE_TTL):
        return reply[:-4] + b'\x00' * 4
    return reply


class _AwayResolver:
    """The normal resolver, for phones outside the home."""

    def __init__(self, resolver):
        self._resolver = resolver

    def _page_ip(self):
        m = self._resolver.matcher
        return getattr(m, 'block_page_ip', '') if getattr(m, 'block_mode', '') == 'block_page' else ''

    def fast_resolve(self, data, client_ip):
        reply, q, rate_state = self._resolver.fast_resolve(data, client_ip)
        return _without_block_page(reply, self._page_ip()), q, rate_state

    def slow_resolve(self, *args):
        return _without_block_page(self._resolver.slow_resolve(*args), self._page_ip())


class DoTServer:
    """
    Async DNS-over-TLS listener on port 853.
    Wraps DNSShieldResolver so all filtering/logging applies equally to DoT queries.
    Each DNS message is length-prefixed with a 2-byte big-endian header (RFC 7858).
    """

    def __init__(self, resolver: 'DNSShieldResolver', host: str, certfile: str, keyfile: str):
        self.resolver = resolver
        self.host = host
        self.certfile = certfile
        self.keyfile = keyfile
        self._server = None
        self._relay = None
        self._thread = None
        self._loop = None
        self._conns = 0
        self.refused = 0
        self._named = {}      # open connections that used a phone's own name
        self._pool = ThreadPoolExecutor(max_workers=32, thread_name_prefix='dot-slow')

    async def _handle_relayed(self, reader, writer):
        await self._handle(reader, writer, relayed=True)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, relayed: bool = False):
        from dns_proxy.server import serve_stream
        if self._conns >= DOT_MAX_CONNECTIONS:
            writer.close()
            return
        peer = writer.get_extra_info('peername')
        peer_ip = peer[0] if peer else '0.0.0.0'
        away = relayed or not _from_home(peer_ip)
        name = getattr(writer.get_extra_info('ssl_object'), 'dns_shield_name', None)
        named_ip = private_names.client_for(name)
        if away and named_ip is None:
            self.refused += 1
            writer.close()
            return
        client_ip = named_ip or peer_ip
        self._conns += 1
        if named_ip:
            self._named[writer] = name
        presence.tls_opened(client_ip)
        try:
            await serve_stream(reader, writer, _AwayResolver(self.resolver) if away else self.resolver,
                               self._pool, DOT_IDLE_TIMEOUT, secure=True, client_ip=client_ip)
        finally:
            self._named.pop(writer, None)
            self._conns -= 1
            presence.tls_closed(client_ip)

    def _remember_name(self, conn, name, _ctx):
        conn.dns_shield_name = name

    def _require_name(self, conn, name, _ctx):
        """Relay listener: refuse unknown names before the handshake finishes."""
        conn.dns_shield_name = name
        if private_names.client_for(name) is None:
            self.refused += 1
            return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME

    def _build_ssl_ctx(self, relay: bool = False) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.set_alpn_protocols(['dot'])
        ctx.load_cert_chain(certfile=self.certfile, keyfile=self.keyfile)
        ctx.sni_callback = self._require_name if relay else self._remember_name
        if relay:   # no resumed sessions: every connection must show its name
            ctx.options |= ssl.OP_NO_TICKET
            ctx.num_tickets = 0
        return ctx

    async def _drop_cancelled(self):
        """Hang up on phones whose name was removed."""
        while True:
            await asyncio.sleep(private_names.REFRESH_INTERVAL)
            for writer, name in list(self._named.items()):
                if private_names.client_for(name) is None:
                    writer.close()

    async def _reload_renewed_cert(self, *contexts: ssl.SSLContext):
        """Let's Encrypt renews the file in place; new connections must get the new one."""
        loaded = os.stat(self.certfile).st_mtime
        while True:
            await asyncio.sleep(DOT_CERT_CHECK_SECONDS)
            try:
                current = os.stat(self.certfile).st_mtime
                if current != loaded:
                    self._build_ssl_ctx()   # reject a half-written pair before touching the live one
                    for ctx in contexts:
                        ctx.load_cert_chain(certfile=self.certfile, keyfile=self.keyfile)
                    loaded = current
                    logger.info("DoT: loaded the renewed TLS certificate")
            except Exception as exc:
                logger.warning(f"DoT: could not load the renewed certificate: {exc}")

    async def _serve(self):
        # Keep a reference to this thread's event loop so stop() — which is
        # called from a different thread — can schedule work on it safely
        # instead of touching asyncio objects cross-thread.
        self._loop = asyncio.get_running_loop()
        try:
            ssl_ctx = self._build_ssl_ctx()
            relay_ctx = self._build_ssl_ctx(relay=True)
        except Exception as exc:
            logger.error(f"DoT: failed to load TLS cert/key — {exc}. DoT disabled.")
            return

        self._server = await asyncio.start_server(
            self._handle,
            host=self.host,
            port=DOT_PORT,
            ssl=ssl_ctx,
        )
        logger.info(f"DoT listener on {self.host}:{DOT_PORT} (TLS)")
        tasks = [asyncio.create_task(self._reload_renewed_cert(ssl_ctx, relay_ctx)),
                 asyncio.create_task(self._drop_cancelled())]
        try:
            self._relay = await asyncio.start_server(
                self._handle_relayed, host=RELAY_HOST, port=RELAY_PORT, ssl=relay_ctx,
                ssl_handshake_timeout=RELAY_HANDSHAKE_TIMEOUT)
            logger.info(f"DoT relay listener on {RELAY_HOST}:{RELAY_PORT} (listed names only)")
        except OSError as exc:
            logger.error(f"DoT relay listener not started: {exc}")
        try:
            async with self._server:
                await self._server.serve_forever()
        finally:
            for task in tasks:
                task.cancel()
            if self._relay:
                self._relay.close()

    def start_thread(self):
        """Start the DoT server in a daemon thread with its own event loop."""
        def _run():
            try:
                asyncio.run(self._serve())
            except asyncio.CancelledError:
                pass  # normal on shutdown (stop() closes the server)
            except Exception as exc:
                logger.error(f"DoT server stopped: {exc}")

        self._thread = threading.Thread(target=_run, name='dot-server', daemon=True)
        self._thread.start()

    def stop(self):
        # self._server.close() must run on the loop that owns it; calling it
        # directly from another thread is unsafe. call_soon_threadsafe()
        # schedules it correctly regardless of which thread calls stop().
        if self._server and self._loop:
            self._loop.call_soon_threadsafe(self._server.close)
        self._pool.shutdown(wait=False, cancel_futures=True)


def _dot_cert_paths() -> tuple[str | None, str | None]:
    """
    Return (certfile, keyfile) from DB settings or well-known paths.
    Returns (None, None) if no cert is found — DoT will be skipped.
    """
    from dns.models import SystemSetting
    try:
        cert = SystemSetting.objects.filter(key='dot_cert_path').first()
        key = SystemSetting.objects.filter(key='dot_key_path').first()
        if cert and key and cert.value and key.value:
            import os
            if os.path.exists(cert.value) and os.path.exists(key.value):
                return cert.value, key.value
    except Exception:
        pass

    # Well-known fallback paths (Let's Encrypt / Cloudflare origin cert)
    import os
    candidates = [
        ('/etc/letsencrypt/live/shield.rklab.online/fullchain.pem',
         '/etc/letsencrypt/live/shield.rklab.online/privkey.pem'),
        ('/etc/ssl/dns-shield/fullchain.pem',
         '/etc/ssl/dns-shield/privkey.pem'),
    ]
    for c, k in candidates:
        if os.path.exists(c) and os.path.exists(k):
            return c, k
    return None, None


# ─── Singleton server ────────────────────────────────────────────────────────

_server = None   # dns_proxy.server.FastDNSServer
_refresher = None
_dot_server: DoTServer | None = None
_server_lock = threading.Lock()


def start_proxy(host: str, port: int, upstream_host: str, upstream_port: int,
                matcher, reuse_port: bool = False, enable_dot: bool = True):
    """Start the UDP+TCP listener (and DoT if a cert exists). Returns the server."""
    global _server, _dot_server
    from dns_proxy.server import FastDNSServer
    with _server_lock:
        if _server is not None:
            return _server
        resolver = DNSShieldResolver(matcher, upstream_host, upstream_port)
        global _refresher
        if _refresher is None:
            _refresher = StateRefresher().start()
        _server = FastDNSServer(resolver, host, port, reuse_port=reuse_port)
        _server.start_thread()

        logger.info(
            f"DNS proxy listening on {host}:{port} "
            f"(UDP + TCP) → {upstream_host}:{upstream_port}"
        )

        # DNS-over-TLS on port 853 (optional — requires cert)
        if enable_dot:
            certfile, keyfile = _dot_cert_paths()
            if certfile and keyfile:
                _dot_server = DoTServer(resolver, host, certfile, keyfile)
                _dot_server.start_thread()
            else:
                logger.info(
                    "DoT (port 853) disabled — no TLS cert found. "
                    "Set dot_cert_path / dot_key_path in System Settings or place cert at "
                    "/etc/ssl/dns-shield/fullchain.pem + privkey.pem"
                )

        return _server


def get_server():
    return _server


def stop_proxy():
    global _server, _dot_server
    with _server_lock:
        if _server:
            _server.stop()
            _server = None
        if _dot_server:
            _dot_server.stop()
            _dot_server = None
