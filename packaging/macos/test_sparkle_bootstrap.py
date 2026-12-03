"""Check the signed channel settings and the helper entry point used by the tray."""

import base64
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
PREVIEW = HERE.parent / "preview"
sys.path[:0] = list(map(str, (HERE, PREVIEW / "macos", PREVIEW / "trust")))
import package
import sparkle_feed
import sparkle_update


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.app = self.home / "Applications/Crossglide.app"
        (self.app / "Contents").mkdir(parents=True)
        self.key = base64.b64encode(bytes(range(32))).decode("ascii")
        self.stable = package.update_metadata(self.key)
        self.fixture = package.update_metadata(self.key, self.home / "appcast.xml")
        self.support = self.home / "Library/Application Support"

    def seal_settings(self, app, settings):
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps(settings))

    def test_package_selects_pinned_trust(self):
        self.assertEqual(self.stable["SUFeedURL"], sparkle_feed.STABLE_FEED)
        self.assertEqual(self.stable["SUPublicEDKey"], self.key)
        self.assertTrue(self.stable["SURequireSignedFeed"])
        self.assertEqual(self.fixture["SUFeedURL"], (self.home / "appcast.xml").as_uri())
        self.assertEqual(package.update_metadata(None), {})
        with self.assertRaises(ValueError):
            package.update_metadata("AAAA")
        with patch.dict(os.environ, CROSSGLIDE_SIGN_IDENTITY="-"), self.assertRaisesRegex(ValueError, "Developer ID"):
            package.package(public_key=self.key)
        with patch.dict(os.environ, CROSSGLIDE_SIGN_IDENTITY="production"), self.assertRaisesRegex(ValueError, "ad-hoc"):
            package.package(public_key=self.key, test_feed=self.home / "appcast.xml")

    def test_installed_helper_and_replacement_require_the_same_trust(self):
        with patch.dict(os.environ, HOME=str(self.home)):
            tx = sparkle_update.Update(self.app, self.support / "Crossglide Updates", fixture=False)
            self.seal_settings(self.app, self.fixture)
            with self.assertRaisesRegex(ValueError, "stable channel"):
                tx.trust(self.app)
            self.seal_settings(self.app, self.stable)
            stage = self.home / "stage/Crossglide.app"
            (stage / "Contents").mkdir(parents=True)
            self.seal_settings(stage, {**self.stable, "SUPublicEDKey": base64.b64encode(b"x" * 32).decode()})
            with (patch.object(tx, "validate_channel", return_value="cdhash"),
                  self.assertRaisesRegex(ValueError, "different Sparkle trust")):
                tx.validate_candidate(stage, "1.0.1")

    def test_installed_helper_imports_in_isolated_python(self):
        helper = self.support / "Crossglide Updates"
        helper.mkdir(parents=True)
        for script in (HERE / "sparkle_update.py", HERE / "sparkle_feed.py", PREVIEW / "macos/preview.py",
                       PREVIEW / "macos/build.py", PREVIEW / "trust/preview_source.py"):
            shutil.copy(script, helper)
        result = subprocess.run([sys.executable, "-I", helper / "sparkle_update.py", "--help"],
                                cwd=self.home, check=True, capture_output=True, text=True)
        for command in ("prepare", "apply-from-tray", "apply-on-exit", "recover"):
            self.assertIn(command, result.stdout)


if __name__ == "__main__":
    unittest.main()
