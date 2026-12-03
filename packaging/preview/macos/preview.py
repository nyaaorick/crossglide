"""Prepare, apply, or recover a personal preview at its installed macOS path."""

import argparse
from contextlib import redirect_stdout
import ctypes
import fcntl
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

# Bootstrap these three reviewed modules together, outside the replaced bundle.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import build
import preview_source


def sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as stream:
        tmp = Path(stream.name)
        try:
            stream.write(value + "\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
            sync_dir(path.parent)
        finally:
            tmp.unlink(missing_ok=True)


def exchange(left, right):
    # Darwin's RENAME_SWAP exchanges both directory entries in one operation.
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    if rename(os.fsencode(left), os.fsencode(right), 2):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    sync_dir(left.parent)
    sync_dir(right.parent)


def holders(path):
    if not path.exists():
        return set()
    result = subprocess.run(["/usr/sbin/lsof", "-t", path], capture_output=True, text=True)
    if result.returncode not in (0, 1) or result.stderr:
        raise RuntimeError(f"Cannot inspect processes using {path}: {result.stderr}")
    return {int(line) for line in result.stdout.splitlines()}


def tray_lock():
    return Path.home() / "Library/Application Support/crossglide/crossglide.lock"


def executable(app):
    return app / "Contents/MacOS/crossglide"


def require_exit(app):
    if holders(executable(app)) or holders(tray_lock()):
        raise ValueError("Quit Crossglide and stop any installed receiver before applying or recovering")


def start(app, *, candidate=False):
    with tempfile.TemporaryDirectory() as tmp:
        ready = Path(tmp) / "tray-ready" if candidate else None
        launch(app, ready)


def launch(app, ready):
    env = os.environ.copy()
    if ready is None:
        # The restored installation may predate the preview bootstrap.
        env.pop("CROSSGLIDE_PREVIEW_READY", None)
    else:
        env["CROSSGLIDE_PREVIEW_READY"] = str(ready)
    process = subprocess.Popen([executable(app)], cwd=app.parent, env=env, start_new_session=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 20
        while process.poll() is None and time.monotonic() < deadline:
            if ((ready is None or ready.is_file()) and process.pid in holders(tray_lock())
                    and process.pid in holders(executable(app))):
                time.sleep(2)
                if process.poll() is None and process.pid in holders(tray_lock()):
                    return
            time.sleep(0.1)
        raise RuntimeError(f"Tray failed to start from {app} (PID {process.pid}, exit {process.poll()})")
    except BaseException:
        if process.poll() is None:
            process.kill()
        process.wait()
        raise


class Transaction:
    def __init__(self, app, state=None):
        if state is None:
            state = preview_source.INSTALL
        home_apps = Path.home().resolve() / "Applications"
        self.app = app.parent.resolve() / app.name
        if (app.is_symlink() or self.app.name != "Crossglide.app"
                or self.app.parent not in (Path("/Applications"), home_apps)):
            raise ValueError("Use /Applications/Crossglide.app or ~/Applications/Crossglide.app")
        self.journal = state / "mac-transaction.json"
        self.version = state / "installed-version"
        self.record = {}
        if self.journal.exists():
            self.record = json.loads(self.journal.read_text())
            if self.record["app"] != str(self.app):
                raise ValueError(f"Pending transaction for {self.record['app']}")
            if uuid.UUID(self.record["id"]).hex != self.record["id"]:
                raise ValueError("Invalid staging directory in journal")

    @property
    def directory(self):
        return self.app.parent / (".crossglide-preview-" + self.record["id"])

    @property
    def other(self):
        return self.directory / "Crossglide.app"

    def save(self, phase):
        self.record["phase"] = phase
        write(self.journal, json.dumps(self.record))

    def clear(self):
        if self.directory.exists():
            shutil.rmtree(self.directory)
            sync_dir(self.directory.parent)
        self.journal.unlink()
        sync_dir(self.journal.parent)
        self.record = {}

    def current(self):
        return self.version.read_text(encoding="ascii").strip()

    def validate_candidate(self, app, version):
        return build.validate(app, version, require_adhoc=True)

    def prepare(self, version, stage=None):
        if self.record:
            raise ValueError("A preview transaction already exists. Apply it or run recover first.")
        old = self.current()
        old_hash = build.validate(self.app, old)
        self.record = dict(app=str(self.app), id=uuid.uuid4().hex, old=old, old_hash=old_hash,
                           new=version, old_inode=self.app.stat().st_ino)
        self.save("preparing")
        try:
            self.directory.mkdir(mode=0o700)
            if stage is None:
                self.record["commit"] = build.build(version, self.other)
            else:
                stage(self.other)
            self.record["new_hash"] = self.validate_candidate(self.other, version)
            self.record["new_inode"] = self.other.stat().st_ino
            self.save("prepared")
        except Exception:
            self.clear()
            raise
        source = f" at {self.record['commit']}" if "commit" in self.record else ""
        print(f"Prepared {version}{source} for {self.app}")

    def verify_old(self, app):
        if (app.stat().st_ino != self.record["old_inode"]
                or build.validate(app, self.record["old"]) != self.record["old_hash"]):
            raise ValueError("The previous installation has changed")

    def check(self):
        if self.record:
            phase = self.record["phase"]
            if phase == "prepared":
                return 10
            if phase != "preparing":
                raise ValueError("Run recover to finish the interrupted preview transaction")
            if self.current() != self.record["old"]:
                raise ValueError("Installed version record changed during preparation")
            self.verify_old(self.app)
            self.clear()

        return self.discover_and_prepare()

    def discover_and_prepare(self):
        version = preview_source.newest_version(self.current())
        if version is None:
            return 0
        self.prepare(version)
        return 10

    def validate_stage(self):
        r = self.record
        if r.get("phase") != "prepared":
            raise ValueError("No prepared preview. Recover an interrupted transaction first.")
        if self.current() != r["old"] or (preview_source.version_tuple(r["new"])
                                          <= preview_source.version_tuple(self.current())):
            raise ValueError("The staged version is no longer eligible")
        self.verify_old(self.app)
        if self.validate_candidate(self.other, r["new"]) != r["new_hash"]:
            raise ValueError("The staged bundle has changed")

    def apply_from_tray(self, pid):
        self.validate_stage()
        if holders(executable(self.app)) != {pid} or holders(tray_lock()) != {pid}:
            raise ValueError("Another installed session is active or the requesting tray exited")
        print("ready", flush=True)
        if sys.stdin.readline() != "apply\n":
            return
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                # The tray has closed its pipe. Write subsequent status to the update log.
                with redirect_stdout(sys.stderr):
                    self.apply()
                return
            time.sleep(0.1)
        raise RuntimeError("Timed out waiting for the requesting tray to exit")

    def apply(self):
        self.validate_stage()
        require_exit(self.app)
        r = self.record
        self.save("applying")
        try:
            exchange(self.app, self.other)
            start(self.app, candidate=True)
        except Exception as error:
            print(f"Preview activation failed, attempting recovery: {error}", file=sys.stderr, flush=True)
            self.recover()
            raise
        write(self.version, r["new"])
        self.clear()
        print(f"Started {r['new']} from {self.app}")

    def recover(self):
        r = self.record
        if not r:
            return
        phase = r["phase"]
        if phase in ("preparing", "prepared", "restored"):
            self.clear()
            return
        if phase != "applying":
            raise ValueError("Unknown macOS transaction phase")
        if self.current() == r["new"]:
            # The atomic version write follows the startup check.
            if build.validate(self.app, r["new"]) != r["new_hash"]:
                raise ValueError("Committed installation has changed")
        elif self.current() == r["old"]:
            if self.app.stat().st_ino != r["old_inode"]:
                if self.app.stat().st_ino != r["new_inode"]:
                    raise ValueError("Another installation has replaced the candidate")
                self.verify_old(self.other)
                require_exit(self.app)
                exchange(self.app, self.other)
            self.verify_old(self.app)
            if not holders(executable(self.app)).intersection(holders(tray_lock())):
                require_exit(self.app)
                start(self.app)
            self.save("restored")
            print(f"Restored {r['old']} at {self.app}")
        else:
            raise ValueError("Installed version record changed during recovery")
        self.clear()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare").add_argument("version")
    commands.add_parser("check")
    commands.add_parser("apply-from-tray").add_argument("tray_pid", type=int)
    commands.add_parser("apply-on-exit")
    commands.add_parser("recover")
    args = parser.parse_args(argv)
    if platform.system() != "Darwin":
        raise ValueError("This updater requires macOS")
    with (preview_source.INSTALL / "mac-update.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("Another preview operation is running") from error
        tx = Transaction(args.app)
        if args.command == "prepare":
            tx.prepare(args.version)
        elif args.command == "check":
            return tx.check()
        elif args.command == "apply-from-tray":
            tx.apply_from_tray(args.tray_pid)
        elif args.command == "apply-on-exit":
            tx.apply()
        else:
            tx.recover()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Preview update failed: {error}")
