"""Exercise the Windows release identity checks without installing an MSI."""

import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest

from package import TARGET, source_commit
from verify_identity import verify


class ReleaseIdentityTests(unittest.TestCase):
    def test_release_evidence(self):
        commit = "12" * 20
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        msi = directory / "release.msi"
        exe = directory / "crossglide.exe"
        msi.write_bytes(b"signed MSI")
        exe.write_bytes(b"signed tray")
        expected = dict(commit=commit, version="1.2.34", msi=msi, exe=exe)
        manifest = dict(commit=commit, target=TARGET, version="1.2.34", architecture="x86_64",
                        file="Crossglide-1.2.34-windows-x86_64.msi",
                        sha256=hashlib.sha256(b"signed MSI").hexdigest(),
                        exe_sha256=hashlib.sha256(b"signed tray").hexdigest())
        properties = dict(msi_name="Crossglide", msi_version="1.2.34",
                          tray_file_version="1.2.34.0", exe_name="Crossglide",
                          exe_version="1.2.34", exe_numeric_version="1.2.34.0")
        verify(manifest, properties, **expected)
        for key, wrong in dict(commit=commit[:12], target="aarch64-pc-windows-msvc",
                               architecture="arm64", version="1.2.35", file="other.msi").items():
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                verify(manifest | {key: wrong}, properties, **expected)
        for key in properties:
            wrong = "Other" if key.endswith("_name") else "1.2.35"
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                verify(manifest, properties | {key: wrong}, **expected)
            with self.subTest(missing=key), self.assertRaisesRegex(ValueError, key):
                verify(manifest, {k: v for k, v in properties.items() if k != key}, **expected)

        exe.write_bytes(b"alternate signed tray with the same version")
        with self.assertRaisesRegex(ValueError, "exe_sha256"):
            verify(manifest, properties, **expected)
        exe.write_bytes(b"signed tray")
        msi.write_bytes(b"another MSI")
        with self.assertRaisesRegex(ValueError, "sha256"):
            verify(manifest, properties, **expected)

    def test_commit_from_verified_preview_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout = root / "source"
            db = root / "repository"
            checkout.mkdir()
            subprocess.run(["git", "init", "--bare", "-q", db], check=True)
            git = ["git", "--git-dir", db, "--work-tree", checkout]
            path = checkout / "Cargo.toml"
            path.write_text("fixture")
            subprocess.run([*git, "add", "Cargo.toml"], check=True)
            subprocess.run([*git, "-c", "user.name=Fixture", "-c", "user.email=test@invalid",
                            "-c", "commit.gpgsign=false", "commit", "-qm", "Fixture"], check=True)
            commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
            self.assertEqual(source_commit(checkout), commit)
            path.write_text("changed")
            with self.assertRaisesRegex(ValueError, "clean source"):
                source_commit(checkout)
