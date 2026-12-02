import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import patch

import preview_source as preview


class PreviewTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "publisher"
        self.repo.mkdir()
        self.git("init", "-q", "--template=")
        self.git("config", "user.name", "Test owner")
        self.git("config", "user.email", "owner@example.invalid")
        self.git("config", "gpg.format", "ssh")
        for name in ["owner", "other"]:
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "",
                            "-f", str(self.root / name)], check=True)
        self.git("config", "user.signingkey", str(self.root / "owner"))
        self.install = self.root / "installed"
        self.install.mkdir()
        shutil.copyfile(self.root / "owner.pub", self.install / "owner.pub")
        self.state = self.install / "installed-version"
        self.state.write_text("uninstalled")
        self.enterContext(patch.object(preview, "INSTALL", self.install))
        self.enterContext(patch.object(preview, "REMOTE", self.repo.as_uri()))
        self.target = preview.HOSTS[(preview.platform.system(), preview.platform.machine().lower())]
        self.prepared = []

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True,
                                       env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull,
                                            "GIT_CONFIG_NOSYSTEM": "1"}).strip()

    def release(self, version, workspace=None, lock=None, agent_lock=None, **tag_options):
        packages = []
        for crate, locked_version in [("ui", lock or version), ("agent", agent_lock or version)]:
            directory = self.repo / "crates" / crate
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "Cargo.toml").write_text(
                f'[package]\nname="crossglide-{crate}"\nversion.workspace=true\n')
            packages.append(f'[[package]]\nname="crossglide-{crate}"\nversion="{locked_version}"\n')
        (self.repo / "Cargo.toml").write_text(
            f'[workspace]\nmembers=["crates/*"]\n[workspace.package]\nversion="{workspace or version}"\n')
        (self.repo / "Cargo.lock").write_text("".join(packages))
        self.git("add", "Cargo.toml", "Cargo.lock", "crates/ui/Cargo.toml", "crates/agent/Cargo.toml")
        self.git("commit", "-qm", version)
        self.tag(version, **tag_options)
        return self.git("rev-parse", "HEAD")

    def tag(self, version, repository=preview.REPOSITORY, channel="personal", target=None,
            flag="-s"):
        self.git("tag", flag, f"personal/v{version}", "-m",
                 f"repository {repository}\nchannel {channel}\ntargets {target or self.target}")

    def prepare(self, version):
        with preview.verified_source(version) as source:
            self.assertTrue((source.checkout / "crates/ui/Cargo.toml").is_file())
            self.prepared.append((source.version, source.target, source.commit))
        self.assertFalse(source.checkout.exists())

    def rejected(self, version):
        before = self.prepared.copy()
        with self.assertRaises((ValueError, subprocess.CalledProcessError)):
            self.prepare(version)
        self.assertEqual(self.prepared, before)

    def test_current_workspace(self):
        workspace = Path(__file__).resolve().parents[3]
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=workspace,
                                         text=True).strip()
        self.git("fetch", "--quiet", "--depth=1", workspace.as_uri(), commit)
        self.git("update-ref", "HEAD", commit)
        manifest = tomllib.loads(self.git("show", "HEAD:Cargo.toml"))
        version = manifest["workspace"]["package"]["version"]
        self.tag(version)
        self.prepare(version)
        self.assertEqual(self.prepared, [(version, self.target, commit)])

    def test_stale_agent_lock_version(self):
        self.release("0.1.0", agent_lock="0.1.1")
        self.rejected("0.1.0")

    def test_upgrade(self):
        first = self.release("0.1.9")
        self.prepare("0.1.9")
        self.state.write_text("0.1.9")
        second = self.release("0.1.10")
        self.prepare("0.1.10")
        self.state.write_text("0.1.10")
        self.rejected("0.1.9")
        self.rejected("0.1.10")
        self.assertEqual(self.prepared, [("0.1.9", self.target, first),
                                         ("0.1.10", self.target, second)])

    def test_unapproved_refs(self):
        self.release("1.0.0")
        self.git("config", "user.signingkey", str(self.root / "other"))
        self.release("1.0.1")
        self.rejected("1.0.1")
        self.release("1.0.2", flag="-a")
        self.rejected("1.0.2")
        # Move the approved name onto changed bytes without a new approval.
        self.git("update-ref", "refs/tags/personal/v1.0.0", "HEAD")
        self.rejected("1.0.0")
        self.git("config", "user.signingkey", str(self.root / "owner"))
        self.tag("2.0.1")
        self.git("update-ref", "refs/tags/personal/v2.0.0", "refs/tags/personal/v2.0.1")
        self.rejected("2.0.0")

    def test_changed_commit_in_signed_tag(self):
        first = self.release("1.0.0")
        (self.repo / "build.rs").write_text("unapproved bytes")
        self.git("add", "build.rs")
        self.git("commit", "-qm", "Unapproved build script")
        second = self.git("rev-parse", "HEAD")
        ref = "refs/tags/personal/v1.0.0"
        signed = self.git("cat-file", "tag", ref) + "\n"
        altered = signed.replace(f"object {first}\n", f"object {second}\n", 1)
        oid = subprocess.check_output(["git", "hash-object", "-w", "-t", "tag", "--stdin"],
                                      input=altered.encode(), cwd=self.repo).decode().strip()
        self.git("update-ref", ref, oid)
        self.rejected("1.0.0")

    def test_signed_policy(self):
        other = next(t for t in preview.HOSTS.values() if t != self.target)
        for i, kwargs in enumerate([dict(repository="other/crossglide"), dict(channel="public"),
                                    dict(target=other), dict(workspace="2.0.0"), dict(lock="2.0.0")]):
            with self.subTest(kwargs=kwargs):
                version = f"1.0.{i}"
                self.release(version, **kwargs)
                self.rejected(version)
        with patch.object(preview.platform, "system", return_value="Linux"):
            self.rejected("1.0.0")

    def test_tampered_checkout(self):
        self.release("1.0.0")
        real_git = preview.git
        for name in ["Cargo.toml", "build.rs"]:
            def tamper(db, *args):
                result = real_git(db, *args)
                if "checkout" in args:
                    checkout = Path(args[0].removeprefix("--work-tree="))
                    (checkout / name).write_text("modified")
                return result

            with self.subTest(name=name), patch.object(preview, "git", tamper):
                self.rejected("1.0.0")


if __name__ == "__main__":
    unittest.main()
