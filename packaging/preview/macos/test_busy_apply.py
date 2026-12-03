"""Exercise the installed fixture's busy-apply verdicts with a disposable tray lock."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_installed


class BusyApplyTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.helper = Path(directory)
        app = self.helper / "Crossglide.app"
        app.mkdir()
        stage = self.helper / ".crossglide-preview-fixture/Crossglide.app"
        stage.mkdir(parents=True)
        record = dict(id="fixture", old="1.0.0", old_inode=app.stat().st_ino,
                      new_inode=stage.stat().st_ino)
        (self.helper / "mac-transaction.json").write_text(json.dumps(record))
        (self.helper / "installed-version").write_text("1.0.0")
        self.mac = SimpleNamespace(config=self.helper, app=app, exe=Path(sys.executable))
        self.lock = self.helper / "crossglide.lock"
        self.tray = self.enterContext(subprocess.Popen(
            [sys.executable, "-c", "import fcntl, sys\nf = open(sys.argv[1], 'w')\n"
             "fcntl.flock(f, fcntl.LOCK_EX)\nprint('locked', flush=True)\nsys.stdin.read()",
             self.lock], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True))
        self.addCleanup(self.tray.kill)
        self.assertEqual(self.tray.stdout.readline().strip(), "locked")
        # Supply the Mac process listing. The process lifetime and flock are real.
        self.listing = self.enterContext(patch.object(test_installed, "lsof_pids",
                                                     return_value={self.tray.pid}))
        self.apply = Mock(return_value=subprocess.CompletedProcess([], 1, "", "Quit Crossglide"))

    def check(self):
        test_installed.check_busy_apply(self.mac, self.tray, self.apply, self.helper)

    def test_original_lost_during_preparation(self):
        self.tray.terminate()
        self.tray.wait(timeout=5)
        with self.assertRaisesRegex(RuntimeError, "Fixture lost baseline during preparation"):
            self.check()
        self.apply.assert_not_called()

    def test_missing_lock_holder_or_executable_mapping(self):
        for listing in ((set(), {self.tray.pid}), ({self.tray.pid}, set())):
            with self.subTest(listing=listing):
                self.listing.side_effect = listing
                with self.assertRaisesRegex(RuntimeError, "Fixture lost baseline"):
                    self.check()
                self.apply.assert_not_called()

    def test_open_file_without_exclusive_lock(self):
        self.lock.rename(self.lock.with_suffix(".old"))
        self.lock.touch()
        with self.assertRaisesRegex(RuntimeError, "Fixture lost baseline"):
            self.check()
        self.apply.assert_not_called()

    def test_refusal_with_original_still_holding_lock(self):
        self.check()
        self.apply.assert_called_once_with()

    def test_success_while_original_is_alive(self):
        self.apply.return_value = subprocess.CompletedProcess([], 0, "Started 1.0.1", "")
        with self.assertRaisesRegex(AssertionError, "Apply accepted a live baseline"):
            self.check()


if __name__ == "__main__":
    unittest.main()
