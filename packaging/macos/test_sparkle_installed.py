"""Exercise a signed test feed, installed restarts, and input-agent startup rollback."""

import argparse
import base64
from contextlib import ExitStack
import ctypes
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

HERE = Path(__file__).resolve().parent
sys.path[:0] = list(map(str, (HERE, HERE.parent / "release", HERE.parent / "preview/macos",
                              HERE.parent / "preview/trust")))
import package
import preview
import sparkle
import sparkle_update
from verify import Installation, free_port, run, wait


# A separate process exercises the same launch contract on Linux. Its version
# is compiled into the fixture independently of the bundle's reported version.
TRAY = '''#!{python}
import fcntl, os, pathlib, signal, socket, time, tomllib
exe = pathlib.Path(__file__).resolve()
config = pathlib.Path.home() / "Library/Application Support/crossglide"
lock = (config / "crossglide.lock").open("w")
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
lock.write(str(os.getpid()))
lock.flush()
with (config / "agent.log").open("a", buffering=1) as log:
    print("tray app started", exe, file=log)
    print("crossglide-agent {version} on fixture", file=log)
    port = tomllib.loads((config / "agent.toml").read_text())["port"]
    agent = socket.socket(type=socket.SOCK_DGRAM)
    try:
        agent.bind(("0.0.0.0", port))
    except OSError:
        print(f"can't listen on UDP 0.0.0.0:{{port}}", file=log)
        # Keep the lock beyond the two-second liveness check, without signaling readiness.
        time.sleep(4)
        raise SystemExit(1)
    print("input agent bound UDP", file=log)
    if ready := os.environ.get("CROSSGLIDE_PREVIEW_READY"):
        pathlib.Path(ready).touch()
    signal.pause()
'''


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def linux_exchange(left, right):
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    if rename(-100, os.fsencode(left), -100, os.fsencode(right), 2):
        raise OSError(ctypes.get_errno(), "renameat2(RENAME_EXCHANGE)")


def linux_validate(app, expected_version, **_):
    plist = app / "Contents/Info.plist"
    assert plistlib.loads(plist.read_bytes())["CFBundleVersion"] == expected_version
    return digest(preview.executable(app)) + digest(plist)


def linux_extract(archive, dest):
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(dest.parent)
    preview.executable(dest).chmod(0o755)


def linux_holders(path):
    lock = preview.tray_lock()
    if not lock.is_file():
        return set()
    with lock.open("rb") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            data = stream.read().strip()
            if data:
                pid = int(data)
                if path == lock or os.fsencode(path) in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0"):
                    return {pid}
    return set()


def build_test_zip(root, version, trust, source=None):
    arch = platform.machine()
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        app = Path(tmp) / "Crossglide.app"
        plist = app / "Contents/Info.plist"
        if source:
            run("ditto", "-x", "-k", source, tmp)
            run("codesign", "--verify", "--strict", app)
            info = plistlib.loads(plist.read_bytes())
            version = info["CFBundleVersion"]
        else:
            exe = preview.executable(app)
            exe.parent.mkdir(parents=True)
            exe.write_text(TRAY.format(python=sys.executable, version=version))
            exe.chmod(0o755)
            info = dict(CFBundleVersion=version, CFBundleShortVersionString=version,
                        CFBundleExecutable="crossglide", CFBundleIdentifier="com.crossglide.tray",
                        CFBundlePackageType="APPL")
        plist.write_bytes(plistlib.dumps({**info, **trust}))
        archive = root / f"Crossglide-{version}-macos-{arch}.zip"
        if source:
            package.bundle_updater(app / "Contents/Resources")
            run("codesign", "--force", "--sign", "-", app)
            run("ditto", "-c", "-k", "--keepParent", app, archive)
        else:
            with zipfile.ZipFile(archive, "w") as bundle:
                for file in (exe, plist):
                    bundle.write(file, file.relative_to(tmp))
    return version, archive


def publish(directory, feed, key, version, archive, arch=None):
    arch = arch or platform.machine()
    cpu = "aarch64" if arch == "arm64" else arch
    asset = dict(file=archive.name, sha256=digest(archive), platform="macos",
                 architecture=arch, target=f"{cpu}-apple-darwin")
    record = dict(repository="nyaaorick/crossglide", distribution="fixture",
                  version=version, assets=[asset])
    (directory / "updater-assets.json").write_text(json.dumps(record))
    sparkle.generate(directory, key, feed, fixture=True)


def exercise(root, native=None):
    home = root / "home"
    app = home / "Applications/Crossglide.app"
    exe = preview.executable(app)
    config = home / "Library/Application Support/crossglide"
    state = home / "Library/Application Support/Crossglide Test Updates"
    state.mkdir(parents=True)
    feed = root / "appcast.xml"
    key = root / "test-key.pem"
    run("openssl", "genpkey", "-algorithm", "ed25519", "-out", key)
    public = subprocess.check_output(["openssl", "pkey", "-in", key, "-pubout", "-outform", "DER"])
    trust = package.update_metadata(base64.b64encode(public[-32:]).decode(), feed)
    old, baseline = build_test_zip(root, "1.0.0", trust, native[0] if native else None)
    new, replacement = build_test_zip(root, "1.1.0", trust, native[1] if native else None)
    assert tuple(map(int, old.split("."))) < tuple(map(int, new.split(".")))
    port = free_port()
    login = home / "Library/LaunchAgents/com.crossglide.tray.plist"
    with ExitStack() as stack:
        if native:
            mac = Installation(home, baseline)
            peer = Installation(root / "peer", baseline)
            stack.callback(mac.stop)
            stack.callback(peer.stop)
            own, remote = mac.first_launch(), peer.first_launch()
            mac.pair(remote, "listen", port)
            peer.pair(own, "connect", port)
            # Keep the fault and recovery cases under direct transaction control.
            for installation in (mac, peer):
                (installation.config / "automatic-updates-disabled").touch()
            peer.start()
        else:
            app.parent.mkdir(parents=True)
            linux_extract(baseline, app)
            config.mkdir(parents=True)
            (config / "agent.toml").write_text(f'port={port}\npeer_fingerprint="paired"\n[touch]\nenabled=false\n')
            for filename in ("cert.pem", "key.pem"):
                (config / filename).write_bytes(os.urandom(32))
            stack.enter_context(patch.object(preview, "holders", linux_holders))
            stack.enter_context(patch.object(preview, "exchange", linux_exchange))
            stack.enter_context(patch.object(preview.build, "validate", linux_validate))
            stack.enter_context(patch.object(sparkle_update, "extract", linux_extract))

        stack.enter_context(patch.dict(os.environ, HOME=str(home)))
        login.parent.mkdir(parents=True, exist_ok=True)
        login.write_bytes(plistlib.dumps(dict(Label="com.crossglide.tray", RunAtLoad=True,
                                               ProgramArguments=[str(exe)])))
        # These are persisted user preferences from the actual agent configuration.
        with (config / "agent.toml").open("a") as settings:
            settings.write('edges=["left"]\ncommand="ctrl"\n')
        log = config / "agent.log"

        def transaction():
            return sparkle_update.Update(app, state, fixture=True)

        # The real updater exits after activation. This long-lived test parent
        # keeps ownership of the detached trays so it can wait for every child.
        children = []

        class TrackedProcess(subprocess.Popen):
            def __init__(self, args, **kwargs):
                super().__init__(args, **kwargs)
                if kwargs.get("start_new_session") and args[0] == exe:
                    children.append(self)

        stack.enter_context(patch.object(subprocess, "Popen", TrackedProcess))

        def stop():
            for child in children:
                if child.poll() is None:
                    child.terminate()
                child.wait(timeout=10)
            children.clear()
            for pid in preview.holders(preview.tray_lock()):
                os.kill(pid, signal.SIGTERM)
            wait(lambda: not preview.holders(preview.tray_lock()))

        stack.callback(stop)
        preview.start(app)
        files = {path: digest(path) for path in (config / "cert.pem", config / "key.pem",
                 config / "agent.toml", login)}

        def assert_running(version, offset):
            pids = preview.holders(exe) & preview.holders(preview.tray_lock())
            assert len(pids) == 1, (exe, pids)
            wait(lambda: f"crossglide-agent {version} on " in log.read_text()[offset:])
            assert str(exe) in log.read_text()[offset:]
            started = "connected to " if native else "input agent bound UDP"
            wait(lambda: started in log.read_text()[offset:])
            assert plistlib.loads((app / "Contents/Info.plist").read_bytes())["CFBundleVersion"] == version
            for path, original in files.items():
                assert digest(path) == original, path
            print(f"Verified running {version}, PID {pids.pop()}, {exe}", flush=True)

        assert_running(old, 0)
        publish(root, feed, key, old, baseline)
        assert transaction().check() == 0
        signed_archive = root / "original.zip"
        shutil.copyfile(replacement, signed_archive)
        wrong_key = root / "wrong-key.pem"
        run("openssl", "genpkey", "-algorithm", "ed25519", "-out", wrong_key)
        for fault in ("no update", "other architecture", "offline", "truncated download",
                      "tampered ZIP", "wrong signer"):
            running = preview.holders(exe) & preview.holders(preview.tray_lock())
            inode = app.stat().st_ino
            if fault == "other architecture":
                other_arch = "x86_64" if platform.machine() == "arm64" else "arm64"
                other = root / f"Crossglide-{new}-macos-{other_arch}.zip"
                os.link(replacement, other)
                publish(root, feed, key, new, other, arch=other_arch)
                other.unlink()
                assert transaction().check() == 0
            elif fault != "no update":
                publish(root, feed, wrong_key if fault == "wrong signer" else key, new, replacement)
                if fault == "offline":
                    feed.unlink()
                elif fault == "truncated download":
                    with replacement.open("r+b") as stream:
                        stream.truncate(replacement.stat().st_size // 2)
                elif fault == "tampered ZIP":
                    with replacement.open("r+b") as stream:
                        stream.seek(-1, os.SEEK_END)
                        changed = bytes([stream.read(1)[0] ^ 1])
                        stream.seek(-1, os.SEEK_END)
                        stream.write(changed)
                with unittest.TestCase().assertRaises((OSError, ValueError, RuntimeError,
                                                       subprocess.CalledProcessError)):
                    transaction().check()
                if fault in ("truncated download", "tampered ZIP"):
                    shutil.copyfile(signed_archive, replacement)
            assert app.stat().st_ino == inode and running == preview.holders(exe)
            stop()
            offset = len(log.read_text())
            preview.start(app)
            assert_running(old, offset)
            print(f"Original launched after {fault}", flush=True)

        publish(root, feed, key, new, replacement)
        assert transaction().check() == 10
        tray_pid, = preview.holders(exe) & preview.holders(preview.tray_lock())
        with (patch("sys.stdin", io.StringIO()), patch("sys.stdout", io.StringIO()) as reply):
            transaction().apply_from_tray(tray_pid)
            assert reply.getvalue() == "ready\n"
        assert transaction().record["phase"] == "prepared"
        with unittest.TestCase().assertRaisesRegex(ValueError, "Quit Crossglide"):
            transaction().apply()
        stop()
        original_start = preview.start

        def start_with_busy_port(path, *, candidate=False):
            if candidate:
                with socket.socket(type=socket.SOCK_DGRAM) as occupied:
                    occupied.bind(("0.0.0.0", port))
                    return original_start(path, candidate=True)
            return original_start(path)

        offset = len(log.read_text())
        with (patch.object(preview, "start", start_with_busy_port),
              unittest.TestCase().assertRaisesRegex(RuntimeError, "Tray failed to start")):
            transaction().apply()
        trial = log.read_text()[offset:]
        prefix, restored = trial.split(f"can't listen on UDP 0.0.0.0:{port}", 1)
        assert "tray app started" in prefix and f"crossglide-agent {new} on " in prefix
        assert_running(old, offset + len(trial) - len(restored))
        assert transaction().current() == old

        offset = len(log.read_text())
        if native:
            stop()
            (config / "automatic-updates-disabled").unlink()
            preview.start(app)
            # The real tray now checks the feed, grants idle exit, and restarts.
            # Reap the original tray so its helper can observe that PID's exit.
            deadline = time.monotonic() + 180
            while ((state / "installed-version").read_text().strip() != new
                   or (state / "mac-transaction.json").exists()):
                for child in children:
                    child.poll()
                if time.monotonic() > deadline:
                    raise RuntimeError(f"Automatic installed update timed out: {log.read_text()[offset:]}")
                time.sleep(0.2)
        else:
            assert transaction().check() == 10
            tray_pid, = preview.holders(exe) & preview.holders(preview.tray_lock())

            class ExitingTray:
                def readline(self):
                    assert reply.getvalue() == "ready\n"
                    stop()
                    return "apply\n"

            with (patch("sys.stdin", ExitingTray()), patch("sys.stdout", io.StringIO()) as reply):
                transaction().apply_from_tray(tray_pid)
        assert_running(new, offset)
        assert transaction().current() == new and transaction().check() == 0
        publish(root, feed, key, old, baseline)
        assert transaction().check() == 0
        if native:
            stop()
            job = plistlib.loads(login.read_bytes())
            assert job["ProgramArguments"] == [str(exe)]
            job["Label"] += f".sparkle-smoke.{os.getpid()}"
            job["EnvironmentVariables"] = {"HOME": str(home)}
            isolated_login = root / "login.plist"
            isolated_login.write_bytes(plistlib.dumps(job))
            offset = len(log.read_text())
            domain = f"gui/{os.getuid()}"
            run("launchctl", "bootstrap", domain, isolated_login)
            try:
                wait(lambda: preview.holders(preview.tray_lock()))
                assert_running(new, offset)
            finally:
                run("launchctl", "bootout", domain + "/" + job["Label"])


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux process and directory-exchange fixture")
class InstalledFeedTest(unittest.TestCase):
    def test_signed_upgrade_and_rollback(self):
        cpu = platform.machine()
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(platform, "machine", return_value="arm64" if cpu == "aarch64" else cpu)):
            exercise(Path(tmp).resolve())


if __name__ == "__main__":
    if "--native" in sys.argv:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--native", required=True, nargs=2, type=Path,
                            metavar=("BASELINE_ZIP", "CANDIDATE_ZIP"))
        archives = parser.parse_args().native
        if sys.platform != "darwin":
            parser.error("The native smoke requires a logged-in Mac")
        with tempfile.TemporaryDirectory() as tmp:
            exercise(Path(tmp).resolve(), archives)
    else:
        unittest.main()
