"""Select GitHub Actions jobs from a NUL-separated list of changed paths."""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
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
    # Cargo resolves proc macros and build dependencies for the machine running the selector.
    graphs = []
    local = {}
    packages = set()
    for root in roots:
        tree = subprocess.check_output([
            "cargo", "tree", "--locked", "--target", target, "-p", root,
            "--edges", "normal,build,features", "--format", "|{p}|{f}",
        ], cwd=directory, encoding="utf-8").replace(os.sep, "/")
        prefix = directory.as_posix() + "/"
        for name, description, features in re.findall(r"\|([\w-]+) v([^|\n]+)\|([^\s|]*)", tree):
            packages.add(name)
            _, separator, path = description.partition(" (" + prefix)
            if separator:
                local.setdefault(path.removesuffix(")") + "/", set()).add(features)
        graphs.append(tree.replace(prefix, "./"))
    return graphs, local, packages


def keep_release_profile(data, packages, directory, target, roots):
    release = data.pop("profile", {}).get("release", {})
    overrides = release.pop("package", {})
    for spec, settings in overrides.items():
        applicable = spec == "*" or spec in packages
        if not applicable and not re.fullmatch(r"[\w-]+", spec):
            # Let Cargo match version- or source-qualified package ID specifications.
            for root in roots:
                match = subprocess.run([
                    "cargo", "tree", "--locked", "--target", target, "-p", root,
                    "--edges", "normal,build", "--invert", spec, "--depth", "0",
                ], cwd=directory, capture_output=True, encoding="utf-8")
                if match.returncode and "did not match any packages" not in match.stderr:
                    match.check_returncode()
                if match.stdout.strip():
                    applicable = True
                    break
        if applicable:
            release.setdefault("package", {})[spec] = settings
    if release:
        data["profile"] = {"release": release}


def matching_cfg_tables(directory, target, predicates):
    # Ask Cargo to resolve the predicates using a dependency feature for each match.
    # The path-only probe needs neither a target SDK nor registry access.
    if not predicates:
        return set()
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        probe = Path(temp)
        (probe / "dep").mkdir()
        manifest = '[package]\nname="probe"\nversion="0.1.0"\n[workspace]\nresolver="2"\n[lib]\npath="lib.rs"\n'
        dep = '[package]\nname="matched"\nversion="0.1.0"\n[lib]\npath="lib.rs"\n[features]\n'
        for index, predicate in enumerate(predicates):
            manifest += f'[target.{json.dumps(predicate)}.dependencies]\n'
            manifest += f'matched = {{path="dep", features=["table{index}"]}}\n'
            dep += f'table{index} = []\n'
        (probe / "lib.rs").touch()
        (probe / "dep/lib.rs").touch()
        (probe / "Cargo.toml").write_text(manifest, encoding="utf-8")
        (probe / "dep/Cargo.toml").write_text(dep, encoding="utf-8")
        features = subprocess.check_output([
            "cargo", "tree", "--offline", "--manifest-path", str(probe / "Cargo.toml"),
            "--target", target, "--prefix", "none", "--format", "{f}",
        ], cwd=directory, text=True).strip().split(",")
    return {key for index, key in enumerate(predicates) if f"table{index}" in features}


def config_settings(directory, target, packages, roots):
    # Cargo prefers the extensionless file when both names exist.
    for name in (".cargo/config", ".cargo/config.toml"):
        path = directory / name
        if path.is_file():
            with path.open("rb") as stream:
                data = tomllib.load(stream)
            break
    else:
        return {}
    keep_release_profile(data, packages, directory, target, roots)
    targets = data.pop("target", {})
    predicates = [key for key in targets if key.startswith("cfg(")]
    applicable = matching_cfg_tables(directory, target, predicates) | {target}
    for key, settings in targets.items():
        if key in applicable:
            data.setdefault("target", {})[key] = settings
    return data


def manifest_settings(directory, path, target, packages, roots):
    # The tree covers dependencies and features. Compare the remaining manifest settings here.
    with (directory / path).open("rb") as stream:
        data = tomllib.load(stream)
    keep_release_profile(data, packages, directory, target, roots)
    for key in ("dependencies", "build-dependencies", "dev-dependencies", "target", "features"):
        data.pop(key, None)
    for key in ("dependencies", "members", "exclude", "default-members"):
        data.get("workspace", {}).pop(key, None)
    return data


def build_script_inputs(script, crate, edition, features):
    # rustc expands include! and module declarations without running the build script.
    # With dep-info on stdout each prerequisite has its own makefile rule.
    result = subprocess.run([
        "rustc", script, "--crate-name", "build_script_build", "--edition", edition,
        "--emit", "dep-info", "-o", "-",
        *(arg for feature in features.split(",") if feature
          for arg in ("--cfg", f'feature="{feature}"')),
    ], cwd=crate, capture_output=True, encoding="utf-8",
        env={**os.environ, "CARGO_MANIFEST_DIR": str(crate)})
    if result.returncode:
        # A script that needs its compiled build dependencies cannot be inspected cheaply.
        # Select the MSI when its external inputs cannot be ruled out.
        return None
    return {(crate / line[:-1].replace(r"\ ", " ")).resolve()
            for line in result.stdout.splitlines() if line.endswith(":")}


def registered_inputs(directory, target, local_dirs, compare_aliases, changed_sources):
    # cargo tree uses package names. Cargo metadata also records dependency aliases.
    command = ["cargo", "metadata", "--locked", "--format-version", "1", "--filter-platform", target]
    checkout = directory.resolve()
    directories = {checkout / d: features for d, features in local_dirs.items()}
    # Source-only changes usually need just the workspace target declarations.
    if not compare_aliases:
        metadata = json.loads(subprocess.check_output([*command, "--no-deps"], cwd=directory))
        workspace = {Path(p["manifest_path"]).parent for p in metadata["packages"]}
    if compare_aliases or directories.keys() - workspace:
        metadata = json.loads(subprocess.check_output(command, cwd=directory))
    local = {package["id"]: package["name"] for package in metadata["packages"]
             if Path(package["manifest_path"]).parent in directories}
    names = {package["id"]: package["name"] for package in metadata["packages"]}
    aliases = set()
    for node in (metadata["resolve"]["nodes"] if compare_aliases else ()):
        if node["id"] in local:
            for dep in node["deps"]:
                name = names[dep["pkg"]]
                if dep["name"] != name.replace("-", "_") and any(
                    kind["kind"] != "dev" for kind in dep["dep_kinds"]
                ):
                    aliases.add((local[node["id"]], dep["name"], name))
    for package in metadata["packages"]:
        if package["id"] not in local:
            continue
        crate = Path(package["manifest_path"]).parent
        for entry in package["targets"]:
            if {"test", "bench", "example"}.intersection(entry["kind"]):
                continue
            source = Path(entry["src_path"]).resolve()
            if source in changed_sources:
                return aliases, True
            if changed_sources and "custom-build" in entry["kind"]:
                for features in directories[crate]:
                    inputs = build_script_inputs(source, crate, entry["edition"], features)
                    if inputs is None or inputs & changed_sources:
                        return aliases, True
    return aliases, False


def package_changed(paths, base, head, target, roots, inputs):
    platform = WINDOWS if "-windows-" in target else MAC if target.endswith("-apple-darwin") else None
    paths = [p for p in paths
             if Path(p).suffix.lower() not in {".md", ".markdown", ".rst"}
             and PLATFORM_FILES.get(p, platform) == platform]
    if not paths:
        return False
    if any(p in {"rust-toolchain.toml",
                 "rust-toolchain", ".gitattributes", ".github/ci-scope.py"}
           or any(p == i or p.startswith(i.rstrip("/") + "/") for i in inputs)
           for p in paths):
        return True
    before, old_dirs, old_packages = build_graph(base, target, roots)
    after, new_dirs, new_packages = build_graph(head, target, roots)
    if before != after:
        return True
    if {".cargo/config", ".cargo/config.toml"}.intersection(paths):
        old_config = config_settings(base, target, old_packages, roots)
        if old_config != config_settings(head, target, new_packages, roots):
            return True
    directories = tuple(old_dirs.keys() | new_dirs.keys())
    manifests = {"Cargo.toml", *(d + "Cargo.toml" for d in directories)}
    for path in paths:
        if path in manifests:
            old_manifest = manifest_settings(base, path, target, old_packages, roots)
            if old_manifest != manifest_settings(head, path, target, new_packages, roots):
                return True
        elif path.startswith(directories):
            return True
    compare_aliases = bool(manifests.intersection(paths))
    sources = set(paths) - manifests - {"Cargo.lock", ".cargo/config", ".cargo/config.toml"}
    if not sources and not compare_aliases:
        return False
    old_aliases, old_changed = registered_inputs(
        base, target, old_dirs, compare_aliases, {base.resolve() / path for path in sources})
    new_aliases, new_changed = registered_inputs(
        head, target, new_dirs, compare_aliases, {head.resolve() / path for path in sources})
    return old_changed or new_changed or old_aliases != new_aliases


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
        value = package_changed(paths, args.base.resolve(), Path.cwd(), args.target, args.root, args.input)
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
