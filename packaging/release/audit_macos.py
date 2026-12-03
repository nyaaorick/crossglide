"""Inspect the verified Mac ZIP and bind its distribution decision to this build."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib
import zipfile


ROOT = Path(__file__).resolve().parents[2]
CONTENTS = "Crossglide.app/Contents/"
RESOURCES = CONTENTS + "Resources/"
TARGETS = {"arm64": "aarch64-apple-darwin", "x86_64": "x86_64-apple-darwin"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def locked_packages(target):
    output = subprocess.check_output(
        ["cargo", "tree", "--color", "never", "--locked", "-p", "crossglide-ui", "--target", target,
         "-e", "normal", "--prefix", "none", "--format", "{p}|{l}"], cwd=ROOT, text=True)
    result = {}
    for line in output.splitlines():
        package, license_id = line.removesuffix(" (*)").split("|")
        package = package.split(" (")[0]
        if not license_id or result.setdefault(package, license_id) != license_id:
            raise ValueError(f"Unresolved license for {package}")
    return result


def audit(archive, packages):
    with zipfile.ZipFile(archive) as bundle:
        inventory = {}
        for entry in bundle.infolist():
            if entry.is_dir():
                continue
            if entry.filename in inventory:
                raise ValueError(f"Duplicate archive entry: {entry.filename}")
            with bundle.open(entry) as stream:
                inventory[entry.filename] = hashlib.file_digest(stream, "sha256").hexdigest()
        license_text = bundle.read(RESOURCES + "LICENSE")
        report = bundle.read(RESOURCES + "THIRD-PARTY.txt").decode()
        if license_text != (ROOT / "LICENSE").read_bytes():
            raise ValueError("Bundled Crossglide license differs from release source")
        for name in (CONTENTS + "MacOS/crossglide", CONTENTS + "_CodeSignature/CodeResources",
                     RESOURCES + "COPYRIGHT-library.html"):
            if name not in inventory:
                raise ValueError(f"Missing signed bundle component: {name}")
    headers = {tuple(line.split(" | ")[:2]) for line in report.splitlines() if " | " in line}
    lock = tomllib.loads((ROOT / "Cargo.lock").read_text())
    local = {f"{pkg['name']} v{pkg['version']}" for pkg in lock["package"] if "source" not in pkg}
    for package, license_id in packages.items():
        if package in local:
            if license_id != "0BSD":
                raise ValueError(f"Review required for changed workspace license: {package}")
            continue
        if (package, license_id) not in headers:
            raise ValueError(f"Missing bundled license declaration for {package}: {license_id}")
        if "MPL-2.0" in license_id:
            name, version = package.split(" v")
            url = f"https://static.crates.io/crates/{name}/{name}-{version}.crate"
            if f"Corresponding source for {package}: {url}" not in report.splitlines():
                raise ValueError(f"Missing corresponding source for {package}")
    return dict(cargo_lock_sha256=digest((ROOT / "Cargo.lock").read_bytes()),
                packages=packages, files=inventory)


def decision_record(archive, artifact_id):
    version = tomllib.loads((ROOT / "Cargo.toml").read_text())["workspace"]["package"]["version"]
    manifest = json.loads(archive.with_suffix(".json").read_bytes())
    target = TARGETS[manifest["architecture"]]
    expected = f"Crossglide-{version}-macos-{manifest['architecture']}.zip"
    if manifest.get("fixture") is not False or (archive.name, manifest["target"]) != (expected, target):
        raise ValueError("Candidate filename or target differs from the release checkout")
    commit = os.environ["GITHUB_SHA"]
    with archive.open("rb") as stream:
        sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
    if (manifest["commit"], manifest["version"], manifest["sha256"]) != (commit, version, sha256):
        raise ValueError("Candidate manifest differs from selected build")
    if not re.fullmatch(r"[1-9][0-9]*", artifact_id):
        raise ValueError("Expected a producer artifact ID")
    evidence = audit(archive, locked_packages(target))
    record = dict(repository=os.environ["GITHUB_REPOSITORY"], run_id=os.environ["GITHUB_RUN_ID"],
                  run_attempt=os.environ["GITHUB_RUN_ATTEMPT"], commit=commit, version=version,
                  target=target, file=archive.name, artifact_id=artifact_id, sha256=sha256,
                  audit_sha256=digest(json.dumps(evidence, sort_keys=True).encode()))
    return record, evidence


def require_approval(record, decision):
    for key, value in {**record, "decision": "approved"}.items():
        if decision.get(key) != value:
            raise ValueError(f"Mac distribution approval differs in {key}")
    if not isinstance(decision.get("evidence"), str) or not decision["evidence"].strip():
        raise ValueError("Mac distribution approval requires review evidence")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["inspect", "approve"])
    parser.add_argument("archive", type=Path)
    parser.add_argument("--artifact-id", required=True)
    parser.add_argument("--approval", type=Path)
    args = parser.parse_args()
    record, evidence = decision_record(args.archive, args.artifact_id)
    if args.command == "inspect":
        print(json.dumps(evidence, indent=2, sort_keys=True))
        print(json.dumps(dict(**record, decision="pending", evidence=""), indent=2))
    else:
        if not args.approval:
            parser.error("approve requires --approval")
        require_approval(record, json.loads(args.approval.read_bytes()))
        print(f"Mac distribution approved for artifact {args.artifact_id}, SHA-256 {record['sha256']}")


if __name__ == "__main__":
    main()
