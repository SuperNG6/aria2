#!/usr/bin/env python3
"""Real, isolated download history regression.
ARIA2C=/path/to/aria2c python3 -B test/download_history_test.py
"""
import hashlib
import http.server
import sqlite3
import threading
import time
import unittest
import xmlrpc.client

import bt_file_selection_test as base

PAYLOAD = b"history-regression" * 8192
MIRROR_PAYLOAD = b"functional-test-" * 262144


class DownloadHistoryTest(base.FileSelectionTest):
    def setUp(self):
        super().setUp()
        self.mirror_hits = []
        mirror_hits = self.mirror_hits
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path in ("/one/file.bin", "/two/file.bin"):
                    mirror_hits.append(self.path)
                    if self.path == "/one/file.bin":
                        self.send_error(404)
                        return
                    range_header = self.headers.get("Range")
                    start = int(range_header.split("=")[1].split("-")[0]) if range_header else 0
                    self.send_response(206 if range_header else 200)
                    if range_header:
                        self.send_header("Content-Range", f"bytes {start}-{len(MIRROR_PAYLOAD)-1}/{len(MIRROR_PAYLOAD)}")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(len(MIRROR_PAYLOAD)-start))
                    self.end_headers()
                    try:
                        for offset in range(start, len(MIRROR_PAYLOAD), 32768):
                            self.wfile.write(MIRROR_PAYLOAD[offset:offset+32768])
                            time.sleep(0.002)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    return
                if self.path.startswith("/missing"):
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(PAYLOAD)))
                self.end_headers()
                self.wfile.write(PAYLOAD)

        self.http = http.server.ThreadingHTTPServer((base.LOCAL, 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.db = self.root / "history.db"

    def start_history(self, *options):
        self.client(f"--download-history-db={self.db}", "--max-download-limit=0", *options)
        self.assertIn("Download History", self.rpc("getVersion")["enabledFeatures"])

    def add_http(self, name, *options):
        return self.rpc("addUri", [f"http://{base.LOCAL}:{self.http.server_port}/{name}"],
                        options[0] if options else {})

    def rows(self, opts=None):
        return self.rpc("getDownloadHistory", opts or {})

    def wait_for_history(self, gid, status="completed", timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for row in self.rows()["items"]:
                if row["gid"] == gid and row["status"] == status:
                    return row
            time.sleep(0.1)
        self.fail(f"Missing {gid} {status}: {self.rows()}")

    def test_persistence_pagination_search_and_delete(self):
        self.start_history("--max-download-result=0")
        ids = []
        for name in ("first-中文.bin", "second.bin", "third.bin"):
            gid = self.add_http(name)
            row = self.wait_for_history(gid)
            ids.append(row["id"])
            self.assertEqual(str(len(PAYLOAD)), row["completedBytes"])
        first = self.rows({"limit": 2})
        second = self.rows({"limit": 2, "cursor": first["nextCursor"]})
        self.assertEqual(ids[::-1], [i["id"] for i in first["items"] + second["items"]])
        self.assertIsNone(second["nextCursor"])
        self.assertEqual([ids[0]], [r["id"] for r in self.rows({"query": "中文"})["items"]])
        # 256 UTF-16 units in the UI can occupy more than 256 UTF-8 bytes.
        self.assertEqual([], self.rows({"query": "汉" * 86})["items"])
        self.assertEqual([], self.rows({"fromMs": str(int(time.time() * 1000) + 60000)})["items"])
        self.stop(self.proc)
        self.start_history("--max-download-result=0")
        self.assertEqual(3, len(self.rows()["items"]))
        detail = self.rpc("getDownloadHistoryDetail", ids[0], {})
        self.assertEqual("first-中文.bin", detail["files"][0]["path"])
        self.assertEqual(str(len(PAYLOAD)), detail["files"][0]["completedBytes"])
        self.assertEqual("1", self.rpc("removeDownloadHistory", [ids[0]])["removedCount"])
        self.assertEqual("0", self.rpc("removeDownloadHistory", [ids[0]])["removedCount"])
        self.assertEqual("2", self.rpc("purgeDownloadHistory")["removedCount"])
        self.assertEqual([], self.rows()["items"])
        for name in ("first-中文.bin", "second.bin", "third.bin"):
            self.assertEqual(hashlib.sha256(PAYLOAD).digest(),
                             hashlib.sha256((self.root / name).read_bytes()).digest())
        with sqlite3.connect(self.db) as db:
            self.assertEqual((0,), db.execute("SELECT count(*) FROM history_files").fetchone())

    def test_pause_remove_failure_and_restart(self):
        self.start_history("--max-tries=1")
        gid = self.add_http("waiting.bin?token=history-test-secret", {"pause": "true"})
        self.wait_status(gid, lambda s: s["status"] == "paused")
        self.assertEqual([], self.rows()["items"])
        self.rpc("remove", gid)
        removed = self.wait_for_history(gid, "removed")
        self.assertEqual("waiting.bin", removed["name"])
        self.assertEqual([removed["id"]], [r["id"] for r in self.rows({"query": "waiting.bin"})["items"]])
        bad = self.add_http("missing-%E4%B8%AD%E6%96%87.bin?token=history-test-secret")
        fail = self.wait_for_history(bad, "failed")
        self.assertNotEqual("0", fail["errorCode"])
        self.assertEqual("missing-中文.bin", fail["name"])
        self.assertEqual([], self.rows({"query": "history-test-secret"})["items"])
        paused = self.add_http("persist-paused.bin", {"pause": "true"})
        self.wait_status(paused, lambda s: s["status"] == "paused")
        self.rpc("saveSession")
        self.stop(self.proc)
        self.start_history("--input-file=session", "--max-tries=1")
        self.assertEqual("paused", self.rpc("tellStatus", paused)["status"])
        self.assertFalse(any(i["gid"] == paused for i in self.rows()["items"]))
        self.rpc("purgeDownloadHistory")
        self.assertEqual("paused", self.rpc("tellStatus", paused)["status"])

    def test_retention_and_unavailable_store(self):
        self.start_history("--download-history-max-results=2")
        for index in range(4):
            gid = self.add_http(f"file{index}.bin")
            self.wait_for_history(gid)
        self.assertEqual(2, len(self.rows()["items"]))
        with sqlite3.connect(self.db) as db:
            self.assertEqual((2,), db.execute("SELECT count(*) FROM history_files").fetchone())
        self.stop(self.proc)
        self.db = self.root  # directory cannot be opened as SQLite
        self.start_history()
        self.rpc("getDownloadHistory", {}, error=True)
        gid = self.add_http("still-works.bin")
        self.wait_status(gid, lambda s: s["status"] == "complete")
        self.assertEqual(PAYLOAD, (self.root / "still-works.bin").read_bytes())

    def test_native_bt_file_selection_history(self):
        self.seed()
        self.start_history(base.IMMEDIATE, "--bt-min-file-size=1MB",
                           f"--gid={base.GID}", str(self.torrent))
        row = self.wait_for_history(base.GID, timeout=40)
        self.assertEqual("bt", row["protocol"])
        self.assertEqual("2", row["selectedCount"])
        self.assertEqual("3", row["fileCount"])
        files = self.rpc("getDownloadHistoryDetail", row["id"], {"fileLimit": 2})["files"]
        self.assertEqual(["false", "true"], [f["selected"] for f in files])
        tail = self.rpc("getDownloadHistoryDetail", row["id"], {"fileOffset": 2})["files"]
        self.assertEqual("true", tail[0]["selected"])
        self.assertFalse((self.download / "first").exists())
        self.rpc("removeDownloadHistory", [row["id"]])
        for name in ("middle", "last"):
            self.assertEqual(base.FILES[name], (self.download / name).read_bytes())

    def test_bt_tail_only_history_uses_full_torrent_offsets(self):
        self.seed()
        self.start_history(base.IMMEDIATE, "--select-file=3",
                           f"--gid={base.GID}", str(self.torrent))
        row = self.wait_for_history(base.GID, timeout=40)
        self.assertEqual("1", row["selectedCount"])
        self.assertEqual("3", row["fileCount"])
        # Confirm actual saved bytes independently before checking the history.
        self.assertEqual(base.FILES["last"], (self.download / "last").read_bytes())
        self.assertFalse((self.download / "first").exists())
        self.assertFalse((self.download / "middle").exists())
        detail = self.rpc("getDownloadHistoryDetail", row["id"], {})
        self.assertEqual("true", detail["files"][2]["selected"])
        self.assertEqual(str(len(base.FILES["last"])),
                         detail["files"][2]["completedBytes"])
        self.assertEqual(str(len(base.DATA)), row["totalBytes"])
        self.assertEqual(str(len(base.FILES["last"])), row["selectedBytes"])

    def test_shutdown_after_failed_mirror_is_not_terminal_history(self):
        self.start_history("--split=1", "--max-tries=1", "--uri-selector=inorder")
        urls = [f"http://{base.LOCAL}:{self.http.server_port}/{part}/file.bin"
                for part in ("one", "two")]
        gid = self.rpc("addUri", urls, {"out": "item.bin", "max-download-limit": "128K"})
        self.wait_status(gid, lambda item: item["status"] == "active" and
                         int(item["completedLength"]) > 0)
        self.assertEqual(["/one/file.bin", "/two/file.bin"], self.mirror_hits[:2])
        self.stop(self.proc)
        self.assertIn(gid, (self.root / "session").read_text())
        with sqlite3.connect(self.db) as db:
            self.assertEqual(0, db.execute("SELECT count(*) FROM history_tasks WHERE gid=?", (gid,)).fetchone()[0])
        self.start_history("--split=1", "--max-tries=1", "--uri-selector=inorder", "--input-file=session")
        self.rpc("changeOption", gid, {"max-download-limit": "0"})
        self.wait_for_history(gid, timeout=30)
        self.assertEqual(MIRROR_PAYLOAD, (self.root / "item.bin").read_bytes())
        self.assertEqual(["completed"], [r["status"] for r in self.rows()["items"] if r["gid"] == gid])

    def test_unrelated_sqlite_is_not_adopted(self):
        with sqlite3.connect(self.db) as db:
            db.execute("CREATE TABLE other_app (value TEXT)")
            db.execute("INSERT INTO other_app VALUES ('preserved')")
        original = self.db.read_bytes()
        self.start_history()
        self.rpc("getDownloadHistory", {}, error=True)
        gid = self.add_http("still-downloads.bin")
        self.wait_status(gid, lambda s: s["status"] == "complete")
        self.assertEqual(PAYLOAD, (self.root / "still-downloads.bin").read_bytes())
        self.stop(self.proc)
        self.assertEqual(original, self.db.read_bytes())

    def test_force_saved_seeder_shutdown_is_not_terminal_history(self):
        self.seed()
        opts = ["--seed-time=10", "--seed-ratio=0", "--force-save=true"]
        self.start_history(*opts, f"--gid={base.GID}", str(self.torrent))
        for attempt in range(2):
            if attempt:
                self.start_history(*opts, "--input-file=session")
            self.wait_status(base.GID, lambda item: item.get("seeder") == "true", timeout=30)
            self.assertFalse(any(r["gid"] == base.GID for r in self.rows()["items"]))
            self.stop(self.proc)
            self.assertIn(base.GID, (self.root / "session").read_text())
            with sqlite3.connect(self.db) as db:
                self.assertEqual(0, db.execute("SELECT count(*) FROM history_tasks WHERE gid=?", (base.GID,)).fetchone()[0])

    def test_history_limit_overflow_does_not_prune(self):
        self.start_history()
        row = self.wait_for_history(self.add_http("kept.bin"))
        self.stop(self.proc)
        original = self.db.read_bytes()
        proc = self.start(self.root, "--enable-rpc",
                          f"--rpc-listen-port={base.unused_port()}",
                          "--rpc-secret=local-test",
                          f"--download-history-db={self.db}",
                          "--download-history-max-results=2147483648")
        self.assertNotEqual(0, proc.wait(timeout=3))
        self.assertEqual(original, self.db.read_bytes())
        self.start_history("--download-history-max-results=2147483647")
        self.assertEqual([row["id"]], [r["id"] for r in self.rows()["items"]])

    def test_xmlrpc_history_final_cursor_is_valid(self):
        self.start_history()
        first = self.wait_for_history(self.add_http("xml-first.bin"))
        second = self.wait_for_history(self.add_http("xml-second.bin"))
        with xmlrpc.client.ServerProxy(f"http://{base.LOCAL}:{self.port}/rpc") as rpc:
            page1 = rpc.aria2.getDownloadHistory("token:local-test", {"limit": 1})
            self.assertEqual(second["id"], page1["items"][0]["id"])
            self.assertTrue(page1["nextCursor"])
            page2 = rpc.aria2.getDownloadHistory("token:local-test", {"limit": 1, "cursor": page1["nextCursor"]})
            self.assertEqual(first["id"], page2["items"][0]["id"])
            self.assertEqual("", page2["nextCursor"])
            empty = rpc.aria2.getDownloadHistory("token:local-test", {"query": "not matched"})
            self.assertEqual([], empty["items"])
            self.assertEqual("", empty["nextCursor"])
        self.assertIsNone(self.rows()["nextCursor"])

    def test_disabled_does_not_advertise(self):
        self.client()
        self.assertNotIn("Download History", self.rpc("getVersion")["enabledFeatures"])
        self.rpc("getDownloadHistory", {}, error=True)
        self.assertFalse(self.db.exists())


if __name__ == "__main__":
    names = ["test_persistence_pagination_search_and_delete",
             "test_pause_remove_failure_and_restart",
             "test_retention_and_unavailable_store",
             "test_native_bt_file_selection_history",
             "test_bt_tail_only_history_uses_full_torrent_offsets",
             "test_shutdown_after_failed_mirror_is_not_terminal_history",
             "test_unrelated_sqlite_is_not_adopted",
             "test_force_saved_seeder_shutdown_is_not_terminal_history",
             "test_history_limit_overflow_does_not_prune",
             "test_xmlrpc_history_final_cursor_is_valid",
             "test_disabled_does_not_advertise"]
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.TestSuite(DownloadHistoryTest(name) for name in names)).wasSuccessful())
