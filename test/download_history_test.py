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

import bt_file_selection_test as base

PAYLOAD = b"history-regression" * 8192


class DownloadHistoryTest(base.FileSelectionTest):
    def setUp(self):
        super().setUp()
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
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
        gid = self.add_http("waiting.bin", {"pause": "true"})
        self.wait_status(gid, lambda s: s["status"] == "paused")
        self.assertEqual([], self.rows()["items"])
        self.rpc("remove", gid)
        self.wait_for_history(gid, "removed")
        bad = self.add_http("missing.bin")
        fail = self.wait_for_history(bad, "failed")
        self.assertNotEqual("0", fail["errorCode"])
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
             "test_disabled_does_not_advertise"]
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.TestSuite(DownloadHistoryTest(name) for name in names)).wasSuccessful())
