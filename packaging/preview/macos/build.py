"""Build the approved checkout and validate its locally packaged macOS app."""

import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import subprocess
import sys
import tempfile

import preview_source


BUNDLE_ID = "com.crossglide.tray"


def validate(app, expected_version, *, require_adhoc=False):
    """Return the code directory hash after verifying the sealed bundle."""
    preview_source.version_tuple(expected_version)
    if app.is_symlink() or not app.is_dir() or any(p.is_symlink() for p in app.rglob("*")):
        raise ValueError(f"Expected a self-contained app bundle at {app}")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", app], check=True)
    with (app / "Contents/Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    for key, value in {
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleExecutable": "crossglide",
        "CFBundlePackageType": "APPL",
        "CFBundleVersion": expected_version,
        "CFBundleShortVersionString": expected_version,
    }.items():
        if info.get(key) != value:
            raise ValueError(f"Expected {key}={value} in {app}")
    exe = app / "Contents/MacOS/crossglide"
    arch = subprocess.check_output(["/usr/bin/lipo", "-archs", exe], text=True).strip()
    if platform.system() != "Darwin" or arch != platform.machine():
        raise ValueError(f"Incompatible bundle architecture: {arch}")
    signature = subprocess.run(["/usr/bin/codesign", "-dvvv", app], check=True,
                               capture_output=True, text=True).stderr.splitlines()
    if f"Identifier={BUNDLE_ID}" not in signature:
        raise ValueError("Unexpected signing identifier")
    if require_adhoc and "Signature=adhoc" not in signature:
        raise ValueError("Expected a local ad-hoc signature")
    for line in signature:
        match = re.fullmatch(r"CDHash=([0-9a-f]{40})", line)
        if match:
            return match[1]
    raise ValueError("Missing code directory hash")


def build(version, destination):
    """Publish a complete, locally signed app at a fresh staging path."""
    if platform.system() != "Darwin":
        raise ValueError("Personal macOS previews must be built on a Mac")
    if os.path.lexists(destination):
        raise FileExistsError(destination)
    with preview_source.verified_source(version) as source:
        # package.py copies the executable after Cargo releases its build lock.
        # Keep other local builds from replacing it between those operations.
        env = dict(os.environ, CROSSGLIDE_SIGN_IDENTITY="-",
                   CARGO_TARGET_DIR=str(source.checkout.parent / "cargo-target"))
        env.pop("CROSSGLIDE_NOTARY_PROFILE", None)
        subprocess.run([sys.executable, "-I", "packaging/macos/package.py"],
                       check=True, cwd=source.checkout, env=env)
        output = source.checkout / "target/package-macos"
        arch = platform.machine()
        stem = f"Crossglide-{source.version}-macos-{arch}"
        manifest = json.loads((output / (stem + ".json")).read_bytes())
        archive = output / (stem + ".zip")
        with archive.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        for key, value in {
            "version": source.version,
            "architecture": arch,
            "target": source.target,
            "bundle_id": BUNDLE_ID,
            "file": archive.name,
            "sha256": digest,
        }.items():
            if manifest.get(key) != value:
                raise ValueError(f"Release manifest does not match {key}")

        with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
            subprocess.run(["/usr/bin/ditto", "-x", "-k", archive, tmp], check=True)
            app = Path(tmp) / "Crossglide.app"
            validate(app, source.version, require_adhoc=True)
            app.rename(destination)
        return source.commit
