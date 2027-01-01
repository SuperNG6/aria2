#!/usr/bin/env python3
"""Local BitTorrent tests.

Run with ARIA2C=build/src/aria2c python3 -B test/bt_file_selection_test.py.
"""

import hashlib
import http.client
import http.server
import json
import os
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path

from tracker_proxy_test import ARIA2C, LOCAL, Tracker, encode, unused_port, wait_until


IMMEDIATE = "--bt-remove-unselected-file-immediately=true"
GID = "a0123456789bcdef"
PIECE = 16 * 1024
# The middle file has 128 exclusive pieces and shares 4 KiB on each edge.
FILES = {
    "first": b"A" * 12288,
    "middle": b"B" * 4096 + bytes(range(256)) * 8192 + b"b" * 4096,
    "last": b"C" * (2 * 1024 * 1024 + 12288),
}
DATA = b"".join(FILES.values())
INFO = {
    "name": "collection",
    "files": [{"path": [name], "length": len(data)} for name, data in FILES.items()],
    "piece length": PIECE,
    "pieces": b"".join(
        hashlib.sha1(DATA[i : i + PIECE]).digest() for i in range(0, len(DATA), PIECE)
    ),
}


class FileSelectionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.download = self.root / "collection"
        self.middle = self.download / "middle"
        self.tracker = http.server.ThreadingHTTPServer((LOCAL, 0), Tracker)
        self.tracker.requests = []
        self.tracker.redirect = None
        self.tracker.peers = b""
        threading.Thread(
            target=self.tracker.serve_forever, args=(0.05,), daemon=True
        ).start()
        self.addCleanup(self.tracker.server_close)
        self.addCleanup(self.tracker.shutdown)
        self.url = f"http://{LOCAL}:{self.tracker.server_port}/announce"
        self.torrent = self.root / "test.torrent"
        self.torrent.write_bytes(encode({"announce": self.url, "info": INFO}))

    def start(self, cwd, *args):
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        env["HOME"] = str(self.root)
        proc = subprocess.Popen(
            [
                ARIA2C,
                "--no-conf",
                "--enable-dht=false",
                "--enable-dht6=false",
                "--enable-peer-exchange=false",
                "--bt-enable-lpd=false",
                "--disable-ipv6=true",
                "--file-allocation=none",
                "--seed-time=0",
                "--log=aria2.log",
                "--log-level=info",
                *args,
            ],
            cwd=cwd,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(self.stop, proc)
        return proc

    @staticmethod
    def stop(proc):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise

    def seed(self):
        folder = self.root / "seed"
        (folder / "collection").mkdir(parents=True)
        for name, data in FILES.items():
            (folder / "collection" / name).write_bytes(data)
        (folder / "seed.torrent").write_bytes(encode({"info": INFO}))
        port = unused_port()
        proc = self.start(
            folder,
            "--check-integrity=true",
            "--seed-ratio=0",
            "--seed-time=10",
            f"--listen-port={port}",
            "seed.torrent",
        )

        def listening():
            if proc.poll() is not None:
                self.fail((folder / "aria2.log").read_text()[-1500:])
            try:
                with socket.create_connection((LOCAL, port), 0.1):
                    return True
            except OSError:
                return False

        wait_until(listening)
        self.tracker.peers = socket.inet_aton(LOCAL) + struct.pack("!H", port)

    def rpc(self, method, *params, error=False):
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "aria2." + method,
                "params": ["token:local-test", *params],
            }
        )
        conn = http.client.HTTPConnection(LOCAL, self.port, timeout=3)
        try:
            conn.request("POST", "/jsonrpc", body, {"Content-Type": "application/json"})
            reply = json.loads(conn.getresponse().read())
            if error:
                self.assertIn("error", reply)
                return reply["error"]
            self.assertIn("result", reply)
            return reply["result"]
        finally:
            conn.close()

    def client(self, *args):
        self.port = unused_port()
        self.peer_port = unused_port()
        self.proc = self.start(
            self.root,
            "--enable-rpc",
            "--rpc-secret=local-test",
            f"--rpc-listen-port={self.port}",
            f"--listen-port={self.peer_port}",
            "--bt-prioritize-piece=head=48K",
            "--max-download-limit=256K",
            "--save-session=session",
            *args,
        )

        def ready():
            if self.proc.poll() is not None:
                self.fail((self.root / "aria2.log").read_text()[-1500:])
            try:
                return self.rpc("getVersion")
            except OSError:
                return False

        wait_until(ready)

    def wait_status(self, gid, predicate, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = self.rpc("tellStatus", gid)
            if status["status"] == "error":
                break
            if predicate(status):
                return status
            time.sleep(0.05)
        tail = (self.root / "aria2.log").read_text()[-1500:]
        self.fail(f"Unexpected status {status}\n{tail}")

    def partial_download(self, *args, magnet=False):
        self.seed()
        if magnet:
            self.client(IMMEDIATE, *args)
            digest = hashlib.sha1(encode(INFO)).hexdigest()
            tracker = urllib.parse.quote(self.url, safe="")
            uri = f"magnet:?xt=urn:btih:{digest}&tr={tracker}"
            metadata = self.rpc("addUri", [uri])
            result = self.wait_status(metadata, lambda s: s.get("followedBy"))
            gid = result["followedBy"][0]
        else:
            self.client(IMMEDIATE, *args, f"--gid={GID}", str(self.torrent))
            gid = GID

        def ready(status):
            # Require both boundary pieces and some exclusive middle data.
            bits = bytes.fromhex(status.get("bitfield", ""))
            return (
                bits
                and bits[0] & 0x80
                and bits[129 // 8] & 0x40
                and int(status["files"][1]["completedLength"]) > 8192
            )

        status = self.wait_status(gid, ready)
        self.assertLess(int(status["files"][1]["completedLength"]), len(FILES["middle"]))
        self.assertTrue(self.middle.exists())
        return gid

    def test_active_deselect_restart_and_reselect(self):
        gid = self.partial_download()
        peers = self.tracker.peers
        self.tracker.peers = b""
        self.rpc("changeOption", gid, {"select-file": "1,3"})
        status = self.wait_status(
            gid, lambda s: s["status"] == "active" and s["files"][1]["selected"] == "false"
        )
        self.assertFalse(self.middle.exists())
        self.assertEqual(8192, int(status["files"][1]["completedLength"]))
        parts = self.root / "collection.aria2.parts"
        size = sum(p.stat().st_size for p in parts.rglob("*") if p.is_file())
        self.assertGreaterEqual(size, 8192)
        self.assertLess(size, PIECE)
        self.stop(self.proc)
        self.assertIn(" select-file=1,3", (self.root / "session").read_text())

        # No peer on restart. Wait for the announce after verification so that
        # only bytes recovered from disk can account for the shared pieces.
        self.tracker.requests.clear()
        self.client(IMMEDIATE, "--check-integrity=true", "--input-file=session")
        wait_until(lambda: self.tracker.requests)
        files = self.rpc("getFiles", gid)
        self.assertEqual("false", files[1]["selected"])
        self.assertEqual(8192, int(files[1]["completedLength"]))
        self.assertFalse(self.middle.exists())

        self.tracker.peers = peers
        self.rpc("changeOption", gid, {"select-file": "1-3", "max-download-limit": "0"})
        self.wait_status(gid, lambda s: s["status"] == "complete")
        for name, expected in FILES.items():
            self.assertTrue((self.download / name).read_bytes() == expected, name)

    def test_missing_part_on_resume(self):
        gid = self.partial_download()
        self.tracker.peers = b""
        self.rpc("changeOption", gid, {"select-file": "1,3"})
        self.wait_status(
            gid, lambda s: s["status"] == "active" and s["files"][1]["selected"] == "false"
        )
        self.stop(self.proc)
        parts = self.root / "collection.aria2.parts"
        next(parts.iterdir()).unlink()
        self.tracker.requests.clear()
        self.client(IMMEDIATE, "--input-file=session")
        wait_until(lambda: self.tracker.requests)
        files = self.rpc("getFiles", gid)
        self.assertFalse(self.middle.exists())
        self.assertEqual("0", files[1]["completedLength"])
        self.assertEqual("0", files[0]["completedLength"])

    def assert_selected_files(self, gid):
        self.wait_status(gid, lambda s: s["status"] == "complete")
        self.assertFalse(self.middle.exists())
        for name in ("first", "last"):
            self.assertTrue((self.download / name).read_bytes() == FILES[name], name)

    def test_magnet_change_selection(self):
        gid = self.partial_download(magnet=True)
        self.rpc("changeOption", gid, {"select-file": "1,3", "max-download-limit": "0"})
        self.assert_selected_files(gid)

    def test_seed_from_parts(self):
        self.seed()
        self.client(
            IMMEDIATE,
            "--seed-time=10",
            "--seed-ratio=0",
            "--max-download-limit=0",
            "--select-file=1,3",
            f"--gid={GID}",
            str(self.torrent),
        )
        self.wait_status(GID, lambda s: s.get("seeder") == "true")
        # Advertise only the selective downloader to a third local peer.
        self.tracker.peers = socket.inet_aton(LOCAL) + struct.pack("!H", self.peer_port)
        folder = self.root / "receiver"
        folder.mkdir()
        receiver = self.start(
            folder, "--select-file=1,3", f"--listen-port={unused_port()}", str(self.torrent)
        )
        self.assertEqual(0, receiver.wait(timeout=25))
        self.assertFalse(self.middle.exists())
        for name in ("first", "last"):
            self.assertTrue((folder / "collection" / name).read_bytes() == FILES[name])

    def test_initial_selection(self):
        self.seed()
        self.client(
            IMMEDIATE,
            "--max-download-limit=0",
            "--select-file=1,3",
            f"--gid={GID}",
            str(self.torrent),
        )
        self.assert_selected_files(GID)

    def test_session_keeps_inherited_size_filter(self):
        # Neither threshold excludes anything from this torrent. There is
        # no select-file to protect the original choice on the next run.
        for threshold in ("0", "3MB"):
            with self.subTest(threshold=threshold):
                conf = self.root / "aria2.conf"
                conf.write_text(f"bt-min-file-size={threshold}\n")
                self.client(
                    "--no-conf=false",
                    f"--conf-path={conf}",
                    "--pause=true",
                    f"--gid={GID}",
                    str(self.torrent),
                )
                self.assertEqual(threshold, self.rpc("getOption", GID)["bt-min-file-size"])
                self.stop(self.proc)
                # Import from a copy so a legacy-session fallback cannot
                # conceal a missing threshold in the saved options.
                (self.root / "session").rename(self.root / "previous")
                self.client("--bt-min-file-size=1MB", "--input-file=previous")
                options = self.rpc("getOption", GID)
                selected = [f["selected"] for f in self.rpc("getFiles", GID)]
                self.stop(self.proc)
                self.assertEqual(threshold, options["bt-min-file-size"])
                self.assertEqual(["true", "true", "true"], selected)

    def test_legacy_session_does_not_filter_existing_downloads(self):
        # An existing Docker volume contains a gid but no threshold.
        (self.root / "session").write_text(f"{self.torrent}\n gid={GID}\n pause=true\n")
        self.client("--bt-min-file-size=1MB", "--input-file=session")
        selected = [f["selected"] for f in self.rpc("getFiles", GID)]
        self.assertEqual(["true", "true", "true"], selected)
        self.assertEqual("1MB", self.rpc("getGlobalOption")["bt-min-file-size"])

    def test_magnet_download_later_only_pauses_once(self):
        digest = hashlib.sha1(encode(INFO)).hexdigest()
        # Use a cached torrent, as on a NAS with bt-load-saved-metadata.
        (self.root / f"{digest}.torrent").write_bytes(self.torrent.read_bytes())
        self.client("--bt-load-saved-metadata=true")
        gid = self.rpc(
            "addUri",
            [f"magnet:?xt=urn:btih:{digest}"],
            {"pause-metadata": "true", "bt-min-file-size": "1MB"},
        )
        self.assertEqual("paused", self.rpc("tellStatus", gid)["status"])
        self.stop(self.proc)

        # A restart must respect an outstanding pause, then remember when
        # the user explicitly starts the task.
        self.client("--bt-load-saved-metadata=true", "--input-file=session")
        self.assertEqual("paused", self.rpc("tellStatus", gid)["status"])
        self.rpc("unpause", gid)
        self.wait_status(gid, lambda task: task["status"] == "active")
        self.stop(self.proc)

        (self.root / "session").rename(self.root / "resumed")
        self.client("--bt-load-saved-metadata=true", "--input-file=resumed")
        task = self.rpc("tellStatus", gid)
        self.assertIn(task["status"], ("waiting", "active"))
        self.assertEqual(
            ["false", "true", "true"], [f["selected"] for f in task["files"]]
        )

    def test_manual_selection_survives_size_filter_session(self):
        self.client("--pause=true", "--bt-min-file-size=1MB", f"--gid={GID}",
                    str(self.torrent))
        self.assertEqual(["false", "true", "true"],
                         [f["selected"] for f in self.rpc("getFiles", GID)])
        # Select the small file again and exclude a large one. Replaying the
        # session must preserve both choices, even with a new global default.
        self.rpc("changeOption", GID, {"select-file": "1,3"})
        self.stop(self.proc)
        self.client("--bt-min-file-size=2MB", "--input-file=session")
        task = self.rpc("tellStatus", GID)
        self.assertEqual("paused", task["status"])
        self.assertEqual(["true", "false", "true"],
                         [f["selected"] for f in task["files"]])
        self.assertEqual("1MB", self.rpc("getOption", GID)["bt-min-file-size"])

    def test_existing_unselected_is_read_only(self):
        self.download.mkdir()
        self.middle.write_bytes(b"unrelated content")
        self.seed()
        self.client(
            IMMEDIATE,
            "--check-integrity=true",
            "--max-download-limit=0",
            "--select-file=1,3",
            "--file-allocation=prealloc",
            "--no-file-allocation-limit=0",
            f"--gid={GID}",
            str(self.torrent),
        )
        self.wait_status(GID, lambda s: s["status"] == "complete")
        self.assertEqual(b"unrelated content", self.middle.read_bytes())
        for name in ("first", "last"):
            self.assertTrue((self.download / name).read_bytes() == FILES[name], name)

    def test_failed_migration_retains_original(self):
        gid = self.partial_download()
        self.rpc("pause", gid)
        self.wait_status(gid, lambda s: s["status"] == "paused")
        snapshot = self.middle.read_bytes()
        (self.root / "collection.aria2.parts").write_bytes(b"unrelated content")
        self.rpc("changeOption", gid, {"select-file": "1,3"})
        self.assertTrue(self.middle.read_bytes() == snapshot)

    def test_failed_control_save_retains_original(self):
        gid = self.partial_download()
        self.rpc("pause", gid)
        self.wait_status(gid, lambda s: s["status"] == "paused")
        snapshot = self.middle.read_bytes()
        # Refuse the atomic control-file rewrite even when running as root.
        (self.root / "collection.aria2__temp").mkdir()
        self.rpc("changeOption", gid, {"select-file": "1,3"})
        self.assertTrue(self.middle.read_bytes() == snapshot)

    def test_protect_existing_and_completed(self):
        self.download.mkdir()
        self.middle.write_bytes(FILES["middle"][:4096])
        gid = self.partial_download(
            "--check-integrity=true", "--bt-remove-unselected-file=true"
        )
        self.rpc("pause", gid)
        self.wait_status(gid, lambda s: s["status"] == "paused")
        snapshot = self.middle.read_bytes()
        self.rpc("changeOption", gid, {"select-file": "3", "max-download-limit": "0"})
        self.assertTrue(self.middle.read_bytes() == snapshot)
        self.assertEqual((self.download / "first").read_bytes(), FILES["first"])
        self.rpc("unpause", gid)
        self.wait_status(gid, lambda s: s["status"] == "complete")
        self.assertTrue(self.middle.exists())
        self.assertEqual((self.download / "first").read_bytes(), FILES["first"])

    def paused_preallocation(self, *args):
        self.client(
            *args,
            "--file-allocation=prealloc",
            "--no-file-allocation-limit=0",
            f"--gid={GID}",
            str(self.torrent),
        )
        gid = GID
        wait_until(lambda: self.tracker.requests)
        self.rpc("pause", gid)
        self.wait_status(gid, lambda s: s["status"] == "paused")
        self.assertEqual(len(FILES["middle"]), self.middle.stat().st_size)
        return gid

    def test_paused_preallocation(self):
        gid = self.paused_preallocation(IMMEDIATE)
        self.rpc("changeOption", gid, {"select-file": "1,3"})
        self.assertFalse(self.middle.exists())

    def test_replaced_file(self):
        gid = self.paused_preallocation(IMMEDIATE)
        self.middle.rename(self.middle.with_suffix(".bak"))
        self.middle.write_bytes(b"external content")
        self.rpc("changeOption", gid, {"select-file": "1,3"})
        self.assertEqual(b"external content", self.middle.read_bytes())

    def test_out_of_range_selection(self):
        gid = self.paused_preallocation(IMMEDIATE)
        self.rpc("changeOption", gid, {"select-file": "4"}, error=True)
        for entry in self.rpc("getFiles", gid):
            self.assertEqual("true", entry["selected"])
            self.assertTrue((self.root / entry["path"]).exists())

    def test_default_keeps_file(self):
        gid = self.paused_preallocation()
        self.rpc("changeOption", gid, {"select-file": "1,3"})
        self.assertTrue(self.middle.exists())


if __name__ == "__main__":
    unittest.main()
