"""Select GitHub Actions jobs from a NUL-separated list of changed paths."""

import json
import os
import sys
import tomllib
from pathlib import Path

MAC = "macos-latest"
WINDOWS = "windows-latest"
PLATFORM_FILES = {
    "crates/touch/src/mac.rs": MAC,
    "crates/touch/src/install.rs": WINDOWS,
    "crates/touch/src/win.rs": WINDOWS,
}


def select(paths):
    packages = {
        manifest.parent.name: tomllib.loads(manifest.read_text(encoding="utf-8"))["package"]["name"]
        for manifest in Path("crates").glob("*/Cargo.toml")
    }
    selected = {MAC: set(), WINDOWS: set()}
    audit = False
    for path in paths:
        if path in {"Cargo.lock", "Cargo.toml", "deny.toml"} or path.endswith("/Cargo.toml"):
            audit = True

        if path in {"Cargo.toml", "rust-toolchain.toml", ".cargo/config", ".cargo/config.toml"}:
            for names in selected.values():
                names.update(packages.values())
        elif path.startswith("drivers/touchpad/"):
            selected[WINDOWS].add(packages["ui"])
        elif path.startswith("crates/"):
            # A removed crate can affect the remaining workspace.
            crate = path.split("/", 2)[1]
            names = [packages[crate]] if crate in packages else packages.values()
            platforms = (PLATFORM_FILES[path],) if path in PLATFORM_FILES else selected
            for platform in platforms:
                selected[platform].update(names)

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
    jobs = json.dumps(select(path for path in paths if path))
    print(jobs)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as stream:
            print(f"jobs={jobs}", file=stream)
