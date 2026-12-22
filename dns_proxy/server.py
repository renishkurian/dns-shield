"""
High-performance UDP + TCP DNS listener.

Replaces dnslib's DNSServer, which is a socketserver ThreadingMixIn: it started
a brand-new OS thread for every single UDP query, handled only one query per
TCP connection, and never truncated oversized UDP replies.

Design:
* One asyncio event loop (uvloop when installed) owns the sockets.
* Cache hits and cached block verdicts are answered inline on the loop from
  raw wire bytes (DNSShieldResolver.fast_resolve) — typically tens of µs.
* Everything else (rule evaluation + upstream I/O) runs on a bounded thread
  pool, so a slow upstream never stalls cache hits.
* With SO_REUSEPORT several worker processes can bind the same port and the
  kernel spreads clients across them (see run_proxy --workers).
"""
import asyncio
import logging
import socket
import struct
import threading
from concurrent.futures import ThreadPoolExecutor

from dns_proxy import presence

logger = logging.getLogger('dns_proxy')

try:
    import uvloop
except ImportError:  # optional speed-up
    uvloop = None

SLOW_PATH_THREADS = 64
MAX_PENDING_SLOW = 4096      # beyond this, UDP queries are dropped (flood guard)
TCP_IDLE_TIMEOUT = 10.0
TCP_MAX_CONNECTIONS = 512
STREAM_MAX_PENDING = 64       # unanswered queries allowed per TCP/TLS connection


async def serve_stream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                       resolver, pool, idle_timeout: float, secure: bool = False,
                       client_ip: str | None = None):
    """
    Answer length-prefixed DNS messages (TCP and DNS-over-TLS) until the client
    goes quiet. Queries run in parallel and replies go out as they are ready
    (RFC 7766 6.2.1.1), so one slow name can't hold up a phone's other lookups.
    """
    peer = writer.get_extra_info('peername')
    client_ip = client_ip or (peer[0] if peer else '0.0.0.0')
    loop = asyncio.get_running_loop()
    slots = asyncio.Semaphore(STREAM_MAX_PENDING)
    pending = set()

    def send(reply):
        if not writer.is_closing():
            writer.write(struct.pack('!H', len(reply)) + reply)

    async def slow(data, rate_state):
        try:
            reply = await loop.run_in_executor(pool, resolver.slow_resolve, data, client_ip, rate_state, 'tcp', None)
            if reply is not None:
                send(reply)
        except Exception as exc:
            logger.debug(f"stream query from {client_ip} failed: {exc}")
        finally:
            slots.release()

    try:
        while True:
            header = await asyncio.wait_for(reader.readexactly(2), idle_timeout)
            (length,) = struct.unpack('!H', header)
            if length == 0:
                break
            data = await asyncio.wait_for(reader.readexactly(length), idle_timeout)
            presence.mark(client_ip, secure)
            reply, _q, rate_state = resolver.fast_resolve(data, client_ip)
            if reply is not None:
                send(reply)
            else:
                await slots.acquire()
                task = loop.create_task(slow(data, rate_state))
                pending.add(task)
                task.add_done_callback(pending.discard)
            await writer.drain()
    except (asyncio.IncompleteReadError, asyncio.TimeoutError, OSError):
        pass
    except Exception as exc:
        logger.debug(f"stream client {client_ip} error: {exc}")
    finally:
        try:
            if pending:
                await asyncio.wait(pending, timeout=idle_timeout)
            writer.close()
        except Exception:
            pass


class _UDPProtocol(asyncio.DatagramProtocol):
    def __init__(self, server: 'FastDNSServer'):
        self.server = server
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        srv = self.server
        client_ip = addr[0]
        presence.mark(client_ip)
        try:
            reply, q, rate_state = srv.resolver.fast_resolve(data, client_ip)
        except Exception as exc:
            logger.debug(f"fast path error: {exc}")
            reply, q, rate_state = None, None, None
        if reply is not None:
            self.transport.sendto(reply, addr)
            return
        if srv.pending >= MAX_PENDING_SLOW:
            srv.dropped += 1
            return
        srv.pending += 1
        udp_size = q.udp_size if q is not None else None
        fut = srv.loop.run_in_executor(srv.pool, srv.resolver.slow_resolve,
                                       data, client_ip, rate_state, 'udp', udp_size)
        fut.add_done_callback(lambda f, a=addr: self._done(f, a))

    def _done(self, fut, addr):
        self.server.pending -= 1
        try:
            reply = fut.result()
        except Exception as exc:
            logger.debug(f"slow path error: {exc}")
            return
        if reply is not None and self.transport is not None:
            self.transport.sendto(reply, addr)

    def error_received(self, exc):
        logger.debug(f"UDP socket error: {exc}")


class FastDNSServer:
    def __init__(self, resolver, host: str, port: int, reuse_port: bool = False):
        self.resolver = resolver
        self.host = host
        self.port = port
        self.reuse_port = reuse_port
        self.pool = ThreadPoolExecutor(max_workers=SLOW_PATH_THREADS, thread_name_prefix='dns-slow')
        self.loop: asyncio.AbstractEventLoop | None = None
        self.pending = 0
        self.dropped = 0
        self._tcp_conns = 0
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._udp_transport = None
        self._tcp_server = None

    # ── TCP ─────────────────────────────────────────────────────────────────

    async def _tcp_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        if self._tcp_conns >= TCP_MAX_CONNECTIONS:
            writer.close()
            return
        self._tcp_conns += 1
        try:
            await serve_stream(reader, writer, self.resolver, self.pool, TCP_IDLE_TIMEOUT)
        finally:
            self._tcp_conns -= 1

    # ── lifecycle ───────────────────────────────────────────────────────────

    def _udp_socket(self) -> socket.socket:
        family = socket.AF_INET6 if ':' in self.host else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if self.reuse_port:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        for opt in (socket.SO_RCVBUF, socket.SO_SNDBUF):
            try:
                sock.setsockopt(socket.SOL_SOCKET, opt, 4 * 1024 * 1024)
            except OSError:
                pass
        sock.bind((self.host, self.port))
        sock.setblocking(False)
        return sock

    async def _main(self):
        self.loop = asyncio.get_running_loop()
        try:
            self._udp_transport, _ = await self.loop.create_datagram_endpoint(
                lambda: _UDPProtocol(self), sock=self._udp_socket())
            self._tcp_server = await asyncio.start_server(
                self._tcp_client, host=self.host, port=self.port,
                reuse_address=True, reuse_port=self.reuse_port or None, backlog=1024)
        except BaseException as exc:
            self._error = exc
            self._ready.set()
            raise
        self._ready.set()
        async with self._tcp_server:
            await self._tcp_server.serve_forever()

    def _run(self):
        try:
            if uvloop is not None:
                uvloop.run(self._main())
            else:
                asyncio.run(self._main())
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            if self._error is None:
                self._error = exc
            logger.error(f"DNS server loop stopped: {exc}")
        finally:
            self._ready.set()

    def start_thread(self):
        self._thread = threading.Thread(target=self._run, name='dns-server', daemon=True)
        self._thread.start()
        self._ready.wait(10)
        if self._error is not None:
            raise self._error
        logger.info(f"Fast DNS server on {self.host}:{self.port} (UDP+TCP, "
                    f"{'uvloop' if uvloop else 'asyncio'}{', SO_REUSEPORT' if self.reuse_port else ''})")

    def stop(self):
        loop = self.loop
        if loop is None:
            return

        def _close():
            if self._udp_transport is not None:
                self._udp_transport.close()
            if self._tcp_server is not None:
                self._tcp_server.close()
        try:
            loop.call_soon_threadsafe(_close)
        except RuntimeError:
            pass
        self.pool.shutdown(wait=False, cancel_futures=True)

    def stats(self) -> dict:
        return {'slow_pending': self.pending, 'dropped': self.dropped, 'tcp_connections': self._tcp_conns}
