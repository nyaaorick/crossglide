"""Select GitHub Actions jobs from a NUL-separated list of changed paths."""

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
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
    # Cargo 按当前宿主解析过程宏和构建依赖；调用方须在打包宿主运行。
    graphs = []
    local = set()
    for root in roots:
        tree = subprocess.check_output([
            "cargo", "tree", "--locked", "--target", target, "-p", root,
            "--edges", "normal,build,features", "--format", "{p}|{f}",
        ], cwd=directory, encoding="utf-8").replace(os.sep, "/")
        prefix = directory.resolve().as_posix() + "/"
        for path in re.findall(r" \(([^\n]+?)\)\|", tree):
            if path.startswith(prefix):
                local.add(path[len(prefix):] + "/")
        graphs.append(tree.replace(prefix, "./"))
    return graphs, local


def manifest_settings(path):
    # Cargo 图记录解析后的依赖和 feature；edition、构建脚本、bin 等另行比较。
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    for key in ("dependencies", "build-dependencies", "dev-dependencies", "target", "features"):
        data.pop(key, None)
    for key in ("dependencies", "members", "exclude", "default-members"):
        data.get("workspace", {}).pop(key, None)
    return data


def dependency_aliases(directory, target, local_dirs):
    # cargo tree 打印包名，编译时传给 --extern 的依赖别名要从解析结果读取。
    metadata = json.loads(subprocess.check_output([
        "cargo", "metadata", "--locked", "--format-version", "1", "--filter-platform", target,
    ], cwd=directory))
    directories = {directory.resolve() / d for d in local_dirs}
    local = {package["id"]: package["name"] for package in metadata["packages"]
             if Path(package["manifest_path"]).parent in directories}
    names = {package["id"]: package["name"] for package in metadata["packages"]}
    aliases = set()
    for node in metadata["resolve"]["nodes"]:
        if node["id"] in local:
            for dep in node["deps"]:
                name = names[dep["pkg"]]
                if dep["name"] != name.replace("-", "_") and any(
                    kind["kind"] != "dev" for kind in dep["dep_kinds"]
                ):
                    aliases.add((local[node["id"]], dep["name"], name))
    return aliases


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
    before, old_dirs = build_graph(base, target, roots)
    after, new_dirs = build_graph(head, target, roots)
    if before != after:
        return True
    directories = tuple(old_dirs | new_dirs)
    manifests = {"Cargo.toml", *(d + "Cargo.toml" for d in directories)}
    for path in paths:
        if path in manifests:
            if manifest_settings(base / path) != manifest_settings(head / path):
                return True
        elif path.startswith(directories):
            return True
    if manifests.intersection(paths):
        # workspace 清单也可以为成员提供继承的依赖别名。
        return dependency_aliases(base, target, old_dirs) != dependency_aliases(head, target, new_dirs)
    return False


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
