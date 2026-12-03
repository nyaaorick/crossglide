"""Exercise installed payload checks using the locked Windows graph on any host."""

from pathlib import Path
import shutil
import tempfile
import unittest

from package import ROOT, write_notices
from verify_distribution import DRIVER_FILES, INSTALLED_FILES, audit_payload, digest


class DistributionTests(unittest.TestCase):
    def test_locked_notices_and_installed_inventory(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        notices = work / "expected"
        notices.mkdir()
        licenses = write_notices(notices)
        self.assertEqual(licenses["option-ext v0.2.0"], "MPL-2.0")
        report = (notices / "THIRD-PARTY.txt").read_text(encoding="utf-8")
        for text in ("[opus/COPYING]", "[LICENSE-BoringSSL]", "option-ext v0.2.0 | MPL-2.0",
                     "windows-sys v", "precision touchpad", "option-ext-0.2.0.crate"):
            self.assertIn(text, report)
        self.assertNotIn("gpui v", report)
        self.assertEqual((notices / "LICENSE").read_bytes(), (ROOT / "LICENSE").read_bytes())
        installed = work / "installed"
        driver = work / "driver"
        shutil.copytree(notices, installed)
        shutil.copytree(ROOT / "drivers/touchpad/package", driver)
        (installed / "crossglide.exe").write_bytes(b"tray")
        manifest = {"exe_sha256": digest(installed / "crossglide.exe")}
        native = {"msi_files": sorted(INSTALLED_FILES),
                  "pe_imports": {name: ["kernel32.dll"]
                                 for name in ("crossglide.exe", "crossglide-touchpad.dll")}}

        def audit():
            return audit_payload(installed, driver, manifest, native, notices)

        self.assertEqual(set(audit()["embedded_driver"]), DRIVER_FILES)
        for name in INSTALLED_FILES | DRIVER_FILES:
            directory = driver if name in DRIVER_FILES else installed
            path = directory / name
            original = path.read_bytes()
            with self.subTest(name=name):
                path.write_bytes(b"substitute")
                with self.assertRaises(ValueError):
                    audit()
                path.unlink()
                with self.assertRaises(ValueError):
                    audit()
                path.write_bytes(original)
        with self.assertRaisesRegex(ValueError, "MSI File table"):
            native["msi_files"].append("unexpected.dll")
            audit()
        native["msi_files"].pop()
        (installed / "unexpected.dll").touch()
        with self.assertRaisesRegex(ValueError, "inventory"):
            audit()


if __name__ == "__main__":
    unittest.main()
