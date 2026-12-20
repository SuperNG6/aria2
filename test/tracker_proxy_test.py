#!/usr/bin/env python3
"""Local end-to-end tests. Run with ARIA2C=/path/to/aria2c python3 <this file>."""

import base64
import hashlib
import http.client
import http.server
import json
import os
import select
import socket
import socketserver
import ssl
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path

ARIA2C = str(Path(os.environ.get("ARIA2C", "src/aria2c")).resolve())
LOCAL = "127.0.0.1"
PROXY_SOURCE = "127.0.0.2"
PAYLOAD = bytes(range(256)) * 256
SECRET = "private-tracker-token"


def encode(value):
    if isinstance(value, dict):
        return b"d" + b"".join(encode(k) + encode(value[k]) for k in sorted(value)) + b"e"
    if isinstance(value, list):
        return b"l" + b"".join(map(encode, value)) + b"e"
    if isinstance(value, int):
        return b"i%d" % value + b"e"
    if isinstance(value, str):
        value = value.encode()
    return b"%d:" % len(value) + value


INFO = {
    "length": len(PAYLOAD),
    "name": "sample.bin",
    "piece length": len(PAYLOAD),
    "pieces": hashlib.sha1(PAYLOAD).digest(),
}
HASH = hashlib.sha1(encode(INFO)).hexdigest()


def unused_port():
    with socket.socket() as s:
        s.bind((LOCAL, 0))
        return s.getsockname()[1]


def wait_until(predicate, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("Timed out waiting for " + repr(predicate))


def read_exact(s, length):
    buf = b""
    while len(buf) < length:
        part = s.recv(length - len(buf))
        if not part:
            raise EOFError
        buf += part
    return buf


def read_address(s):
    kind = read_exact(s, 1)[0]
    if kind == 3:
        host = read_exact(s, read_exact(s, 1)[0]).decode()
    elif kind in (1, 4):
        host = socket.inet_ntop(
            socket.AF_INET if kind == 1 else socket.AF_INET6,
            read_exact(s, 4 if kind == 1 else 16),
        )
    else:
        raise ValueError("bad address type")
    return host, struct.unpack("!H", read_exact(s, 2))[0]


class UdpTracker(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        server = self.server
        server.requests.append((self.client_address, data))
        if data.startswith(b"d"):  # A local DHT bootstrap observer.
            return
        connection, action, tx = struct.unpack_from("!QII", data)
        if action == 0 and connection == 0x41727101980:
            reply = struct.pack("!IIQ", 0, tx, server.port)
        elif action == 1 and connection == server.port:
            reply = struct.pack("!IIIII", 1, tx, 1, 0, 1) + server.peers
        else:
            return
        sock.sendto(reply, self.client_address)


def udp_associate(control, proxy):
    with socket.socket(proxy.address_family, socket.SOCK_DGRAM) as udp:
        ipv6 = proxy.address_family == socket.AF_INET6
        udp.bind(("::1" if ipv6 else LOCAL, 0))
        port = udp.getsockname()[1]
        control.sendall(
            bytes([5, 0, 0, 4 if ipv6 else 1])
            + bytes(16 if ipv6 else 4)
            + struct.pack("!H", port)
        )
        while True:
            ready = select.select([control, udp], [], [], 8)[0]
            if not ready or control in ready:
                return
            frame, client = udp.recvfrom(2048)
            if frame[:3] != bytes(3):
                raise ValueError("invalid UDP header")
            kind = frame[3]
            if kind == 3:
                address = frame[5 : 5 + frame[4]].decode()
                pos = 5 + frame[4]
            else:
                pos = 8 if kind == 1 else 20
                address = socket.inet_ntop(
                    socket.AF_INET if kind == 1 else socket.AF_INET6, frame[4:pos]
                )
            target = struct.unpack_from("!H", frame, pos)[0]
            payload = frame[pos + 2 :]
            proxy.datagrams.append((port, address, target, payload))
            if proxy.drop_control:
                proxy.drop_control = False
                return
            if target not in proxy.allowed:
                continue
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as upstream:
                upstream.bind((PROXY_SOURCE, 0))
                upstream.settimeout(3)
                upstream.sendto(payload, (LOCAL, target))
                reply, _ = upstream.recvfrom(2048)
            if proxy.tracker_ipv6:
                header = bytes([0, 0, 0, 4]) + socket.inet_pton(socket.AF_INET6, "::1")
            else:
                header = bytes([0, 0, 0, 1]) + socket.inet_aton(LOCAL)
            header += struct.pack("!H", target)
            if proxy.noise:
                # All of these are invalid. Any accepted CONNECT would make
                # the next announce use a bogus connection ID.
                fake = reply[:8] + bytes(8)
                udp.sendto(header + b"x", client)
                udp.sendto(header[:2] + b"\1" + header[3:] + fake, client)
                wrong_tx = bytearray(fake)
                wrong_tx[4] ^= 1
                udp.sendto(header + wrong_tx, client)
                udp.sendto(header[:8] + bytes(2) + fake, client)
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as foreign:
                    foreign.sendto(header + fake, client)
            udp.sendto(header + reply, client)


class Proxy(socketserver.BaseRequestHandler):
    def handle(self):
        s, server = self.request, self.server
        s.settimeout(8)
        try:
            version, methods = read_exact(s, 2)
            offered = read_exact(s, methods)
            server.greetings.append((version, offered))
            if server.stall:
                s.recv(1)
                return
            method = 2 if server.auth else 0
            s.sendall(bytes([5, method]))
            if method == 2:
                version, length = read_exact(s, 2)
                user = read_exact(s, length)
                password = read_exact(s, read_exact(s, 1)[0])
                ok = (version, user, password) == (1, *server.auth)
                s.sendall(bytes([1, int(not ok)]))
                if not ok:
                    return
            version, cmd, rsv = read_exact(s, 3)
            host, port = read_address(s)
            server.requests.append((cmd, host, port))
            if (version, rsv) != (5, 0):
                raise ValueError("bad SOCKS version or reserved byte")
            if cmd == 3 and server.udp:
                udp_associate(s, server)
            elif cmd == 1 and port in server.allowed:
                with socket.create_connection(
                    (LOCAL, port), 4, source_address=(PROXY_SOURCE, 0)
                ) as upstream:
                    s.sendall(bytes([5, 0, 0, 1]) + bytes(6))
                    while True:
                        ready = select.select([s, upstream], [], [], 8)[0]
                        if not ready:
                            return
                        for src in ready:
                            data = src.recv(65536)
                            if not data:
                                return
                            (upstream if src is s else s).sendall(data)
            else:
                s.sendall(bytes([5, 7, 0, 1]) + bytes(6))
        except (EOFError, OSError):
            return


class Tracker(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        server = self.server
        server.requests.append((self.client_address[0], self.headers["Host"], self.path))
        if server.redirect:
            self.send_response(302)
            self.send_header("Location", server.redirect)
            self.end_headers()
            return
        data = PAYLOAD if self.path == "/file" else encode({"interval": 1, "peers": server.peers})
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class TrackerProxyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        self.env["HOME"] = str(self.root)
        self.args = [
            ARIA2C,
            "--no-conf",
            "--enable-dht=false",
            "--enable-dht6=false",
            "--enable-peer-exchange=false",
            "--bt-enable-lpd=false",
            "--disable-ipv6=true",
            "--file-allocation=none",
            "--seed-time=0",
            "--summary-interval=0",
            "--bt-tracker-connect-timeout=2",
            "--bt-tracker-timeout=4",
            "--console-log-level=warn",
            "--log-level=debug",
            "--log=aria2.log",
        ]
        self.seed_port = unused_port()
        self.compact = socket.inet_aton(LOCAL) + struct.pack("!H", self.seed_port)
        self.proxy = self.new_proxy()
        self.http = self.new_http()
        self.url = f"http://tracker.invalid:{self.http.port}/{SECRET}/announce"
        self.proxy_arg = f"--bt-tracker-proxy=socks5://{LOCAL}:{self.proxy.port}"

    def serve(self, server):
        server.port = server.server_address[1]
        server.requests = []
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def new_proxy(self, ipv6=False):
        class Server(socketserver.ThreadingTCPServer):
            address_family = socket.AF_INET6 if ipv6 else socket.AF_INET

        server = Server(("::1" if ipv6 else LOCAL, 0), Proxy)
        server.allowed = set()
        server.auth = None
        server.stall = False
        server.udp = server.drop_control = server.noise = False
        server.tracker_ipv6 = False
        server.datagrams = []
        server.greetings = []
        return self.serve(server)

    def new_http(self, tls=False):
        server = http.server.ThreadingHTTPServer((LOCAL, 0), Tracker)
        server.peers = self.compact
        server.redirect = None
        if tls:
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-subj",
                    "/CN=secure.invalid",
                    "-days",
                    "1",
                    "-addext",
                    "subjectAltName=DNS:secure.invalid",
                    "-keyout",
                    "key",
                    "-out",
                    "cert",
                ],
                cwd=self.root,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(self.root / "cert", self.root / "key")
            server.names = []
            ctx.set_servername_callback(lambda s, name, ctx: server.names.append(name))
            server.socket = ctx.wrap_socket(server.socket, server_side=True)
        self.serve(server)
        self.proxy.allowed.add(server.port)
        return server

    def torrent(self, *urls):
        path = self.root / "test.torrent"
        path.write_bytes(
            encode({"announce": urls[0], "announce-list": [[u] for u in urls], "info": INFO})
        )
        return str(path)

    def start(self, cwd, *args):
        proc = subprocess.Popen(
            self.args + list(args),
            cwd=cwd,
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(self.stop, proc)
        return proc

    def stop(self, proc):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise

    def seed(self):
        folder = self.root / "seed"
        folder.mkdir()
        (folder / "sample.bin").write_bytes(PAYLOAD)
        torrent = folder / "seed.torrent"
        torrent.write_bytes(encode({"info": INFO}))
        self.seeder = self.start(
            folder,
            "--seed-time=10",
            "--seed-ratio=0",
            "--check-integrity=true",
            f"--listen-port={self.seed_port}",
            str(torrent),
        )

        def listening():
            if self.seeder.poll() is not None:
                self.fail((folder / "aria2.log").read_text()[-1200:])
            try:
                with socket.create_connection((LOCAL, self.seed_port), 0.1):
                    return True
            except OSError:
                return False

        wait_until(listening)

    def download(self, *args):
        proc = self.start(self.root, *args)
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.stop(proc)
            self.fail(self.log()[-3500:])
        self.assertEqual(proc.returncode, 0, self.log()[-3500:])
        self.assertEqual((self.root / "sample.bin").read_bytes(), PAYLOAD)
        self.assertNotIn(self.seed_port, [r[2] for r in self.proxy.requests])

    def log(self):
        path = self.root / "aria2.log"
        return path.read_text(errors="replace") if path.exists() else ""

    def test_http(self):
        self.seed()
        self.download(
            self.proxy_arg,
            "--all-proxy=http://127.0.0.1:1",
            "--no-proxy=tracker.invalid",
            self.torrent(self.url),
        )
        self.assertIn((1, "tracker.invalid", self.http.port), self.proxy.requests)
        self.assertTrue(self.http.requests)
        self.assertTrue(all(r[0] == PROXY_SOURCE for r in self.http.requests))
        self.assertIn("event=started", self.http.requests[0][2])
        self.assertNotIn(SECRET, self.log())

    def test_direct(self):
        self.seed()
        self.download(self.torrent(self.url.replace("tracker.invalid", LOCAL)))
        self.assertTrue(self.http.requests)
        self.assertTrue(all(r[0] == LOCAL for r in self.http.requests))
        self.assertEqual(self.proxy.greetings, [])

    def test_https_magnet(self):
        self.seed()
        secure = self.new_http(tls=True)
        self.http.redirect = f"https://secure.invalid:{secure.port}/announce"
        magnet = "magnet:?xt=urn:btih:" + HASH + "&tr=" + urllib.parse.quote(self.url, safe="")
        self.download(self.proxy_arg, "--ca-certificate=cert", magnet)
        self.assertTrue(secure.requests)
        self.assertEqual(set(secure.names), {"secure.invalid"})
        self.assertEqual(
            {r[1] for r in self.proxy.requests}, {"tracker.invalid", "secure.invalid"}
        )
        self.assertTrue(all(r[0] == PROXY_SOURCE for r in secure.requests + self.http.requests))

    def test_auth_config_and_failover(self):
        self.seed()
        self.proxy.auth = (b"user", b"good-secret")
        (self.root / "aria2.conf").write_text(
            f"bt-tracker-proxy=socks5://localhost:{self.proxy.port}\n"
            "bt-tracker-proxy-user=user\nbt-tracker-proxy-passwd=good-secret\n"
        )
        # Deny the first tracker at the proxy. A direct retry would be
        # visible at this local HTTP server.
        denied = self.new_http()
        self.proxy.allowed.remove(denied.port)
        self.args.remove("--no-conf")
        self.download(
            "--conf-path=aria2.conf",
            self.torrent(f"http://{LOCAL}:{denied.port}/announce", self.url),
        )
        self.assertIn((1, LOCAL, denied.port), self.proxy.requests)
        self.assertIn((1, "tracker.invalid", self.http.port), self.proxy.requests)
        self.assertFalse(denied.requests)
        self.assertTrue(all(methods == b"\x02" for _, methods in self.proxy.greetings))
        self.assertNotIn("good-secret", self.log())

    def test_auth_denied(self):
        self.proxy.auth = (b"user", b"correct")
        proc = self.start(
            self.root,
            self.proxy_arg,
            "--bt-tracker-proxy-user=user",
            "--bt-tracker-proxy-passwd=wrong-secret",
            self.torrent(self.url.replace("tracker.invalid", LOCAL)),
        )
        wait_until(lambda: "SOCKS5 authentication failed" in self.log())
        self.stop(proc)
        self.assertFalse(self.http.requests)
        self.assertNotIn("wrong-secret", self.log())
        self.assertNotIn(SECRET, self.log())

    def test_local_dns(self):
        self.seed()
        self.download(
            self.proxy_arg,
            "--bt-tracker-proxy-remote-dns=false",
            self.torrent(self.url.replace("tracker.invalid", "localhost")),
        )
        self.assertTrue(self.proxy.requests)
        self.assertEqual({r[1] for r in self.proxy.requests}, {LOCAL})
        self.assertTrue(all(r[0] == PROXY_SOURCE for r in self.http.requests))

    def test_local_dns_failure(self):
        proc = self.start(
            self.root,
            self.proxy_arg,
            "--bt-tracker-proxy-remote-dns=false",
            self.torrent(self.url),
        )
        wait_until(
            lambda: (
                "name resolution failed" in self.log().lower()
                or "failed to resolve" in self.log().lower()
            )
        )
        self.stop(proc)
        self.assertFalse(self.proxy.requests)
        self.assertFalse(self.http.requests)

    def test_bad_certificate(self):
        tls = self.new_http(tls=True)
        proc = self.start(
            self.root,
            self.proxy_arg,
            "--ca-certificate=cert",
            self.torrent(f"https://wrong.invalid:{tls.port}/announce"),
        )
        wait_until(lambda: "wrong.invalid" in tls.names)
        wait_until(lambda: "certificate" in self.log().lower())
        self.stop(proc)
        self.assertFalse(tls.requests)

    def rpc(self, method, *params, error=False):
        connection = http.client.HTTPConnection(LOCAL, self.rpc_port, timeout=3)
        try:
            body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "aria2." + method,
                    "params": ["token:local-test", *params],
                }
            )
            connection.request("POST", "/jsonrpc", body, {"Content-Type": "application/json"})
            reply = json.loads(connection.getresponse().read())
            if error:
                self.assertIn("error", reply)
                return reply["error"]
            self.assertIn("result", reply)
            return reply["result"]
        finally:
            connection.close()

    def start_rpc(self, *args):
        self.rpc_port = unused_port()
        proc = self.start(
            self.root,
            "--enable-rpc",
            "--rpc-secret=local-test",
            f"--rpc-listen-port={self.rpc_port}",
            *args,
        )

        def ready():
            if proc.poll() is not None:
                self.fail(self.log()[-1000:])
            try:
                return self.rpc("getVersion")
            except OSError:
                return False

        wait_until(ready)
        return proc

    def test_rpc_isolation(self):
        self.http.peers = b""
        second = self.new_proxy()
        second.allowed.add(self.http.port)
        self.proxy.auth = (b"u", b"rpc-password")
        self.start_rpc(
            self.proxy_arg, "--bt-tracker-proxy-user=u", "--bt-tracker-proxy-passwd=rpc-password"
        )
        self.assertNotIn("bt-tracker-proxy-passwd", self.rpc("getGlobalOption"))
        magnet = "magnet:?xt=urn:btih:" + HASH + "&tr=" + urllib.parse.quote(self.url, safe="")
        self.rpc("addUri", [magnet], {"bt-tracker-proxy": 123}, error=True)
        self.rpc("addUri", [magnet], {"bt-tracker-proxy": "http://bad:1"}, error=True)
        self.rpc("addUri", [magnet], {"bt-tracker-proxy-passwd": ""}, error=True)
        gid = self.rpc("addUri", [magnet])
        self.assertNotIn("bt-tracker-proxy-passwd", self.rpc("getOption", gid))
        other = self.url.replace("tracker.invalid", "other.invalid")
        t = encode({"announce": other, "info": dict(INFO, name="second.bin")})
        self.rpc(
            "addTorrent",
            base64.b64encode(t).decode(),
            [],
            {
                "bt-tracker-proxy": f"socks5://{LOCAL}:{second.port}",
                "bt-tracker-proxy-user": "",
                "bt-tracker-proxy-passwd": "",
            },
        )
        self.rpc("addUri", [f"http://{LOCAL}:{self.http.port}/file"])
        direct = self.url.replace("tracker.invalid", LOCAL)
        t = encode({"announce": direct, "info": dict(INFO, name="third.bin")})
        self.rpc("addTorrent", base64.b64encode(t).decode(), [], {"bt-tracker-proxy": ""})
        wait_until(
            lambda: (
                self.proxy.requests
                and second.requests
                and (self.root / "file").exists()
                and any(ip == LOCAL and SECRET in path for ip, _, path in self.http.requests)
            )
        )
        self.assertEqual({r[1] for r in self.proxy.requests}, {"tracker.invalid"})
        self.assertEqual({r[1] for r in second.requests}, {"other.invalid"})
        self.assertEqual((self.root / "file").read_bytes(), PAYLOAD)
        self.assertIn((LOCAL, f"{LOCAL}:{self.http.port}", "/file"), self.http.requests)
        self.assertNotIn("rpc-password", self.log())

    def test_handshake_timeout(self):
        self.proxy.stall = True
        self.start_rpc(self.proxy_arg, "--bt-tracker-connect-timeout=1")
        t = Path(self.torrent(self.url.replace("tracker.invalid", LOCAL))).read_bytes()
        self.rpc("addTorrent", base64.b64encode(t).decode())
        wait_until(lambda: self.proxy.greetings)
        self.assertTrue(self.rpc("getVersion"))
        wait_until(lambda: "SOCKS5 timeout" in self.log())
        self.assertFalse(self.http.requests)

    @unittest.skipUnless(socket.has_ipv6, "IPv6 disabled")
    def test_ipv6_proxy(self):
        self.seed()
        proxy = self.new_proxy(ipv6=True)
        proxy.allowed.add(self.http.port)
        self.download(
            "--disable-ipv6=false",
            f"--bt-tracker-proxy=socks5://[::1]:{proxy.port}",
            self.torrent(self.url),
        )
        self.assertIn((1, "tracker.invalid", self.http.port), proxy.requests)

    def test_lifecycle(self):
        self.seed()
        self.download(
            self.proxy_arg,
            "--bt-tracker-interval=1",
            "--seed-time=0.06",
            "--seed-ratio=0",
            self.torrent(self.url),
        )
        events = [
            urllib.parse.parse_qs(urllib.parse.urlsplit(path).query).get("event", [""])[0]
            for _, _, path in self.http.requests
        ]
        self.assertTrue({"started", "completed", "", "stopped"}.issubset(events), events)
        self.assertTrue(all(ip == PROXY_SOURCE for ip, _, _ in self.http.requests))

    def test_proxy_recovery(self):
        self.seed()
        self.proxy.allowed.clear()
        proc = self.start(
            self.root,
            self.proxy_arg,
            "--bt-tracker-interval=1",
            self.torrent(self.url.replace("tracker.invalid", LOCAL)),
        )
        wait_until(lambda: len(self.proxy.requests) >= 2)
        self.assertFalse(self.http.requests)
        self.proxy.allowed.add(self.http.port)
        self.assertEqual(proc.wait(timeout=16), 0)
        self.assertTrue(self.http.requests)
        self.assertTrue(all(ip == PROXY_SOURCE for ip, _, _ in self.http.requests))
        self.assertEqual((self.root / "sample.bin").read_bytes(), PAYLOAD)

    def new_udp(self):
        server = socketserver.UDPServer((LOCAL, 0), UdpTracker)
        server.peers = self.compact
        self.serve(server)
        self.proxy.allowed.add(server.port)
        return server

    def test_udp_no_dht(self):
        self.seed()
        tracker = self.new_udp()
        self.proxy.udp = self.proxy.noise = True
        self.proxy.auth = (b"user", b"pw")
        self.download(
            self.proxy_arg,
            "--bt-tracker-proxy-user=user",
            "--bt-tracker-proxy-passwd=pw",
            self.torrent(f"udp://tracker.invalid:{tracker.port}/announce"),
        )
        self.assertTrue(self.proxy.requests)
        self.assertTrue(all(cmd == 3 for cmd, _, _ in self.proxy.requests))
        self.assertTrue(all(addr[0] == PROXY_SOURCE for addr, _ in tracker.requests))
        self.assertEqual(self.proxy.datagrams[0][1], "tracker.invalid")
        self.assertEqual(self.proxy.datagrams[1][1], LOCAL)
        self.assertEqual(tracker.requests[1][1][16:36], bytes.fromhex(HASH))

    def test_udp_refused(self):
        self.seed()
        tracker = self.new_udp()
        self.download(
            self.proxy_arg, self.torrent(f"udp://{LOCAL}:{tracker.port}/announce", self.url)
        )
        self.assertTrue(any(cmd == 3 for cmd, _, _ in self.proxy.requests))
        self.assertFalse(tracker.requests)
        self.assertTrue(self.http.requests)

    def test_udp_direct_opt_out(self):
        self.seed()
        tracker = self.new_udp()
        dht = self.new_udp()
        self.download(
            self.proxy_arg,
            "--bt-tracker-proxy-udp=false",
            "--enable-dht=true",
            f"--dht-entry-point={LOCAL}:{dht.port}",
            self.torrent(f"udp://{LOCAL}:{tracker.port}/announce"),
        )
        self.assertFalse(self.proxy.greetings)
        self.assertTrue(tracker.requests)
        self.assertTrue(all(addr[0] == LOCAL for addr, _ in tracker.requests))
        self.assertTrue(dht.requests)
        self.assertTrue(all(data.startswith(b"d") for _, data in dht.requests))

    def test_udp_recovery_and_dht(self):
        self.seed()
        tracker = self.new_udp()
        dht = self.new_udp()
        self.proxy.udp = self.proxy.drop_control = True
        self.download(
            self.proxy_arg,
            "--enable-dht=true",
            "--bt-tracker-interval=1",
            f"--dht-entry-point={LOCAL}:{dht.port}",
            self.torrent(f"udp://tracker.invalid:{tracker.port}/announce"),
        )
        self.assertGreaterEqual(len(self.proxy.requests), 2)
        self.assertTrue(all(addr[0] == PROXY_SOURCE for addr, _ in tracker.requests))
        self.assertTrue(dht.requests)
        self.assertTrue(
            all(addr[0] == LOCAL and data.startswith(b"d") for addr, data in dht.requests)
        )
        self.assertIn("control connection closed", self.log())
        self.assertEqual({port for _, _, port, _ in self.proxy.datagrams}, {tracker.port})

    def test_udp_concurrent(self):
        first, second = self.new_udp(), self.new_udp()
        self.proxy.udp = True
        self.start_rpc(self.proxy_arg)
        expected = {}
        for name, server in [("first", first), ("second", second)]:
            server.peers = b""
            info = dict(INFO, name=name)
            expected[server.port] = hashlib.sha1(encode(info)).digest()
            t = encode({"announce": f"udp://{name}.invalid:{server.port}/announce", "info": info})
            self.rpc("addTorrent", base64.b64encode(t).decode())
        wait_until(lambda: len(first.requests) >= 2 and len(second.requests) >= 2)
        for server in [first, second]:
            self.assertEqual(server.requests[1][1][16:36], expected[server.port])

    def test_udp_timeout(self):
        tracker = self.new_udp()
        self.proxy.allowed.remove(tracker.port)
        self.proxy.udp = True
        proc = self.start(
            self.root,
            self.proxy_arg,
            "--bt-tracker-timeout=1",
            self.torrent(f"udp://{LOCAL}:{tracker.port}/announce"),
        )
        wait_until(lambda: "SOCKS5 UDP tracker timeout" in self.log())
        self.stop(proc)
        self.assertFalse(tracker.requests)

    def test_invalid_cli(self):
        for arg in [
            "http://127.0.0.1:1",
            "socks5://user:bad-secret@localhost:1",
            "socks5://foo:0",
            "socks5://[foobar]:123",
        ]:
            result = subprocess.run(
                self.args + ["--bt-tracker-proxy=" + arg, self.torrent(self.url)],
                cwd=self.root,
                env=self.env,
                capture_output=True,
                timeout=3,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"bt-tracker-proxy", result.stderr)
            self.assertNotIn(b"bad-secret", result.stderr)

    def test_proxy_offline(self):
        with socket.socket() as unavailable:
            # Bound, deliberately not listening.
            unavailable.bind((LOCAL, 0))
            port = unavailable.getsockname()[1]
            proc = self.start(
                self.root,
                f"--bt-tracker-proxy=socks5://{LOCAL}:{port}",
                self.torrent(self.url.replace("tracker.invalid", LOCAL)),
            )
            wait_until(lambda: "SOCKS5 proxy connection failed" in self.log())
            self.stop(proc)
            self.assertFalse(self.http.requests)

    def test_webseed_and_extra_tracker(self):
        self.http.peers = b""
        t = self.root / "web.torrent"
        t.write_bytes(encode({"url-list": f"http://{LOCAL}:{self.http.port}/file", "info": INFO}))
        self.download(self.proxy_arg, "--bt-tracker=" + self.url, "--split=1", str(t))
        self.assertIn((LOCAL, f"{LOCAL}:{self.http.port}", "/file"), self.http.requests)
        self.assertTrue(any(ip == PROXY_SOURCE for ip, _, _ in self.http.requests))
        self.assertTrue(all(host == "tracker.invalid" for _, host, _ in self.proxy.requests))

    def test_legacy_http_proxy(self):
        self.seed()
        self.download(f"--http-proxy=http://{LOCAL}:{self.http.port}", self.torrent(self.url))
        self.assertTrue(self.http.requests)
        self.assertTrue(all(path.startswith(self.url) for _, _, path in self.http.requests))
        self.assertEqual(self.proxy.requests, [])

    def test_peer_survives_proxy_failure(self):
        self.seed()
        proc = self.start(
            self.root,
            self.proxy_arg,
            "--bt-tracker-interval=1",
            "--disk-cache=0",
            "--max-download-limit=8K",
            self.torrent(self.url),
        )
        file = self.root / "sample.bin"
        wait_until(lambda: file.exists() and 0 < file.stat().st_size < len(PAYLOAD))
        self.proxy.allowed.clear()
        wait_until(lambda: "SOCKS5 request rejected" in self.log())
        self.assertEqual(proc.wait(timeout=20), 0)
        self.assertEqual(file.read_bytes(), PAYLOAD)
        self.assertTrue(all(addr == PROXY_SOURCE for addr, _, _ in self.http.requests))

    def test_cancel(self):
        self.proxy.udp = True
        tracker = self.new_udp()
        self.proxy.allowed.remove(tracker.port)
        proc = self.start_rpc(
            self.proxy_arg, "--bt-tracker-timeout=40", "--bt-tracker-connect-timeout=40"
        )
        fd_dir = Path(f"/proc/{proc.pid}/fd")

        def socket_count():
            return sum(entry.is_socket() for entry in fd_dir.iterdir()) if fd_dir.exists() else 0

        baseline = socket_count()
        for n in range(6):
            self.proxy.stall = n % 2 == 1
            url = (
                self.url if self.proxy.stall else f"udp://tracker.invalid:{tracker.port}/announce"
            )
            t = encode({"announce": url, "info": dict(INFO, name=f"cancel-{n}")})
            gid = self.rpc("addTorrent", base64.b64encode(t).decode())
            if self.proxy.stall:
                wait_until(lambda n=n: len(self.proxy.greetings) >= n + 1)
            else:
                wait_until(lambda n=n: len(self.proxy.datagrams) >= n // 2 + 1)
            self.rpc("forceRemove", gid)
            wait_until(lambda gid=gid: self.rpc("tellStatus", gid)["status"] == "removed")
            wait_until(lambda: socket_count() <= baseline + 1)
        self.assertTrue(self.rpc("getVersion"))

    @unittest.skipUnless(socket.has_ipv6, "IPv6 disabled")
    def test_udp_ipv6_relay(self):
        self.seed()
        proxy = self.new_proxy(ipv6=True)
        proxy.udp = True
        tracker = self.new_udp()
        proxy.allowed.add(tracker.port)
        self.download(
            "--disable-ipv6=false",
            f"--bt-tracker-proxy=socks5://[::1]:{proxy.port}",
            self.torrent(f"udp://tracker.invalid:{tracker.port}/announce"),
        )
        self.assertIn((3, "::", 0), proxy.requests)
        self.assertTrue(all(addr[0] == PROXY_SOURCE for addr, _ in tracker.requests))

    @unittest.skipUnless(socket.has_ipv6, "IPv6 disabled")
    def test_udp_ipv6_tracker(self):
        self.args.append("--disable-ipv6=false")
        self.seed()
        tracker = self.new_udp()
        tracker.peers = socket.inet_pton(socket.AF_INET6, "::1") + struct.pack(
            "!H", self.seed_port
        )
        self.proxy.udp = True
        self.proxy.tracker_ipv6 = True
        self.download(
            self.proxy_arg, self.torrent(f"udp://[0:0:0:0:0:0:0:1]:{tracker.port}/announce")
        )
        self.assertTrue(self.proxy.datagrams)
        self.assertTrue(all(host == "::1" for _, host, _, _ in self.proxy.datagrams))

    def test_udp_local_dns(self):
        self.seed()
        self.proxy.udp = True
        tracker = self.new_udp()
        self.download(
            self.proxy_arg,
            "--bt-tracker-proxy-remote-dns=false",
            self.torrent(f"udp://localhost:{tracker.port}/announce"),
        )
        self.assertTrue(self.proxy.datagrams)
        self.assertEqual({r[1] for r in self.proxy.datagrams}, {LOCAL})

    def test_unsupported_redirect(self):
        self.http.redirect = f"ftp://{LOCAL}:{self.http.port}/redirected"
        proc = self.start(self.root, self.proxy_arg, self.torrent(self.url))
        wait_until(lambda: "Unsupported SOCKS5 tracker redirect protocol" in self.log())
        self.stop(proc)
        self.assertEqual({r[1] for r in self.proxy.requests}, {"tracker.invalid"})
        self.assertNotIn(SECRET, self.log())


if __name__ == "__main__":
    unittest.main(verbosity=2)
