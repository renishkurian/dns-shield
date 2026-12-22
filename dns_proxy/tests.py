"""Tests for the TCP/cache/block-mode/XFF hardening. Run: python -m unittest dns_proxy.tests"""
import socket
import struct
import threading
import time
import unittest

import dnslib

from dns_proxy import cache as cache_mod
from dns_proxy import forwarder
from dns_proxy.proxy import _block_reply


def _q(name='example.com', qtype='A', do=False):
    r = dnslib.DNSRecord.question(name, qtype)
    if do:
        r.add_ar(dnslib.EDNS0(flags='do', udp_len=4096))
    return r


class FakeUpstream:
    """UDP replies truncated; TCP replies with a full answer."""
    def __init__(self):
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(('127.0.0.1', 0))
        self.port = self.udp.getsockname()[1]
        self.tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.tcp.bind(('127.0.0.1', self.port))
        self.tcp.listen(5)
        threading.Thread(target=self._udp, daemon=True).start()
        threading.Thread(target=self._tcp, daemon=True).start()

    def _answer(self, data, tc):
        req = dnslib.DNSRecord.parse(data)
        rep = req.reply()
        rep.header.tc = 1 if tc else 0
        if not tc:
            rep.add_answer(dnslib.RR(req.q.qname, ttl=60, rdata=dnslib.A('1.2.3.4')))
        return rep.pack()

    def _udp(self):
        while True:
            data, addr = self.udp.recvfrom(4096)
            self.udp.sendto(self._answer(data, True), addr)

    def _tcp(self):
        while True:
            conn, _ = self.tcp.accept()
            (n,) = struct.unpack('!H', conn.recv(2))
            data = conn.recv(n)
            out = self._answer(data, False)
            conn.sendall(struct.pack('!H', len(out)) + out)
            conn.close()


class ForwarderTests(unittest.TestCase):
    def test_tcp_retry_on_truncation(self):
        up = FakeUpstream()
        reply = forwarder.forward(_q(), '127.0.0.1', up.port)
        self.assertFalse(reply.header.tc)
        self.assertEqual(str(reply.rr[0].rdata), '1.2.3.4')


class CacheTests(unittest.TestCase):
    def _reply(self, req, ttl=60):
        rep = req.reply()
        rep.add_answer(dnslib.RR(req.q.qname, ttl=ttl, rdata=dnslib.A('9.9.9.9')))
        return rep

    def test_hit_updates_id_and_returns_independent_objects(self):
        c = cache_mod.DNSCache(max_size=10)
        req = _q(); req.header.id = 111
        c.put(req, self._reply(req))
        req2 = _q(); req2.header.id = 222
        a, b = c.get(req2), c.get(req2)
        self.assertEqual(a.header.id, 222)
        self.assertIsNot(a, b)

    def test_ttl_counts_down(self):
        c = cache_mod.DNSCache(max_size=10)
        req = _q(); c.put(req, self._reply(req, ttl=60))
        key = c._make_key(req)
        c._cache[key].stored_at -= 10
        self.assertLessEqual(c.get(req).rr[0].ttl, 50)

    def test_do_bit_separates_entries(self):
        c = cache_mod.DNSCache(max_size=10)
        plain, do = _q(), _q(do=True)
        c.put(plain, self._reply(plain))
        self.assertIsNone(c.get(do))
        self.assertIsNotNone(c.get(plain))

    def test_lru_eviction_and_no_cache_of_errors(self):
        c = cache_mod.DNSCache(max_size=2)
        for n in ('a.test', 'b.test', 'c.test'):
            r = _q(n); c.put(r, self._reply(r))
        self.assertIsNone(c.get(_q('a.test')))
        bad = _q('bad.test'); rep = bad.reply(); rep.header.rcode = dnslib.RCODE.SERVFAIL
        rep.add_answer(dnslib.RR(bad.q.qname, ttl=60, rdata=dnslib.A('1.1.1.1')))
        c.put(bad, rep)
        self.assertIsNone(c.get(bad))


class BlockModeTests(unittest.TestCase):
    def test_modes(self):
        self.assertEqual(_block_reply(_q(), 'nxdomain').header.rcode, dnslib.RCODE.NXDOMAIN)
        self.assertEqual(_block_reply(_q(), 'refused').header.rcode, dnslib.RCODE.REFUSED)
        r = _block_reply(_q(), 'null_ip')
        self.assertEqual(str(r.rr[0].rdata), '0.0.0.0')
        r6 = _block_reply(_q(qtype='AAAA'), 'null_ip')
        self.assertEqual(str(r6.rr[0].rdata), '::')
        self.assertEqual(len(_block_reply(_q(qtype='MX'), 'null_ip').rr), 0)


class ClientIpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from django.conf import settings
        if not settings.configured:
            settings.configure(TRUSTED_PROXIES=['127.0.0.1', '::1'])

    def _req(self, remote, xff=None):
        class R:
            META = {'REMOTE_ADDR': remote}
        if xff:
            R.META['HTTP_X_FORWARDED_FOR'] = xff
        return R

    def test_untrusted_peer_cannot_spoof(self):
        from dns.net_utils import get_client_ip
        self.assertEqual(get_client_ip(self._req('203.0.113.5', '10.0.0.1')), '203.0.113.5')

    def test_trusted_proxy_uses_real_client(self):
        from dns.net_utils import get_client_ip
        self.assertEqual(get_client_ip(self._req('127.0.0.1', '192.168.1.50')), '192.168.1.50')

    def test_spoofed_leading_entry_ignored(self):
        from dns.net_utils import get_client_ip
        self.assertEqual(get_client_ip(self._req('127.0.0.1', '10.9.9.9, 198.51.100.7')), '198.51.100.7')


if __name__ == '__main__':
    unittest.main()


class RateLimiterTests(unittest.TestCase):
    def test_window_and_limit(self):
        from dns_proxy import proxy
        ip = '10.9.9.9'
        proxy._rate_limiter.pop(ip, None)
        self.assertTrue(all(proxy._check_rate_limit(ip, limit=5, window_sec=60) for _ in range(5)))
        self.assertFalse(proxy._check_rate_limit(ip, limit=5, window_sec=60))
        # A zero-length window forgets everything immediately.
        self.assertTrue(proxy._check_rate_limit(ip, limit=5, window_sec=0))


class CacheGroupIsolationTests(unittest.TestCase):
    def test_group_scoped_entries_and_ttl_info(self):
        c = cache_mod.DNSCache(max_size=10)
        req = _q('grp.example')
        rep = req.reply()
        rep.add_answer(dnslib.RR(req.q.qname, ttl=120, rdata=dnslib.A('1.1.1.1')))
        c.put(req, rep, group_id=1)
        self.assertIsNone(c.get(req, group_id=2))
        resp, remaining, ttl = c.get_with_ttl(req, group_id=1)
        self.assertIsNotNone(resp)
        self.assertEqual(ttl, 120)
        self.assertGreater(remaining, 100)
        c.evict(req, group_id=1)
        self.assertIsNone(c.get(req, group_id=1))


class SuffixMatchTests(unittest.TestCase):
    def test_parent_walk(self):
        from dns_proxy.matcher import Matcher
        idx = {'example.com': '*.example.com'}
        self.assertEqual(Matcher._suffix_match('a.b.example.com', idx), 'example.com')
        self.assertEqual(Matcher._suffix_match('example.com', idx), 'example.com')
        self.assertIsNone(Matcher._suffix_match('notexample.com', idx))


class WireFastPathTests(unittest.TestCase):
    def test_key_matches_dnslib_and_ttl_aging(self):
        from dns_proxy import wire
        req = _q('Mixed.Example.ORG', 'AAAA', do=True)
        q = wire.parse_query(req.pack())
        self.assertIsNotNone(q)
        c = cache_mod.DNSCache(max_size=10)
        self.assertEqual((q.qname, q.qtype, q.qclass, q.do, None), c._make_key(req))
        self.assertEqual(q.udp_size, 4096)

        rep = req.reply()
        rep.add_answer(dnslib.RR(req.q.qname, dnslib.QTYPE.AAAA, ttl=300, rdata=dnslib.AAAA('::1')))
        rep.add_auth(dnslib.RR('example.org', dnslib.QTYPE.SOA, ttl=900, rdata=dnslib.SOA('ns', 'h')))
        slots = wire.ttl_slots(rep.pack())
        self.assertEqual([t for _, t in slots], [300, 900])

        other = _q('mixed.example.org', 'AAAA', do=True)
        other.header.rd = 0
        oq = wire.parse_query(other.pack())
        out = dnslib.DNSRecord.parse(wire.render(rep.pack(), oq, slots, 100))
        self.assertEqual(out.header.id, other.header.id)
        self.assertEqual(str(out.q.qname), 'mixed.example.org.')
        self.assertEqual(out.header.rd, 0)
        self.assertEqual([rr.ttl for rr in out.rr + out.auth], [200, 800])

    def test_unusual_queries_fall_back(self):
        from dns_proxy import wire
        self.assertIsNone(wire.parse_query(b'\x00' * 5))
        resp = _q('a.example').reply().pack()            # a response, not a query
        self.assertIsNone(wire.parse_query(resp))

    def test_truncate_for_udp(self):
        from dns_proxy import wire
        req = _q('big.example', 'TXT')
        rep = req.reply()
        for i in range(40):
            rep.add_answer(dnslib.RR(req.q.qname, dnslib.QTYPE.TXT, ttl=60, rdata=dnslib.TXT('x' * 50)))
        packed = rep.pack()
        self.assertGreater(len(packed), 512)
        out = dnslib.DNSRecord.parse(wire.truncate_for_udp(packed, 512))
        self.assertEqual(out.header.tc, 1)
        self.assertEqual(len(out.rr), 0)
        self.assertEqual(str(out.q.qname), 'big.example.')
        self.assertIs(wire.truncate_for_udp(b'short', 512), b'short')


class BlockPageModeTests(unittest.TestCase):
    class M:
        block_page_ip = '192.168.0.50'

    def test_a_points_at_block_page_with_short_ttl(self):
        from dns_proxy.proxy import BLOCK_PAGE_TTL
        r = _block_reply(dnslib.DNSRecord.question('ads.example.com', 'A'), 'block_page', self.M)
        self.assertEqual(str(r.rr[0].rdata), '192.168.0.50')
        self.assertEqual(r.rr[0].ttl, BLOCK_PAGE_TTL)

    def test_other_types_are_nodata(self):
        for qt in ('AAAA', 'HTTPS'):
            r = _block_reply(dnslib.DNSRecord.question('ads.example.com', qt), 'block_page', self.M)
            self.assertEqual(r.header.rcode, dnslib.RCODE.NOERROR)
            self.assertEqual(len(r.rr), 0)

    def test_no_ip_falls_back_to_nxdomain(self):
        class NoIp:
            block_page_ip = ''
        r = _block_reply(dnslib.DNSRecord.question('ads.example.com', 'A'), 'block_page', NoIp)
        self.assertEqual(r.header.rcode, dnslib.RCODE.NXDOMAIN)


class TemporaryAllowMatchTests(unittest.TestCase):
    def test_exact_parent_and_expiry(self):
        from dns_proxy.proxy import _ClientState, _temp_allow_match
        now = time.time()
        st = _ClientState(temp_allow={'10.0.0.5': {'proxysite.com': now + 60, 'old.example': now - 1}})
        self.assertEqual(_temp_allow_match(st, '10.0.0.5', 'proxysite.com'), 'proxysite.com')
        self.assertEqual(_temp_allow_match(st, '10.0.0.5', 'WWW.ProxySite.com.'), 'proxysite.com')
        self.assertIsNone(_temp_allow_match(st, '10.0.0.5', 'notproxysite.com'))
        self.assertIsNone(_temp_allow_match(st, '10.0.0.5', 'old.example'))
        self.assertIsNone(_temp_allow_match(st, '10.0.0.6', 'proxysite.com'))


class StreamTests(unittest.TestCase):
    """One TCP/TLS connection carrying several queries at once."""

    class Resolver:
        def fast_resolve(self, data, client_ip):
            return (data, None, None) if b'cached' in data else (None, None, None)

        def slow_resolve(self, data, *args):
            time.sleep(0.4 if b'slow' in data else 0.01)
            return data

    def ask(self, *messages):
        import asyncio
        from concurrent.futures import ThreadPoolExecutor
        from dns_proxy.server import serve_stream

        async def run():
            pool = ThreadPoolExecutor(8)
            server = await asyncio.start_server(
                lambda r, w: serve_stream(r, w, self.Resolver(), pool, 1), '127.0.0.1', 0)
            reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname())
            writer.write(b''.join(struct.pack('!H', len(m)) + m for m in messages))
            writer.write_eof()   # pending replies must still arrive
            out = []
            for _ in messages:
                (n,) = struct.unpack('!H', await reader.readexactly(2))
                out.append(await reader.readexactly(n))
            writer.close()
            server.close()
            pool.shutdown()
            return out
        return asyncio.run(run())

    def test_slow_name_does_not_block_others(self):
        self.assertEqual(self.ask(b'slow', b'quick', b'cached')[-1], b'slow')

    def test_queries_run_in_parallel(self):
        start = time.monotonic()
        self.assertEqual(len(self.ask(*[b'slow%d' % i for i in range(6)])), 6)
        self.assertLess(time.monotonic() - start, 1.2)


class PresenceTests(unittest.TestCase):
    def setUp(self):
        from dns_proxy import presence
        self.p = presence
        presence._seen.clear()
        presence._tls_open.clear()

    def test_latest_transport_and_window(self):
        self.p.mark('10.0.0.1')
        self.p.mark('10.0.0.2', secure=True)
        self.p.mark('127.0.0.1')
        self.assertEqual({d['ip']: d['private_dns'] for d in self.p.active()},
                         {'10.0.0.1': False, '10.0.0.2': True})
        self.assertEqual(self.p.active(time.time() + self.p.ACTIVE_WINDOW + 5), [])
        self.assertEqual(self.p._seen, {})

    def test_open_connections(self):
        for _ in range(2):
            self.p.tls_opened('10.0.0.1')
        self.p.mark('10.0.0.1')
        self.p.tls_closed('10.0.0.1')
        self.assertEqual(self.p.active()[0]['connections'], 1)
        self.p.tls_closed('10.0.0.1')
        self.assertEqual(self.p._tls_open, {})

    def test_spoofed_sources_are_bounded(self):
        for i in range(self.p.MAX_TRACKED + 50):
            self.p.mark(f'10.{i >> 8}.{i & 255}.1')
        self.assertEqual(len(self.p._seen), self.p.MAX_TRACKED)

    def test_anonymized_devices_merge(self):
        from dns_proxy.proxy import _anonymized_ip_cached
        self.p.mark('10.0.0.1')
        self.p.mark('10.0.0.2', secure=True)
        out = self.p.masked(self.p.active(), _anonymized_ip_cached)
        self.assertEqual([(d['ip'], d['private_dns']) for d in out], [('10.0.0.0', True)])

    def test_private_dns_connection_is_answered_and_counted(self):
        import asyncio
        from dns_proxy.proxy import DoTServer
        dot = DoTServer(StreamTests.Resolver(), '127.0.0.1', '', '')

        async def run():
            server = await asyncio.start_server(dot._handle, '127.0.0.1', 0)
            reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname())
            writer.write(struct.pack('!H', 6) + b'cached')
            reply = await asyncio.wait_for(reader.readexactly(8), 5)
            during = dict(self.p._tls_open)
            writer.close()
            for _ in range(50):
                if not self.p._tls_open:
                    break
                await asyncio.sleep(0.02)
            server.close()
            return reply, during
        reply, during = asyncio.run(run())
        self.assertEqual(reply[2:], b'cached')
        self.assertEqual(during, {'127.0.0.1': 1})
        self.assertEqual(self.p._tls_open, {})
        self.assertGreater(self.p._seen['127.0.0.1'][1], 0)

    def test_stream_marks_the_client(self):
        StreamTests().ask(b'cached')
        self.assertIn('127.0.0.1', self.p._seen)


class PrivateNameTests(unittest.TestCase):
    """Real TLS connections to the DoT server and its relay listener."""

    class Resolver:
        class matcher:
            block_mode, block_page_ip = 'block_page', '192.168.0.50'

        def fast_resolve(self, data, client_ip):
            return data + client_ip.encode(), None, None

    @classmethod
    def setUpClass(cls):
        import subprocess
        import tempfile
        from unittest import mock
        from dns_proxy import private_names, proxy
        cls.names = private_names
        cls.dir = tempfile.TemporaryDirectory()
        cert, key = f'{cls.dir.name}/c.pem', f'{cls.dir.name}/k.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-keyout', key,
                        '-out', cert, '-subj', '/CN=t'], check=True, capture_output=True)
        ports = []
        for _ in range(2):
            with socket.socket() as s:
                s.bind(('127.0.0.1', 0))
                ports.append(s.getsockname()[1])
        cls.direct, cls.relay = ports
        cls.patches = [mock.patch.object(proxy, 'DOT_PORT', cls.direct),
                       mock.patch.object(proxy, 'RELAY_PORT', cls.relay),
                       mock.patch.object(private_names, 'REFRESH_INTERVAL', 0.05)]
        for p in cls.patches:
            p.start()
        cls.server = proxy.DoTServer(cls.Resolver(), '127.0.0.1', cert, key)
        cls.server.start_thread()
        for _ in range(100):
            if cls.server._relay:
                break
            time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        for p in cls.patches:
            p.stop()
        cls.dir.cleanup()

    def setUp(self):
        self.names._names = {'mum-abc.shield.test': '10.53.53.7'}
        self.names._domain = 'shield.test'
        self.addCleanup(setattr, self.names, '_names', {})

    def connect(self, port, name):
        import ssl
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        raw = socket.create_connection(('127.0.0.1', port), 5)
        self.addCleanup(raw.close)
        conn = ctx.wrap_socket(raw, server_hostname=name)
        self.addCleanup(conn.close)
        return conn

    def ask(self, conn):
        conn.sendall(struct.pack('!H', 2) + b'q=')
        return conn.recv(100)[2:]

    def test_relay_serves_only_listed_names(self):
        self.assertEqual(self.ask(self.connect(self.relay, 'MUM-abc.shield.test')), b'q=10.53.53.7')
        for name in ('shield.test', 'mum-abd.shield.test', None):
            with self.subTest(name), self.assertRaises(OSError):
                if not self.ask(self.connect(self.relay, name)):
                    raise ConnectionError('closed without an answer')

    def test_home_connections_need_no_name(self):
        self.assertEqual(self.ask(self.connect(self.direct, 'shield.test')), b'q=127.0.0.1')
        self.assertEqual(self.ask(self.connect(self.direct, 'mum-abc.shield.test')), b'q=10.53.53.7')

    def test_direct_connections_from_the_internet_need_a_name(self):
        from unittest import mock
        from dns_proxy import proxy
        self.assertFalse(proxy._from_home('8.8.8.8'))
        self.assertTrue(proxy._from_home('192.168.0.71'))
        with mock.patch.object(proxy, '_from_home', return_value=False):
            self.assertEqual(self.ask(self.connect(self.direct, 'mum-abc.shield.test')), b'q=10.53.53.7')
            with self.assertRaises(OSError):
                if not self.ask(self.connect(self.direct, 'shield.test')):
                    raise ConnectionError('closed without an answer')

    def test_removed_name_is_disconnected(self):
        conn = self.connect(self.relay, 'mum-abc.shield.test')
        self.assertTrue(self.ask(conn))
        self.names._names = {}
        conn.settimeout(3)
        self.assertEqual(conn.recv(10), b'')

    def test_block_page_fails_fast_away_from_home(self):
        from types import SimpleNamespace
        from dns_proxy.proxy import _without_block_page
        reply = _block_reply(_q('ad.example'), 'block_page', SimpleNamespace(block_page_ip='192.168.0.50')).pack()
        out = dnslib.DNSRecord.parse(_without_block_page(reply, '192.168.0.50'))
        self.assertEqual(str(out.rr[0].rdata), '0.0.0.0')
        local = _q('nas.example').reply()
        local.add_answer(*dnslib.RR.fromZone('nas.example 300 A 192.168.0.50'))
        self.assertEqual(_without_block_page(local.pack(), '192.168.0.50'), local.pack())

    def test_phone_name_resolves_to_the_home_address(self):
        from dns_proxy.local_dns import LocalDnsStore
        store = LocalDnsStore.__new__(LocalDnsStore)
        store._lock = threading.RLock()
        store.a_records, store.cname_records = {'shield.test': {'ip': '192.168.0.50', 'ttl': 60}}, {}
        rr = store.resolve(_q('mum-abc.shield.test'))[0].rr[0]
        self.assertEqual((str(rr.rname), str(rr.rdata)), ('mum-abc.shield.test.', '192.168.0.50'))
        self.assertIsNone(store.resolve(_q('other.shield.test')))


class LocalNameTests(unittest.TestCase):
    def test_local_name_never_leaks_public_https_records(self):
        from dns_proxy.local_dns import LocalDnsStore
        store = LocalDnsStore.__new__(LocalDnsStore)
        store._lock = threading.RLock()
        store.a_records, store.cname_records = {'nas.example': {'ip': '192.168.0.9', 'ttl': 60}}, {}
        self.assertEqual(str(store.resolve(_q('nas.example'))[0].rr[0].rdata), '192.168.0.9')
        for qtype in ('AAAA', 'HTTPS'):
            self.assertEqual(store.resolve(_q('nas.example', qtype))[0].rr, [])
        self.assertIsNone(store.resolve(_q('nas.example', 'MX')))
