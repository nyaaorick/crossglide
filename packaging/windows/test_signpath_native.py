"""Exercise the native release verifier's extraction boundary on any host."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from signpath import verify_signed_msi


class NativeReleaseTests(unittest.TestCase):
    def test_extracted_tray_must_match_signed_input(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        msi = directory / "approved.msi"
        approved = directory / "crossglide.exe"
        approved.write_bytes(b"approved packaging input")
        version = "1.2.3"
        msi_identity = dict(msi_name="Crossglide", msi_version=version,
                            tray_file_version=version + ".0")
        exe_identity = dict(exe_name="Crossglide", exe_version=version,
                            exe_numeric_version=version + ".0")
        for payload in (approved.read_bytes(), b"another signed build of the same version"):
            def extract(command, *, check):
                self.assertTrue(check)
                self.assertEqual(command[:5], ["msiexec.exe", "/a", msi, "/qn", "/norestart"])
                extracted = Path(command[5].removeprefix("TARGETDIR=")) / "crossglide.exe"
                extracted.write_bytes(payload)

            def verify_properties(kind, path):
                if kind == "Msi":
                    self.assertEqual(path, msi)
                    return msi_identity
                self.assertEqual(kind, "Exe")
                self.assertNotEqual(path, approved)
                self.assertEqual(path.read_bytes(), payload)
                return exe_identity

            with self.subTest(payload=payload), patch("signpath.subprocess.run", extract), \
                    patch("signpath.signed_properties", side_effect=verify_properties) as verify:
                if payload == approved.read_bytes():
                    verify_signed_msi(msi, approved, version)
                else:
                    with self.assertRaisesRegex(ValueError, "signed WiX input"):
                        verify_signed_msi(msi, approved, version)
                self.assertEqual(verify.call_count, 2)
