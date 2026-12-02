"""Exercise a local publisher, preview bootstrap, paired trays and rollback on a logged-in Mac."""

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "packaging/macos"))
from verify import Installation, free_port, output, run, wait


def publisher(directory, installed, baseline):
    repo = directory / "publisher"
    run("git", "clone", "--quiet", "--no-local", "--no-tags", str(ROOT), repo)
    for name in ("owner", "other"):
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", directory / name)
    shutil.copyfile(directory / "owner.pub", installed / "owner.pub")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True,
                                       env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull,
                                            "GIT_CONFIG_NOSYSTEM": "1"}).strip()

    git("config", "user.name", "Preview fixture")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "commit.gpgSign", "false")
    git("config", "gpg.format", "ssh")
    target = next(line.split()[1] for line in output("rustc", "-vV").splitlines()
                  if line.startswith("host:"))
    series, patch = baseline.rsplit(".", 1)
    versions = [f"{series}.{int(patch) + offset}" for offset in range(1, 5)]
    for index, version in enumerate(versions):
        manifest = repo / "Cargo.toml"
        manifest.write_text(re.sub(r'(?m)^version = "[\d.]+"$', f'version = "{version}"',
                                   manifest.read_text(), count=1))
        lock = repo / "Cargo.lock"
        lock.write_text(re.sub(r'(name = "crossglide-[^"]+"\nversion = ")[\d.]+',
                               lambda match: match[1] + version, lock.read_text()))
        paths = ["Cargo.toml", "Cargo.lock"]
        if index == 0:
            path = "packaging/macos/package.py"
            package = repo / path
            pause = ('import os, signal\nfrom pathlib import Path\n'
                     'if marker := os.environ.get("PREVIEW_TEST_BUILD_MARKER"):\n'
                     '    Path(marker).touch()\n'
                     '    signal.pause()\n')
            package.write_text(pause + package.read_text())
            paths.append(path)
        if index == 1:
            # Hold the actual singleton lock beyond the old two-second startup check.
            path = "crates/ui/src/main.rs"
            main = repo / path
            source = main.read_text()
            before_logging = "    if let Err(e) = app::start_logging"
            assert source.count(before_logging) == 1
            main.write_text(source.replace(before_logging,
                '    std::thread::sleep(Duration::from_secs(5));\n'
                '    std::process::exit(73);\n' + before_logging))
            paths.append(path)
        if index == 2:
            path = "packaging/macos/package.py"
            (repo / path).write_text('raise SystemExit("fixture packaging failure")\n')
            paths.append(path)
        git("add", *paths)
        git("commit", "-qm", "Build fixture " + version)
        key = directory / ("other" if index == 3 else "owner")
        git("-c", f"user.signingkey={key}", "tag", "-s", f"personal/v{version}", "-m",
            f"repository nyaaorick/crossglide\nchannel personal\ntargets {target}")
        print(f"Fixture {version} {git('rev-parse', 'HEAD')}", flush=True)
    return repo, versions


def observed(mac, peer, before, version, files):
    for tray, offset in zip((mac, peer), before):
        wait(lambda: "connected to " in tray.log()[offset:])
    assert f"crossglide-agent {version} on " in mac.log()[before[0]:]
    assert str(mac.exe) in mac.log()[before[0]:]
    for path, digest in files.items():
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, path
    info = plistlib.loads((mac.app / "Contents/Info.plist").read_bytes())
    assert info["CFBundleVersion"] == version
    print(f"Connected on {version}, PID {mac.pid()}, stable executable {mac.exe}", flush=True)


def interrupted_check(command, env, helper, mac, baseline, upgrade, commit):
    journal = helper / "mac-transaction.json"
    marker = helper / "build-started"
    pid = mac.pid()
    process = subprocess.Popen(command, start_new_session=True,
                               env=dict(env, PREVIEW_TEST_BUILD_MARKER=str(marker)))
    try:
        deadline = time.monotonic() + 180
        while not marker.exists():
            if process.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError(f"Build did not reach the interruption point (exit {process.poll()})")
            time.sleep(0.1)
        before = journal.read_bytes()
        record = json.loads(before)
        assert record["phase"] == "preparing" and record["new"] == upgrade
        partial = mac.app.parent / (".crossglide-preview-" + record["id"])
        assert partial.is_dir()
        busy = subprocess.run(command, env=env, capture_output=True, text=True, timeout=10)
        assert busy.returncode == 1 and "Another preview operation is running" in busy.stderr
        assert journal.read_bytes() == before and partial.is_dir()
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=10)
    assert process.returncode == -signal.SIGKILL
    assert journal.read_bytes() == before
    assert pid and mac.pid() == pid and mac.app.stat().st_ino == record["old_inode"]
    assert (helper / "installed-version").read_text().strip() == baseline
    run("codesign", "--verify", "--strict", mac.app)

    retry = subprocess.run(command, env=env)
    assert retry.returncode == 10, retry.returncode
    prepared = journal.read_bytes()
    stage = json.loads(prepared)
    assert stage["phase"] == "prepared" and stage["new"] == upgrade and stage["commit"] == commit
    assert stage["id"] != record["id"] and not partial.exists()
    assert subprocess.run(command, env=env, timeout=10).returncode == 10
    assert journal.read_bytes() == prepared and mac.pid() == pid
    print(f"Installed {baseline}, candidate {upgrade}: interrupted preparing, prepared, reused",
          flush=True)


def exercise(directory, archive, baseline):
    installed = directory / "bootstrap"
    installed.mkdir(mode=0o700)
    for source in (ROOT / "packaging/preview/trust/preview_source.py",
                   Path(__file__).with_name("build.py"), Path(__file__).with_name("preview.py")):
        shutil.copy(source, installed)
    state = installed / "installed-version"
    state.write_text(baseline + "\n")
    repo, (upgrade, crash, bad_build, bad_tag) = publisher(directory, installed, baseline)
    mac = Installation(directory / "mac", archive)
    peer = Installation(directory / "peer", archive)
    env = dict(os.environ, HOME=str(mac.home),
               CARGO_HOME=os.environ.get("CARGO_HOME", str(Path.home() / ".cargo")),
               RUSTUP_HOME=os.environ.get("RUSTUP_HOME", str(Path.home() / ".rustup")),
               TMPDIR=str(directory))
    # Change the verifier's transport endpoint only in these test processes.
    launch = ("import sys, runpy; sys.path.insert(0, sys.argv.pop(1)); "
              "import preview_source; preview_source.REMOTE = sys.argv.pop(1); "
              "runpy.run_module('preview', run_name='__main__')")

    def preview(*args, failure=None):
        result = subprocess.run([sys.executable, "-IB", "-c", launch, str(installed), repo.as_uri(),
                                 "--app", str(mac.app), *args], env=env,
                                stderr=subprocess.PIPE if failure else None, text=True)
        if failure:
            print(result.stderr, end="", flush=True)
            assert result.returncode != 0 and failure in result.stderr, args
        else:
            result.check_returncode()

    def offsets():
        return [len(tray.log()) for tray in (mac, peer)]

    with ExitStack() as cleanup:
        for tray in (mac, peer):
            cleanup.callback(tray.stop)
        local_fp, remote_fp = mac.first_launch(), peer.first_launch()
        port = free_port()
        mac.pair(remote_fp, "listen", port)
        peer.pair(local_fp, "connect", port)
        mac.plist.parent.mkdir(parents=True, exist_ok=True)
        mac.plist.write_bytes(plistlib.dumps(dict(Label="com.crossglide.tray",
                                                  ProgramArguments=[str(mac.exe)], RunAtLoad=True)))
        before = offsets()
        mac.start()
        peer.start()
        wait(lambda: "connected to " in mac.log()[before[0]:])
        # The tray rewrites an enabled LaunchAgent through the menu's production code on launch.
        assert plistlib.loads(mac.plist.read_bytes())["ProgramArguments"] == [str(mac.exe)]
        files = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in
                 (mac.config / "agent.toml", mac.config / "cert.pem", mac.config / "key.pem", mac.plist)}
        observed(mac, peer, before, baseline, files)
        original = mac.pid()
        # Advertise just the approved upgrade during automatic discovery.
        feed = directory / "check-feed.git"
        tag = f"refs/tags/personal/v{upgrade}"
        run("git", "init", "--quiet", "--bare", feed)
        run("git", "-C", feed, "fetch", "--quiet", "--no-tags", repo, f"{tag}:{tag}")
        commit = output("git", "-C", feed, "rev-parse", tag + "^{commit}")
        check = [sys.executable, "-IB", "-c", launch, str(installed), feed.as_uri(),
                 "--app", str(mac.app), "check"]
        interrupted_check(check, env, installed, mac, baseline, upgrade, commit)
        preview("apply-on-exit", failure="Quit Crossglide")
        assert mac.pid() == original and state.read_text().strip() == baseline
        mac.stop()
        before = offsets()
        preview("apply-on-exit")
        observed(mac, peer, before, upgrade, files)
        assert state.read_text().strip() == upgrade

        mac.stop()
        job = plistlib.loads(mac.plist.read_bytes())
        job["Label"] += f".preview-test.{os.getpid()}"
        job["EnvironmentVariables"] = {"HOME": str(mac.home)}
        test_job = directory / "login.plist"
        test_job.write_bytes(plistlib.dumps(job))
        domain = f"gui/{os.getuid()}"
        before = offsets()
        run("launchctl", "bootstrap", domain, test_job)
        try:
            observed(mac, peer, before, upgrade, files)
        finally:
            run("launchctl", "bootout", domain + "/" + job["Label"])
        wait(lambda: not mac.pid())
        mac.start()
        original = mac.pid()
        for rejected, reason in ((baseline, "newer version"), (bad_tag, "ssh-keygen"),
                                 (bad_build, "fixture packaging failure")):
            preview("prepare", rejected, failure=reason)
            assert mac.pid() == original and state.read_text().strip() == upgrade
        preview("prepare", crash)
        mac.stop()
        before = offsets()
        preview("apply-on-exit", failure="exit 73")
        observed(mac, peer, before, upgrade, files)
        assert state.read_text().strip() == upgrade
        recovered_pid = mac.pid()
        preview("recover")
        assert recovered_pid == mac.pid()
        print(f"Pairing certificate SHA-256 {files[mac.config / 'cert.pem']}", flush=True)


if __name__ == "__main__":
    baseline = tomllib.loads((ROOT / "Cargo.toml").read_text())["workspace"]["package"]["version"]
    arch = output("uname", "-m")
    archive = ROOT / f"target/package-macos/Crossglide-{baseline}-macos-{arch}.zip"
    if not archive.is_file():
        raise SystemExit("Build the baseline with python3 packaging/macos/package.py first.")
    with tempfile.TemporaryDirectory(dir=ROOT / "target") as tmp:
        exercise(Path(tmp), archive, baseline)
