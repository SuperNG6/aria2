#!/usr/bin/env python3
"""Additional integration coverage for the native MB-based BT file filter.

Uses a local loopback tracker and temporary downloads only.
Run ARIA2C=/path/to/aria2c python3 -B test/bt_native_filter_review_test.py.
"""
import base64
import hashlib
import http.client
import http.server
import json
import socket
import struct
import threading
import time
import unittest
import urllib.parse

import bt_file_selection_test as base


class NativeFilterReviewTest(base.FileSelectionTest):
    def selection(self, gid):
        return [int(f["index"]) for f in self.rpc("getFiles", gid)
                if f["selected"] == "true"]

    def add_torrent(self, opts):
        return self.rpc("addTorrent", base64.b64encode(self.torrent.read_bytes()).decode(),
                        [], opts)

    def magnet(self):
        digest = hashlib.sha1(base.encode(base.INFO)).hexdigest()
        tracker = urllib.parse.quote(self.url, safe="")
        return digest, f"magnet:?xt=urn:btih:{digest}&tr={tracker}"

    def multicall(self, methods):
        conn = http.client.HTTPConnection(base.LOCAL, self.port, timeout=3)
        try:
            conn.request("POST", "/jsonrpc", json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "system.multicall",
                "params": [methods],
            }), {"Content-Type": "application/json"})
            reply = json.loads(conn.getresponse().read())
            self.assertIn("result", reply)
            return reply["result"]
        finally:
            conn.close()

    def test_review_pending_magnet_later_cache_appears_before_restore(self):
        # A metadata cache file can appear after a periodic session save,
        # e.g. power loss between saving metadata and saving the content group.
        # No peer is advertised in this run, so an actual metadata root persists.
        digest, uri = self.magnet()
        self.client("--bt-load-saved-metadata=true")
        root = self.rpc("addUri", [uri], {
            "pause-metadata": "true", "bt-min-file-size": "1MB",
            "bt-save-metadata": "true",
        })
        self.wait_status(root, lambda s: s["status"] == "active")
        self.assertEqual("true", self.rpc("getOption", root)["pause-metadata"])
        self.rpc("saveSession")
        self.stop(self.proc)
        saved = (self.root / "session").read_text()
        self.assertIn("pause-metadata=true", saved)
        self.assertIn("bt-min-file-size=1MB", saved)
        (self.root / f"{digest}.torrent").write_bytes(self.torrent.read_bytes())
        self.client("--input-file=session", "--bt-load-saved-metadata=true")
        self.assertEqual([2, 3], self.selection(root))
        self.assertEqual("paused", self.rpc("tellStatus", root)["status"])

    def test_review_cached_new_magnet_explicit_gid_on_resumed_daemon(self):
        # Paths match on a running NAS, but a new RPC request is not a legacy
        # session record just because its caller explicitly supplies a GID.
        digest, uri = self.magnet()
        (self.root / f"{digest}.torrent").write_bytes(self.torrent.read_bytes())
        (self.root / "session").write_text("")
        self.client("--input-file=session", "--bt-load-saved-metadata=true")
        gid = self.rpc("addUri", [uri], {"gid": base.GID,
                       "pause-metadata": "true", "bt-min-file-size": "1MB"})
        self.assertEqual(base.GID, gid)
        self.assertEqual([2, 3], self.selection(gid))
        self.assertEqual("paused", self.rpc("tellStatus", gid)["status"])

    def test_review_legacy_cached_content_respects_actual_pause(self):
        # Old sessions may contain a stale pause-metadata=true after resume.
        digest, uri = self.magnet()
        (self.root / f"{digest}.torrent").write_bytes(self.torrent.read_bytes())
        (self.root / "session").write_text(
            f"{uri}\n gid={base.GID}\n pause-metadata=true\n select-file=1,3\n")
        self.client("--input-file=session", "--bt-load-saved-metadata=true",
                    "--bt-min-file-size=1MB")
        self.assertIn(self.rpc("tellStatus", base.GID)["status"], ("waiting", "active"))
        self.assertEqual([1, 3], self.selection(base.GID))
        self.assertEqual("0", self.rpc("getOption", base.GID)["bt-min-file-size"])

    def test_review_legacy_session_path_alias_preserves_filter_and_pause(self):
        digest, uri = self.magnet()
        session = self.root / "session"
        (self.root / f"{digest}.torrent").write_bytes(self.torrent.read_bytes())
        for select, paused, chosen in ((" select-file=1,3\n", False, [1, 3]),
                                       ("", False, [1, 2, 3]),
                                       ("", True, [1, 2, 3])):
            with self.subTest(selection=select, paused=paused):
                pause = " pause=true\n" if paused else ""
                session.write_text(
                    f"{uri}\n gid={base.GID}\n pause-metadata=true\n{select}{pause}")
                self.client("--input-file=./session", "--bt-load-saved-metadata=true",
                            "--bt-min-file-size=1MB")
                try:
                    self.assertEqual("1MB", self.rpc("getGlobalOption")["bt-min-file-size"])
                    threshold = self.rpc("getOption", base.GID)["bt-min-file-size"]
                    status = self.rpc("tellStatus", base.GID)["status"]
                    self.assertEqual(("0", chosen, paused),
                                     (threshold, self.selection(base.GID),
                                      status == "paused"))
                    if not paused:
                        self.assertIn(status, ("waiting", "active"))
                finally:
                    self.stop(self.proc)

        # A separate import with a GID must inherit the new default even
        # when another session file already exists in the same directory.
        (self.root / "import").write_text(
            f"{self.torrent}\n gid={base.GID}\n pause=true\n")
        self.client("--input-file=import", "--bt-min-file-size=1MB")
        self.assertEqual("1MB", self.rpc("getOption", base.GID)["bt-min-file-size"])
        self.assertEqual([2, 3], self.selection(base.GID))
        self.assertEqual("paused", self.rpc("tellStatus", base.GID)["status"])

    def test_review_pending_magnet_global_change_and_uncached_restore(self):
        self.seed()
        _, uri = self.magnet()
        self.client("--bt-min-file-size=1MB", "--bt-load-saved-metadata=false")
        root = self.rpc("addUri", [uri], {
            "pause": "true", "pause-metadata": "true", "bt-save-metadata": "true",
        })
        self.assertEqual("1MB", self.rpc("getOption", root)["bt-min-file-size"])
        self.rpc("changeGlobalOption", {"bt-min-file-size": "0"})
        self.assertEqual("1MB", self.rpc("getOption", root)["bt-min-file-size"])
        self.rpc("saveSession")
        self.stop(self.proc)
        self.client("--input-file=session", "--bt-min-file-size=0",
                    "--bt-load-saved-metadata=false")
        self.rpc("unpause", root)
        child = self.wait_status(root, lambda s: s.get("followedBy"))["followedBy"][0]
        self.assertEqual([2, 3], self.selection(child))
        self.assertEqual("paused", self.rpc("tellStatus", child)["status"])
        self.rpc("unpause", child)
        self.wait_status(child, lambda s: s["status"] == "active" and
                         int(s["completedLength"]) > 0)
        self.rpc("saveSession")
        self.stop(self.proc)
        self.assertIn("pause-metadata=false", (self.root / "session").read_text())
        self.client("--input-file=session", "--bt-load-saved-metadata=false")
        child2 = self.wait_status(root, lambda s: s.get("followedBy"))["followedBy"][0]
        self.wait_status(child2, lambda s: s["status"] == "active")
        self.assertEqual([2, 3], self.selection(child2))

    def test_review_zero_global_snapshot(self):
        self.seed()
        _, uri = self.magnet()
        self.client("--bt-min-file-size=0")
        root = self.rpc("addUri", [uri], {"pause": "true", "pause-metadata": "true"})
        self.rpc("changeGlobalOption", {"bt-min-file-size": "1MB"})
        self.assertEqual("0", self.rpc("getOption", root)["bt-min-file-size"])
        self.stop(self.proc)
        self.client("--input-file=session", "--bt-min-file-size=1MB")
        self.rpc("unpause", root)
        child = self.wait_status(root, lambda s: s.get("followedBy"))["followedBy"][0]
        self.assertEqual([1, 2, 3], self.selection(child))
        self.assertEqual("paused", self.rpc("tellStatus", child)["status"])

    def test_review_remote_torrent_pauses_after_filter(self):
        case = self
        class TorrentHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(handler):
                content = case.torrent.read_bytes()
                handler.send_response(200)
                handler.send_header("Content-Type", "application/x-bittorrent")
                handler.send_header("Content-Length", str(len(content)))
                handler.end_headers()
                handler.wfile.write(content)
            def log_message(handler, *args):
                pass
        server = http.server.ThreadingHTTPServer((base.LOCAL, 0), TorrentHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.client()
        root = self.rpc("addUri", [f"http://{base.LOCAL}:{server.server_port}/file.torrent"],
                        {"pause-metadata": "true", "bt-min-file-size": "1MB"})
        child = self.wait_status(root, lambda s: s.get("followedBy"))["followedBy"][0]
        self.assertEqual([2, 3], self.selection(child))
        self.assertEqual("paused", self.rpc("tellStatus", child)["status"])

    def test_review_duplicate_magnet_preserves_existing_manual_selection(self):
        self.client()
        existing = self.add_torrent({"select-file": "1,3"})
        self.wait_status(existing, lambda s: s["status"] == "active")
        _, uri = self.magnet()
        dup = self.rpc("addUri", [uri], {"bt-min-file-size": "1MB"})
        base.wait_until(lambda: self.rpc("tellStatus", dup).get("errorCode") == "12")
        self.assertEqual([1, 3], self.selection(existing))

    def test_review_active_filter_conflict_user_pause(self):
        gid = self.partial_download()
        result = self.multicall([
            {"methodName": "aria2.changeOption",
             "params": ["token:local-test", gid, {"bt-min-file-size": "1MB"}]},
            {"methodName": "aria2.changeOption",
             "params": ["token:local-test", gid, {"bt-min-file-size": "2MB"}]},
            {"methodName": "aria2.pause", "params": ["token:local-test", gid]},
        ])
        self.assertEqual(["OK"], result[0])
        self.assertIn("code", result[1])
        self.assertEqual([gid], result[2])
        self.wait_status(gid, lambda s: s["status"] == "paused")
        self.assertEqual([2, 3], self.selection(gid))

    def test_review_many_files_exact_threshold_and_session(self):
        # A media collection has adjacent large files, many small files
        # and sometimes empty files. Test range construction and the exact
        # byte boundary without requiring a huge disk fixture.
        mib = 1024 * 1024
        sizes = [mib if i % 16 in (0, 1) else (0 if i % 5 == 0 else 1024)
                 for i in range(256)]
        info = {"name": "many-files", "piece length": base.PIECE,
                "files": [{"path": [f"{i:03}.bin"], "length": size}
                          for i, size in enumerate(sizes)]}
        data = b"".join(bytes([i % 251]) * size for i, size in enumerate(sizes))
        info["pieces"] = b"".join(hashlib.sha1(data[i:i + base.PIECE]).digest()
                                  for i in range(0, len(data), base.PIECE))
        raw = base.encode({"announce": self.url, "info": info})
        self.client("--bt-min-file-size=1MB")
        gid = self.rpc("addTorrent", base64.b64encode(raw).decode(), [],
                       {"pause": "true", "gid": base.GID})
        wanted = [i + 1 for i, size in enumerate(sizes) if size >= mib]
        self.assertEqual(wanted, self.selection(gid))
        self.assertEqual("paused", self.rpc("tellStatus", gid)["status"])
        ranges = ",".join(f"{i}-{i+1}" for i in wanted[::2])
        self.assertEqual(ranges, self.rpc("getOption", gid)["select-file"])
        self.stop(self.proc)
        self.client("--input-file=session", "--bt-min-file-size=2MB")
        self.assertEqual(wanted, self.selection(gid))
        self.assertEqual("paused", self.rpc("tellStatus", gid)["status"])

    def test_review_completed_selective_payload_can_reseed_from_parts(self):
        # Fork-owned shared fragments are payload, not disposable scratch
        # bytes while a selective download can still be verified or reseeded.
        self.seed()
        self.client(base.IMMEDIATE, "--select-file=1,3", "--max-download-limit=0",
                    f"--gid={base.GID}", str(self.torrent))
        self.wait_status(base.GID, lambda s: s["status"] == "complete", 40)
        self.assertFalse(self.middle.exists())
        self.assertTrue((self.root / "collection.aria2.parts").is_dir())
        for name in ("first", "last"):
            self.assertEqual(base.FILES[name], (self.download / name).read_bytes())
        self.stop(self.proc)
        # No advertised peer: the second process must be able to verify and
        # seed the selected pieces using only the existing files and sidecar.
        self.tracker.peers = b""
        self.client(base.IMMEDIATE, "--select-file=1,3", "--check-integrity=true",
                    "--seed-time=10", "--seed-ratio=0", "--max-download-limit=0",
                    f"--gid={base.GID}", str(self.torrent))
        self.wait_status(base.GID, lambda s: s.get("seeder") == "true", 25)
        self.assertEqual([1, 3], self.selection(base.GID))
        self.assertFalse(self.middle.exists())

    def test_review_peer_disconnect_reconnect_preserves_filtered_download(self):
        # Real peer disconnect while a selected payload is partially received.
        # Re-advertise the same verified seeder after the interruption.
        folder = self.root / "seed"
        (folder / "collection").mkdir(parents=True)
        for name, data in base.FILES.items():
            (folder / "collection" / name).write_bytes(data)
        (folder / "seed.torrent").write_bytes(base.encode({"info": base.INFO}))
        port = base.unused_port()

        def start_seed():
            proc = self.start(folder, "--check-integrity=true", "--seed-ratio=0",
                              "--seed-time=10", f"--listen-port={port}", "seed.torrent")
            def listening():
                if proc.poll() is not None:
                    self.fail("seeder exited")
                try:
                    with socket.create_connection((base.LOCAL, port), 0.1):
                        return True
                except OSError:
                    return False
            base.wait_until(listening)
            self.tracker.peers = socket.inet_aton(base.LOCAL) + struct.pack("!H", port)
            return proc

        seed = start_seed()
        self.client(base.IMMEDIATE, "--bt-min-file-size=1MB",
                    "--bt-tracker-interval=1", "--max-download-limit=128K",
                    f"--gid={base.GID}", str(self.torrent))
        self.wait_status(base.GID, lambda s: s["status"] == "active" and
                         0 < int(s["completedLength"]) < int(s["totalLength"]))
        self.assertEqual([2, 3], self.selection(base.GID))
        self.tracker.peers = b""
        self.stop(seed)
        time.sleep(1)
        self.assertEqual("active", self.rpc("tellStatus", base.GID)["status"])
        self.assertEqual([2, 3], self.selection(base.GID))
        start_seed()
        self.rpc("changeOption", base.GID, {"max-download-limit": "0"})
        self.wait_status(base.GID, lambda s: s["status"] == "complete", 60)
        for name in ("middle", "last"):
            self.assertEqual(hashlib.sha256(base.FILES[name]).digest(),
                             hashlib.sha256((self.download / name).read_bytes()).digest())
        self.assertFalse((self.download / "first").exists())

    def test_review_repeated_restart_preserves_manual_selection_and_pause(self):
        self.client("--pause=true", "--bt-min-file-size=1MB",
                    f"--gid={base.GID}", str(self.torrent))
        self.assertEqual([2, 3], self.selection(base.GID))
        self.rpc("changeOption", base.GID, {"select-file": "1,3"})
        for threshold in ("0", "2MB", "3MB", "0", "1MB", "2MB"):
            self.rpc("saveSession")
            self.stop(self.proc)
            self.client("--input-file=session", f"--bt-min-file-size={threshold}")
            self.assertEqual([1, 3], self.selection(base.GID))
            self.assertEqual("paused", self.rpc("tellStatus", base.GID)["status"])
            self.assertEqual("1MB", self.rpc("getOption", base.GID)["bt-min-file-size"])

    def test_review_internal_restart_suppresses_pause_hook(self):
        # docker-aria2's optional move-paused-task is reached via this hook.
        # Verify the real core's event distinction without moving NAS files.
        hook = self.root / "pause-hook.sh"
        marker = self.root / "pause-hook.log"
        hook.write_text("#!/bin/sh\nprintf '%s\\n' \"$1\" >> \"" + str(marker) + "\"\n")
        hook.chmod(0o700)
        gid = self.partial_download(f"--on-download-pause={hook}")
        self.rpc("changeOption", gid, {"bt-min-file-size": "1MB"})
        self.wait_status(gid, lambda s: s["status"] == "active" and
                         [int(f["index"]) for f in s["files"]
                          if f["selected"] == "true"] == [2, 3])
        self.assertFalse(marker.exists(), "Internal filter restart invoked user pause hook")
        self.rpc("pause", gid)
        self.wait_status(gid, lambda s: s["status"] == "paused")
        base.wait_until(marker.exists)
        self.assertEqual([gid], marker.read_text().splitlines())

    def test_review_pending_native_filter_survives_other_reserved_change(self):
        gid = self.partial_download()
        # Another client may change a reserved BT option during the internal
        # restart. A successful filter RPC must not be silently replaced.
        result = self.multicall([
            {"methodName": "aria2.changeOption",
             "params": ["token:local-test", gid, {"bt-min-file-size": "1MB"}]},
            {"methodName": "aria2.changeOption",
             "params": ["token:local-test", gid, {"bt-prioritize-piece": "tail=16K"}]},
            {"methodName": "aria2.pause", "params": ["token:local-test", gid]},
        ])
        self.assertEqual(["OK"], result[0])
        self.assertEqual(["OK"], result[1])
        if result[2] != [gid]:
            # Wait until the second change has been applied before recording
            # the baseline failure and its actual selection.
            base.wait_until(lambda: self.rpc("getOption", gid).get(
                "bt-prioritize-piece") == "tail=16K")
            self.fail(f"Accepted filter was replaced: responses={result}; "
                      f"selected={self.selection(gid)}; "
                      f"status={self.rpc('tellStatus', gid)['status']}")
        self.wait_status(gid, lambda s: s["status"] == "paused")
        self.assertEqual([2, 3], self.selection(gid))
        self.assertEqual("tail=16K", self.rpc("getOption", gid)["bt-prioritize-piece"])

    def check_pending_filter_snapshot(self, manual_pause):
        gid = self.partial_download()
        methods = [
            {"methodName": "aria2.changeOption",
             "params": ["token:local-test", gid, {"bt-min-file-size": "1MB"}]},
            {"methodName": "aria2.changeOption",
             "params": ["token:local-test", gid, {"bt-prioritize-piece": "tail=16K"}]},
        ]
        if manual_pause:
            methods += [
                {"methodName": "aria2.changeOption",
                 "params": ["token:local-test", gid, {"select-file": "1,3"}]},
                {"methodName": "aria2.pause", "params": ["token:local-test", gid]},
            ]
        methods += [{"methodName": "aria2.saveSession", "params": ["token:local-test"]}]
        responses = self.multicall(methods)
        expected = [["OK"], ["OK"]]
        if manual_pause:
            expected += [["OK"], [gid]]
        self.assertEqual(expected + [["OK"]], responses)

        # Preserve the exact snapshot taken inside the RPC call, before
        # the event loop can apply its pending options. Shutdown may write
        # a later snapshot; deliberately restore the earlier one instead.
        snapshot = (self.root / "session").read_text()
        options = dict(line.strip().split("=", 1) for line in snapshot.splitlines()
                       if line.startswith(" "))
        self.assertEqual(
            ("1MB", "1,3" if manual_pause else "2-3", "tail=16K", manual_pause),
            (options.get("bt-min-file-size"), options.get("select-file"),
             options.get("bt-prioritize-piece"), options.get("pause") == "true"))

        (self.root / "snapshot").write_text(snapshot)
        self.tracker.peers = b""
        self.stop(self.proc)
        self.client("--input-file=snapshot", "--bt-min-file-size=3MB")
        self.assertEqual("1MB", self.rpc("getOption", gid)["bt-min-file-size"])
        self.assertEqual("tail=16K", self.rpc("getOption", gid)["bt-prioritize-piece"])
        self.assertEqual([1, 3] if manual_pause else [2, 3], self.selection(gid))
        status = self.rpc("tellStatus", gid)["status"]
        if manual_pause:
            self.assertEqual("paused", status)
        else:
            self.assertIn(status, ("waiting", "active"))

    def test_review_pending_filter_snapshot_resumes_download(self):
        self.check_pending_filter_snapshot(False)

    def test_review_pending_filter_snapshot_retains_manual_pause_and_selection(self):
        self.check_pending_filter_snapshot(True)

    def test_review_explicit_zero_manual_priority_and_invalid_threshold(self):
        self.client("--bt-min-file-size=1MB")
        gid = self.add_torrent({"pause": "true", "bt-min-file-size": "0"})
        self.assertEqual([1, 2, 3], self.selection(gid))
        self.rpc("changeOption", gid, {"bt-min-file-size": "3MB"})
        self.assertEqual([1, 2, 3], self.selection(gid))
        for value in ("-1MB", "1", "1mb", "1.5MB", "8796093022208MB", 1):
            self.rpc("changeOption", gid, {"bt-min-file-size": value}, error=True)
            self.assertEqual([1, 2, 3], self.selection(gid))
        self.rpc("changeOption", gid, {"select-file": "1,3", "bt-min-file-size": "1MB"})
        self.assertEqual([1, 3], self.selection(gid))
        self.rpc("changeOption", gid, {"bt-min-file-size": "1MB"})
        self.assertEqual([3], self.selection(gid))
        self.rpc("changeOption", gid, {"bt-min-file-size": "3MB"})
        self.assertEqual([3], self.selection(gid))


if __name__ == "__main__":
    names = [name for name in unittest.defaultTestLoader.getTestCaseNames(NativeFilterReviewTest)
             if name.startswith("test_review_")]
    import sys
    suite = unittest.TestSuite(NativeFilterReviewTest(name) for name in names)
    if len(sys.argv) > 1:
        suite = unittest.TestSuite(NativeFilterReviewTest(name) for name in names
                                   if any(s in name for s in sys.argv[1:]))
    if not suite.countTestCases():
        print("No native filter review tests matched the requested names.",
              file=sys.stderr)
        sys.exit(2)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(not result.wasSuccessful())
