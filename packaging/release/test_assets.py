"""Exercise the combined caller on Linux with isolated producer and download directories."""

import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
import zipfile
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "packaging/macos"))
from handoff import recover
import sparkle_feed


def yaml(path):
    return json.loads(subprocess.check_output(
        ["ruby", "-ryaml", "-rjson", "-e", "puts YAML.safe_load_file(ARGV[0]).to_json", path]))


class ReleaseCaller(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.jobs = yaml(ROOT / ".github/workflows/release.yml")["jobs"]
        self.receive = self.jobs["receive"]["steps"]
        self.request = next(s for s in self.receive if s.get("id") == "request")
        self.version, self.commit = self.checkout()
        self.env = dict(os.environ, GITHUB_SHA=self.commit, COMMIT=self.commit,
                        GITHUB_REPOSITORY="nyaaorick/crossglide", GITHUB_RUN_ID="314",
                        GITHUB_RUN_ATTEMPT="1", GITHUB_STEP_SUMMARY=str(self.work / "summary"),
                        GITHUB_OUTPUT=str(self.work / "outputs"), GITHUB_REF="refs/heads/main",
                        RUNNER_TEMP=str(self.work), MAC_ID="271", WINDOWS_ID="272", MAC_ARCH="arm64", FAULT="none",
                        DISTRIBUTION="fixture", MODE="fixture", PUBLISH="false")
        # The host-neutral ZIP exercises recovery. Native signatures and launch run on macOS.
        mac = self.work / "store" / self.env["MAC_ID"]
        mac.mkdir(parents=True)
        archive = mac / f"Crossglide-{self.version}-macos-arm64.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            info = zipfile.ZipInfo("Crossglide.app/Contents/Resources/LICENSE")
            bundle.writestr(info, (ROOT / "LICENSE").read_bytes())
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.env.update(MAC_SHA256=digest, PACKAGE_KEY="local-fixture-key")
        archive.with_suffix(".json").write_text(json.dumps(dict(
            file=archive.name, version=self.version, architecture="arm64", target="aarch64-apple-darwin",
            commit=self.commit, fixture=True, bundle_id="com.crossglide.tray", sha256=digest)))
        archive.with_suffix(".zip.sha256").write_text(f"{digest}  {archive.name}\n")
        subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt", "-pass", "env:PACKAGE_KEY",
                        "-in", archive, "-out", archive.with_suffix(".zip.enc")], env=self.env, check=True)
        archive.unlink()
        win = self.work / "store" / self.env["WINDOWS_ID"]
        subprocess.run([sys.executable, "-B", ROOT / "packaging/release/windows/gate.py",
                        "fixture", "--stage", win, "--mode", "fixture"], env=self.env, check=True)
        msi, = win.glob("*.msi")
        self.env.update(WINDOWS_SHA256=hashlib.sha256(msi.read_bytes()).hexdigest(),
                        PRODUCER_MANIFEST_SHA256=hashlib.sha256(msi.with_suffix(".json").read_bytes()).hexdigest())
        self.stage = self.work / "target/release-assets"

    def checkout(self):
        # Share the immutable checkout for source validation. All staged files live in the sandbox.
        git_dir = subprocess.check_output(["git", "rev-parse", "--absolute-git-dir"], cwd=ROOT, text=True)
        (self.work / ".git").write_text("gitdir: " + git_dir)
        for name in ("Cargo.toml", "packaging"):
            (self.work / name).symlink_to(ROOT / name)
        version = tomllib.loads((ROOT / "Cargo.toml").read_text())["workspace"]["package"]["version"]
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        return version, commit

    def shell(self, step, check=True):
        return subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], env=self.env,
                              cwd=self.work, check=check, capture_output=True, text=True)

    def request_mac(self):
        self.shell(self.request)
        outputs = dict(line.split("=", 1) for line in (self.work / "outputs").read_text().splitlines())
        download = next(s for s in self.receive if s.get("uses", "").startswith("actions/download-artifact@"))
        self.assertEqual(download["with"]["artifact-ids"], "${{ steps.request.outputs.artifact_id }}")
        requested = outputs["artifact_id"]
        shutil.copytree(self.work / "store" / requested, self.work / download["with"]["path"])
        return requested

    def test_missing_key_stops_producer_before_upload(self):
        mac = self.jobs["mac"]
        self.assertTrue(mac["with"]["handoff"])
        self.assertIn("inputs.fault != 'missing-key'", mac["secrets"]["package_key"])
        producer = yaml(ROOT / mac["uses"].removeprefix("./"))["jobs"]["package"]["steps"]
        prepare = next(s for s in producer if s.get("name") == "Prepare the handoff key")
        upload = next(s for s in producer if s.get("id") == "upload")
        self.assertLess(producer.index(prepare), producer.index(upload))
        self.env.update(HANDOFF="true", PACKAGE_KEY="", RUNNER_TEMP=str(self.work))
        failure = self.shell(prepare, check=False)
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn("Handoff requires package_key", failure.stderr)
        self.assertFalse((self.work / "package-key").exists())
        self.env["PACKAGE_KEY"] = "fixture-secret"
        result = self.shell(prepare)
        self.assertEqual((self.work / "package-key").read_text(), "fixture-secret\n")
        self.assertNotIn("fixture-secret", result.stdout + result.stderr)

    def test_unavailable_id_stops_before_staging(self):
        self.assertEqual(self.jobs["mac"]["uses"], "./.github/workflows/package-macos.yml")
        self.assertEqual(self.jobs["receive"]["env"]["MAC_ID"], "${{ needs.mac.outputs.artifact_id }}")
        self.assertEqual(self.jobs["receive"]["env"]["MAC_SHA256"], "${{ needs.mac.outputs.sha256 }}")
        self.env["FAULT"] = "unavailable-id"
        with self.assertRaises(FileNotFoundError):
            self.request_mac()
        summary = (self.work / "summary").read_text()
        self.assertIn(f"producer ID 271, requested ID 1, verified ZIP SHA-256 {self.env['MAC_SHA256']}", summary)
        self.assertFalse(self.stage.exists())
        self.assertFalse(any(s.get("continue-on-error") for s in self.receive))
        self.assertIn("receive", self.jobs["download"]["needs"])
        self.assertIn("download", self.jobs["publish"]["needs"])
        self.assertNotIn("always()", self.jobs["publish"]["if"])

    def test_staged_round_trip_and_substitution(self):
        self.assertEqual(self.request_mac(), self.env["MAC_ID"])
        self.assertEqual(self.jobs["windows"]["uses"], "./.github/workflows/package-windows.yml")
        action = next(s for s in self.receive if s.get("uses") == "./.github/actions/verify-windows-handoff")
        for key in ("artifact_id", "sha256", "manifest_sha256"):
            self.assertEqual(action["with"][key], "${{ needs.windows.outputs." + key + " }}")
        shutil.copytree(self.work / "store" / self.env["WINDOWS_ID"], self.work / "target/download-windows")
        self.env.update(ARTIFACT_ID=self.env["WINDOWS_ID"], PRODUCER_SHA256=self.env["WINDOWS_SHA256"])
        receiver = yaml(ROOT / ".github/actions/verify-windows-handoff/action.yml")["runs"]["steps"]
        self.shell(next(s for s in receiver if s.get("id") == "verify"))
        # Reuse the same decrypt-and-compare function as the native caller.
        with patch.dict(os.environ, PACKAGE_KEY=self.env["PACKAGE_KEY"]):
            recover(self.work / "target/download-macos", self.version, self.env["MAC_SHA256"],
                    "arm64", self.commit, fixture=True)
        assemble = next(s for s in self.receive if "assets.py assemble" in s.get("run", ""))
        self.shell(assemble)
        self.env["APPCAST_SHA256"], = [line.split("=", 1)[1] for line in
                                      (self.work / "outputs").read_text().splitlines()
                                      if line.startswith("appcast_sha256=")]
        upload = next(s for s in self.receive if s.get("id") == "stage")
        stored = self.work / "store/273"
        shutil.copytree(self.work / upload["with"]["path"], stored)
        shutil.rmtree(self.stage)
        steps = self.jobs["download"]["steps"]
        download = next(s for s in steps if s.get("uses", "").startswith("actions/download-artifact@"))
        self.assertEqual(download["with"]["artifact-ids"], "${{ needs.receive.outputs.artifact_id }}")
        shutil.copytree(stored, self.work / download["with"]["path"])
        verify = next(s for s in steps if "assets.py verify" in s.get("run", ""))
        self.shell(verify)
        record = json.loads((self.stage / "updater-assets.json").read_bytes())
        self.assertEqual(record["commit"], self.commit)
        self.assertEqual([item["artifact_id"] for item in record["assets"]], ["271", "272"])
        self.assertEqual([item["target"] for item in record["assets"]],
                         ["aarch64-apple-darwin", "x86_64-pc-windows-msvc"])
        # Consume the same Mac bytes that survived the encrypted handoff and download.
        public = subprocess.check_output(["openssl", "pkey", "-pubin", "-outform", "DER",
                                          "-in", self.env["GITHUB_STEP_SUMMARY"]])
        key = base64.b64encode(public[-32:]).decode()
        appcast = self.stage / "appcast.xml"
        candidate = sparkle_feed.select(appcast.as_uri(), key, "0.0.0", "arm64", fixture=True)
        self.assertEqual(candidate.version, self.version)
        local_zip = self.work / "verified.zip"
        sparkle_feed.download(candidate, key, local_zip, fixture=True)
        self.assertEqual(hashlib.sha256(local_zip.read_bytes()).hexdigest(), self.env["MAC_SHA256"])
        # Run the same gate used on the downloaded draft before it can become Latest.
        publish = self.jobs["publish"]["steps"][-1]["run"].splitlines()
        draft_verify = next(line for line in publish if "assets.py verify" in line)
        self.assertLess(publish.index(draft_verify), next(i for i, line in enumerate(publish)
                        if "gh release edit" in line and "--draft=false --latest" in line))
        draft = self.work / "target/release-download"
        shutil.copytree(stored, draft)
        self.shell({"run": draft_verify})
        self.assertEqual({p.name for p in draft.iterdir()}, {
            "updater-assets.json", "appcast.xml", *(asset["file"] for asset in record["assets"])})
        for metadata in ("appcast.xml", "updater-assets.json"):
            path = draft / metadata
            original = path.read_bytes()
            with self.subTest(metadata=metadata):
                path.unlink()
                self.assertIn("Unexpected release file set", self.shell({"run": draft_verify}, False).stderr)
                path.write_bytes(b"{}" if metadata.endswith("json") else b"substituted signed feed")
                self.assertNotEqual(self.shell({"run": draft_verify}, False).returncode, 0)
            path.write_bytes(original)
        msi = self.stage / record["assets"][1]["file"]
        msi.write_bytes(b"replacement")
        self.assertNotEqual(self.shell(verify, False).returncode, 0)
        record["assets"][1]["sha256"] = hashlib.sha256(msi.read_bytes()).hexdigest()
        (self.stage / "updater-assets.json").write_text(json.dumps(record))
        self.assertIn("manifest differs", self.shell(verify, False).stderr)

    def test_source_and_publish_constraints(self):
        source = self.jobs["source"]["steps"][-1]
        self.shell(source)
        for change in (dict(COMMIT="a" * 40), dict(PUBLISH="true"),
                       dict(MODE="candidate", FAULT="wrong-key"),
                       dict(MODE="candidate", PUBLISH="true", GITHUB_REF="refs/tags/v0.0.1")):
            with self.subTest(change=change):
                original = self.env.copy()
                self.env.update(change)
                self.assertNotEqual(self.shell(source, False).returncode, 0)
                self.env = original
        self.env.update(MODE="candidate", PUBLISH="true", GITHUB_REF="refs/tags/v" + self.version)
        self.shell(source)


if __name__ == "__main__":
    unittest.main()
