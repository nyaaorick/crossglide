"""Interrupt the real macOS exchange and reopen its journal at each boundary."""

import io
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


class TransactionFixture(unittest.TestCase):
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


class BusyTransactionTests(TransactionFixture):
    def test_lock_holder_keeps_candidate_staged(self):
        self.tx.prepare("1.0.1")
        before = self.tx.journal.read_bytes()
        with (patch.object(preview, "holders", side_effect=lambda path:
                           {os.getpid()} if path == preview.tray_lock() else set()),
              self.assertRaisesRegex(ValueError, "Quit Crossglide")):
            self.tx.apply()
        self.assertEqual(self.tx.current(), "1.0.0")
        self.assertEqual(self.tx.journal.read_bytes(), before)
        preview.Transaction(self.app).validate_stage()
        self.start.assert_not_called()


class InterruptedPreparationTests(TransactionFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(preview.platform, "system", return_value="Darwin"))
        with (patch.object(preview.build, "build", side_effect=KeyboardInterrupt),
              self.assertRaises(KeyboardInterrupt)):
            self.tx.prepare("1.0.1")
        self.discover = self.enterContext(patch.object(preview.preview_source, "newest_version",
                                                      return_value="1.0.2"))

    def check(self):
        return preview.main(["--app", str(self.app), "check"])

    def test_retry_discovers_current_candidate_and_reuses_it(self):
        self.assertEqual(self.check(), 10)
        self.assertFalse(self.tx.directory.exists())
        staged = preview.Transaction(self.app)
        staged.validate_stage()
        self.assertEqual(staged.record["new"], "1.0.2")
        self.assertEqual(self.check(), 10)
        self.assertEqual(preview.Transaction(self.app).record, staged.record)
        self.discover.assert_called_once_with("1.0.0")

    def test_candidate_no_longer_advertised(self):
        self.discover.return_value = None
        self.assertEqual(self.check(), 0)
        self.assertFalse(self.tx.journal.exists())
        self.assertFalse(self.tx.directory.exists())
        self.assertEqual(self.tx.current(), "1.0.0")
        self.discover.assert_called_once_with("1.0.0")

    def assert_preserved(self, message):
        with self.assertRaisesRegex(ValueError, message):
            self.check()
        self.assertEqual(preview.Transaction(self.app).record, self.tx.record)
        self.assertTrue(self.tx.directory.is_dir())
        self.discover.assert_not_called()

    def test_live_preparation_owns_the_lock(self):
        with (self.version.parent / "mac-update.lock").open("a") as lock:
            preview.fcntl.flock(lock, preview.fcntl.LOCK_EX)
            self.assert_preserved("Another preview operation is running")

    def test_replacement_requires_recovery(self):
        self.tx.save("applying")
        self.assert_preserved("Run recover")

    def test_version_record_changed(self):
        self.version.write_text("1.0.1")
        self.assert_preserved("Installed version record changed")

    def test_baseline_replaced(self):
        self.app.rename(self.app.with_suffix(".moved"))
        self.build("1.0.0", self.app)
        self.assert_preserved("The previous installation has changed")

    def test_baseline_signature_changed(self):
        self.tx.record["old_hash"] = "different signature"
        self.tx.save("preparing")
        self.assert_preserved("The previous installation has changed")


@unittest.skipUnless(platform.system() == "Darwin", "requires macOS directory exchange")
class TransactionTests(TransactionFixture):
    def setUp(self):
        super().setUp()
        self.tx.prepare("1.0.1")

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

    def test_tray_check_prepares_once_and_apply_requires_permission(self):
        self.recover()
        args = ["--app", str(self.app)]
        with patch.object(preview.preview_source, "newest_version",
                          side_effect=[None, "1.0.2"]) as discover:
            self.assertEqual(preview.main([*args, "check"]), 0)
            self.assertEqual(preview.main([*args, "check"]), 10)
            self.assertEqual(preview.main([*args, "check"]), 10)
            self.assertEqual(discover.call_count, 2)
        tray = os.getpid()
        apply = [*args, "apply-from-tray", str(tray)]
        with (patch.object(preview, "holders", return_value={tray}),
              patch("sys.stdin", io.StringIO()), patch("sys.stdout", io.StringIO()) as reply):
            preview.main(apply)
            self.assertEqual(reply.getvalue(), "ready\n")
            self.assert_installed("1.0.0")
        with (patch.object(preview, "holders", return_value={tray, tray + 1}),
              self.assertRaisesRegex(ValueError, "Another installed session")):
            preview.main(apply)
        with (patch.object(preview, "holders", side_effect=[{tray}, {tray}, set(), set()]),
              patch.object(os, "kill", side_effect=ProcessLookupError),
              patch("sys.stdin", io.StringIO("apply\n")),
              patch("sys.stdout", io.StringIO()) as reply):
            preview.main(apply)
            self.assertEqual(reply.getvalue(), "ready\n")
        self.assert_installed("1.0.2")
        self.start.assert_called_once_with(self.app, candidate=True)

    def test_crash_before_exchange(self):
        self.tx.save("applying")
        self.recover()
        self.assert_installed("1.0.0")
        self.start.assert_called_once_with(self.app)

    def test_crash_after_exchange(self):
        self.tx.save("applying")
        preview.exchange(self.app, self.tx.other)
        with self.assertRaisesRegex(ValueError, "Run recover"):
            preview.main(["--app", str(self.app), "check"])
        self.assertEqual(preview.Transaction(self.app).record, self.tx.record)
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
