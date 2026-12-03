"""Assemble the verified native handoffs and recheck the exact release download."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tomllib


def require(value, pattern, field):
    if not re.fullmatch(pattern, value):
        raise ValueError(f"Invalid {field}")
    return value


def source():
    commit = require(os.environ["GITHUB_SHA"], r"[0-9a-f]{40}", "release commit")
    if subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != commit:
        raise ValueError("Release checkout differs from the selected commit")
    with Path("Cargo.toml").open("rb") as cargo:
        version = tomllib.load(cargo)["workspace"]["package"]["version"]
    require(version, r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", "workspace version")
    if tuple(map(int, version.split("."))) < (0, 1, 5):
        raise ValueError("Native release requires version 0.1.5 or later")
    return version, commit


def manifest():
    version, commit = source()
    arch = require(os.environ["MAC_ARCH"], "arm64|x86_64", "Mac architecture")
    mode = require(os.environ["DISTRIBUTION"], "candidate|fixture", "distribution")
    targets = [("macos", arch, ("aarch64" if arch == "arm64" else arch) + "-apple-darwin", "zip", "MAC"),
               ("windows", "x86_64", "x86_64-pc-windows-msvc", "msi", "WINDOWS")]
    assets = []
    for platform, architecture, target, extension, prefix in targets:
        assets.append(dict(platform=platform, architecture=architecture, target=target,
                           file=f"Crossglide-{version}-{platform}-{architecture}.{extension}",
                           sha256=require(os.environ[prefix + "_SHA256"], r"[0-9a-f]{64}", "producer digest"),
                           artifact_id=require(os.environ[prefix + "_ID"], r"[1-9][0-9]*", "artifact ID")))
    return dict(version=version, commit=commit, repository=os.environ["GITHUB_REPOSITORY"],
                run_id=os.environ["GITHUB_RUN_ID"], run_attempt=os.environ["GITHUB_RUN_ATTEMPT"],
                distribution=mode, assets=assets)


def check_file(path, expected):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing regular release asset {path.name}")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"Release digest mismatch for {path.name}")


def verify(directory, record):
    metadata = directory / "updater-assets.json"
    expected = {metadata.name, *(asset["file"] for asset in record["assets"])}
    if {p.name for p in directory.iterdir()} != expected:
        raise ValueError("Unexpected release file set")
    if metadata.is_symlink() or json.loads(metadata.read_bytes()) != record:
        raise ValueError("Updater asset manifest differs from the verified handoffs")
    for asset in record["assets"]:
        check_file(directory / asset["file"], asset["sha256"])


def assemble(directory, record):
    directory.mkdir(parents=True, exist_ok=False)
    for asset in record["assets"]:
        path = Path("target") / ("download-" + asset["platform"]) / asset["file"]
        check_file(path, asset["sha256"])
        shutil.copyfile(path, directory / path.name)
    (directory / "updater-assets.json").write_text(json.dumps(record, indent=2) + "\n")
    verify(directory, record)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("version", "assemble", "verify"))
    parser.add_argument("directory", type=Path, nargs="?", default=Path("target/release-assets"))
    args = parser.parse_args()
    if args.command == "version":
        print(source()[0])
    elif args.command == "assemble":
        assemble(args.directory, manifest())
    else:
        verify(args.directory, manifest())
