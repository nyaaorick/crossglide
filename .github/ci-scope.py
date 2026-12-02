"""Select GitHub Actions jobs from a NUL-separated list of changed paths."""

import json
import os
import subprocess
import sys
from pathlib import Path

MAC = "macos-latest"
WINDOWS = "windows-latest"
PLATFORM_FILES = {
    "crates/agent/src/touch/mac.rs": MAC,
    "crates/agent/src/touch/pc.rs": WINDOWS,
    "crates/touch/src/mac.rs": MAC,
    "crates/touch/src/install.rs": WINDOWS,
    "crates/touch/src/win.rs": WINDOWS,
}


def select(paths, metadata):
    packages = {
        Path(package["manifest_path"]).parent: package["name"]
        for package in metadata["packages"]
    }
    dependents = {name: set() for name in packages.values()}
    for package in metadata["packages"]:
        for dependency in package["dependencies"]:
            if "path" in dependency:
                name = packages.get(Path(dependency["path"]))
                if name:
                    dependents[name].add(package["name"])

    selected = {MAC: set(), WINDOWS: set()}
    audit = False
    for path in paths:
        if Path(path).suffix.lower() in {".md", ".markdown", ".rst"}:
            continue
        if path in {"Cargo.lock", "Cargo.toml"} or path.endswith("/Cargo.toml"):
            audit = True

        if path in {"Cargo.toml", "rust-toolchain.toml", ".cargo/config", ".cargo/config.toml"}:
            for names in selected.values():
                names.update(packages.values())
        elif path.startswith("drivers/touchpad/"):
            selected[WINDOWS].add(packages[Path.cwd() / "crates/ui"])
        elif path.startswith("crates/"):
            # 已删除的 crate 可能影响其余 workspace 成员。
            crate = packages.get(Path.cwd() / "crates" / path.split("/", 2)[1])
            names = [crate] if crate else packages.values()
            platforms = (PLATFORM_FILES[path],) if path in PLATFORM_FILES else selected
            for platform in platforms:
                selected[platform].update(names)

    for names in selected.values():
        pending = list(names)
        while pending:
            callers = dependents[pending.pop()] - names
            names.update(callers)
            pending.extend(callers)

    return [
        {
            "os": platform,
            "packages": " ".join(f"-p {name}" for name in sorted(names)),
            "audit": audit and platform == MAC,
        }
        for platform, names in selected.items()
        if names or (audit and platform == MAC)
    ]


if __name__ == "__main__":
    paths = os.fsdecode(sys.stdin.buffer.read()).split("\0")
    metadata = json.loads(subprocess.check_output(
        ["cargo", "metadata", "--offline", "--no-deps", "--format-version", "1"]
    ))
    jobs = json.dumps(select(filter(None, paths), metadata))
    print(jobs)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as stream:
            print(f"jobs={jobs}", file=stream)
