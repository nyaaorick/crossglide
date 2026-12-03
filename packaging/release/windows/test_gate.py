"""Exercise the same command line used in the producing and receiving jobs."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import gate


class WindowsHandoff(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.stage = self.root / "producing-job"
        self.download = self.root / "receiving-job"
        self.env = dict(os.environ, GITHUB_REPOSITORY="nyaaorick/crossglide",
                        GITHUB_SHA="c" * 40, GITHUB_RUN_ID="817", GITHUB_RUN_ATTEMPT="1",
                        UPLOAD_PATTERNS="*.json\n*.msi.sha256\n*.msi", ARTIFACT_ID="123")
        for key in ("DISTRIBUTION_APPROVAL", "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
            self.env.pop(key, None)
        self.run_gate("fixture")
        self.msi, = self.stage.glob("*.msi")
        self.manifest = self.msi.with_suffix(".json")
        self.checksum = self.stage / (self.msi.name + ".sha256")

    def run_gate(self, command, mode="fixture", *, stage=None, error=None):
        p = subprocess.run([sys.executable, "-B", gate.__file__, command, "--mode", mode,
                            "--stage", stage or self.stage], env=self.env, text=True, capture_output=True)
        if error is not None:
            self.assertNotEqual(p.returncode, 0)
            self.assertIn(error, p.stderr)
            return
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout) if p.stdout else None

    def test_metadata_selection_and_accidental_broadening(self):
        self.env["UPLOAD_PATTERNS"] = "*.json\n*.msi.sha256"
        output = self.root / "step-output"
        self.env["GITHUB_OUTPUT"] = str(output)
        result = self.run_gate("select", "metadata")
        names = sorted([self.manifest.as_posix(), self.checksum.as_posix()])
        self.assertEqual(result["paths"], names)
        self.assertIn("paths<<END_PATHS\n" + "\n".join(names) + "\nEND_PATHS\n", output.read_text())
        output.unlink()
        self.env["UPLOAD_PATTERNS"] += "\n*.msi"
        self.run_gate("select", "metadata", error=self.msi.name)
        self.assertFalse(output.exists())

    def test_approved_fixture_in_separate_download_directory(self):
        record = self.run_gate("select")
        self.env.update(PRODUCER_SHA256=record["sha256"], PRODUCER_MANIFEST_SHA256=record["manifest_sha256"])
        self.download.mkdir()
        for file in record["paths"]:
            shutil.copy2(file, self.download)
        result = self.run_gate("verify", stage=self.download)
        self.assertEqual(result["artifact_id"], "123")
        self.assertEqual(result["sha256"], record["sha256"])
        (self.download / "unexpected.json").touch()
        self.run_gate("verify", stage=self.download, error="unexpected.json")
        (self.download / "unexpected.json").unlink()
        self.env["PRODUCER_SHA256"] = "3" * 64
        self.run_gate("verify", stage=self.download, error="differs from the producing job")
        self.env["PRODUCER_SHA256"] = record["sha256"]
        (self.download / self.msi.name).write_bytes(b"replacement")
        self.run_gate("verify", stage=self.download, error="differs in sha256")

    def test_fixture_substitution_with_matching_manifest_and_checksum(self):
        self.replace_bytes(b"Different package")
        self.run_gate("select", error="explicitly redistributable fixture")

    def replace_bytes(self, replacement):
        self.msi.write_bytes(replacement)
        sha256 = hashlib.sha256(replacement).hexdigest()
        data = json.loads(self.manifest.read_bytes())
        data["sha256"] = sha256
        self.manifest.write_text(json.dumps(data))
        self.checksum.write_bytes(f"{sha256}  {self.msi.name}\n".encode())

    def test_candidate_requires_current_independent_approval(self):
        self.run_gate("select", "candidate", error="Installed Windows audit")
        self.replace_bytes(b"test-only candidate")
        manifest = json.loads(self.manifest.read_bytes())
        del manifest["fixture"]
        manifest["audit"] = {key: ["test data"] for key in
                             ("installed_files", "embedded_driver", "cargo_packages", "pe_imports",
                              "rustc", "cargo_lock_sha256")}
        self.manifest.write_text(json.dumps(manifest))
        review = self.run_gate("inspect", "candidate")
        self.run_gate("select", "candidate", error="Missing distribution approval")
        approval = dict(review, decision="approved")
        self.env["DISTRIBUTION_APPROVAL"] = json.dumps(approval)
        self.run_gate("select", "candidate", error="missing review evidence")
        approval["evidence"] = "Reviewed the test inventory and fixture redistribution grant."
        for key, stale in (("decision", "denied"), ("commit", "d" * 40), ("version", "2.0.1"),
                           ("run_id", "818"), ("run_attempt", "2"), ("sha256", "e" * 64),
                           ("manifest_sha256", "f" * 64), ("file", "other.msi")):
            with self.subTest(key=key):
                self.env["DISTRIBUTION_APPROVAL"] = json.dumps(dict(approval, **{key: stale}))
                self.run_gate("select", "candidate", error=f"differs in {key}")
        self.env["DISTRIBUTION_APPROVAL"] = json.dumps(approval)
        result = self.run_gate("select", "candidate")
        self.assertEqual(result["decision"], "approved")
        shutil.copytree(self.stage, self.download)
        self.env.update(PRODUCER_SHA256=result["sha256"], PRODUCER_MANIFEST_SHA256=result["manifest_sha256"])
        self.run_gate("verify", "candidate", stage=self.download)
        self.env["DISTRIBUTION_APPROVAL"] = json.dumps(dict(approval, decision="withdrawn"))
        self.run_gate("verify", "candidate", stage=self.download, error="differs in decision")

    def test_stale_fixture_and_extra_metadata(self):
        self.env["GITHUB_RUN_ATTEMPT"] = "2"
        self.run_gate("select", error="differs in run_attempt")
        self.env["GITHUB_RUN_ATTEMPT"] = "1"
        (self.stage / "unreviewed.json").touch()
        self.run_gate("select", error="unreviewed.json")


if __name__ == "__main__":
    unittest.main()
