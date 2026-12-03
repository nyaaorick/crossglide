"""Select exact upload paths and verify the immutable Windows artifact handoff."""

import argparse
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tomllib


ROOT = Path(__file__).resolve().parents[3]
TARGET = "x86_64-pc-windows-msvc"

# Redistribution of these exact, inert fixture bytes is expressly authorized.
FIXTURE = (b"Crossglide artifact handoff test fixture\n"
           b"Permission to copy and distribute these fixture bytes is hereby granted.\n")


def checked(value, pattern, description):
    if not re.fullmatch(pattern, value):
        raise ValueError(f"Invalid {description}")
    return value


def identity():
    with (ROOT / "Cargo.toml").open("rb") as cargo:
        version = tomllib.load(cargo)["workspace"]["package"]["version"]
    checked(version, r"[0-9]+\.[0-9]+\.[0-9]+", "workspace version")
    return dict(repository=os.environ["GITHUB_REPOSITORY"],
                commit=checked(os.environ["GITHUB_SHA"], r"[a-f0-9]{40}", "commit"),
                version=version, target=TARGET, file=f"Crossglide-{version}-windows-x86_64.msi",
                run_id=checked(os.environ["GITHUB_RUN_ID"], r"[1-9][0-9]*", "run ID"),
                run_attempt=checked(os.environ["GITHUB_RUN_ATTEMPT"], r"[1-9][0-9]*", "run attempt"))


def paths(stage, record):
    msi = stage / record["file"]
    return msi, msi.with_suffix(".json"), stage / (msi.name + ".sha256")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def make_fixture(stage, record):
    stage.mkdir(parents=True, exist_ok=True)
    if any(stage.iterdir()):
        raise ValueError("Fixture staging requires an empty directory")
    msi, manifest, checksum = paths(stage, record)
    msi.write_bytes(FIXTURE)
    sha256 = hashlib.sha256(FIXTURE).hexdigest()
    data = dict(**record, fixture=True, architecture="x86_64", sha256=sha256)
    manifest.write_bytes((json.dumps(data, indent=2) + "\n").encode())
    checksum.write_bytes(f"{sha256}  {msi.name}\n".encode())


def require_fields(actual, expected, description):
    if not isinstance(actual, dict):
        raise ValueError(f"Invalid {description}")
    for key, value in expected.items():
        if actual.get(key) != value:
            raise ValueError(f"{description} differs in {key}")


def read_record(stage, mode):
    record = identity()
    msi, manifest, checksum = paths(stage, record)
    for path in (msi, manifest, checksum):
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(f"Expected a regular file: {path}")
    record.update(sha256=digest(msi), manifest_sha256=digest(manifest))
    data = json.loads(manifest.read_bytes())
    identity_fields = ("repository", "commit", "version", "target", "file", "run_id", "run_attempt", "sha256")
    require_fields(data, {key: record[key] for key in identity_fields}, "Package manifest")
    require_fields(data, {"architecture": "x86_64"}, "Package manifest")
    if checksum.read_bytes() != f"{record['sha256']}  {msi.name}\n".encode():
        raise ValueError("Checksum sidecar differs from the MSI")
    if mode == "fixture":
        sha256 = hashlib.sha256(FIXTURE).hexdigest()
        expected = {k: v for k, v in record.items() if k != "manifest_sha256"}
        expected.update(fixture=True, architecture="x86_64", sha256=sha256)
        if data != expected or record["sha256"] != sha256:
            raise ValueError("Only the explicitly redistributable fixture may use fixture approval")
    if mode == "candidate":
        audit = data.get("audit", {})
        for key in ("installed_files", "embedded_driver", "cargo_packages", "pe_imports",
                    "rustc", "cargo_lock_sha256"):
            if not audit.get(key):
                raise ValueError(f"Installed Windows audit is missing {key}")
    return record


def approve(record, mode):
    if mode == "candidate":
        approval = os.environ.get("DISTRIBUTION_APPROVAL")
        if not approval:
            raise ValueError("Missing distribution approval")
        decision = json.loads(approval)
        require_fields(decision, dict(record, decision="approved"), "Distribution approval")
        evidence = decision.get("evidence")
        if not isinstance(evidence, str) or not evidence.strip():
            raise ValueError("Distribution approval is missing review evidence")


def select_paths(stage, record, mode, patterns):
    # Expand once. The action consumes these exact literal paths without reusing a glob.
    entries = list(stage.iterdir())
    selected = set()
    for pattern in patterns.splitlines():
        checked(pattern, r"[a-zA-Z0-9.*_-]+", "upload basename pattern")
        selected.update(p for p in entries if fnmatch.fnmatchcase(p.name, pattern))
    msi, manifest, checksum = paths(stage, record)
    expected = {manifest, checksum} if mode == "metadata" else {msi, manifest, checksum}
    if selected != expected:
        raise ValueError(f"Unexpected upload selection: extra {sorted(p.name for p in selected - expected)}, "
                         f"missing {sorted(p.name for p in expected - selected)}")
    return sorted(expected)


def emit(record, selected):
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as stream:
            for key in ("sha256", "manifest_sha256", "version", "file"):
                print(f"{key}={record[key]}", file=stream)
            print("paths<<END_PATHS", *[p.as_posix() for p in selected], "END_PATHS",
                  sep="\n", file=stream)
    result = dict(record, paths=[p.as_posix() for p in selected])
    print(json.dumps(result, sort_keys=True))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as stream:
            print("```json", json.dumps(result, indent=2), "```", sep="\n", file=stream)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("fixture", "inspect", "select", "verify"))
    parser.add_argument("--stage", required=True, type=Path)
    parser.add_argument("--mode", required=True, choices=("metadata", "candidate", "fixture"))
    args = parser.parse_args()
    stage = args.stage.resolve()
    # Brackets and wildcards have meaning to @actions/glob even in an absolute path.
    if any(c in stage.as_posix() for c in "\r\n*?[]{}!"):
        raise ValueError("Staging path contains upload pattern syntax")
    if args.command == "fixture":
        if args.mode != "fixture":
            raise ValueError("Fixture generation requires fixture mode")
        make_fixture(stage, identity())
        return
    record = read_record(stage, args.mode)
    if args.command == "inspect":
        emit(dict(record, decision="pending"), [])
        return
    approve(record, args.mode)
    if args.command == "select":
        selected = select_paths(stage, record, args.mode, os.environ["UPLOAD_PATTERNS"])
    else:
        if args.mode == "metadata":
            raise ValueError("Downstream handoff requires an approved package")
        for key in ("sha256", "manifest_sha256"):
            if record[key] != os.environ[f"PRODUCER_{key.upper()}"]:
                raise ValueError(f"Downloaded {key} differs from the producing job")
        record["artifact_id"] = checked(os.environ["ARTIFACT_ID"], r"[1-9][0-9]*", "artifact ID")
        selected = select_paths(stage, record, args.mode, "*")
    record["decision"] = {"metadata": "metadata-only", "fixture": "fixture-approved",
                          "candidate": "approved"}[args.mode]
    emit(record, selected)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError) as error:
        raise SystemExit(str(error)) from error
