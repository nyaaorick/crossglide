#!/usr/bin/env python3
"""在 macOS 上生成保留签名的 Crossglide 测试产物。"""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "target/package-macos"
BUNDLE_ID = "com.crossglide.tray"
SUPPLEMENTS = Path(__file__).resolve().parent / "notices"

# Some published crate archives omit their repository's license files. Review the
# supplemental text again when a package version changes.
SUPPLEMENTAL_LICENSES = {
    "dtor v0.0.6": "dtor-LICENSE-MIT",
    "dtor-proc-macro v0.0.5": "dtor-LICENSE-MIT",
    "lyon v1.0.19": "lyon-LICENSE-MIT",
    "lyon_algorithms v1.0.22": "lyon-LICENSE-MIT",
    "lyon_geom v1.0.20": "lyon-LICENSE-MIT",
    "lyon_path v1.0.19": "lyon-LICENSE-MIT",
    "lyon_tessellation v1.0.23": "lyon-LICENSE-MIT",
    "pathfinder_geometry v0.5.1": "pathfinder-LICENSE-MIT",
    "pathfinder_simd v0.5.7": "pathfinder-LICENSE-MIT",
    "profiling v1.0.18": "profiling-LICENSE-MIT",
    "profiling-procmacros v1.0.18": "profiling-LICENSE-MIT",
    "stacksafe v0.1.4": "stacksafe-LICENSE",
    "stacksafe-macro v0.1.4": "stacksafe-LICENSE",
    "svg_fmt v0.4.5": "svg_fmt-LICENSE",
    "taffy v0.9.0": "taffy-LICENSE.md",
    "zune-inflate v0.2.54": "zune-inflate-LICENSE-ZLIB",
}

# These releases specify MIT in Cargo.toml and credit their authors there.
MIT_FROM_MANIFEST = {
    "block v0.1.6", "convert_case v0.4.0", "leak v0.1.2", "leaky-cow v0.1.1",
    "malloc_buf v0.0.6", "seahash v4.1.0",
}


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def source_commit(root):
    if (root / ".git").exists():
        return output("git", "-C", root, "rev-parse", "--verify", "HEAD^{commit}")
    # Personal preview checkouts share their verified, detached HEAD with a sibling bare repository.
    repository = root.parent / "repository"
    if repository.is_dir():
        return output("git", "--git-dir", repository, "rev-parse", "--verify", "HEAD^{commit}")
    return None


def notices(resources, packages, target):
    tree = output("cargo", "tree", "--color", "never", "--locked", "--target", target, "-p", "crossglide-ui",
                  "-e", "normal", "--prefix", "none", "--format", "{p}")
    linked = {line.split(" (")[0] for line in tree.splitlines()}
    sysroot = Path(output("rustc", "--print", "sysroot"))
    shutil.copyfile(sysroot / "share/doc/rust/COPYRIGHT-library.html",
                    resources / "COPYRIGHT-library.html")
    shutil.copyfile(ROOT / "LICENSE", resources / "LICENSE")
    with (resources / "THIRD-PARTY.txt").open("w", encoding="utf-8") as report:
        for pkg in packages:
            name = f"{pkg['name']} v{pkg['version']}"
            if not pkg["source"] or name not in linked:
                continue
            print(name, pkg["license"] or pkg["license_file"], pkg["repository"] or "",
                  sep=" | ", file=report)
            if target.endswith("-apple-darwin") and "MPL-2.0" in (pkg["license"] or ""):
                source = f"https://static.crates.io/crates/{pkg['name']}/{pkg['name']}-{pkg['version']}.crate"
                print(f"Corresponding source for {name}: {source}", file=report)
            directory = Path(pkg["manifest_path"]).parent
            files = sorted(p for p in directory.rglob("*") if p.is_file()
                           and p.name.lower().startswith(("license", "licence", "notice",
                                                          "copying", "copyright")))
            if not files:
                mit = (SUPPLEMENTS / "dasp-LICENSE-MIT").read_text()
                if name in SUPPLEMENTAL_LICENSES:
                    print((SUPPLEMENTS / SUPPLEMENTAL_LICENSES[name]).read_text(), file=report)
                elif pkg["name"] == "dasp_sample":
                    print(mit, file=report)
                elif (pkg["repository"] == "https://github.com/madsmtm/objc2"
                      or pkg["name"] == "realfft" or name in MIT_FROM_MANIFEST):
                    if pkg["repository"] == "https://github.com/madsmtm/objc2":
                        print((SUPPLEMENTS / "objc2-LICENSE.md").read_text(), file=report)
                    print("Authors: " + ", ".join(pkg["authors"]), file=report)
                    print(mit[mit.index("Permission is hereby granted"):], file=report)
                else:
                    raise SystemExit(f"{name} 缺少许可声明，请核对上游文件")
            for path in files:
                print(f"\n[{path.relative_to(directory)}]", file=report)
                print(path.read_text(encoding="utf-8", errors="replace"), file=report)
            print(file=report)


FIXTURE_NOTICE = "The Crossglide handoff fixture links only the macOS system runtime.\n"


def update_metadata(public_key, test_feed=None):
    """Seal the channel and its verification key into the bundle before signing."""
    if public_key is None and test_feed is None:
        return {}
    if not public_key or len(base64.b64decode(public_key, validate=True)) != 32:
        raise ValueError("Supply a base64-encoded Ed25519 public key")
    from sparkle_feed import STABLE_FEED
    return {
        "SUPublicEDKey": public_key,
        "SUFeedURL": test_feed.resolve().as_uri() if test_feed else STABLE_FEED,
        "SURequireSignedFeed": True,
        "CrossglideUpdateChannel": "test" if test_feed else "stable",
    }


def bundle_updater(resources):
    # The bundle signature seals the helper imports beside the entry point.
    updater = resources / "updater"
    updater.mkdir()
    for source in ("macos/sparkle_update.py", "macos/sparkle_feed.py", "preview/macos/preview.py",
                   "preview/macos/build.py", "preview/trust/preview_source.py"):
        shutil.copyfile(ROOT / "packaging" / source, updater / Path(source).name)


def package(fixture=False, destination=OUTPUT, fixture_version=None, *, public_key=None, test_feed=None):
    update = update_metadata(public_key, test_feed)
    identity = os.environ.get("CROSSGLIDE_SIGN_IDENTITY", "-")
    if update:
        if test_feed and identity != "-":
            raise ValueError("Test feeds require ad-hoc package signing")
        if not test_feed and (fixture or identity == "-" or not os.environ.get("CROSSGLIDE_NOTARY_PROFILE")):
            raise ValueError("Stable feeds require a Developer ID and notarized release package")
    os.chdir(ROOT)
    target = next(line.split()[1] for line in output("rustc", "-vV").splitlines()
                  if line.startswith("host:"))
    if not target.endswith("-apple-darwin"):
        raise SystemExit("请在 macOS 构建机执行")
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination) as stage:
        stage = Path(stage)
        if fixture:
            workspace = json.loads(output("cargo", "metadata", "--locked", "--no-deps",
                                          "--format-version", "1"))
            version = fixture_version or next(p["version"] for p in workspace["packages"]
                                              if p["name"] == "crossglide-ui")
            binary = stage / "fixture"
            subprocess.run(["xcrun", "clang", str(Path(__file__).with_name("fixture.c")),
                            "-o", binary], check=True)
        else:
            metadata = json.loads(output("cargo", "metadata", "--locked", "--format-version", "1",
                                         "--filter-platform", target))
            version = next(p["version"] for p in metadata["packages"] if p["name"] == "crossglide-ui")
            subprocess.run(["cargo", "build", "--release", "--locked", "--target", target,
                            "-p", "crossglide-ui"], check=True)
            binary = Path(metadata["target_directory"]) / target / "release/crossglide"
        arch = output("lipo", "-archs", binary)
        for line in output("otool", "-L", binary).splitlines()[1:]:
            if not line.strip().startswith(("/System/Library/", "/usr/lib/")):
                raise SystemExit(f"Unexpected non-system dynamic dependency: {line}")
        stem = f"Crossglide-{version}-macos-{arch}"
        app = stage / "Crossglide.app"
        contents = app / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        resources = contents / "Resources"
        resources.mkdir()
        shutil.copy2(binary, contents / "MacOS/crossglide")
        with (contents / "Info.plist").open("wb") as plist:
            plistlib.dump(dict(CFBundleIdentifier=BUNDLE_ID, CFBundleExecutable="crossglide",
                               CFBundleName="Crossglide", CFBundlePackageType="APPL",
                               CFBundleShortVersionString=version, CFBundleVersion=version,
                               LSUIElement=True, NSLocalNetworkUsageDescription="连接局域网中的配对设备。",
                               **update), plist)
        if update:
            bundle_updater(resources)
        if fixture:
            shutil.copyfile(ROOT / "LICENSE", resources / "LICENSE")
            (resources / "THIRD-PARTY.txt").write_text(FIXTURE_NOTICE)
        else:
            notices(resources, metadata["packages"], target)
        signing = ["codesign", "--force", "--options", "runtime", "--sign", identity]
        if identity != "-":
            signing.append("--timestamp")
        subprocess.run([*signing, app], check=True)
        archive = stage / (stem + ".zip")
        zip_command = ["ditto", "-c", "-k", "--keepParent", app, archive]
        subprocess.run(zip_command, check=True)
        profile = os.environ.get("CROSSGLIDE_NOTARY_PROFILE")
        if profile:
            submit = ["xcrun", "notarytool", "submit", archive, "--keychain-profile", profile, "--wait"]
            if keychain := os.environ.get("CROSSGLIDE_NOTARY_KEYCHAIN"):
                submit.extend(["--keychain", keychain])
            subprocess.run(submit, check=True)
            subprocess.run(["xcrun", "stapler", "staple", app], check=True)
            subprocess.run(["xcrun", "stapler", "validate", app], check=True)
            archive.unlink()
            subprocess.run(zip_command, check=True)
        extracted = stage / "verify"
        subprocess.run(["ditto", "-x", "-k", archive, extracted], check=True)
        subprocess.run(["codesign", "--verify", "--strict", "--verbose=2",
                        extracted / app.name], check=True)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        checksum = stage / (archive.name + ".sha256")
        checksum.write_text(f"{digest}  {archive.name}\n")
        manifest = stage / (stem + ".json")
        manifest.write_text(json.dumps(dict(version=version, architecture=arch, target=target,
                                            fixture=fixture, commit=source_commit(ROOT),
                                            bundle_id=BUNDLE_ID, file=archive.name,
                                            sha256=digest), indent=2) + "\n")
        for path in (archive, checksum, manifest):
            path.replace(destination / path.name)
    print(destination / archive.name)
    return destination / archive.name


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", action="store_true")
    parser.add_argument("--sparkle-public-key", help="Base64 Ed25519 public key to pin in the signed app")
    parser.add_argument("--sparkle-test-feed", type=Path, help="Local test appcast path for an ad-hoc build")
    args = parser.parse_args()
    package(args.fixture, public_key=args.sparkle_public_key, test_feed=args.sparkle_test_feed)
