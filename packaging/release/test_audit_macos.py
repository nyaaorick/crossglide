"""Exercise the Mac license decision without installation or signing credentials."""

import tempfile
import unittest
import zipfile
from pathlib import Path

import audit_macos as audit


class MacLicenseTests(unittest.TestCase):
    def test_decision_requires_exact_build_inventory_and_recorded_rationale(self):
        record = dict(commit="a" * 40, artifact_id="123", sha256="1" * 64, audit_sha256="2" * 64)
        approved = dict(record, decision="approved", evidence="Compared the locked graph and bundled notices.")
        audit.require_approval(record, approved)
        for key, value in dict(commit="b" * 40, artifact_id="456", sha256="3" * 64,
                               audit_sha256="4" * 64, decision="pending", evidence=" ").items():
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "approval"):
                audit.require_approval(record, dict(approved, **{key: value}))

    def test_missing_notice_or_source_blocks_review(self):
        packages = {"option-ext v0.2.0": "MPL-2.0"}
        source = ("Corresponding source for option-ext v0.2.0: "
                  "https://static.crates.io/crates/option-ext/option-ext-0.2.0.crate")
        header = "option-ext v0.2.0 | MPL-2.0 | upstream"
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "bundle.zip"
            for report, missing in ((header + "\n" + source, None), (source, "license"), (header, "source")):
                with self.subTest(missing=missing):
                    with zipfile.ZipFile(archive, "w") as bundle:
                        for name in ("MacOS/crossglide", "_CodeSignature/CodeResources",
                                     "Resources/COPYRIGHT-library.html"):
                            bundle.writestr(audit.CONTENTS + name, b"fixture")
                        bundle.writestr(audit.RESOURCES + "LICENSE", (audit.ROOT / "LICENSE").read_bytes())
                        bundle.writestr(audit.RESOURCES + "THIRD-PARTY.txt", report)
                    if missing:
                        with self.assertRaisesRegex(ValueError, missing):
                            audit.audit(archive, packages)
                    else:
                        self.assertEqual(audit.audit(archive, packages)["packages"], packages)
