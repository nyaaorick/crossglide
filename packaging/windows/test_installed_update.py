"""Pass a locally assembled Release through the installed Windows update helper."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


@unittest.skipUnless(shutil.which("pwsh"), "requires PowerShell 7 (pwsh)")
class InstalledUpdate(unittest.TestCase):
    def test_release_handoff_and_transactions(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            version = tomllib.loads((ROOT / "Cargo.toml").read_text())["workspace"]["package"]["version"]
            shutil.copyfile(ROOT / "Cargo.toml", work / "Cargo.toml")
            # The assembler verifies HEAD and Cargo.toml in its current directory.
            env = dict(os.environ,
                       GIT_DIR=subprocess.check_output(["git", "rev-parse", "--absolute-git-dir"],
                                                       cwd=ROOT, text=True).strip(),
                       GITHUB_SHA=subprocess.check_output(["git", "rev-parse", "HEAD"],
                                                          cwd=ROOT, text=True).strip(),
                       GITHUB_REPOSITORY="nyaaorick/crossglide", GITHUB_RUN_ID="123",
                       GITHUB_RUN_ATTEMPT="1", DISTRIBUTION="fixture",
                       MAC_ARCH="arm64", MAC_ID="456", WINDOWS_ID="457")
            win = work / "target/download-windows"
            subprocess.run([sys.executable, "-B", ROOT / "packaging/release/windows/gate.py",
                            "fixture", "--stage", win, "--mode", "fixture"], check=True, cwd=work, env=env)
            msi, = win.glob("*.msi")
            mac = work / "target/download-macos"
            mac.mkdir()
            archive = mac / f"Crossglide-{version}-macos-arm64.zip"
            archive.write_bytes(b"Local Mac release fixture")
            env.update(WINDOWS_SHA256=hashlib.sha256(msi.read_bytes()).hexdigest(),
                       MAC_SHA256=hashlib.sha256(archive.read_bytes()).hexdigest())
            key = work / "fixture.pem"
            subprocess.run(["openssl", "genpkey", "-algorithm", "Ed25519", "-out", key], check=True)
            release = work / "release"
            subprocess.run([sys.executable, "-B", ROOT / "packaging/release/assets.py",
                            "assemble", release, "--key", key], check=True, cwd=work, env=env)
            subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-File",
                            HERE / "test-installed-update.ps1", release],
                           check=True, cwd=work, timeout=100)


if __name__ == "__main__":
    unittest.main()
