"""Exercise signed preview upgrades on the disposable Windows packaging runner."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[3]
VERSIONS = ("0.250.1", "0.250.2")


def publish_fixtures(directory, versions=VERSIONS):
    repo = directory / "publisher"
    subprocess.run(["git", "-c", "core.autocrlf=false", "clone", "--quiet",
                    "--no-tags", str(ROOT), str(repo)], check=True)

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True)

    key = directory / "disposable"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    git("config", "user.name", "Preview fixture")
    git("config", "user.email", "preview@example.invalid")
    git("config", "gpg.format", "ssh")
    git("config", "user.signingkey", key.as_posix())
    git("config", "core.autocrlf", "false")
    for version in versions:
        manifest = repo / "Cargo.toml"
        lock = repo / "Cargo.lock"
        contents = manifest.read_text("utf-8")
        current = tomllib.loads(contents)["workspace"]["package"]["version"]
        manifest.write_text(contents.replace(f'[workspace.package]\nversion = "{current}"',
                                             f'[workspace.package]\nversion = "{version}"'),
                            encoding="utf-8", newline="\n")
        text = lock.read_text("utf-8")
        for package in tomllib.loads(text)["package"]:
            if "source" not in package:
                entry = f'[[package]]\nname = "{package["name"]}"\nversion = "{current}"'
                text = text.replace(entry, entry.removesuffix(f'"{current}"') + f'"{version}"')
        lock.write_text(text, encoding="utf-8", newline="\n")
        git("add", "Cargo.toml", "Cargo.lock")
        git("commit", "-qm", f"Local CI fixture {version}")
        git("tag", "-s", f"personal/v{version}", "-m",
            "repository nyaaorick/crossglide\nchannel personal\ntargets x86_64-pc-windows-msvc")
    return repo


def stop_fixture_tray():
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", r"""
$ErrorActionPreference = 'Stop'
$tray = @(Get-Process crossglide | Where-Object Path -eq "$env:LOCALAPPDATA\Crossglide\crossglide.exe")
if ($tray.Count -ne 1) { throw 'Expected one running installed tray' }
$tray[0].Kill()
$tray[0].WaitForExit()
"""], check=True)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def exercise(directory):
    import winreg

    helper = directory / "helper"
    helper.mkdir()
    for filename in ("preview.py", "native.py", "build.py"):
        shutil.copyfile(Path(__file__).with_name(filename), helper / filename)
    shutil.copyfile(ROOT / "packaging/preview/trust/preview_source.py", helper / "preview_source.py")
    repo = publish_fixtures(directory)
    shutil.copyfile(directory / "disposable.pub", helper / "owner.pub")
    version_file = helper / "installed-version"
    version_file.write_text("uninstalled", encoding="ascii")
    sys.path.insert(0, str(helper))
    import build
    import native
    import preview
    import preview_source

    # Only this disposable harness substitutes a local signed-tag publisher.
    preview_source.REMOTE = repo.as_uri()
    manager = preview.Preview(helper, native, preview_source.verified_source, build.build)
    exe = Path(os.environ["LOCALAPPDATA"]) / "Crossglide/crossglide.exe"
    data = Path(os.environ["APPDATA"]) / "crossglide"
    driver = Path(os.environ["ProgramFiles"]) / "Crossglide/driver"
    files = [data / name for name in ("agent.toml", "cert.pem", "key.pem")]
    files.extend(path for path in driver.iterdir() if path.is_file())
    preserved = {path: digest(path) for path in files}
    run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE) as key:
        source_exe = repo / "target" / "release" / "crossglide.exe"
        winreg.SetValueEx(key, "Crossglide", 0, winreg.REG_SZ, f'"{source_exe}"')
    login = {"text": f'"{exe}"', "type": winreg.REG_SZ}

    def verify_version(version):
        assert native.installed_version() == version_file.read_text("ascii").strip() == version
        assert native.read_login() == login
        assert {path: digest(path) for path in files} == preserved
        print(f"Verified preview {version}, installed executable SHA-256 {digest(exe)}", flush=True)

    baseline, update = VERSIONS
    manager.prepare(baseline)
    manager.apply_on_exit()
    verify_version(baseline)
    first_hash = digest(exe)
    manager.prepare(update)
    stop_fixture_tray()
    manager.apply_on_exit()
    verify_version(update)
    assert digest(exe) != first_hash
    stop_fixture_tray()
    manager.rollback()
    verify_version(baseline)
    assert digest(exe) == first_hash
    stop_fixture_tray()


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true" or sys.platform != "win32":
        raise SystemExit("Run on the disposable Windows packaging runner after verify.ps1")
    with tempfile.TemporaryDirectory() as temp:
        exercise(Path(temp))
