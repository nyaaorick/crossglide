"""Check each production MSI property reader in its own PowerShell process."""

from pathlib import Path
import shutil
import subprocess
import unittest


HERE = Path(__file__).resolve().parent


@unittest.skipUnless(shutil.which("pwsh"), "requires PowerShell 7 (pwsh)")
class MsiValue(unittest.TestCase):
    def test_single_product_name(self):
        for reader in ("read-product.ps1", "installed-update.ps1"):
            with self.subTest(reader=reader):
                subprocess.run(
                    ["pwsh", "-NoProfile", "-NonInteractive", "-File",
                     HERE / "test-msi-value.ps1", HERE / reader],
                    check=True, timeout=30,
                )
