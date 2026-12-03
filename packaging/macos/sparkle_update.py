"""Prepare a Sparkle enclosure and activate it at the installed Mac app path."""

import argparse
import fcntl
import platform
import plistlib
from pathlib import Path
import subprocess
import sys
import tempfile

# Import the reviewed modules before the transaction exchanges the bundles.
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import preview
import sparkle_feed


def info(app):
    with (app / "Contents/Info.plist").open("rb") as stream:
        return plistlib.load(stream)


def extract(archive, destination):
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        subprocess.run(["/usr/bin/ditto", "-x", "-k", archive, tmp], check=True)
        (Path(tmp) / "Crossglide.app").rename(destination)


class Update(preview.Transaction):
    def __init__(self, app, state, *, fixture):
        super().__init__(app, state)
        self.fixture = fixture

    def trust(self, app):
        settings = info(app)
        channel = "test" if self.fixture else "stable"
        if settings.get("CrossglideUpdateChannel") != channel:
            raise ValueError(f"Expected a {channel} channel installation")
        if settings.get("SURequireSignedFeed") is not True:
            raise ValueError("Expected a signed Sparkle feed")
        url = settings["SUFeedURL"]
        if not self.fixture and url != sparkle_feed.STABLE_FEED:
            raise ValueError("Unexpected stable feed URL")
        return url, settings["SUPublicEDKey"]

    def validate_channel(self, app, version):
        digest = preview.build.validate(app, version, require_adhoc=self.fixture)
        if not self.fixture:
            subprocess.run(["/usr/sbin/spctl", "--assess", "--type", "execute", app], check=True)
        return digest

    def validate_candidate(self, app, version):
        digest = self.validate_channel(app, version)
        if self.trust(app) != self.trust(self.app):
            raise ValueError("Replacement has different Sparkle trust settings")
        return digest

    def discover_and_prepare(self):
        current = info(self.app)["CFBundleShortVersionString"]
        self.validate_channel(self.app, current)
        url, key = self.trust(self.app)
        if self.version.exists():
            if current != self.current():
                raise ValueError("Installed app differs from the last committed version")
        else:
            preview.write(self.version, current)
        candidate = sparkle_feed.select(url, key, current, platform.machine(), fixture=self.fixture)
        if candidate is None:
            return 0

        def stage(destination):
            with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
                archive = Path(tmp) / "update.zip"
                sparkle_feed.download(candidate, key, archive, fixture=self.fixture)
                extract(archive, destination)

        self.prepare(candidate.version, stage)
        return 10


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare")
    commands.add_parser("apply-from-tray").add_argument("tray_pid", type=int)
    commands.add_parser("apply-on-exit")
    commands.add_parser("recover")
    args = parser.parse_args(argv)
    if platform.system() != "Darwin":
        raise ValueError("The installed updater requires macOS")
    support = Path.home().resolve() / "Library/Application Support"
    bundled = HERE == args.app.resolve() / "Contents/Resources/updater"
    if bundled:
        channel = info(args.app).get("CrossglideUpdateChannel")
        if channel not in ("test", "stable"):
            raise ValueError("The installed app requires a configured update channel")
        fixture = channel == "test"
        state = support / ("Crossglide Test Updates" if fixture else "Crossglide Updates")
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
    else:
        # P15 also supports a separately bootstrapped helper for manual recovery.
        state = HERE
        fixture = state == support / "Crossglide Test Updates"
        if not fixture and state != support / "Crossglide Updates":
            raise ValueError("Run the installed helper from the app or the channel's bootstrap directory")
    with (state / "mac-update.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        tx = Update(args.app, state, fixture=fixture)
        if args.command == "prepare":
            return tx.check()
        if args.command == "apply-from-tray":
            tx.apply_from_tray(args.tray_pid)
        elif args.command == "apply-on-exit":
            tx.apply()
        else:
            tx.recover()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Mac update failed: {error}")
