"""Exercise the protected caller's signing phases with redistributable test bytes."""

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import tomllib
import unittest
import uuid
from unittest.mock import patch

import gate
import signing
import stable


class FixtureService:
    """A local stand-in for a request that waits for a member decision."""

    def __init__(self):
        self.key = secrets.token_bytes(32)
        self.requests = []

    def sign(self, subject, content):
        message = subject.encode() + b"\0" + content
        return hmac.digest(self.key, message, "sha256") + message

    def payload(self, path, publisher):
        signed = path.read_bytes()
        tag, message = signed[:32], signed[32:]
        if not hmac.compare_digest(tag, hmac.digest(self.key, message, "sha256")):
            raise ValueError("Invalid fixture signature")
        subject, content = message.split(b"\0", 1)
        if subject.decode() != publisher:
            raise ValueError("Wrong fixture publisher")
        return content

    def await_decision(self, request, artifact, output, decision, publisher):
        self.requests.append(request)
        if decision == "pending":
            raise TimeoutError("Still waiting for a project member")
        if decision == "denied":
            raise PermissionError("Project member denied this signing request")
        if decision != "approved":
            raise ValueError("Unknown decision")
        output.parent.mkdir(exist_ok=True)
        output.write_bytes(self.sign(publisher, artifact))
        return str(uuid.uuid4())


PUBLISHER = "CN=Crossglide Fixture"
with (gate.ROOT / "Cargo.toml").open("rb") as manifest:
    VERSION = tomllib.load(manifest)["workspace"]["package"]["version"]
EXE_CONTENT = f"ProductName=Crossglide\nProductVersion={VERSION}\n".encode() + gate.FIXTURE


class SigningRelease(unittest.TestCase):
    def setUp(self):
        stage = tempfile.TemporaryDirectory()
        self.addCleanup(stage.cleanup)
        self.root = Path(stage.name)
        self.service = FixtureService()
        self.calls = []
        self.exe = self.root / "build/crossglide.exe"
        self.signed_exe = self.root / "signed-exe/crossglide.exe"
        self.package = self.root / "package/Crossglide.msi"
        self.signed_msi = self.root / "signed-msi/Crossglide.msi"
        self.exe.parent.mkdir()
        self.exe.write_bytes(EXE_CONTENT)
        self.artifacts = {"123": EXE_CONTENT}
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=gate.ROOT, text=True).strip()
        env = patch.dict(os.environ, GITHUB_REPOSITORY="nyaaorick/crossglide", GITHUB_SHA=commit,
                         GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF="refs/heads/main",
                         GITHUB_REF_PROTECTED="true",
                         GITHUB_WORKFLOW_REF="nyaaorick/crossglide/.github/workflows/signpath-windows.yml@refs/heads/main",
                         GITHUB_RUN_ID="817", GITHUB_RUN_ATTEMPT="1", APPROVED_COMMIT=commit,
                         EXE_ARTIFACT_ID="123", EXE_SHA256=hashlib.sha256(EXE_CONTENT).hexdigest(),
                         SIGNPATH_PROJECT="fixture", SIGNPATH_POLICY="member-approval",
                         SIGNPATH_ORGANIZATION_ID="bbbbbbbb-1234-4321-9999-000000000000",
                         SIGNPATH_EXE_CONFIGURATION="tray", SIGNPATH_MSI_CONFIGURATION="installer",
                         BUILD_PUBLISHER=PUBLISHER, SIGNPATH_PUBLISHER=PUBLISHER)
        env.start()
        self.addCleanup(env.stop)
        for name in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "MSI_SHA256", "MSI_ARTIFACT_ID",
                     "EXE_REQUEST_ID", "MSI_REQUEST_ID"):
            os.environ.pop(name, None)

    def test_updater_publisher_must_match_approved_signing_policy(self):
        with patch.dict(os.environ, BUILD_PUBLISHER="CN=Other"):
            with self.assertRaisesRegex(ValueError, "updater publisher"):
                signing.run("prepare-exe", self.root, self.native)
        self.assertFalse((self.root / "exe-request.json").exists())

    def native(self, command, *paths):
        self.calls.append(command)
        if command == "verify-exe":
            signed, unsigned = paths
            payload = self.service.payload(signed, PUBLISHER)
            if payload != unsigned.read_bytes() or payload != EXE_CONTENT:
                raise ValueError("Wrong fixture executable")
        elif command == "package":
            exe, msi = paths
            msi.parent.mkdir(exist_ok=True)
            msi.write_bytes(json.dumps({
                "product": "Crossglide", "version": VERSION,
                "exe": base64.b64encode(exe.read_bytes()).decode(),
            }).encode())
        elif command == "verify-msi":
            msi, exe, unsigned = paths
            package = json.loads(self.service.payload(msi, PUBLISHER))
            if (package["product"], package["version"]) != ("Crossglide", VERSION):
                raise ValueError("Wrong fixture MSI product")
            if base64.b64decode(package["exe"]) != exe.read_bytes():
                raise ValueError("Wrong packaged executable")
            if package != json.loads(unsigned.read_bytes()):
                raise ValueError("Wrong signed installer content")
            if self.service.payload(exe, PUBLISHER) != EXE_CONTENT:
                raise ValueError("Wrong extracted fixture executable")
        else:
            self.fail(f"Unexpected native adapter command {command}")

    def phase(self, name):
        return signing.run(name, self.root, self.native)

    def request(self, kind, *, decision="approved", publisher=PUBLISHER):
        request = self.phase("prepare-" + kind)
        output = self.signed_exe if kind == "exe" else self.signed_msi
        source = self.artifacts[str(request["artifact_id"])]
        self.assertEqual(hashlib.sha256(source).hexdigest(), request["sha256"])
        approval_id = self.service.await_decision(request, source, output, decision, publisher)
        os.environ[kind.upper() + "_REQUEST_ID"] = approval_id

    def package_signed_exe(self):
        self.request("exe")
        result = self.phase("accept-exe")
        self.artifacts["456"] = self.package.read_bytes()
        os.environ.update(MSI_ARTIFACT_ID="456", MSI_SHA256=result["sha256"])

    def test_approved_requests_then_hash_final_msi(self):
        self.package_signed_exe()
        self.request("msi")
        final = self.phase("accept-msi")
        self.assertEqual([str(r["artifact_id"]) for r in self.service.requests], ["123", "456"])
        for request, configuration in zip(self.service.requests, ("tray", "installer"), strict=True):
            for field, expected in {
                "repository": "nyaaorick/crossglide", "commit": os.environ["APPROVED_COMMIT"],
                "run_id": "817", "run_attempt": "1", "project": "fixture", "policy": "member-approval",
                "artifact_configuration": configuration, "publisher": PUBLISHER,
            }.items():
                with self.subTest(field=field, configuration=configuration):
                    self.assertEqual(request[field], expected)
        self.assertEqual(self.calls, ["verify-exe", "package", "verify-msi"])
        self.assertEqual(final["sha256"], hashlib.sha256(self.signed_msi.read_bytes()).hexdigest())
        self.assertNotEqual(final["sha256"], os.environ["MSI_SHA256"])

    def test_stable_release_consumes_only_the_reviewed_signed_msi(self):
        self.package_signed_exe()
        self.request("msi")
        final = self.phase("accept-msi")
        stage = self.root / "release"
        identity = gate.identity()
        gate.make_fixture(stage, identity)
        package, manifest, checksum = gate.paths(stage, identity)
        for field, replacement in (("commit", "0" * 40), ("sha256", "0" * 64),
                                   ("target", "i686"), ("publisher", "CN=Other"),
                                   ("msi_request_id", final["exe_request_id"])):
            with self.subTest(field=field), self.assertRaises(ValueError):
                stable.stage_signed(stage, self.signed_msi, dict(final, **{field: replacement}), PUBLISHER)
            self.assertEqual(package.read_bytes(), gate.FIXTURE)
        stable.stage_signed(stage, self.signed_msi, final, PUBLISHER)
        self.assertEqual(package.read_bytes(), self.signed_msi.read_bytes())
        self.assertEqual(json.loads(manifest.read_bytes())["exe_sha256"], gate.digest(self.signed_exe))
        self.assertEqual(checksum.read_bytes(), f"{final['sha256']}  {package.name}\n".encode())

    def check_blocked(self, kind, decision, error):
        signed = self.signed_exe if kind == "exe" else self.signed_msi
        with self.assertRaises(error):
            self.request(kind, decision=decision)
        self.assertFalse(signed.exists())
        with self.assertRaises((ValueError, FileNotFoundError)):
            self.phase("accept-" + kind)

    def test_exe_approval_pending(self):
        self.check_blocked("exe", "pending", TimeoutError)
        self.assertFalse(self.package.exists())

    def test_exe_approval_denied(self):
        self.check_blocked("exe", "denied", PermissionError)
        self.assertFalse(self.package.exists())

    def test_msi_approval_pending(self):
        self.package_signed_exe()
        self.check_blocked("msi", "pending", TimeoutError)

    def test_msi_approval_denied(self):
        self.package_signed_exe()
        self.check_blocked("msi", "denied", PermissionError)

    def test_only_dispatched_approved_source(self):
        for name, wrong in (("GITHUB_EVENT_NAME", "pull_request"),
                            ("GITHUB_REPOSITORY", "fork/crossglide"),
                            ("GITHUB_REF", "refs/heads/test"),
                            ("GITHUB_REF_PROTECTED", "false"),
                            ("GITHUB_WORKFLOW_REF", "other-workflow@refs/heads/main"),
                            ("APPROVED_COMMIT", "d" * 40)):
            with self.subTest(source=name), patch.dict(os.environ, {name: wrong}):
                with self.assertRaises(ValueError):
                    self.request("exe")
        self.assertEqual(self.service.requests, [])

    def test_requested_commit_must_match_checkout(self):
        wrong = "d" * 40
        with patch.dict(os.environ, APPROVED_COMMIT=wrong, GITHUB_SHA=wrong):
            with self.assertRaises(ValueError):
                self.request("exe")
        self.assertEqual(self.service.requests, [])

    def test_approval_is_bound_to_the_request(self):
        self.request("exe")
        for name, replacement in (("EXE_ARTIFACT_ID", "999"), ("GITHUB_RUN_ATTEMPT", "2"),
                                  ("SIGNPATH_POLICY", "other-policy")):
            with self.subTest(field=name), patch.dict(os.environ, {name: replacement}):
                with self.assertRaises(ValueError):
                    self.phase("accept-exe")
                self.assertFalse(self.package.exists())

    def test_swapped_unsigned_executable(self):
        self.exe.write_bytes(b"other executable")
        with self.assertRaises(ValueError):
            self.request("exe")
        self.assertEqual(self.service.requests, [])

    def test_swapped_package_before_signing(self):
        self.package_signed_exe()
        self.package.write_bytes(b"other installer")
        with self.assertRaises(ValueError):
            self.request("msi")
        self.assertEqual(len(self.service.requests), 1)

    def test_exe_response_from_another_publisher(self):
        self.request("exe", publisher="CN=Other")
        with self.assertRaisesRegex(ValueError, "publisher"):
            self.phase("accept-exe")
        self.assertFalse(self.package.exists())

    def test_msi_response_from_another_publisher(self):
        self.package_signed_exe()
        self.request("msi", publisher="CN=Other")
        with self.assertRaisesRegex(ValueError, "publisher"):
            self.phase("accept-msi")

    def test_same_publisher_signed_a_different_exe(self):
        self.request("exe")
        self.signed_exe.write_bytes(self.service.sign(PUBLISHER, EXE_CONTENT + b"other code"))
        with self.assertRaisesRegex(ValueError, "fixture executable"):
            self.phase("accept-exe")
        self.assertFalse(self.package.exists())

    def test_same_publisher_signed_a_different_installer(self):
        self.package_signed_exe()
        self.request("msi")
        other = json.loads(self.package.read_bytes())
        other["other_file"] = "unexpected"
        self.signed_msi.write_bytes(self.service.sign(PUBLISHER, json.dumps(other).encode()))
        with self.assertRaisesRegex(ValueError, "installer content"):
            self.phase("accept-msi")

    def test_valid_outer_signature_but_wrong_packaged_exe(self):
        self.package_signed_exe()
        self.request("msi")
        substituted = json.loads(self.package.read_bytes())
        substituted["exe"] = base64.b64encode(self.service.sign(PUBLISHER, b"other build")).decode()
        self.signed_msi.write_bytes(self.service.sign(PUBLISHER, json.dumps(substituted).encode()))
        with self.assertRaisesRegex(ValueError, "packaged executable"):
            self.phase("accept-msi")


if __name__ == "__main__":
    unittest.main()
