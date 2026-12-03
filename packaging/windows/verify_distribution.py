"""Audit the signed MSI's installed payload against the checked-out release inputs."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from package import ROOT, write_notices

DRIVER_FILES = {"crossglide-touchpad." + ext for ext in ("dll", "inf", "cat", "cer")}
INSTALLED_FILES = {"LICENSE", "THIRD-PARTY.txt", "COPYRIGHT-library.html", "crossglide.exe"}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inventory(directory, expected):
    names = {path.name for path in directory.iterdir()}
    if names != expected:
        raise ValueError(f"Unexpected file inventory in {directory}: expected {expected}, got {names}")
    return {name: digest(directory / name) for name in sorted(names)}


def audit_payload(installed, driver, manifest, native, notices):
    # The MSI file table includes components outside INSTALLDIR and conditional files.
    if sorted(native["msi_files"]) != sorted(INSTALLED_FILES):
        raise ValueError(f"Unexpected MSI File table: {native['msi_files']}")
    files = inventory(installed, INSTALLED_FILES)
    for name in INSTALLED_FILES - {"crossglide.exe"}:
        if files[name] != digest(notices / name):
            raise ValueError(f"Installed notice differs from source: {name}")
    if files["crossglide.exe"] != manifest["exe_sha256"]:
        raise ValueError("Installed tray differs from the signed packaging input")
    drivers = inventory(driver, DRIVER_FILES)
    if drivers != inventory(ROOT / "drivers/touchpad/package", DRIVER_FILES):
        raise ValueError("Installed driver package differs from its embedded inputs")
    for name in ("crossglide.exe", "crossglide-touchpad.dll"):
        imports = native["pe_imports"][name]
        if not isinstance(imports, list) or not imports:
            raise ValueError(f"Missing PE import inventory for {name}")
    return dict(installed_files=files, embedded_driver=drivers, pe_imports=native["pe_imports"])


def audit(manifest_file, installed, driver, native):
    manifest = json.loads(manifest_file.read_bytes())
    with tempfile.TemporaryDirectory() as directory:
        expected = Path(directory)
        licenses = write_notices(expected)
        result = audit_payload(installed, driver, manifest, native, expected)
    result["cargo_packages"] = licenses
    result["rustc"] = subprocess.check_output(["rustc", "-vV"], encoding="utf-8").strip()
    result["cargo_lock_sha256"] = digest(ROOT / "Cargo.lock")
    if "GITHUB_RUN_ID" in os.environ:
        manifest.update(repository=os.environ["GITHUB_REPOSITORY"], run_id=os.environ["GITHUB_RUN_ID"],
                        run_attempt=os.environ["GITHUB_RUN_ATTEMPT"])
    manifest["audit"] = result
    manifest_file.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    manifest_file, installed, driver = map(Path, sys.argv[1:])
    audit(manifest_file, installed, driver, json.load(sys.stdin))
