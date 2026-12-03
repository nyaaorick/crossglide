"""Recover the Mac producer's accepted ZIP on an independent runner."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import tempfile
import zipfile

from package import BUNDLE_ID, output
from verify import verify


def recover(directory, version, sha256, arch, commit, fixture):
    targets = {"arm64": "aarch64-apple-darwin", "x86_64": "x86_64-apple-darwin"}
    if arch not in targets or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Unexpected release version or Mac architecture")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("Invalid producer ZIP digest")
    if not os.environ.get("PACKAGE_KEY"):
        raise ValueError("Handoff requires PACKAGE_KEY")
    manifests = list(directory.glob("*.json"))
    if len(manifests) != 1:
        raise ValueError("Expected one Mac artifact manifest")
    manifest = json.loads(manifests[0].read_text())
    # Compare the producer's receipt before trusting a downloaded path or sidecar.
    if manifest.get("sha256") != sha256:
        raise ValueError("ZIP digest mismatch with producer")
    archive = directory / f"Crossglide-{version}-macos-{arch}.zip"
    expected = dict(version=version, architecture=arch, target=targets[arch],
                    commit=commit, bundle_id=BUNDLE_ID, file=archive.name)
    if manifest.get("fixture") is not fixture or any(manifest.get(k) != v for k, v in expected.items()):
        raise ValueError("Mac manifest differs from the requested release build")
    checksum = directory / (archive.name + ".sha256")
    encrypted = directory / (archive.name + ".enc")
    if set(directory.iterdir()) != {archive.with_suffix(".json"), checksum, encrypted}:
        raise ValueError("Unexpected Mac handoff contents")
    if checksum.read_text() != f"{sha256}  {archive.name}\n":
        raise ValueError("ZIP checksum differs from producer")
    with tempfile.NamedTemporaryFile(dir=directory) as recovered:
        result = subprocess.run(["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2",
                                 "-pass", "env:PACKAGE_KEY", "-in", encrypted],
                                stdout=recovered, stderr=subprocess.DEVNULL)
        recovered.flush()
        if result.returncode or not zipfile.is_zipfile(recovered.name):
            raise ValueError("Unable to recover encrypted ZIP with the caller key")
        recovered.seek(0)
        if hashlib.sha256(recovered.read()).hexdigest() != sha256:
            raise ValueError("Recovered ZIP digest mismatch with producer")
        # Rename only after authenticating the entire plaintext.
        os.link(recovered.name, archive)
    return archive


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--fixture", action="store_true")
    parser.add_argument("--production", action="store_true")
    args = parser.parse_args()
    directory = args.directory.resolve()
    recover(directory, args.version, args.sha256, platform.machine(),
            output("git", "rev-parse", "HEAD"), args.fixture)
    verify(directory, args.fixture, args.production)


if __name__ == "__main__":
    main()
