"""Exercise the native release verifier's extraction boundary on any host."""

from io import BytesIO
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch

from signpath import msi_contents, verify_signed_image, verify_signed_msi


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

    def test_signed_pe_matches_build_except_authenticode_fields(self):
        pe = 64
        optional = pe + 24
        unsigned = bytearray(513)
        unsigned[:2] = b"MZ"
        struct.pack_into("<I", unsigned, 0x3c, pe)
        unsigned[pe:pe + 6] = b"PE\x00\x00\x64\x86"
        struct.pack_into("<H", unsigned, pe + 20, 240)
        struct.pack_into("<H", unsigned, optional, 0x20b)
        struct.pack_into("<I", unsigned, optional + 108, 16)
        signed = unsigned + bytes(7) + b"12345678"
        table = optional + 144
        struct.pack_into("<II", signed, table, 520, 8)
        struct.pack_into("<I", signed, optional + 64, 0x105fee)
        verify_signed_image(unsigned, signed)
        for offset in (0, optional + 60, optional + 68, table + 8, 512, 513, table, table + 4):
            wrong = signed.copy()
            wrong[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                verify_signed_image(unsigned, wrong)
        with self.assertRaises(ValueError):
            verify_signed_image(unsigned, signed + bytes(8))
        with self.assertRaisesRegex(ValueError, "unsigned EXE"):
            verify_signed_image(signed, signed)

    def test_msi_comparison_covers_tables_cabinets_and_storages(self):
        signature = ("\x05DigitalSignature",)
        extended = ("\x05MsiDigitalSignatureEx",)
        nested = ("embedded", signature[0])
        streams = {("cab",): b"tray", ("Property",): b"Crossglide", nested: b"embedded signature"}
        clsids = {(): "installer", ("embedded",): "object"}

        def inventory(streams, clsids, signed):
            database = Mock()
            database.listdir.side_effect = [list(streams), [path for path in clsids if path]]
            database.getclsid.side_effect = lambda path: clsids[tuple(path)]
            database.openstream.side_effect = lambda path: BytesIO(streams[path])
            return msi_contents(database, signed=signed)

        expected = inventory(streams, clsids, signed=False)
        result = streams | {signature: b"signature", extended: b"extended signature"}
        self.assertEqual(inventory(result, clsids, signed=True), expected)
        for path in streams:
            with self.subTest(stream=path):
                self.assertNotEqual(inventory(result | {path: b"other"}, clsids, True), expected)
        for path in clsids:
            with self.subTest(storage=path):
                self.assertNotEqual(inventory(result, clsids | {path: "other"}, True), expected)
        for unexpected, signed in [(result, False), (streams, True), (streams | {extended: b"x"}, False)]:
            with self.assertRaisesRegex(ValueError, "signature streams"):
                inventory(unexpected, clsids, signed)
