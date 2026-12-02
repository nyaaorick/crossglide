"""Run after package.py to exercise the extracted app's notice checks."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from package import OUTPUT
from verify import verify_resources


class NoticeTests(unittest.TestCase):
    def test_missing_and_stale_resources(self):
        manifest_path, = OUTPUT.glob("*.json")
        manifest = json.loads(manifest_path.read_text())
        with tempfile.TemporaryDirectory() as work:
            subprocess.run(["ditto", "-x", "-k", OUTPUT / manifest["file"], work], check=True)
            resources = Path(work) / "Crossglide.app/Contents/Resources"
            for name in ("LICENSE", "THIRD-PARTY.txt"):
                path = resources / name
                original = path.read_bytes()
                with self.subTest(resource=name, condition="missing"):
                    path.unlink()
                    with self.assertRaises(ValueError) as error:
                        verify_resources(resources, manifest["target"])
                    self.assertEqual(str(error.exception), f"Missing resource: {name}")
                with self.subTest(resource=name, condition="stale"):
                    path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
                    with self.assertRaises(ValueError) as error:
                        verify_resources(resources, manifest["target"])
                    self.assertEqual(str(error.exception), f"Resource differs from expected contents: {name}")
                path.write_bytes(original)


if __name__ == "__main__":
    unittest.main()
