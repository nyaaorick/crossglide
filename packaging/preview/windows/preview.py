"""Prepare an approved Windows MSI, apply it after tray exit, or restore it."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

# Isolated Python (-I) omits the script directory. Only import installed helpers.
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from native import UPGRADE_CODE
from preview_source import newest_version, verified_source, version_tuple

TARGET = "x86_64-pc-windows-msvc"
EMPTY = "uninstalled"


def msi_version(value):
    parts = version_tuple(value)
    if any(n > limit for n, limit in zip(parts, (255, 255, 65535))):
        raise ValueError("Version exceeds the MSI ProductVersion range")
    return parts


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        with tmp.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def version(record):
    return record["version"] if record else EMPTY


class Preview:
    def __init__(self, root, native, verify, build):
        self.root = Path(root)
        self.native = native
        self.verify = verify
        self.build = build
        self.packages = self.root / "packages"
        self.journal = self.root / "windows-preview.json"
        self.marker = self.root / "installed-version"

    @contextmanager
    def locked(self):
        self.native.host_check()
        with (self.root / "windows-preview.lock").open("a+b") as lock:
            lock.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if self.journal.exists():
                state = json.loads(self.journal.read_text("utf-8"))
            else:
                state = dict(current=None, previous=None, staged=None, pending=None)
            yield state

    def save(self, state):
        atomic_write(self.journal, json.dumps(state, indent=2).encode() + b"\n")

    def check_current(self, state):
        if state["pending"]:
            raise RuntimeError("Run recover to finish the interrupted transaction")
        expected = version(state["current"])
        if self.marker.read_text("ascii").strip() != expected or self.native.installed_version() != expected:
            raise RuntimeError("Installed preview, MSI registration and version record must agree")

    def artifact(self, record):
        if (record["target"] != TARGET or not re.fullmatch("[0-9a-f]{40}", record["commit"])
                or not re.fullmatch("[0-9a-f]{64}", record["sha256"])):
            raise ValueError("Invalid local Windows preview record")
        msi_version(record["version"])
        path = self.packages / (record["sha256"] + ".msi")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != record["sha256"]:
                raise ValueError("Retained MSI digest mismatch")
        return path

    def prune(self, state):
        keep = {state[k]["sha256"] for k in ("current", "previous", "staged") if state[k]}
        for path in self.packages.glob("*.msi"):
            if re.fullmatch("[0-9a-f]{64}", path.stem) and path.stem not in keep:
                path.unlink()

    def prepare(self, requested):
        with self.locked() as state:
            self.check_current(state)
            self.prepare_locked(state, requested)

    def check(self):
        with self.locked() as state:
            self.check_current(state)
            if not state["staged"]:
                requested = newest_version(version(state["current"]))
                if requested is None:
                    return 0
                self.prepare_locked(state, requested)
            return 10

    def prepare_locked(self, state, requested):
        newer = msi_version(requested)
        if state["current"] and newer <= msi_version(version(state["current"])):
            raise ValueError("Prepare requires a newer version")
        with self.verify(requested) as source:
            if (source.target != TARGET or source.version != requested
                    or not re.fullmatch("[0-9a-f]{40}", source.commit)):
                raise ValueError("Expected verified Windows x64 source for the requested version")
            staged = self.stage(source)
            self.check_current(state)
            state["staged"] = staged
            self.save(state)
            self.prune(state)

    def stage(self, source):
        manifest = self.build(source).resolve()
        if not manifest.is_relative_to(source.checkout.resolve()):
            raise ValueError("Expected build output inside the verified checkout")
        info = json.loads(manifest.read_text("utf-8"))
        filename = f"Crossglide-{source.version}-windows-x86_64.msi"
        expected = dict(file=filename, version=source.version, architecture="x86_64",
                        target=TARGET, upgrade_code=UPGRADE_CODE)
        if not isinstance(info, dict) or any(info.get(k) != v for k, v in expected.items()):
            raise ValueError("Package manifest differs from approved Windows preview")
        digest = info.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("Invalid package digest")
        msi = (manifest.parent / filename).resolve()
        if msi.parent != manifest.parent:
            raise ValueError("MSI escaped build output directory")
        self.packages.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.packages, delete=False) as stream:
            tmp = Path(stream.name)
        try:
            shutil.copyfile(msi, tmp)
            with tmp.open("rb+") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError("Built MSI digest differs from package manifest")
                os.fsync(stream.fileno())
            tmp.replace(self.packages / (digest + ".msi"))
        finally:
            tmp.unlink(missing_ok=True)
        return dict(version=source.version, target=TARGET, commit=source.commit, sha256=digest)

    def apply_on_exit(self):
        self.change("staged")

    def rollback(self):
        self.change("previous")

    def change(self, slot, *, tray_pid=None):
        with self.locked() as state:
            self.check_current(state)
            candidate = state[slot]
            old = state["current"]
            if not candidate:
                raise ValueError(f"No {slot} preview is available")
            if slot == "staged" and old and msi_version(version(candidate)) <= msi_version(version(old)):
                raise ValueError("Apply requires a newer version")
            for record in (candidate, old):
                if record:
                    self.artifact(record)
            if tray_pid is not None:
                if self.native.installed_pids() != {tray_pid}:
                    raise RuntimeError("The requesting tray must be the only installed Crossglide process")
                print("ready", flush=True)
                if sys.stdin.readline() != "apply\n":
                    return
            self.native.wait_for_exit()
            self.check_current(state)
            state["pending"] = dict(candidate=candidate, login=self.native.read_login())
            self.save(state)
            try:
                self.activate(candidate, old, state["pending"]["login"])
                atomic_write(self.marker, (version(candidate) + "\n").encode())
                committed = dict(current=candidate, previous=old, pending=None, staged=None)
                self.save(committed)
            except Exception as error:
                print(f"Preview activation failed, attempting recovery: {error}", file=sys.stderr, flush=True)
                self.restore(state)
                raise
            self.prune(committed)

    def activate(self, desired, other, login):
        actual = self.native.installed_version()
        if actual not in (version(desired), version(other), EMPTY):
            raise RuntimeError("Unexpected installed MSI during preview transaction")
        path = self.artifact(desired) if desired else None
        if actual != version(desired):
            if actual != EMPTY and (not desired or msi_version(actual) > msi_version(version(desired))):
                self.native.uninstall(self.artifact(other))
            if desired:
                # Uninstall can clear Run. Let WiX migrate the saved preference.
                self.native.restore_login(login)
                self.native.install(path)
        if self.native.installed_version() != version(desired):
            raise RuntimeError("MSI registration differs from the requested installation")
        if not desired or actual == version(desired) or login is None:
            self.native.restore_login(login)
        if desired:
            self.native.start()

    def restore(self, state):
        # Keep the journal until the original package and its login value are usable again.
        pending = state["pending"]
        self.native.wait_for_exit()
        self.activate(state["current"], pending["candidate"], pending["login"])
        atomic_write(self.marker, (version(state["current"]) + "\n").encode())
        state.update(staged=None, pending=None)
        self.save(state)
        self.prune(state)

    def recover(self):
        with self.locked() as state:
            if state["pending"]:
                self.restore(state)
            else:
                self.check_current(state)


def main():
    from build import build
    import native

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare").add_argument("version")
    commands.add_parser("check")
    commands.add_parser("apply-from-tray").add_argument("tray_pid", type=int)
    for name in ("apply-on-exit", "recover", "rollback"):
        commands.add_parser(name)
    args = parser.parse_args()
    preview = Preview(HERE, native, verified_source, build)
    try:
        if args.command == "prepare":
            preview.prepare(args.version)
            print(f"Prepared Windows preview {args.version}")
        elif args.command == "check":
            return preview.check()
        elif args.command == "apply-from-tray":
            preview.change("staged", tray_pid=args.tray_pid)
        else:
            print("Waiting for any running installed Crossglide process to exit.", flush=True)
            if args.command == "apply-on-exit":
                preview.apply_on_exit()
            elif args.command == "rollback":
                preview.rollback()
            else:
                preview.recover()
            print(f"Installed preview state: {preview.marker.read_text('ascii').strip()}")
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Windows preview {args.command} failed: {error}\n")


if __name__ == "__main__":
    sys.exit(main())
