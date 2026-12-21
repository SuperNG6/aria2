"""Offline tests for the release gates. No network, CLI tokens or publication."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import dependency_report
from linux import verify
import release_info as info


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dist = Path(tmp.name)

    def archive(self, target, payload=b"binary", **overrides):
        metadata = {
            "target": target,
            "aria2c_sha256": hashlib.sha256(b"binary").hexdigest(),
            "commit": "source",
            "base_image": "base",
            "snapshot": "day",
            "packages": {"libssl-dev": "3.5.10-1~deb13u1"},
            "libraries": {
                "wslay": "1.1.1", "zlib": "1.3.1", "openssl": "3.5.10",
                "expat": "2.9.0", "c-ares": "1.34.9",
            },
            **overrides,
        }
        manifest = json.dumps(metadata).encode()
        if target.startswith("windows-"):
            path = self.dist / f"aria2-{target}.zip"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("aria2c.exe", payload)
                z.writestr("build-info.json", manifest)
        else:
            path = self.dist / f"aria2-{target}.tar.gz"
            with tarfile.open(path, "w:gz") as tar:
                for name, data in (("aria2c", payload), ("build-info.json", manifest)):
                    member = tarfile.TarInfo("./" + name)
                    member.size = len(data)
                    tar.addfile(member, io.BytesIO(data))
        return path

    def all_targets(self):
        jobs = info.matrix(False)
        targets = jobs["target"] + [j["target"] for j in jobs["include"]]
        self.assertEqual(13, len(set(targets)))
        for target in targets:
            self.archive(target)

    def test_schedule_only_checks_linux(self):
        self.assertEqual({"target": ["linux-amd64", "linux-i386", "linux-arm64",
                                     "linux-armv7", "linux-riscv64"]}, info.matrix(True))

    def test_hash_and_target_checks(self):
        for target in ("linux-armv7", "windows-i686"):
            with self.archive(target, b"modified").open("rb") as blob:
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    info.read_manifest(blob, target)
        with self.archive("linux-i386").open("rb") as blob:
            with self.assertRaisesRegex(ValueError, "linux-arm64"):
                info.read_manifest(blob, "linux-arm64")

    def test_missing_and_mixed_builds_fail(self):
        with self.assertRaises(FileNotFoundError):
            info.collect(self.dist, "source")
        self.all_targets()
        for field in ("commit", "snapshot", "base_image"):
            self.archive("linux-riscv64", **{field: "different"})
            with self.assertRaisesRegex(ValueError, field):
                info.collect(self.dist, "source")

    def test_notes_preserve_arch_specific_versions(self):
        self.all_targets()
        records = info.collect(self.dist, "source")
        records["linux-arm64"]["packages"]["libssl-dev"] = "3.5.10-1~deb13u2"
        records["linux-arm64"]["libraries"]["openssl"] = "3.5.11"
        output = io.StringIO()
        with redirect_stdout(output):
            info.render(records)
        text = output.getvalue()
        self.assertIn("| 组件 | Linux | Windows | macOS | Android |", text)
        self.assertIn("arm64 OpenSSL 3.5.11", text)
        self.assertIn("arm64 3.5.10-1~deb13u2", text)
        self.assertIn("系统 AppleTLS", text)

    def test_debian_revision_only_change(self):
        current = {"target": "linux-i386", "snapshot": "day", "aria2c_sha256": "abc",
                   "packages": {"libssl-dev": "3.5.10-1~deb13u2"}}
        output = io.StringIO()
        with redirect_stdout(output):
            dependency_report.summary(current, "old", {"libssl-dev": "3.5.10-1~deb13u1"})
        self.assertIn("**`3.5.10-1~deb13u2`**", output.getvalue())

    def test_reject_wrong_architecture_and_dynamic_linking(self):
        native = "  Class:  ELF64\n  Machine:  Advanced Micro Devices X86-64"
        for lines in ([native, "INTERP"], [native, "", "NEEDED"]):
            with patch.object(verify, "run", side_effect=lines):
                with self.assertRaisesRegex(ValueError, "ELF"):
                    verify.check_elf("aria2c", "amd64")
        with patch.object(verify, "run", return_value=native):
            with self.assertRaisesRegex(ValueError, "Machine"):
                verify.check_elf("aria2c", "arm64")


if __name__ == "__main__":
    unittest.main()
