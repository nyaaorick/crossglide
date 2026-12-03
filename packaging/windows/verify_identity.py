"""Compare native product properties and installed bytes with the release inputs."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from package import TARGET, cargo_metadata


def verify(manifest, properties, *, commit, version, exe, msi):
    expected_manifest = {
        "commit": commit,
        "target": TARGET,
        "architecture": "x86_64",
        "version": version,
        "file": f"Crossglide-{version}-windows-x86_64.msi",
        "sha256": hashlib.sha256(msi.read_bytes()).hexdigest(),
        "exe_sha256": hashlib.sha256(exe.read_bytes()).hexdigest(),
    }
    check_fields(manifest, expected_manifest)
    verify_msi_properties(properties, version)
    verify_exe_properties(properties, version)


def check_fields(actual, expected):
    for key, value in expected.items():
        if actual.get(key) != value:
            raise ValueError(f"{key}: expected {value!r}, found {actual.get(key)!r}")


def verify_exe_properties(properties, version):
    check_fields(properties, {"exe_name": "Crossglide", "exe_version": version,
                              "exe_numeric_version": version + ".0"})


def verify_msi_properties(properties, version):
    check_fields(properties, {"msi_name": "Crossglide", "msi_version": version,
                              "tray_file_version": version + ".0"})


if __name__ == "__main__":
    manifest, msi, exe = map(Path, sys.argv[1:])
    properties = json.load(sys.stdin)
    version, _ = cargo_metadata()
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if os.environ.get("GITHUB_SHA", commit) != commit:
        raise ValueError(f"Checked-out commit {commit} differs from the selected workflow commit")
    verify(json.loads(manifest.read_text("utf-8")), properties, commit=commit, version=version,
           exe=exe, msi=msi)
    print(f"Verified installed EXE and MSI product properties for {commit}: {properties}")
