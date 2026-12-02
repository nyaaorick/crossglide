"""Exercise the Windows preview transaction on a temporary per-user installation."""

from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "trust"))
from preview_source import Source, version_tuple
from preview import Preview, main
import native


TARGET = "x86_64-pc-windows-msvc"
UPGRADE_CODE = "A8132CED-9A3B-417D-8A2D-7F701079F952"
REJECTED = (ValueError, RuntimeError, OSError)


class PowerLoss(BaseException):
    """Bypass normal exception handling, as if the helper had stopped."""


class Desktop:
    def __init__(self, exe):
        self.exe = exe
        exe.parent.mkdir(parents=True)
        self.running = False
        self.holders = set()
        self.login = None
        self.fail_start = None
        self.interrupt_install = None
        self.interrupt_uninstall = False
        self.events = []

    def host_check(self):
        pass

    def installed_version(self):
        return self.exe.read_text() if self.exe.exists() else "uninstalled"

    def installed_pids(self):
        return self.holders

    def wait_for_exit(self):
        self.events.append(("wait", self.installed_version()))
        self.running = False

    def install(self, msi):
        if self.running:
            raise AssertionError("MSI ran before the installed tray exited")
        version = msi.read_text()
        current = self.installed_version()
        if current != "uninstalled" and version_tuple(version) < version_tuple(current):
            raise AssertionError("WiX rejects a downgrade while the newer product is registered")
        self.events.append(("install", version))
        self.exe.write_text(version)
        if self.login:
            self.login = f'"{self.exe}"'
        if version == self.interrupt_install:
            raise PowerLoss()

    def uninstall(self, msi):
        if self.running or msi.read_text() != self.installed_version():
            raise AssertionError("Attempted to remove a running or unrelated product")
        self.events.append(("uninstall", self.installed_version()))
        self.exe.unlink()
        self.login = None
        if self.interrupt_uninstall:
            raise PowerLoss()

    def start(self):
        version = self.installed_version()
        self.events.append(("start", version))
        if version == "uninstalled":
            raise AssertionError("No installed tray")
        if version == self.fail_start:
            raise RuntimeError("Tray exited during startup")
        self.running = True

    def read_login(self):
        return self.login

    def restore_login(self, value):
        self.login = value


class PreviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        local = self.home / "Local"
        roaming = self.home / "Roaming"
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(local), APPDATA=str(roaming)))
        self.root = local / "CrossglidePreview"
        self.root.mkdir(parents=True)
        self.marker = self.root / "installed-version"
        self.marker.write_text("uninstalled\n", encoding="ascii")
        self.native = Desktop(local / "Crossglide" / "crossglide.exe")
        self.files = {
            roaming / "crossglide" / "agent.toml": b'peer_fingerprint = "paired"\n',
            roaming / "crossglide" / "cert.pem": b"existing certificate",
            roaming / "crossglide" / "key.pem": b"existing private key",
            self.home / "Program Files" / "Crossglide" / "driver" / "driver.cat": b"installed catalog",
        }
        for path, data in self.files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.builds = []
        self.bad_fields = {}
        self.preview = self.controller()

    def controller(self):
        return Preview(self.root, self.native, self.verify, self.build)

    @contextmanager
    def verify(self, version):
        with tempfile.TemporaryDirectory(dir=self.home) as directory:
            commit = hashlib.sha1(version.encode()).hexdigest()
            yield Source(Path(directory), version, TARGET, commit)

    def build(self, source):
        self.builds.append(source.version)
        output = source.checkout / "target" / "package-windows"
        output.mkdir(parents=True)
        package = output / f"Crossglide-{source.version}-windows-x86_64.msi"
        package.write_text(source.version, encoding="ascii")
        manifest = dict(version=source.version, target=TARGET, architecture="x86_64",
                        upgrade_code=UPGRADE_CODE, file=package.name,
                        sha256=hashlib.sha256(package.read_bytes()).hexdigest())
        manifest.update(self.bad_fields)
        metadata = package.with_suffix(".json")
        metadata.write_text(json.dumps(manifest))
        return metadata

    def assert_installed(self, version):
        self.assertEqual(self.native.installed_version(), version)
        self.assertEqual(self.marker.read_text().strip(), version)
        for path, data in self.files.items():
            self.assertEqual(path.read_bytes(), data)

    def baseline(self):
        self.preview.prepare("0.1.9")
        self.preview.apply_on_exit()
        self.assert_installed("0.1.9")
        self.assertIsNone(self.native.login)
        self.native.login = f'"{self.native.exe}"'
        self.native.events.clear()

    def test_first_install_migrates_enabled_source_login(self):
        self.native.login = f'"{self.home / "source build" / "crossglide.exe"}"'
        self.preview.prepare("0.1.9")
        self.preview.apply_on_exit()
        self.assert_installed("0.1.9")
        self.assertEqual(self.native.login, f'"{self.native.exe}"')

    def test_failed_first_start_restores_enabled_source_login(self):
        source_login = f'"{self.home / "source build" / "crossglide.exe"}"'
        self.native.login = source_login
        self.native.fail_start = "0.1.9"
        self.preview.prepare("0.1.9")
        with self.assertRaisesRegex(RuntimeError, "Tray exited during startup"):
            self.preview.apply_on_exit()
        self.assert_installed("uninstalled")
        self.assertEqual(self.native.login, source_login)

    def test_stage_while_running_and_apply_after_exit(self):
        self.baseline()
        self.preview.prepare("0.1.10")
        self.assert_installed("0.1.9")
        self.assertTrue(self.native.running)
        self.assertEqual(self.native.events, [])
        self.controller().apply_on_exit()
        self.assert_installed("0.1.10")
        self.assertTrue(self.native.running)
        self.assertEqual(self.native.events, [("wait", "0.1.9"), ("install", "0.1.10"),
                                              ("start", "0.1.10")])
        self.assertEqual(self.native.login, f'"{self.native.exe}"')
        self.assertEqual(self.builds, ["0.1.9", "0.1.10"])

    def test_tray_check_resumes_staging_and_waits_for_permission(self):
        self.baseline()
        with patch("preview.newest_version", return_value="0.1.10") as discover:
            self.assertEqual(self.preview.check(), 10)
            self.assertEqual(self.controller().check(), 10)
            discover.assert_called_once_with("0.1.9")
        requester = 103
        receiver = 205
        self.native.holders = {requester, receiver}
        journal = self.preview.journal.read_bytes()
        staged = json.loads(journal)["staged"]
        package = self.preview.artifact(staged)
        package_bytes = package.read_bytes()

        def handshake(pid, permission):
            with (patch.dict(sys.modules, native=self.native),
                  patch("preview.HERE", self.root),
                  patch("sys.argv", ["preview.py", "apply-from-tray", str(pid)]),
                  patch("sys.stdout", io.StringIO()) as reply,
                  patch("sys.stdin") as request,
                  patch("sys.stderr", io.StringIO())):
                def respond():
                    self.assertEqual(reply.getvalue(), "ready\n")
                    self.native.events.append(("ready", pid))
                    if permission:
                        self.native.events.append(("apply", pid))
                        self.native.running = False
                        self.native.holders.remove(pid)
                        self.native.events.append(("exit", pid))
                    return permission

                request.readline.side_effect = respond
                try:
                    main()
                except SystemExit as error:
                    self.assertEqual(error.code, 1)
                return reply.getvalue()

        def assert_retained():
            self.assertTrue(self.native.running)
            self.assert_installed("0.1.9")
            self.assertEqual(self.preview.journal.read_bytes(), journal)
            self.assertEqual(package.read_bytes(), package_bytes)

        busy_reply = handshake(requester, "")
        assert_retained()
        self.assertEqual(self.native.holders, {requester, receiver})
        self.assertEqual(busy_reply, "")
        self.assertEqual(self.native.events, [])

        self.native.holders.remove(receiver)
        self.assertEqual(handshake(receiver, ""), "")
        with patch.object(self.native, "installed_pids", side_effect=RuntimeError("Unknown path")):
            self.assertEqual(handshake(requester, ""), "")
        self.assertEqual(self.native.events, [])
        assert_retained()

        self.assertEqual(handshake(requester, ""), "ready\n")
        self.assertEqual(self.native.events, [("ready", requester)])
        assert_retained()
        self.native.events.clear()
        self.assertEqual(handshake(requester, "apply\n"), "ready\n")
        self.assertEqual(self.native.events, [
            ("ready", requester), ("apply", requester), ("exit", requester),
            ("wait", "0.1.9"), ("install", "0.1.10"), ("start", "0.1.10"),
        ])
        self.assert_installed("0.1.10")
        self.assertTrue(self.native.running)
        self.assertEqual(json.loads(self.preview.journal.read_text())["current"], staged)
        self.assertEqual(self.builds, ["0.1.9", "0.1.10"])

    def test_rejected_verification_never_builds_or_replaces_stage(self):
        self.baseline()
        self.preview.prepare("0.1.10")

        def rejected(version):
            raise ValueError("Invalid owner signature")

        with self.assertRaises(ValueError):
            Preview(self.root, self.native, rejected, self.build).prepare("0.1.11")
        self.preview.apply_on_exit()
        self.assert_installed("0.1.10")
        self.assertEqual(self.builds, ["0.1.9", "0.1.10"])

    def test_reject_manifest_mismatch_before_staging(self):
        for field, value in (("version", "1.0.0"), ("target", "aarch64-apple-darwin"),
                             ("architecture", "arm64"), ("upgrade_code", "another product"),
                             ("file", "../other.msi"), ("sha256", "0" * 64)):
            with self.subTest(field=field):
                self.bad_fields = {field: value}
                with self.assertRaises(REJECTED):
                    self.preview.prepare("0.1.9")
                self.assert_installed("uninstalled")
                self.assertEqual(self.native.events, [])
                self.assertEqual(list(self.root.rglob("*.msi")), [])

    def test_downgrade_and_unmanaged_installation(self):
        self.baseline()
        for version in ("0.1.8", "0.1.9"):
            with self.subTest(version=version), self.assertRaises(REJECTED):
                self.preview.prepare(version)
        self.assert_installed("0.1.9")
        self.native.exe.write_text("2.0.0")
        with self.assertRaises(REJECTED):
            self.preview.prepare("0.1.10")
        self.assertEqual(self.native.events, [])

    def test_apply_rechecks_registered_version_after_prepare(self):
        self.baseline()
        self.preview.prepare("0.1.10")
        self.native.exe.write_text("0.1.11")
        with self.assertRaises(REJECTED):
            self.controller().apply_on_exit()
        self.assertEqual(self.native.installed_version(), "0.1.11")
        self.assertEqual(self.marker.read_text().strip(), "0.1.9")
        self.assertNotIn(("install", "0.1.10"), self.native.events)

    def test_tampered_stage_cannot_replace_installed_tray(self):
        self.baseline()
        self.preview.prepare("0.1.10")
        staged, = [p for p in self.root.rglob("*.msi") if p.read_text() == "0.1.10"]
        staged.write_text("tampered")
        with self.assertRaises(REJECTED):
            self.preview.apply_on_exit()
        self.assert_installed("0.1.9")
        self.assertNotIn(("install", "tampered"), self.native.events)

    def test_early_exit_reinstalls_and_starts_previous_product(self):
        self.baseline()
        self.native.fail_start = "0.1.10"
        self.preview.prepare("0.1.10")
        with self.assertRaises(REJECTED):
            self.preview.apply_on_exit()
        self.assert_installed("0.1.9")
        self.assertTrue(self.native.running)
        self.assertEqual(self.native.events[-1], ("start", "0.1.9"))
        self.assertEqual(self.native.login, f'"{self.native.exe}"')

    def test_live_tray_without_agent_readiness_restores_working_version(self):
        self.baseline()
        self.preview.prepare("0.1.10")
        children = []
        real_popen = subprocess.Popen

        def launch(args, **kwargs):
            exe, flag, ready_file = args
            self.assertEqual((exe, flag), (self.native.exe, "--preview-ready-file"))
            self.assertFalse(ready_file.exists())
            if self.native.installed_version() == "0.1.10":
                script = "import time; print('agent startup failed', flush=True); time.sleep(60)"
            else:
                self.assertIsNotNone(children[0].returncode)
                script = "import pathlib, sys, time; pathlib.Path(sys.argv[1]).touch(); time.sleep(60)"
            child = real_popen([sys.executable, "-c", script, ready_file], **kwargs)
            self.addCleanup(child.wait)
            self.addCleanup(child.kill)
            children.append(child)
            return child

        with (patch.object(self.native, "start", native.start),
              patch.object(native.subprocess, "Popen", side_effect=launch),
              patch.object(native, "STARTUP_TIMEOUT", 1)):
            with self.assertRaisesRegex(RuntimeError, "did not confirm agent startup"):
                self.preview.apply_on_exit()

        self.assert_installed("0.1.9")
        self.assertEqual(len(children), 2)
        self.assertIsNone(children[1].poll())
        self.assertIsNone(json.loads(self.preview.journal.read_text())["pending"])

    def test_recover_after_msi_commits_before_startup(self):
        self.baseline()
        self.preview.prepare("0.1.10")
        self.native.interrupt_install = "0.1.10"
        with self.assertRaises(PowerLoss):
            self.preview.apply_on_exit()
        self.assertEqual(self.native.installed_version(), "0.1.10")
        self.assertEqual(self.marker.read_text().strip(), "0.1.9")
        self.controller().recover()
        self.assert_installed("0.1.9")
        self.assertTrue(self.native.running)
        self.assertEqual(self.native.login, f'"{self.native.exe}"')

    def test_explicit_rollback_uses_retained_package(self):
        self.baseline()
        self.preview.prepare("0.1.10")
        self.preview.apply_on_exit()
        self.controller().rollback()
        self.assert_installed("0.1.9")
        self.assertTrue(self.native.running)
        self.assertEqual(self.native.login, f'"{self.native.exe}"')
        self.assertEqual(self.builds, ["0.1.9", "0.1.10"])

    def test_interrupted_explicit_rollback_restores_last_committed_version(self):
        self.baseline()
        self.preview.prepare("0.1.10")
        self.preview.apply_on_exit()
        self.native.interrupt_uninstall = True
        with self.assertRaises(PowerLoss):
            self.controller().rollback()
        self.assertEqual(self.native.installed_version(), "uninstalled")
        self.assertEqual(self.marker.read_text().strip(), "0.1.10")
        self.controller().recover()
        self.assert_installed("0.1.10")
        self.assertTrue(self.native.running)
        self.assertEqual(self.native.login, f'"{self.native.exe}"')

    def test_concurrent_prepare_cannot_replace_in_progress_build(self):
        def contended_build(source):
            with self.assertRaises(REJECTED):
                self.controller().prepare("0.1.11")
            return self.build(source)

        Preview(self.root, self.native, self.verify, contended_build).prepare("0.1.10")
        self.preview.apply_on_exit()
        self.assert_installed("0.1.10")
        self.assertEqual(self.builds, ["0.1.10"])

    def test_reject_unsupported_native_host_before_building(self):
        with patch.object(native.platform, "system", return_value="Darwin"):
            with self.assertRaises(ValueError):
                Preview(self.root, native, self.verify, self.build).prepare("0.1.9")
        self.assert_installed("uninstalled")
        self.assertEqual(self.builds, [])
        self.assertEqual(list(self.root.rglob("*.msi")), [])

    def test_failed_bootstrap_restores_empty_installation(self):
        self.native.fail_start = "0.1.9"
        self.preview.prepare("0.1.9")
        with self.assertRaises(REJECTED):
            self.preview.apply_on_exit()
        self.assert_installed("uninstalled")
        self.assertIsNone(self.native.login)


if __name__ == "__main__":
    unittest.main()
