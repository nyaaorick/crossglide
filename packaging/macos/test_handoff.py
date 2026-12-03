"""Exercise the release caller's encrypted ZIP boundary."""

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from handoff import recover
from package import BUNDLE_ID, ROOT, package, source_commit
from verify import verify


def encrypt(source, encrypted):
    subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt",
                    "-pass", "env:PACKAGE_KEY", "-in", source, "-out", encrypted], check=True)


def replace_fixture(directory):
    """Substitute another signed fixture for the accepted encrypted ZIP."""
    manifest_path, = directory.glob("*.json")
    encrypted, = directory.glob("*.zip.enc")
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("fixture") is not True:
        raise ValueError("Replacement test requires a fixture artifact")
    major, minor, patch_version = map(int, manifest["version"].split("."))
    other_version = f"{major}.{minor}.{patch_version + 1}"
    with tempfile.TemporaryDirectory() as stage:
        replacement = package(fixture=True, destination=Path(stage), fixture_version=other_version)
        encrypt(replacement, encrypted)


class HandoffTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.stage = Path(work.name)
        self.version = "0.1.5"
        self.commit = "a" * 40
        self.archive = self.stage / "Crossglide-0.1.5-macos-arm64.zip"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("fixture", "Crossglide handoff test")
        self.zip_bytes = buffer.getvalue()
        self.digest = hashlib.sha256(self.zip_bytes).hexdigest()
        self.archive.write_bytes(self.zip_bytes)
        key = patch.dict(os.environ, PACKAGE_KEY="fixture-passphrase")
        key.start()
        self.addCleanup(key.stop)
        encrypt(self.archive, self.archive.with_suffix(".zip.enc"))
        self.archive.unlink()
        self.checksum = self.archive.with_suffix(".zip.sha256")
        self.checksum.write_text(f"{self.digest}  {self.archive.name}\n")
        self.manifest = self.archive.with_suffix(".json")
        self.manifest.write_text(json.dumps(dict(file=self.archive.name, bundle_id=BUNDLE_ID,
                                                 version=self.version, architecture="arm64",
                                                 target="aarch64-apple-darwin", commit=self.commit,
                                                 sha256=self.digest, fixture=True)))

    def recover(self):
        return recover(self.stage, self.version, self.digest, "arm64", self.commit, True)

    def test_personal_preview_source_commit(self):
        checkout = self.stage / "source"
        checkout.mkdir()
        self.assertIsNone(source_commit(checkout))
        subprocess.run(["git", "clone", "--quiet", "--bare", ROOT, self.stage / "repository"], check=True)
        self.assertEqual(source_commit(checkout), source_commit(ROOT))

    def test_restore(self):
        self.assertEqual(self.recover().read_bytes(), self.zip_bytes)

    def test_recovery_failure(self):
        for key, message in (("", "requires PACKAGE_KEY"), ("other", "Unable to recover encrypted ZIP")):
            with self.subTest(key=bool(key)), patch.dict(os.environ, PACKAGE_KEY=key):
                with self.assertRaisesRegex(ValueError, message):
                    self.recover()
                self.assertFalse(self.archive.exists())

    def test_release_signing_requires_candidate_and_credentials(self):
        with self.assertRaisesRegex(ValueError, "restricted to release candidates"):
            verify(self.stage, fixture=True, production=True)
        script = Path(__file__).with_name("signing-keychain.sh")
        for fixture in ("true", "false"):
            with self.subTest(fixture=fixture):
                result = subprocess.run(["bash", script], env={"FIXTURE": fixture},
                                        capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                if fixture == "false":
                    self.assertIn("Developer ID PKCS#12 required", result.stderr)

    def test_replaced_archive(self):
        with tempfile.NamedTemporaryFile(suffix=".zip") as replacement:
            with zipfile.ZipFile(replacement, "w") as archive:
                archive.writestr("fixture", "Another version")
            replacement.flush()
            encrypt(replacement.name, self.archive.with_suffix(".zip.enc"))
        with self.assertRaisesRegex(ValueError, "Recovered ZIP digest mismatch"):
            self.recover()
        self.assertFalse(self.archive.exists())

    def test_replaced_manifest(self):
        original = json.loads(self.manifest.read_text())
        for key, value, message in (("commit", "b" * 40, "requested release"),
                                    ("version", "0.1.6", "requested release"),
                                    ("target", "x86_64-apple-darwin", "requested release"),
                                    ("fixture", False, "requested release"),
                                    ("sha256", "0" * 64, "digest mismatch")):
            with self.subTest(key=key):
                self.manifest.write_text(json.dumps({**original, key: value}))
                with self.assertRaisesRegex(ValueError, message):
                    self.recover()
        self.assertFalse(self.archive.exists())


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--replace-fixture":
        replace_fixture(Path(sys.argv[2]).resolve())
    else:
        unittest.main()
