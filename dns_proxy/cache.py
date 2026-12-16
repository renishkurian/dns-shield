import time
import threading
import dnslib
from collections import OrderedDict

from dns_proxy import wire

ANSWER = 'answer'
VERDICT = 'verdict'   # a block decision (e.g. gravity, DGA, CNAME uncloaking)


class _Entry:
    __slots__ = ('packed', 'stored_at', 'expiry', 'slots', 'kind', 'meta')

    def __init__(self, packed, stored_at, expiry, slots, kind, meta):
        self.packed = packed
        self.stored_at = stored_at
        self.expiry = expiry
        self.slots = slots      # TTL offsets in packed (None = fast path unusable)
        self.kind = kind
        self.meta = meta        # logging info for fast-path hits


def _dnssec_ok(request: dnslib.DNSRecord) -> bool:
    """True if the request carries an EDNS0 OPT record with the DO bit set."""
    for rr in request.ar:
        if rr.rtype == dnslib.QTYPE.OPT and (rr.ttl & 0x8000):
            return True
    return False


class DNSCache:
    """
    Thread-safe LRU response cache.

    Entries are stored as wire bytes and re-parsed on every hit, so concurrent
    threads never share (and mutate) the same DNSRecord. TTLs in cached answers
    are reduced to the remaining lifetime. The key includes class and the DO bit
    so DNSSEC and non-DNSSEC answers are not mixed.
    """

    def __init__(self, max_size=None):
        if max_size is None:
            try:
                from django.conf import settings
                max_size = int(getattr(settings, 'DNS_CACHE_SIZE', 10000))
            except Exception:
                max_size = 10000
        self._cache = OrderedDict()
        self._lock = threading.Lock()
        self.max_size = max_size
        # Configurable via SystemSetting through Matcher.reload() -> configure()
        self.min_ttl = 0          # floor applied to every cached positive TTL
        self.max_ttl = 0          # 0 = no ceiling
        self.negative_ttl = 60    # how long to cache NXDOMAIN answers
        self.stale_grace_seconds = 3600  # serve expired entries this long if upstream fails
        self.hits = 0
        self.misses = 0

    def configure(self, min_ttl=0, max_ttl=0, negative_ttl=60, stale_grace_seconds=3600):
        with self._lock:
            self.min_ttl = max(0, int(min_ttl or 0))
            self.max_ttl = max(0, int(max_ttl or 0))
            self.negative_ttl = max(0, int(negative_ttl or 0))
            self.stale_grace_seconds = max(0, int(stale_grace_seconds or 0))

    def get(self, request: dnslib.DNSRecord, group_id=None):
        """Return a fresh cached response, or None if missing/expired."""
        resp, _stale, _remaining, _ttl = self._get_internal(request, allow_stale=False, group_id=group_id)
        return resp

    def get_with_ttl(self, request: dnslib.DNSRecord, group_id=None):
        """Return (response, seconds_remaining, original_ttl) or (None, 0, 0).
        Used by the resolver to decide when to prefetch a popular name."""
        resp, _stale, remaining, ttl = self._get_internal(request, allow_stale=False, group_id=group_id)
        if resp is None:
            self.misses += 1
            return None, 0, 0
        self.hits += 1
        return resp, remaining, ttl

    def stats(self) -> dict:
        with self._lock:
            size = len(self._cache)
        total = self.hits + self.misses
        return {
            'size': size,
            'max_size': self.max_size,
            'hits': self.hits,
            'misses': self.misses,
            'hit_ratio': round(self.hits / total * 100, 1) if total else 0.0,
        }

    def evict(self, request: dnslib.DNSRecord, group_id=None):
        key = self._make_key(request, group_id)
        with self._lock:
            self._cache.pop(key, None)

    def get_stale(self, request: dnslib.DNSRecord, group_id=None):
        """
        Return a cached response even if its TTL has expired, as long as it's
        within stale_grace_seconds of expiry. Used when the upstream resolver
        fails (timeout/SERVFAIL) so an outage doesn't break already-cached names.
        Returns (response, is_stale) or (None, False).
        """
        resp, stale, _remaining, _ttl = self._get_internal(request, allow_stale=True, group_id=group_id)
        return resp, stale

    def _get_internal(self, request: dnslib.DNSRecord, allow_stale: bool, group_id=None):
        key = self._make_key(request, group_id)
        with self._lock:
            entry = self._cache.get(key)
            if entry is None or entry.kind != ANSWER:
                return None, False, 0, 0
            packed, stored_at, expiry = entry.packed, entry.stored_at, entry.expiry
            now = time.time()
            is_stale = now >= expiry
            if is_stale:
                # Keep expired entries around until the grace window fully elapses,
                # so a later get_stale() call (triggered by an upstream failure)
                # can still serve them even though a plain get() already reported
                # them as expired.
                if now >= expiry + self.stale_grace_seconds:
                    del self._cache[key]
                    return None, False, 0, 0
                if not allow_stale:
                    return None, False, 0, 0
            else:
                self._cache.move_to_end(key)
        try:
            resp = dnslib.DNSRecord.parse(packed)
        except Exception:
            return None, False, 0, 0
        elapsed = int(now - stored_at)
        for rr in resp.rr + resp.auth:
            rr.ttl = max(1, rr.ttl - elapsed) if not is_stale else 1
        resp.header.id = request.header.id
        return resp, is_stale, max(0.0, expiry - now), int(expiry - stored_at)

    def clear(self):
        with self._lock:
            self._cache.clear()

    # ── fast path (raw wire bytes, no dnslib) ──────────────────────────────

    def get_wire(self, query: 'wire.Query', group_id=None):
        """
        Fast-path lookup straight from a parsed wire query.
        Returns (reply_bytes, entry, remaining, original_ttl) or None.
        """
        key = (query.qname, query.qtype, query.qclass, query.do, group_id)
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            now = time.time()
            if now >= entry.expiry:
                return None   # expired: slow path handles stale/refresh
            if entry.slots is None:
                return None
            self._cache.move_to_end(key)
        if entry.kind == ANSWER:
            self.hits += 1
        elapsed = int(now - entry.stored_at)
        return (wire.render(entry.packed, query, entry.slots, elapsed), entry,
                entry.expiry - now, int(entry.expiry - entry.stored_at))

    def put_verdict(self, request: dnslib.DNSRecord, reply: dnslib.DNSRecord, group_id, meta: dict,
                    ttl: int = 3600):
        """Remember a block decision so repeats skip rule evaluation entirely.
        The whole cache is cleared whenever rules reload, so this can't go stale
        with respect to rule changes."""
        packed = reply.pack()
        now = time.time()
        entry = _Entry(packed, now, now + ttl, (), VERDICT, meta)
        self._store(self._make_key(request, group_id), entry)

    def _store(self, key, entry):
        with self._lock:
            self._cache[key] = entry
            self._cache.move_to_end(key)
            while len(self._cache) > self.max_size:
                self._cache.popitem(last=False)

    def put(self, request: dnslib.DNSRecord, response: dnslib.DNSRecord, group_id=None, meta=None):
        with self._lock:
            min_ttl_floor = self.min_ttl
            max_ttl_ceiling = self.max_ttl
            negative_ttl = self.negative_ttl

        if response.header.tc:
            return

        if response.header.rcode == dnslib.RCODE.NXDOMAIN:
            # Negative caching: no records to hold TTLs, so use the configured window.
            if negative_ttl <= 0:
                return
            ttl = negative_ttl
        elif response.header.rcode == dnslib.RCODE.NOERROR:
            ttls = [rr.ttl for rr in response.rr if rr.ttl > 0]
            if not ttls:
                return  # Don't cache if no TTL (e.g. empty NODATA with no SOA minimum)
            ttl = min(ttls)
            if min_ttl_floor:
                ttl = max(ttl, min_ttl_floor)
            if max_ttl_ceiling:
                ttl = min(ttl, max_ttl_ceiling)
        else:
            return

        if meta is None:
            resolved_ip = None
            for rr in response.rr:
                if rr.rtype in (dnslib.QTYPE.A, dnslib.QTYPE.AAAA):
                    resolved_ip = str(rr.rdata)
                    break
            meta = {'resolved_ip': resolved_ip}
        packed = response.pack()
        now = time.time()
        self._store(self._make_key(request, group_id),
                    _Entry(packed, now, now + ttl, wire.ttl_slots(packed), ANSWER, meta))

    def _make_key(self, request: dnslib.DNSRecord, group_id=None):
        # group_id is part of the key: CNAME-uncloaking verdicts depend on the
        # client's group, so one group's allowed answer must not be served to
        # another group that blocks the CNAME target.
        q = request.q
        return (str(q.qname).lower(), q.qtype, q.qclass, _dnssec_ok(request), group_id)


_cache = DNSCache()


def get_cache() -> DNSCache:
    return _cache
