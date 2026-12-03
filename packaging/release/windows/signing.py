"""Verify each immutable signing input and the response from its waiting SignPath action."""

import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from uuid import UUID

import gate


def setting(name):
    value = os.environ.get(name, "")
    if not value.strip() or not value.isprintable():
        raise ValueError(f"Missing or invalid {name}")
    return value


def request_id(kind):
    return str(UUID(setting(f"{kind.upper()}_REQUEST_ID")))


def only_file(path):
    if set(path.parent.iterdir()) != {path}:
        raise ValueError(f"Expected exactly {path.name} in {path.parent}")
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"Expected a regular artifact file at {path}")
    return path


def request(kind, unsigned):
    identity = gate.identity()
    repository = "nyaaorick/crossglide"
    ref = "refs/heads/main"
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=gate.ROOT, text=True).strip()
    if (identity["repository"] != repository or os.environ["GITHUB_REF"] != ref or
            os.environ["GITHUB_EVENT_NAME"] != "workflow_dispatch" or
            os.environ["GITHUB_REF_PROTECTED"] != "true" or
            os.environ["GITHUB_WORKFLOW_REF"] != f"{repository}/.github/workflows/signpath-windows.yml@{ref}" or
            identity["commit"] != head or setting("APPROVED_COMMIT") != head):
        raise ValueError("Release source differs from the protected dispatch and reviewed commit")
    publisher = setting("SIGNPATH_PUBLISHER")
    if setting("BUILD_PUBLISHER") != publisher:
        raise ValueError("Installed updater publisher differs from the protected signing policy")
    artifact = kind.upper()
    digest = gate.digest(only_file(unsigned))
    if digest != setting(f"{artifact}_SHA256"):
        raise ValueError(f"The {artifact} bytes differ from the producing step")
    return dict(identity, file=unsigned.name,
                artifact_id=gate.checked(setting(f"{artifact}_ARTIFACT_ID"), r"[1-9][0-9]*", "artifact ID"),
                sha256=digest, organization=setting("SIGNPATH_ORGANIZATION_ID"),
                project=setting("SIGNPATH_PROJECT"), policy=setting("SIGNPATH_POLICY"),
                artifact_configuration=setting(f"SIGNPATH_{artifact}_CONFIGURATION"),
                publisher=publisher)


def save(path, record):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(record, stream)


def match(path, record):
    if json.loads(path.read_bytes()) != record:
        raise ValueError(f"Signing inputs changed since {path.name} was recorded")


def run(phase, root, native):
    exe = root / "build/crossglide.exe"
    signed_exe = root / "signed-exe/crossglide.exe"
    msi = root / "package/Crossglide.msi"
    signed_msi = root / "signed-msi/Crossglide.msi"
    exe_record = request("exe", exe)
    exe_request = root / "exe-request.json"
    package_record = root / "package.json"

    if phase == "prepare-exe":
        if signed_exe.parent.exists():
            raise ValueError("EXE signing output already exists")
        save(exe_request, exe_record)
        return exe_record

    match(exe_request, exe_record)
    receipt = dict(exe_request_id=request_id("exe"), exe_artifact_id=exe_record["artifact_id"],
                   exe_input_sha256=exe_record["sha256"], exe_sha256=gate.digest(only_file(signed_exe)))
    if phase == "accept-exe":
        if msi.parent.exists():
            raise ValueError("Packaging output already exists")
        native("verify-exe", signed_exe, exe)
        native("package", signed_exe, msi)
        package = dict(receipt, sha256=gate.digest(only_file(msi)))
        save(package_record, package)
        return package

    record = request("msi", msi)
    match(package_record, dict(receipt, sha256=record["sha256"]))
    if record["artifact_id"] == receipt["exe_artifact_id"]:
        raise ValueError("Expected separate EXE and MSI artifacts")
    record.update(receipt)
    msi_request = root / "msi-request.json"
    if phase == "prepare-msi":
        if signed_msi.parent.exists():
            raise ValueError("MSI signing output already exists")
        save(msi_request, record)
        return record
    if phase != "accept-msi":
        raise ValueError(f"Unknown signing phase {phase}")
    match(msi_request, record)
    msi_request_id = request_id("msi")
    if msi_request_id == receipt["exe_request_id"]:
        raise ValueError("Expected separate EXE and MSI approvals")
    native("verify-msi", only_file(signed_msi), signed_exe, msi)
    return dict(record, msi_request_id=msi_request_id, msi_input_sha256=record["sha256"],
                sha256=gate.digest(signed_msi))


def windows(command, *paths):
    subprocess.run([sys.executable, "-B", gate.ROOT / "packaging/windows/signpath.py",
                    command, *paths], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare-exe", "accept-exe", "prepare-msi", "accept-msi"))
    args = parser.parse_args()
    record = run(args.phase, gate.ROOT / "target/signpath", windows)
    print(json.dumps(record, indent=2))
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        print(f"### {args.phase}", "```json", json.dumps(record, indent=2), "```", sep="\n", file=summary)
    if args.phase == "accept-exe":
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(f"sha256={record['sha256']}", file=output)
