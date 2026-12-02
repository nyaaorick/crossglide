"""Select GitHub Actions jobs from a NUL-separated list of changed paths."""

import argparse
import json
import os
import re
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


def build_graph(directory, target, roots):
    graphs = []
    local = set()
    for root in roots:
        tree = subprocess.check_output([
            "cargo", "tree", "--locked", "--target", target, "-p", root,
            "--edges", "normal,build,features", "--format", "{p}|{f}",
        ], cwd=directory, text=True)
        prefix = str(directory.resolve()) + "/"
        for path in re.findall(r" \(([^\n]+?)\)\|", tree):
            if path.startswith(prefix):
                local.add(path[len(prefix):] + "/")
        graphs.append(tree.replace(prefix, "./"))
    return graphs, local


def package_changed(paths, base, head, target, roots, inputs):
    platform = WINDOWS if "-windows-" in target else MAC if target.endswith("-apple-darwin") else None
    paths = [p for p in paths
             if Path(p).suffix.lower() not in {".md", ".markdown", ".rst"}
             and PLATFORM_FILES.get(p, platform) == platform]
    if not paths:
        return False
    if any(p in {".cargo/config", ".cargo/config.toml", "rust-toolchain.toml",
                 "rust-toolchain", ".gitattributes", ".github/ci-scope.py"}
           or any(p == i or p.startswith(i.rstrip("/") + "/") for i in inputs)
           for p in paths):
        return True
    if "Cargo.toml" in paths:
        # 图比较覆盖依赖声明和成员变化；profile、继承版本等仍影响编译。
        import tomllib

        def settings(directory):
            data = tomllib.loads((directory / "Cargo.toml").read_text())
            for key in ("dependencies", "members", "exclude", "default-members"):
                data.get("workspace", {}).pop(key, None)
            return data

        if settings(base) != settings(head):
            return True
    before, old_dirs = build_graph(base, target, roots)
    after, new_dirs = build_graph(head, target, roots)
    directories = tuple(old_dirs | new_dirs)
    return before != after or any(p.startswith(directories) for p in paths)


if __name__ == "__main__":
    paths = list(filter(None, os.fsdecode(sys.stdin.buffer.read()).split("\0")))
    if sys.argv[1:]:
        parser = argparse.ArgumentParser()
        parser.add_argument("--base", type=Path, required=True)
        parser.add_argument("--target", required=True)
        parser.add_argument("--root", action="append", required=True)
        parser.add_argument("--input", action="append", default=[])
        args = parser.parse_args()
        key = "package"
        value = package_changed(paths, args.base, Path.cwd(), args.target, args.root, args.input)
    else:
        metadata = json.loads(subprocess.check_output(
            ["cargo", "metadata", "--offline", "--no-deps", "--format-version", "1"]
        ))
        key = "jobs"
        value = select(paths, metadata)
    result = json.dumps(value)
    print(result)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as stream:
            print(f"{key}={result}", file=stream)
