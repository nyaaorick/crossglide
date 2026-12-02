"""Run the installed GPUI updater against a prepared fixture in a temporary home."""

from contextlib import ExitStack
import os
from pathlib import Path
import plistlib
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE), str(HERE.parent / "trust"), str(ROOT / "packaging/macos")]
import preview
from verify import free_port, wait


def bundle(binary, app, version):
    contents = app / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    shutil.copy2(binary, preview.executable(app))
    info = dict(CFBundleIdentifier=preview.build.BUNDLE_ID, CFBundleExecutable="crossglide",
                CFBundlePackageType="APPL", CFBundleShortVersionString=version,
                CFBundleVersion=version, LSUIElement=True)
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    subprocess.run(["codesign", "--force", "--sign", "-", app], check=True)
    return "0" * 40


def exercise(binary, home):
    app = home / "Applications/Crossglide.app"
    support = home / "Library/Application Support"
    helper = support / "Crossglide Preview"
    helper.mkdir(parents=True)
    for script in (HERE / "build.py", HERE / "preview.py", HERE.parent / "trust/preview_source.py"):
        shutil.copy(script, helper)
    marker = helper / "installed-version"
    marker.write_text("1.0.0")
    bundle(binary, app, "1.0.0")

    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, HOME=str(home)))
        stack.enter_context(patch.object(preview.preview_source, "INSTALL", helper))
        # Exercise replacement and startup with the same tested executable in both bundles.
        stack.enter_context(patch.object(preview.build, "build", lambda v, dest: bundle(binary, dest, v)))
        preview.Transaction(app).prepare("1.0.1")

        exe = preview.executable(app)
        config = support / "crossglide/agent.toml"
        ready = home / "trial-ready"
        trial = subprocess.run([exe], env=dict(os.environ, CROSSGLIDE_PREVIEW_READY=str(ready)),
                               timeout=15)
        assert trial.returncode == 1
        assert not ready.exists()
        assert "the preview agent failed to start" in (config.parent / "agent.log").read_text()
        port = free_port()
        config.write_text(f'role="listen"\nport={port}\npeer_fingerprint="'
                          + ":".join(["01"] * 32) + '"\n[touch]\nenabled=false\n')
        with socket.socket(type=socket.SOCK_DGRAM) as occupied:
            occupied.bind(("0.0.0.0", port))
            trial = subprocess.run([exe], env=dict(os.environ, CROSSGLIDE_PREVIEW_READY=str(ready)),
                                   timeout=10)
            assert trial.returncode == 1
            assert not ready.exists()
            assert f"can't listen on UDP 0.0.0.0:{port}" in (config.parent / "agent.log").read_text()

        (helper / "background-python").write_text(sys.executable)
        process = subprocess.Popen([exe])
        try:
            if process.wait(timeout=90) != 0:
                raise RuntimeError("The original tray failed to exit normally")
            wait(lambda: marker.read_text().strip() == "1.0.1")
            restarted, = preview.holders(exe) & preview.holders(preview.tray_lock())
            assert restarted != process.pid
            assert "quitting to apply the staged personal preview" in (config.parent / "agent.log").read_text()
            print(f"Installed tray {process.pid} applied the staged fixture and restarted as {restarted}")
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
            for pid in preview.holders(exe) & preview.holders(preview.tray_lock()):
                os.kill(pid, signal.SIGTERM)
            wait(lambda: not preview.holders(exe))


if __name__ == "__main__":
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "target") as temporary:
        exercise(binary, Path(temporary))
