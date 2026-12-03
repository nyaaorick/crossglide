"""在仓库根目录运行，生成已签名的 Windows MSI 及校验文件。"""

import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
TARGET = "x86_64-pc-windows-msvc"
SOURCE = ROOT / "packaging/windows/Crossglide.wxs"
OUTPUT = ROOT / "target/package-windows"


def sign(path, thumbprint, timestamp):
    args = ["signtool", "sign", "/fd", "SHA256", "/sha1", thumbprint]
    if timestamp:
        args.extend(["/tr", timestamp, "/td", "SHA256"])
    subprocess.run([*args, path], check=True)
    subprocess.run(["signtool", "verify", "/pa", path], check=True)


def source_commit(root):
    # The personal preview verifier materializes its bare repository in a sibling directory.
    git = ["git", "-C", root]
    if not (root / ".git").exists():
        git.extend(["--git-dir", root.parent / "repository", "--work-tree", root])
    if subprocess.check_output([*git, "status", "--porcelain", "--untracked-files=normal"]):
        raise ValueError("Build the Windows package from a clean source checkout")
    return subprocess.check_output([*git, "rev-parse", "--verify", "HEAD^{commit}"],
                                   text=True).strip()


def cargo_metadata():
    metadata = json.loads(subprocess.check_output(
        ["cargo", "metadata", "--locked", "--no-deps", "--format-version", "1"]))
    version = next(p["version"] for p in metadata["packages"] if p["name"] == "crossglide-ui")
    if (not re.fullmatch(r"\d+\.\d+\.\d+", version)
            or any(int(n) > limit for n, limit in zip(version.split("."), [255, 255, 65535]))):
        raise SystemExit(f"版本超出 MSI ProductVersion 的范围：{version}")
    return version, Path(metadata["target_directory"])


def write_notices(stage):
    metadata = json.loads(subprocess.check_output(
        ["cargo", "metadata", "--locked", "--format-version", "1", "--filter-platform", TARGET]))
    # The Mac packager's notice collector accepts an explicit Cargo target and
    # includes reviewed supplements for crates that omit their upstream texts.
    collector = runpy.run_path(str(ROOT / "packaging/macos/package.py"))["notices"]
    collector(stage, metadata["packages"], TARGET)
    tree = subprocess.check_output(
        ["cargo", "tree", "--color", "never", "--locked", "--target", TARGET, "-p", "crossglide-ui",
         "-e", "normal", "--prefix", "none", "--format", "{p}"], encoding="utf-8")
    selected = {line.split(" (")[0] for line in tree.splitlines()}
    packages = {key: p for p in metadata["packages"]
                if (key := f"{p['name']} v{p['version']}") in selected}
    licenses = {key: p["license"] or p["license_file"] for key, p in packages.items()}
    if set(packages) != selected or not all(licenses.values()):
        raise ValueError("Incomplete locked Windows dependency license inventory")
    with (stage / "THIRD-PARTY.txt").open("a", encoding="utf-8") as report:
        for key, pkg in packages.items():
            if "MPL-2.0" in licenses[key]:
                name, version = pkg["name"], pkg["version"]
                print(f"Corresponding source for {key}: "
                      f"https://static.crates.io/crates/{name}/{name}-{version}.crate", file=report)
        print("\nThe tray embeds the Crossglide touchpad DLL, INF, catalog and public test "
              "certificate. The driver links the Microsoft WDK UMDF stub and MSVC runtime "
              "and includes the Windows precision touchpad sample certification-status blob. "
              "The driver installer requests permission to trust the test certificate locally.",
              file=report)
    return licenses


def build_tray(target_directory, *, stable=False):
    command = ["cargo", "build", "--release", "--locked", "--target", TARGET, "-p", "crossglide-ui"]
    if stable:
        command.extend(["--features", "stable-msi"])
    subprocess.run(command, check=True)
    return target_directory / TARGET / "release" / "crossglide.exe"


def build_msi(stage, msi, version):
    subprocess.run(["wix", "build", "-arch", "x64", "-d", f"Version={version}",
                    "-d", f"Stage={stage}", "-intermediateFolder", stage / "obj",
                    "-o", msi, SOURCE], check=True)


def package():
    os.chdir(ROOT)
    thumbprint = os.environ["CROSSGLIDE_SIGN_THUMBPRINT"]
    timestamp = os.environ.get("CROSSGLIDE_TIMESTAMP_URL")
    commit = source_commit(ROOT)
    version, target_directory = cargo_metadata()
    tray = build_tray(target_directory)
    stem = f"Crossglide-{version}-windows-x86_64"
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=OUTPUT) as directory:
        stage = Path(directory)
        write_notices(stage)
        exe = stage / "crossglide.exe"
        shutil.copy2(tray, exe)
        sign(exe, thumbprint, timestamp)
        exe_digest = hashlib.sha256(exe.read_bytes()).hexdigest()
        msi = stage / (stem + ".msi")
        build_msi(stage, msi, version)
        sign(msi, thumbprint, timestamp)
        digest = hashlib.sha256(msi.read_bytes()).hexdigest()
        checksum = stage / (msi.name + ".sha256")
        checksum.write_bytes(f"{digest}  {msi.name}\n".encode())
        upgrade_code = ET.parse(SOURCE).getroot().find("{*}Package").attrib["UpgradeCode"]
        manifest = stage / (stem + ".json")
        identity = dict(commit=commit, version=version, architecture="x86_64", target=TARGET,
                        upgrade_code=upgrade_code, file=msi.name, sha256=digest,
                        exe_sha256=exe_digest)
        manifest.write_text(json.dumps(identity, indent=2) + "\n", encoding="utf-8")
        for path in (msi, checksum, manifest):
            path.replace(OUTPUT / path.name)
    print(OUTPUT / msi.name)


if __name__ == "__main__":
    package()
