#!/usr/bin/env python3
"""Loopback tests for HTTP download options. Set ARIA2C to the built binary."""

import http.server
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
import time
import unittest

ARIA2C = str(Path(os.environ.get("ARIA2C", "src/aria2c")).resolve())
PAYLOAD = bytes(range(256)) * 1024
LOCAL = "127.0.0.1"


class Server(http.server.ThreadingHTTPServer):
    request_queue_size = 32

    def __init__(self):
        super().__init__((LOCAL, 0), Handler)
        self.requests = []
        self.statuses = []
        self.parallel = 1
        self.ready = threading.Event()
        self.wait_expired = threading.Event()
        self.slow = False
        self.tls = None
        self.connections = 0

    def get_request(self):
        sock, addr = super().get_request()
        self.connections += 1
        sock.settimeout(6)
        if self.tls:
            # 第一次连接在握手时关闭，第二次必须完成证书校验。
            if self.connections == 1:
                sock.close()
                raise ConnectionAbortedError()
            sock = self.tls.wrap_socket(sock, server_side=True)
        return sock, addr


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        server = self.server
        server.requests.append((time.monotonic(), self.headers))
        number = len(server.requests)
        if number <= len(server.statuses):
            self.send_response(server.statuses[number - 1])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        start, end = 0, len(PAYLOAD) - 1
        if "Range" in self.headers:
            first, last = self.headers["Range"].split("=")[1].split("-")
            start, end = int(first), int(last or end)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(PAYLOAD)}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()

        # 先发响应头再等待分片请求，以便验证并发连接确实超过 16。
        if number >= server.parallel:
            server.ready.set()
        try:
            if server.slow and number == 1:
                # 保持连接活跃且低于 1 KiB/s，排除超时和 EOF 触发的重试。
                for i in range(20):
                    self.wfile.write(PAYLOAD[i : i + 1])
                    if server.ready.wait(1):
                        break
                return
            if not server.ready.wait(6):
                server.wait_expired.set()
                return
            self.wfile.write(PAYLOAD[start : end + 1])
        except (BrokenPipeError, ConnectionResetError):
            pass


class DownloadOptionsTest(unittest.TestCase):
    def download(
        self, *args, statuses=(), parallel=1, slow=False, tls=False, code=0, proxy=False
    ):
        with tempfile.TemporaryDirectory() as tmp, Server() as server:
            server.statuses = statuses
            server.parallel = parallel
            server.slow = slow
            env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
            env["HOME"] = tmp
            command = [
                ARIA2C,
                "--no-conf",
                "--file-allocation=none",
                "--summary-interval=0",
                "--max-tries=2",
                "--timeout=10",
                "--split=1",
                "--out=file",
            ]
            address = f"{LOCAL}:{server.server_port}"
            url = f"http://{address}/file"
            if proxy:
                command.append(f"--http-proxy=http://{address}")
                url = "http://download.invalid/file"
            if tls:
                subprocess.run(
                    [
                        "openssl",
                        "req",
                        "-newkey",
                        "rsa:2048",
                        "-nodes",
                        "-x509",
                        "-days",
                        "1",
                        "-subj",
                        "/CN=localhost",
                        "-addext",
                        f"subjectAltName=IP:{LOCAL}",
                        "-keyout",
                        "key",
                        "-out",
                        "cert",
                    ],
                    cwd=tmp,
                    check=True,
                    capture_output=True,
                    timeout=10,
                )
                server.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                server.tls.load_cert_chain(Path(tmp, "cert"), Path(tmp, "key"))
                command.append("--ca-certificate=cert")
                url = f"https://{address}/file"
            thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            try:
                result = subprocess.run(
                    command + list(args) + [url],
                    env=env,
                    cwd=tmp,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=25,
                )
            finally:
                server.ready.set()
                server.shutdown()
                thread.join()
            self.assertFalse(server.wait_expired.is_set(), "parallel requests timed out")
            self.assertEqual(code, result.returncode, result.stdout)
            if code == 0:
                self.assertEqual(PAYLOAD, Path(tmp, "file").read_bytes())
            if tls:
                self.assertEqual(2, server.connections)
            return server.requests

    def test_split_and_connection_limit(self):
        requests = self.download("-x17", "-s17", "-k1K", "--piece-length=1K", parallel=17)
        self.assertGreaterEqual(len(requests), 17)
        self.assertTrue(any("Range" in headers for _, headers in requests))

    def test_invalid_sizes_and_connection_counts(self):
        for arg in ("-x0", "-x2147483648", "-k1023", "--piece-length=1023"):
            with self.subTest(arg=arg):
                self.assertFalse(self.download(arg, code=28))

    def test_want_digest(self):
        self.assertNotIn("Want-Digest", self.download()[0][1])
        for proxy in (False, True):
            headers = self.download("--http-want-digest", proxy=proxy)[0][1]
            self.assertIn("SHA", headers["Want-Digest"])
        headers = self.download("--http-want-digest", "--no-want-digest-header")[0][1]
        self.assertNotIn("Want-Digest", headers)
        headers = self.download("--http-want-digest", "--header=Want-Digest: custom")[0][1]
        self.assertEqual(["custom"], headers.get_all("Want-Digest"))

    def test_optional_retries(self):
        for status, key in ((400, "400"), (403, "403"), (406, "406"), (418, "unknown")):
            with self.subTest(status=status):
                arg = "--retry-on-" + key
                for opts in ((arg,), ("--retry-wait=1",)):
                    self.assertEqual(1, len(self.download(*opts, statuses=[status], code=22)))
                requests = self.download(arg, "--retry-wait=1", statuses=[status])
                self.assertEqual(2, len(requests))
                self.assertGreaterEqual(requests[1][0] - requests[0][0], 0.9)

    def test_busy_and_gateway_statuses(self):
        for status in (408, 429, 502, 503, 507, 520, 521):
            with self.subTest(status=status):
                self.assertEqual(1, len(self.download(statuses=[status], code=29)))
                requests = self.download("--retry-wait=1", statuses=[status])
                self.assertEqual(2, len(requests))
                self.assertGreaterEqual(requests[1][0] - requests[0][0], 0.9)
        self.assertEqual(2, len(self.download(statuses=[504])))

    def test_fallback_and_retry_limit(self):
        args = ["--retry-wait=1", "--retry-on-unknown"]
        self.assertEqual(2, len(self.download(*args, statuses=[403, 403], code=22)))
        for status, code in ((401, 24), (404, 3)):
            with self.subTest(status=status):
                self.assertEqual(1, len(self.download(*args, statuses=[status], code=code)))

    def test_low_speed_retry(self):
        requests = self.download("--lowest-speed-limit=1K", slow=True, parallel=2)
        self.assertEqual(2, len(requests))
        self.assertGreaterEqual(requests[1][0] - requests[0][0], 9)
        self.assertLess(requests[1][0] - requests[0][0], 19)

    def test_tls_handshake_retry(self):
        self.assertEqual(1, len(self.download(tls=True)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
