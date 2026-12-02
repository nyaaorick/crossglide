"""Interrupt the real macOS exchange and reopen its journal at each boundary."""

import os
from pathlib import Path
import platform
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "trust")]
import preview


@unittest.skipUnless(platform.system() == "Darwin", "requires macOS directory exchange")
class TransactionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        self.enterContext(patch.dict(os.environ, HOME=str(home)))
        self.app = home / "Applications/Crossglide.app"
        self.app.mkdir(parents=True)
        (self.app / "payload").write_text("1.0.0")
        self.version = home / "installed-version"
        self.version.write_text("1.0.0")
        self.enterContext(patch.object(preview.preview_source, "INSTALL", home))
        self.start = self.enterContext(patch.object(preview, "start"))
        self.enterContext(patch.object(preview.build, "build", self.build))
        self.enterContext(patch.object(preview.build, "validate", self.validate))
        self.tx = preview.Transaction(self.app)
        self.tx.prepare("1.0.1")

    @staticmethod
    def build(version, dest):
        dest.mkdir()
        (dest / "payload").write_text(version)
        return "fixture"

    @staticmethod
    def validate(app, version, **kwargs):
        contents = (app / "payload").read_text()
        if contents != version:
            raise ValueError("Unexpected payload")
        return contents

    def recover(self):
        preview.Transaction(self.app).recover()
        preview.Transaction(self.app).recover()
        self.assertFalse(self.tx.journal.exists())
        self.assertFalse(self.tx.directory.exists())

    def assert_installed(self, version):
        self.assertEqual((self.app / "payload").read_text(), version)
        self.assertEqual(self.version.read_text().strip(), version)

    def test_cancel_prepared(self):
        self.recover()
        self.assert_installed("1.0.0")
        self.start.assert_not_called()

    def test_crash_before_exchange(self):
        self.tx.save("applying")
        self.recover()
        self.assert_installed("1.0.0")
        self.start.assert_called_once_with(self.app)

    def test_crash_after_exchange(self):
        self.tx.save("applying")
        preview.exchange(self.app, self.tx.other)
        self.recover()
        self.assert_installed("1.0.0")
        self.start.assert_called_once_with(self.app)

    def test_crash_after_version_commit(self):
        self.tx.save("applying")
        preview.exchange(self.app, self.tx.other)
        preview.write(self.version, "1.0.1")
        self.recover()
        self.assert_installed("1.0.1")
        self.start.assert_not_called()

    def test_recover_after_interrupted_restoration(self):
        self.tx.save("applying")
        preview.exchange(self.app, self.tx.other)
        self.start.side_effect = OSError("cannot start restored app")
        with self.assertRaises(OSError):
            self.tx.recover()
        self.assert_installed("1.0.0")
        self.assertTrue(self.tx.journal.exists())
        self.start.side_effect = None
        self.recover()
        self.assert_installed("1.0.0")

    def test_staged_version_no_longer_eligible(self):
        self.version.write_text("2.0.0")
        with self.assertRaisesRegex(ValueError, "eligible"):
            self.tx.apply()
        self.assertEqual((self.app / "payload").read_text(), "1.0.0")
        self.start.assert_not_called()

    def test_replaced_installed_directory(self):
        self.tx.save("applying")
        preview.exchange(self.app, self.tx.other)
        self.app.rename(self.app.with_suffix(".moved"))
        self.app.mkdir()
        with self.assertRaisesRegex(ValueError, "Another installation"):
            self.tx.recover()
        self.assertEqual((self.tx.other / "payload").read_text(), "1.0.0")

    def test_replaced_stage_signature(self):
        self.tx.record["new_hash"] = "different signature"
        with self.assertRaisesRegex(ValueError, "staged bundle has changed"):
            self.tx.apply()
        self.assert_installed("1.0.0")
        self.start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
