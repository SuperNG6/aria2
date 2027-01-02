#!/usr/bin/env python3
"""Real, isolated download history regression.
ARIA2C=/path/to/aria2c python3 -B test/download_history_test.py
"""
import base64
import hashlib
import http.server
import os
import sqlite3
import sys
import threading
import time
import unittest
from unittest.mock import patch
import urllib.parse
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

    def start_history(self, *options, port=None):
        if port is None:
            self.client(f"--download-history-db={self.db}", "--max-download-limit=0", *options)
        else:
            # Keep the actual RPC URL identical across a database swap.
            self.port = port
            self.proc = self.start(self.root, "--enable-rpc",
                                   "--rpc-secret=local-test",
                                   f"--rpc-listen-port={port}",
                                   f"--listen-port={base.unused_port()}",
                                   "--save-session=session",
                                   f"--download-history-db={self.db}",
                                   "--max-download-limit=0", *options)
            def ready():
                if self.proc.poll() is not None:
                    self.fail((self.root / "aria2.log").read_text()[-1500:])
                try:
                    return self.rpc("getVersion")
                except OSError:
                    return False
            base.wait_until(ready)
        self.assertIn("Download History", self.rpc("getVersion")["enabledFeatures"])

    def add_http(self, name, *options):
        return self.rpc("addUri", [f"http://{base.LOCAL}:{self.http.server_port}/{name}"],
                        options[0] if options else {})

    def rows(self, opts=None):
        return self.rpc("getDownloadHistory", opts or {})

    def session_id(self):
        current = self.rows()["sessionId"]
        self.assertEqual(self.rpc("getSessionInfo")["sessionId"], current)
        return current

    def detail(self, history_id, opts=None):
        return self.rpc("getDownloadHistoryDetailV2", history_id,
                        dict(opts or {}, sessionId=self.session_id()))

    def remove_history(self, ids):
        return self.rpc("removeDownloadHistoryV2", ids, self.session_id())

    def purge_history(self):
        return self.rpc("purgeDownloadHistoryV2", self.session_id())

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
        second = self.rows({"limit": 2, "cursor": first["nextCursor"], "sessionId": first["sessionId"]})
        self.assertEqual(ids[::-1], [i["id"] for i in first["items"] + second["items"]])
        self.assertIsNone(second["nextCursor"])
        self.assertEqual([ids[0]], [r["id"] for r in self.rows({"query": "中文"})["items"]])
        # 256 UTF-16 units in the UI can occupy more than 256 UTF-8 bytes.
        self.assertEqual([], self.rows({"query": "汉" * 86})["items"])
        self.assertEqual([], self.rows({"fromMs": str(int(time.time() * 1000) + 60000)})["items"])
        self.stop(self.proc)
        self.start_history("--max-download-result=0")
        self.assertEqual(3, len(self.rows()["items"]))
        detail = self.detail(ids[0])
        self.assertEqual("first-中文.bin", detail["files"][0]["path"])
        self.assertEqual(str(len(PAYLOAD)), detail["files"][0]["completedBytes"])
        self.assertEqual("1", self.remove_history([ids[0]])["removedCount"])
        self.assertEqual("0", self.remove_history([ids[0]])["removedCount"])
        self.assertEqual("2", self.purge_history()["removedCount"])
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
        self.purge_history()
        self.assertEqual("paused", self.rpc("tellStatus", paused)["status"])

    def test_archive_only_current_pause_after_move(self):
        self.start_history("--max-download-limit=128K")
        gid = self.add_http("two/file.bin")
        self.wait_status(gid, lambda s: int(s["completedLength"]) > 0)
        self.rpc("pause", gid)
        first = self.wait_status(gid, lambda s: s["status"] == "paused")["pauseId"]
        self.rpc("unpause", gid)
        self.wait_status(gid, lambda s: s["status"] == "active")
        self.rpc("archivePausedDownload", gid, first, error=True)
        self.rpc("pause", gid)
        paused = self.wait_status(gid, lambda s: s["status"] == "paused")
        current = self.rpc("tellStatus", gid, ["pauseId"])["pauseId"]
        self.assertNotEqual(first, current)
        self.rpc("archivePausedDownload", gid, first, error=True)
        self.rpc("archivePausedDownload", gid, "", error=True)
        self.rpc("archivePausedDownload", gid, error=True)
        self.assertEqual([], self.rows()["items"])

        moved = self.root / "completed" / "file.bin"
        moved.parent.mkdir()
        (self.root / "file.bin").rename(moved)
        (self.root / "file.bin.aria2").unlink(missing_ok=True)
        # Losing the history write must not also lose the paused task.
        with sqlite3.connect(self.db) as db:
            db.execute("BEGIN IMMEDIATE")
            self.rpc("archivePausedDownload", gid, current, error=True)
        self.assertEqual("paused", self.rpc("tellStatus", gid)["status"])
        self.assertEqual([], self.rows()["items"])
        self.assertEqual(gid, self.rpc("archivePausedDownload", gid, current))
        self.rpc("archivePausedDownload", gid, current, error=True)
        self.rpc("tellStatus", gid, error=True)
        self.assertEqual([], self.rpc("tellWaiting", 0, 10))
        self.assertEqual([], self.rpc("tellStopped", 0, 10))
        self.rpc("saveSession")
        self.stop(self.proc)
        self.start_history("--input-file=session")
        self.rpc("tellStatus", gid, error=True)
        row, = self.rows()["items"]
        self.assertEqual([row], self.rows({"status": "completed"})["items"])
        self.assertEqual("movedAfterPause", row["completionReason"])
        self.assertEqual("true", row["incompleteManualMove"])
        self.assertEqual(paused["completedLength"], row["completedBytes"])
        self.assertLess(int(row["completedBytes"]), int(row["totalBytes"]))
        detail = self.detail(row["id"])
        self.assertEqual("movedAfterPause", detail["completionReason"])
        self.assertEqual("true", detail["incompleteManualMove"])
        self.assertEqual(paused["files"][0]["completedLength"],
                         detail["files"][0]["completedBytes"])
        self.remove_history([row["id"]])
        self.assertTrue(moved.exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux pause hook")
    def test_pause_hook_identity_lock_and_output_changes(self):
        import fcntl
        prefix = str(self.root / "pause-")
        hook = self.root / "pause.sh"
        hook.write_text('#!/bin/sh\nprintf "%s" "$ARIA2_PAUSE_ID" > hook-id\n')
        hook.chmod(0o700)
        with patch.dict(os.environ, ARIA2_PAUSE_LOCK_PREFIX=prefix):
            self.start_history("--max-download-limit=128K",
                               f"--on-download-pause={hook}")
        gid = self.add_http("two/file.bin", {"out": "original.bin"})
        self.wait_status(gid, lambda s: int(s["completedLength"]) > 0)
        self.rpc("pause", gid)
        paused = self.wait_status(gid, lambda s: s["status"] == "paused")
        pause_id = paused["pauseId"]
        captured = self.root / "hook-id"
        base.wait_until(lambda: captured.exists() and captured.read_text() == pause_id)
        other = self.add_http("other.bin", {"pause": "true"})
        with open(prefix + gid + ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.rpc("unpause", gid, error=True)
            self.rpc("changeOption", gid, {"out": "changed.bin"}, error=True)
            self.rpc("unpauseAll")
            self.wait_status(other, lambda s: s["status"] == "complete")
            self.assertEqual("paused", self.rpc("tellStatus", gid)["status"])
        self.rpc("changeOption", gid, {"out": "original.bin"})
        self.assertEqual(pause_id, self.rpc("tellStatus", gid)["pauseId"])
        self.rpc("changeOption", gid, {"out": "changed.bin"})
        self.rpc("archivePausedDownload", gid, pause_id, error=True)
        self.assertNotIn("pauseId", self.rpc("tellStatus", gid))
        self.assertTrue((self.root / "original.bin").exists())
        self.assertFalse(any(r["gid"] == gid for r in self.rows()["items"]))
        self.rpc("changeOption", gid, {"out": "original.bin"})
        self.rpc("unpause", gid)
        self.wait_status(gid, lambda s: s["status"] == "active")

    def test_archive_paused_bt_preserves_selection(self):
        self.seed()
        self.start_history("--select-file=3", "--max-download-limit=128K",
                           f"--gid={base.GID}", str(self.torrent))
        self.wait_status(base.GID, lambda s: int(s["completedLength"]) > 0)
        self.rpc("pause", base.GID)
        paused = self.wait_status(base.GID, lambda s: s["status"] == "paused")
        self.download.rename(self.root / "moved")
        self.rpc("archivePausedDownload", base.GID, paused["pauseId"])
        row, = self.rows()["items"]
        self.assertEqual("bt", row["protocol"])
        self.assertEqual("movedAfterPause", row["completionReason"])
        self.assertEqual("true", row["incompleteManualMove"])
        self.assertEqual(paused["completedLength"], row["completedBytes"])
        self.assertEqual(str(len(base.FILES["last"])), row["selectedBytes"])
        files = self.detail(row["id"])["files"]
        self.assertEqual(["false", "false", "true"], [f["selected"] for f in files])
        self.assertEqual([f["completedLength"] for f in paused["files"]],
                         [f["completedBytes"] for f in files])

    def test_archive_paused_seeder_is_not_incomplete(self):
        self.seed()
        self.start_history("--seed-time=10", "--seed-ratio=0", "--select-file=3",
                           f"--gid={base.GID}", str(self.torrent))
        self.wait_status(base.GID, lambda s: s.get("seeder") == "true", timeout=30)
        self.rpc("pause", base.GID)
        paused = self.wait_status(base.GID, lambda s: s["status"] == "paused")
        self.download.rename(self.root / "moved")
        self.rpc("archivePausedDownload", base.GID, paused["pauseId"])
        row, = self.rows({"status": "completed"})["items"]
        self.assertLess(int(row["selectedBytes"]), int(row["totalBytes"]))
        # The boundary piece also includes bytes of an unselected file.
        self.assertEqual(paused["completedLength"], row["completedBytes"])
        self.assertEqual(row["selectedBytes"],
                         self.detail(row["id"])["files"][2]["completedBytes"])
        self.assertEqual("movedAfterPause", row["completionReason"])
        self.assertEqual("false", row["incompleteManualMove"])
        self.assertEqual("false", self.detail(row["id"])["incompleteManualMove"])

    def test_archive_after_paused_reselection_without_cleanup(self):
        self.seed()
        self.start_history("--seed-time=10", "--seed-ratio=0", "--select-file=3",
                           "--bt-remove-unselected-file-immediately=false",
                           f"--gid={base.GID}", str(self.torrent))
        self.wait_status(base.GID, lambda s: s.get("seeder") == "true", timeout=30)
        self.rpc("pause", base.GID)
        paused = self.wait_status(base.GID, lambda s: s["status"] == "paused")
        # The first file shares no pieces with the downloaded last file.
        self.rpc("changeOption", base.GID, {"select-file": "1"})
        current = self.rpc("tellStatus", base.GID)
        self.assertEqual("0", current["completedLength"])
        self.assertEqual(base.FILES["last"], (self.download / "last").read_bytes())

        self.download.rename(self.root / "moved")
        self.rpc("archivePausedDownload", base.GID, paused["pauseId"])
        row, = self.rows()["items"]
        self.assertEqual("true", row["incompleteManualMove"])
        self.assertEqual("0", row["completedBytes"])
        self.assertEqual(str(len(base.FILES["first"])), row["selectedBytes"])
        files = self.detail(row["id"])["files"]
        self.assertEqual(["true", "false", "false"], [f["selected"] for f in files])
        self.assertEqual("0", files[0]["completedBytes"])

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
        files = self.detail(row["id"], {"fileLimit": 2})["files"]
        self.assertEqual(["false", "true"], [f["selected"] for f in files])
        tail = self.detail(row["id"], {"fileOffset": 2})["files"]
        self.assertEqual("true", tail[0]["selected"])
        self.assertFalse((self.download / "first").exists())
        self.remove_history([row["id"]])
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
        detail = self.detail(row["id"])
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
            page2 = rpc.aria2.getDownloadHistory("token:local-test", {"limit": 1, "cursor": page1["nextCursor"], "sessionId": page1["sessionId"]})
            self.assertEqual(first["id"], page2["items"][0]["id"])
            self.assertEqual("", page2["nextCursor"])
            empty = rpc.aria2.getDownloadHistory("token:local-test", {"query": "not matched"})
            self.assertEqual([], empty["items"])
            self.assertEqual("", empty["nextCursor"])
        self.assertIsNone(self.rows()["nextCursor"])

    def test_stale_history_session_fails_closed_on_same_rpc_address(self):
        self.start_history()
        port = self.port
        a1 = self.wait_for_history(self.add_http("A-archive.zip"))
        a2 = self.wait_for_history(self.add_http("A-second.zip"))
        page_a = self.rows({"limit": 1})
        old_session = page_a["sessionId"]
        self.assertTrue(page_a["nextCursor"])
        self.stop(self.proc)
        old_db = self.db

        self.db = self.root / "history-B.db"
        self.start_history(port=port)
        b1 = self.wait_for_history(self.add_http("B-unrelated.pdf"))
        b2 = self.wait_for_history(self.add_http("B-second.pdf"))
        self.assertEqual((a1["id"], a2["id"]), (b1["id"], b2["id"]))
        new_session = self.session_id()
        self.assertNotEqual(old_session, new_session)

        expected_error = "Download history session changed; refresh the list"
        for method, args in (
            ("getDownloadHistory", ({"cursor": page_a["nextCursor"]},)),
            ("getDownloadHistory", ({"cursor": page_a["nextCursor"], "sessionId": old_session},)),
            ("getDownloadHistory", ({"sessionId": old_session},)),
            ("getDownloadHistoryDetailV2", (a1["id"], {})),
            ("getDownloadHistoryDetailV2", (a1["id"], {"sessionId": old_session})),
            ("removeDownloadHistoryV2", ([a1["id"]],)),
            ("removeDownloadHistoryV2", ([a1["id"]], old_session)),
            ("removeDownloadHistoryV2", ([a1["id"], a2["id"]], old_session)),
            ("purgeDownloadHistoryV2", ()),
            ("purgeDownloadHistoryV2", (old_session,)),
        ):
            with self.subTest(method=method, args=args):
                err = self.rpc(method, *args, error=True)
                self.assertEqual(expected_error, err["message"])
                self.assertEqual([b2["id"], b1["id"]],
                                 [r["id"] for r in self.rows()["items"]])

        # The old *unversioned* methods are not registered. Otherwise a
        # stale pre-release client could still mutate the new instance.
        for method, args in (
            ("getDownloadHistoryDetail", (a1["id"], {})),
            ("removeDownloadHistory", ([a1["id"]],)),
            ("purgeDownloadHistory", ()),
        ):
            self.rpc(method, *args, error=True)
        with xmlrpc.client.ServerProxy(f"http://{base.LOCAL}:{self.port}/rpc") as rpc:
            for request in (
                lambda: rpc.aria2.removeDownloadHistoryV2("token:local-test", [a1["id"]], old_session),
                lambda: rpc.aria2.purgeDownloadHistoryV2("token:local-test", old_session),
                lambda: rpc.aria2.getDownloadHistoryDetailV2("token:local-test", a1["id"], {"sessionId": old_session}),
            ):
                with self.assertRaises(xmlrpc.client.Fault) as cm:
                    request()
                self.assertIn(expected_error, cm.exception.faultString)
            self.assertEqual("B-unrelated.pdf", rpc.aria2.getDownloadHistoryDetailV2(
                "token:local-test", b1["id"], {"sessionId": new_session})["name"])
            self.assertEqual("1", rpc.aria2.removeDownloadHistoryV2(
                "token:local-test", [b1["id"]], new_session)["removedCount"])
        self.assertEqual("1", self.purge_history()["removedCount"])
        self.assertEqual([], self.rows()["items"])
        for name in ("A-archive.zip", "A-second.zip", "B-unrelated.pdf", "B-second.pdf"):
            self.assertEqual(PAYLOAD, (self.root / name).read_bytes())
        with sqlite3.connect(old_db) as conn:
            self.assertEqual(2, conn.execute("SELECT count(*) FROM history_tasks").fetchone()[0])
            self.assertEqual("ok", conn.execute("PRAGMA integrity_check").fetchone()[0])

    def test_force_saved_completed_torrent_replay_is_idempotent(self):
        self.seed()
        peer = self.tracker.peers
        opts = ["--force-save=true", base.IMMEDIATE, "--bt-min-file-size=1MB",
                "--check-integrity=true"]
        self.start_history(*opts, f"--gid={base.GID}", str(self.torrent))
        original = self.wait_for_history(base.GID, timeout=40)
        self.assertEqual(1, len(self.rows()["items"]))
        self.stop(self.proc)
        self.assertIn(base.GID, (self.root / "session").read_text())
        self.tracker.peers = b""
        for _ in range(3):
            self.start_history(*opts, "--input-file=session")
            self.wait_status(base.GID, lambda item: item["status"] == "complete",
                             timeout=30)
            self.assertEqual([original["id"]], [r["id"] for r in self.rows()["items"]])
            self.stop(self.proc)

        # A real subsequent data transfer after session recovery is a new
        # completed event, not a zero-payload replay. Force integrity checking.
        (self.download / "last").write_bytes(b"\0" * len(base.FILES["last"]))
        self.tracker.peers = peer
        self.start_history(*opts, "--input-file=session")
        self.wait_status(base.GID, lambda item: item["status"] == "complete", timeout=40)
        self.assertEqual(base.FILES["last"], (self.download / "last").read_bytes())
        self.assertEqual(2, len(self.rows()["items"]))
        self.stop(self.proc)

        # New explicit RPC adds are not marked as input-list recovery, even
        # if a caller deliberately reuses the prior GID with existing files.
        self.tracker.peers = b""
        self.start_history(*opts)
        gid = self.rpc("addTorrent", base64.b64encode(self.torrent.read_bytes()).decode(),
                       [], {"gid": base.GID})
        self.assertEqual(base.GID, gid)
        self.wait_status(gid, lambda item: item["status"] == "complete", timeout=30)
        self.assertEqual(3, len(self.rows()["items"]))
        for name in ("middle", "last"):
            self.assertEqual(base.FILES[name], (self.download / name).read_bytes())

    def test_force_saved_magnet_replay_uses_metadata_parent_gid(self):
        self.seed()
        peer = self.tracker.peers
        opts = ["--force-save=true", "--bt-save-metadata=true",
                "--bt-load-saved-metadata=true", base.IMMEDIATE,
                "--bt-min-file-size=1MB", "--check-integrity=true"]
        self.start_history(*opts)
        digest = hashlib.sha1(base.encode(base.INFO)).hexdigest()
        uri = f"magnet:?xt=urn:btih:{digest}&tr={urllib.parse.quote(self.url, safe='')}"
        parent_gid = self.rpc("addUri", [uri])
        parent = self.wait_status(parent_gid, lambda item: item.get("followedBy"), timeout=40)
        child_gid = parent["followedBy"][0]
        self.assertNotEqual(parent_gid, child_gid)
        original = self.wait_for_history(child_gid, timeout=40)
        metadata_file = self.root / f"{digest}.torrent"
        self.assertTrue(metadata_file.is_file())
        self.stop(self.proc)
        self.assertIn(parent_gid, (self.root / "session").read_text())
        with sqlite3.connect(self.db) as conn:
            self.assertEqual(parent_gid, conn.execute(
                "SELECT session_gid FROM history_tasks WHERE id=?", (original["id"],)).fetchone()[0])

        # Cached restore uses the former metadata parent as the payload GID.
        self.tracker.peers = b""
        self.start_history(*opts, "--input-file=session")
        self.wait_status(parent_gid, lambda item: item["status"] == "complete", timeout=30)
        self.assertEqual([original["id"]], [r["id"] for r in self.rows()["items"]])
        self.stop(self.proc)

        # Uncached restore has a new random payload GID; the original parent
        # GID still defines the recovered logical task.
        metadata_file.unlink()
        self.tracker.peers = peer
        self.start_history(*opts, "--input-file=session")
        again = self.wait_status(parent_gid, lambda item: item.get("followedBy"), timeout=40)
        again_gid = again["followedBy"][0]
        self.assertNotEqual(child_gid, again_gid)
        self.wait_status(again_gid, lambda item: item["status"] == "complete", timeout=40)
        self.assertEqual([original["id"]], [r["id"] for r in self.rows()["items"]])
        self.stop(self.proc)

        # A separate new magnet submission with the same InfoHash/path must
        # not be suppressed just because the payload is already on disk.
        self.tracker.peers = b""
        self.start_history(*opts)
        new_gid = self.rpc("addUri", [uri])
        self.assertNotEqual(parent_gid, new_gid)
        self.wait_status(new_gid, lambda item: item["status"] == "complete", timeout=30)
        self.assertEqual(2, len(self.rows()["items"]))
        for name in ("middle", "last"):
            self.assertEqual(base.FILES[name], (self.download / name).read_bytes())

    def test_v1_schema_extension_retains_existing_rows(self):
        # Mimic the specific original schema rather than an unrelated or
        # future database. Existing IDs, files and version are preserved.
        with sqlite3.connect(self.db) as conn:
            conn.executescript("""
            CREATE TABLE history_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,gid TEXT NOT NULL,
                name TEXT NOT NULL,protocol TEXT NOT NULL,status TEXT NOT NULL,
                ended_at_ms INTEGER NOT NULL,dir TEXT NOT NULL,total_bytes INTEGER NOT NULL,
                selected_bytes INTEGER NOT NULL,completed_bytes INTEGER NOT NULL,
                info_hash TEXT NOT NULL,error_code INTEGER NOT NULL,
                file_count INTEGER NOT NULL,selected_count INTEGER NOT NULL);
            CREATE TABLE history_files (
                history_id INTEGER NOT NULL REFERENCES history_tasks(id) ON DELETE CASCADE,
                file_index INTEGER NOT NULL,path TEXT NOT NULL,total_bytes INTEGER NOT NULL,
                completed_bytes INTEGER NOT NULL,selected INTEGER NOT NULL,
                PRIMARY KEY(history_id,file_index));
            CREATE INDEX history_ended_idx ON history_tasks(ended_at_ms DESC,id DESC);
            PRAGMA user_version=1;
            INSERT INTO history_tasks VALUES
               (8,'123456789012abcd','old.bin','http','completed',1000,
                '/downloads',5,5,5,'',0,1,1);
            INSERT INTO history_files VALUES (8,1,'old.bin',5,5,1);
            """)
        self.start_history()
        self.assertEqual("8", self.rows()["items"][0]["id"])
        self.assertNotIn("completionReason", self.detail("8"))
        self.assertEqual("old.bin", self.detail("8")["files"][0]["path"])
        new = self.wait_for_history(self.add_http("new.bin"))
        self.assertNotIn("completionReason", new)
        self.assertNotIn("incompleteManualMove", new)
        self.assertGreater(int(new["id"]), 8)
        self.stop(self.proc)
        with sqlite3.connect(self.db) as conn:
            self.assertEqual(1, conn.execute("PRAGMA user_version").fetchone()[0])
            self.assertEqual("123456789012abcd", conn.execute(
                "SELECT session_gid FROM history_tasks WHERE id=8").fetchone()[0])
            self.assertEqual(2, conn.execute("SELECT count(*) FROM history_tasks").fetchone()[0])
            self.assertEqual("ok", conn.execute("PRAGMA integrity_check").fetchone()[0])

    def test_literal_history_search_wildcards_and_unicode(self):
        self.start_history()
        first = self.wait_for_history(self.add_http("source1", {"out": "Case%_汉Ä.bin"}))
        second = self.wait_for_history(self.add_http("source2", {"out": "Casexy汉ä.bin"}))
        # Use a synthetic file-path field for the escaped backslash (the real
        # platform filesystem's path separator is independent of SQL search).
        self.stop(self.proc)
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE history_files SET path=? WHERE history_id=?",
                         ("folder\\literal%_汉Ä.bin", first["id"]))
        self.start_history()
        def ids(query):
            return [r["id"] for r in self.rows({"query": query})["items"]]
        self.assertEqual([second["id"], first["id"]], ids("cAsE"))
        self.assertEqual([first["id"]], ids("%_"))
        self.assertEqual([first["id"]], ids("CASE%_"))
        self.assertEqual([first["id"]], ids("\\literal%_"))
        self.assertEqual([first["id"]], ids("Ä"))
        self.assertEqual([second["id"]], ids("ä"))
        self.assertEqual([second["id"], first["id"]], ids("汉"))
        self.assertEqual([], ids("CASE_"))
        self.assertEqual([], ids("not matched"))

    def test_disabled_does_not_advertise(self):
        self.client()
        self.assertNotIn("Download History", self.rpc("getVersion")["enabledFeatures"])
        self.rpc("getDownloadHistory", {}, error=True)
        self.assertFalse(self.db.exists())


if __name__ == "__main__":
    names = ["test_persistence_pagination_search_and_delete",
             "test_pause_remove_failure_and_restart",
             "test_archive_only_current_pause_after_move",
             "test_pause_hook_identity_lock_and_output_changes",
             "test_archive_paused_bt_preserves_selection",
             "test_archive_paused_seeder_is_not_incomplete",
             "test_archive_after_paused_reselection_without_cleanup",
             "test_retention_and_unavailable_store",
             "test_native_bt_file_selection_history",
             "test_bt_tail_only_history_uses_full_torrent_offsets",
             "test_shutdown_after_failed_mirror_is_not_terminal_history",
             "test_unrelated_sqlite_is_not_adopted",
             "test_force_saved_seeder_shutdown_is_not_terminal_history",
             "test_history_limit_overflow_does_not_prune",
             "test_xmlrpc_history_final_cursor_is_valid",
             "test_stale_history_session_fails_closed_on_same_rpc_address",
             "test_force_saved_completed_torrent_replay_is_idempotent",
             "test_force_saved_magnet_replay_uses_metadata_parent_gid",
             "test_v1_schema_extension_retains_existing_rows",
             "test_literal_history_search_wildcards_and_unicode",
             "test_disabled_does_not_advertise"]
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(
        unittest.TestSuite(DownloadHistoryTest(name) for name in names)).wasSuccessful())
