"""
Minimal DNS wire-format helpers for the fast path.

Full dnslib parse + pack costs ~60–80 µs per message in Python. For cache hits
we only need the question (to build the cache key) and the TTL positions in
the stored answer (to age them), so these helpers read just that much of the
packet. Anything unusual returns None and the caller falls back to dnslib.
"""
import struct

_HDR = struct.Struct('!HHHHHH')
_U16 = struct.Struct('!H')
_U32 = struct.Struct('!I')
_RR_FIXED = struct.Struct('!HHIH')  # type, class, ttl, rdlength

# Bytes allowed in a label for the fast path: what str(dnslib.DNSLabel) prints
# unescaped. Everything else (rare) takes the slow path so cache keys stay
# identical to the ones dnslib produces.
_SAFE = frozenset(b'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_*')

QTYPE_OPT = 41


class Query:
    __slots__ = ('txid', 'flags', 'qname', 'qtype', 'qclass', 'do', 'udp_size', 'question')

    def __init__(self, txid, flags, qname, qtype, qclass, do, udp_size, question):
        self.txid = txid
        self.flags = flags
        self.qname = qname        # lower-case, dotted, with trailing '.' (dnslib str form)
        self.qtype = qtype
        self.qclass = qclass
        self.do = do              # EDNS DO bit
        self.udp_size = udp_size  # EDNS payload size (512 without EDNS)
        self.question = question  # raw question section bytes (original case)


def _skip_name(data: bytes, pos: int) -> int:
    """Return the offset just after a (possibly compressed) name, or -1."""
    n = len(data)
    while pos < n:
        length = data[pos]
        if length == 0:
            return pos + 1
        if length & 0xC0 == 0xC0:
            return pos + 2
        if length & 0xC0:
            return -1
        pos += 1 + length
    return -1


def parse_query(data: bytes) -> Query | None:
    """Parse a standard single-question query. None = use the slow path."""
    if len(data) < 17:
        return None
    txid, flags, qd, an, ns, ar = _HDR.unpack_from(data)
    # QR=0, opcode QUERY, exactly one question, no answers/authority.
    if flags & 0xF800 or qd != 1 or an or ns or ar > 1:
        return None
    pos = 12
    labels = []
    n = len(data)
    while True:
        if pos >= n:
            return None
        length = data[pos]
        pos += 1
        if length == 0:
            break
        if length > 63 or pos + length > n:
            return None
        label = data[pos:pos + length]
        for b in label:
            if b not in _SAFE:
                return None
        labels.append(label)
        pos += length
    if pos + 4 > n:
        return None
    qtype, qclass = struct.unpack_from('!HH', data, pos)
    question = data[12:pos + 4]
    pos += 4
    qname = (b'.'.join(labels).decode('ascii').lower() + '.') if labels else '.'

    do = False
    udp_size = 512
    if ar:
        if pos >= n or data[pos] != 0:   # OPT owner must be root
            return None
        pos += 1
        if pos + 10 > n:
            return None
        rtype, rclass, ttl, rdlen = _RR_FIXED.unpack_from(data, pos)
        if rtype != QTYPE_OPT:
            return None
        do = bool(ttl & 0x8000)
        udp_size = max(512, rclass)
    return Query(txid, flags, qname, qtype, qclass, do, udp_size, question)


def ttl_slots(wire: bytes):
    """
    Offsets and values of every TTL in the answer + authority sections of a
    packed response (the OPT pseudo-RR in 'additional' is left alone, matching
    DNSCache's slow path). Returns a tuple of (offset, ttl) or None if the
    message can't be walked.
    """
    try:
        _txid, _flags, qd, an, ns, _ar = _HDR.unpack_from(wire)
        pos = 12
        for _ in range(qd):
            pos = _skip_name(wire, pos)
            if pos < 0:
                return None
            pos += 4
        slots = []
        for _ in range(an + ns):
            pos = _skip_name(wire, pos)
            if pos < 0:
                return None
            _t, _c, ttl, rdlen = _RR_FIXED.unpack_from(wire, pos)
            slots.append((pos + 4, ttl))
            pos += 10 + rdlen
        if pos > len(wire):
            return None
        return tuple(slots)
    except struct.error:
        return None


def render(wire: bytes, query: Query, slots, elapsed: int) -> bytes:
    """
    Turn a stored response into the reply for `query`: its transaction id, its
    RD bit, its original question bytes (keeps 0x20 case randomisation intact)
    and TTLs aged by `elapsed` seconds.
    """
    buf = bytearray(wire)
    _U16.pack_into(buf, 0, query.txid)
    # copy RD (0x0100) from the request; keep everything else from the stored reply
    stored_flags = _U16.unpack_from(buf, 2)[0]
    _U16.pack_into(buf, 2, (stored_flags & ~0x0100) | (query.flags & 0x0100))
    q = query.question
    buf[12:12 + len(q)] = q
    if elapsed > 0:
        for off, ttl in slots:
            _U32.pack_into(buf, off, max(1, ttl - elapsed))
    return bytes(buf)


def truncate_for_udp(wire: bytes, max_size: int) -> bytes:
    """If a UDP reply exceeds the client's payload size, send header+question
    with TC set so the client retries over TCP (RFC 1035 §4.2.1)."""
    if len(wire) <= max_size:
        return wire
    qd = _U16.unpack_from(wire, 4)[0]
    pos = 12
    for _ in range(qd):
        pos = _skip_name(wire, pos)
        if pos < 0:
            pos = 12
            qd = 0
            break
        pos += 4
    flags = _U16.unpack_from(wire, 2)[0] | 0x0200
    return wire[:2] + struct.pack('!HHHHH', flags, qd, 0, 0, 0) + wire[12:pos]
