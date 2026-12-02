import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SELECTOR = Path(__file__).with_name("ci-scope.py").resolve()
ROOT = SELECTOR.parents[1]
MAC = "macos-latest"
WINDOWS = "windows-latest"


def create_workspace(root):
    dependencies = {
        "touch": [],
        "audio": [],
        "agent": ["audio", "touch"],
        "ui": ["agent"],
        "spike": ["audio"],
        "new": ["spike"],
    }
    (root / "Cargo.toml").write_text('[workspace]\nmembers = ["crates/*"]\nresolver = "2"\n')
    for name, deps in dependencies.items():
        crate = root / "crates" / name
        (crate / "src").mkdir(parents=True)
        (crate / "src/lib.rs").touch()
        (crate / "Cargo.toml").write_text(
            f'[package]\nname = "crossglide-{name}"\nversion = "0.1.0"\nedition = "2021"\n'
            + "[dependencies]\n"
            + "".join(f'crossglide-{dep} = {{ path = "../{dep}" }}\n' for dep in deps)
        )


def module_platforms(root, entry):
    # These are the cfg forms used on external modules in the two touch entry points.
    cfg_platforms = {
        "": (MAC, WINDOWS),
        '#[cfg(target_os="macos")]': (MAC,),
        "#[cfg(windows)]": (WINDOWS,),
        '#[cfg(any(windows,all(test,target_os="macos")))]': (MAC, WINDOWS),
    }
    yield entry, (MAC, WINDOWS)
    directory = entry.parent if entry.name == "lib.rs" else entry.with_suffix("")
    source = re.sub(r"//[^\n]*", "", (root / entry).read_text())
    declarations = re.finditer(
        r"^((?:#\[[^\]]*\]\s*)*)(?:pub(?:\([^)]*\))?\s+)?mod\s+(\w+)\s*;",
        source, re.MULTILINE,
    )
    for declaration in declarations:
        attributes, name = declaration.groups()
        cfg = "".join(attributes.split())
        if cfg not in cfg_platforms:
            raise ValueError(f"{entry}: unsupported attributes on mod {name}: {attributes.strip()}")
        path = directory / f"{name}.rs"
        if not (root / path).is_file():
            path = directory / name / "mod.rs"
        if not (root / path).is_file():
            raise ValueError(f"{entry}: cannot locate mod {name}")
        yield path, cfg_platforms[cfg]


def job(os, *crates, audit=False):
    packages = " ".join(f"-p crossglide-{crate}" for crate in crates)
    return {"os": os, "packages": packages, "audit": audit}


class ScopeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        create_workspace(self.root)
        for crate in ("touch", "agent"):
            src = Path("crates") / crate / "src"
            shutil.copytree(ROOT / src, self.root / src, dirs_exist_ok=True)

    def select(self, paths):
        output = subprocess.check_output(
            [sys.executable, SELECTOR], cwd=self.root,
            input=b"".join(os.fsencode(path) + b"\0" for path in paths),
            env={**os.environ, "GITHUB_OUTPUT": ""},
        )
        return json.loads(output)

    def test_documents_and_packaging(self):
        self.assertEqual(self.select(["drivers/touchpad/README.md", "crates/touch/README.md",
                                      "packaging/windows/Crossglide.wxs", "packaging/macos/package.py"]), [])
        self.assertEqual(self.select(["drivers/touchpad/package/crossglide-touchpad.inf"]),
                         [job(WINDOWS, "ui")])

    def check_touch_modules(self, entry, callers):
        for path, platforms in module_platforms(self.root, entry):
            jobs = self.select([path])
            actual = [row["os"] for row in jobs]
            self.assertEqual(actual, list(platforms),
                             f"{path}: expected platforms {list(platforms)}, actual platforms {actual}")
            self.assertEqual(jobs, [job(os, *callers) for os in platforms], str(path))

    def test_touch_callers_on_affected_platforms(self):
        self.check_touch_modules(Path("crates/agent/src/touch.rs"), ("agent", "ui"))
        self.check_touch_modules(Path("crates/touch/src/lib.rs"), ("agent", "touch", "ui"))

    def test_renamed_platform_module_reports_stale_mapping(self):
        entry = Path("crates/agent/src/touch.rs")
        old, (platform,) = next((path, platforms) for path, platforms in module_platforms(self.root, entry)
                                if len(platforms) == 1 and path.name != "mod.rs")
        renamed = old.with_name("renamed_platform_module.rs")
        (self.root / old).rename(self.root / renamed)
        source = self.root / entry
        source.write_text(re.sub(rf"\bmod\s+{old.stem}\s*;", f"mod {renamed.stem};", source.read_text()))

        with self.assertRaises(AssertionError) as failure:
            self.check_touch_modules(entry, ("agent", "ui"))
        self.assertIn(f"{renamed}: expected platforms {[platform]}, actual platforms {[MAC, WINDOWS]}",
                      str(failure.exception))

    def test_shared_audio_callers(self):
        self.assertEqual(self.select(["crates/audio/src/lib.rs"]),
                         [job(os, "agent", "audio", "new", "spike", "ui") for os in (MAC, WINDOWS)])

    def test_dependency_changes(self):
        self.assertEqual(self.select(["deny.toml"]), [])
        self.assertEqual(self.select(["Cargo.lock"]), [job(MAC, audit=True)])
        self.assertEqual(self.select(["crates/touch/Cargo.toml", "Cargo.lock", "deny.toml"]),
                         [job(MAC, "agent", "touch", "ui", audit=True),
                          job(WINDOWS, "agent", "touch", "ui")])

    def test_workspace_configuration(self):
        crates = ("agent", "audio", "new", "spike", "touch", "ui")
        for path in ("Cargo.toml", "rust-toolchain.toml", ".cargo/config.toml"):
            with self.subTest(path=path):
                self.assertEqual(self.select([path]), [job(MAC, *crates, audit=path == "Cargo.toml"),
                                                       job(WINDOWS, *crates)])


class PackageScopeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base, self.head = (Path(temp.name).resolve() / name for name in ("base", "head"))
        for checkout in (self.base, self.head):
            checkout.mkdir()
            (checkout / "Cargo.toml").write_text(
                '[workspace]\nmembers = ["app", "middle", "leaf", "other"]\nresolver = "2"\n'
                '[workspace.dependencies]\nleaf = {path = "leaf"}')
            for name, dep in (("app", "middle"), ("middle", "leaf"),
                              ("leaf", None), ("other", None)):
                crate = checkout / name
                (crate / "src").mkdir(parents=True)
                (crate / "src/lib.rs").touch()
                manifest = f'[package]\nname = "{name}"\nversion = "0.1.0"\n[features]\nextra = []\n'
                if dep == "leaf":
                    manifest += "[dependencies]\nleaf.workspace = true"
                elif dep:
                    manifest += f'[dependencies]\n{dep} = {{path = "../{dep}"}}'
                (crate / "Cargo.toml").write_text(manifest)
            subprocess.run(["cargo", "generate-lockfile", "--offline"], cwd=checkout, check=True)

    def changed(self, *paths, target="x86_64-pc-windows-msvc", roots=("app",)):
        return json.loads(subprocess.check_output(
            [sys.executable, SELECTOR, "--base", self.base, "--target", target,
             *(arg for root in roots for arg in ("--root", root)), "--input", "packaging/windows"],
            cwd=self.head, input=b"".join(os.fsencode(p) + b"\0" for p in paths),
            env={**os.environ, "GITHUB_OUTPUT": ""},
        ))

    def test_target_build_inputs(self):
        self.assertFalse(self.changed("Cargo.lock", "other/src/lib.rs", "app/README.md"))
        self.assertTrue(self.changed("leaf/src/lib.rs"))
        (self.head / "leaf/build.rs").touch()
        self.assertTrue(self.changed("leaf/build.rs"))
        (self.head / "leaf/build.rs").unlink()
        manifest = self.head / "Cargo.toml"
        manifest.write_text(manifest.read_text().replace('path = "leaf"',
                                                         'path = "leaf", features = ["extra"]'))
        self.assertTrue(self.changed("Cargo.toml"))

    def test_target_config(self):
        path = ".cargo/config.toml"
        config = self.head / path
        config.parent.mkdir()
        mac = "aarch64-apple-darwin"
        config.write_text(f'[target.{mac}]\nrustflags = ["-C", "debuginfo=1"]\n')
        self.assertFalse(self.changed(path))
        self.assertTrue(self.changed(path, target=mac))
        (self.base / path).parent.mkdir()
        config.rename(self.base / path)
        self.assertFalse(self.changed(path))
        self.assertTrue(self.changed(path, target=mac))
        config.write_text('[target.x86_64-pc-windows-msvc]\nrustflags = ["-C", "debuginfo=1"]\n')
        self.assertTrue(self.changed(path))

    def test_cfg_target_config(self):
        path = ".cargo/config"
        config = self.head / path
        config.parent.mkdir()
        config.write_text("""[target.'cfg(all(unix, target_os = "macos"))']
rustflags = ["-C", "debuginfo=1"]
""")
        self.assertFalse(self.changed(path))
        self.assertTrue(self.changed(path, target="aarch64-apple-darwin"))
        with config.open("a") as stream:
            stream.write("""\n[target.'cfg(windows)']\nrustflags = ["-C", "debuginfo=1"]\n""")
        self.assertTrue(self.changed(path))
        (self.base / path).parent.mkdir()
        (self.base / path).write_text(config.read_text().replace("debuginfo=1", "debuginfo=2", 1))
        self.assertFalse(self.changed(path))

    def test_release_profile(self):
        for checkout, level in ((self.base, 2), (self.head, 1)):
            with (checkout / "Cargo.toml").open("a") as stream:
                stream.write(f'\n[profile.dev.package.other]\nopt-level = {level}\n')
        self.assertFalse(self.changed("Cargo.toml"))
        with (self.head / "Cargo.toml").open("a") as stream:
            stream.write('\n[profile.release.package.leaf]\nopt-level = 1\n')
        self.assertTrue(self.changed("Cargo.toml"))

    def test_external_build_script(self):
        path = "scripts/build.rs"
        for checkout in (self.base, self.head):
            manifest = checkout / "leaf/Cargo.toml"
            manifest.write_text(manifest.read_text().replace(
                "[package]", f'[package]\nbuild = "../{path}"'))
            (checkout / path).parent.mkdir()
            (checkout / path).write_text("fn main() {}")
        (self.head / path).write_text('fn main() { println!("cargo:rustc-env=REVIEW=1"); }')
        self.assertTrue(self.changed(path))
        self.assertFalse(self.changed("scripts/unrelated.rs"))

    def test_manifest_inputs(self):
        for checkout in (self.base, self.head):
            manifest = checkout / "app/Cargo.toml"
            with manifest.open("a") as stream:
                stream.write("""\n[target.'cfg(target_os = "macos")'.dependencies]\n""")
                optional = ", optional = true" if checkout == self.head else ""
                stream.write(f'other = {{path = "../other"{optional}}}\n')
            subprocess.run(["cargo", "generate-lockfile", "--offline"], cwd=checkout, check=True)
        self.assertFalse(self.changed("app/Cargo.toml", "Cargo.lock"))
        self.assertTrue(self.changed("app/Cargo.toml", target="aarch64-apple-darwin"))
        manifest = self.head / "app/Cargo.toml"
        manifest.write_text(manifest.read_text().replace("[package]", '[package]\nedition = "2024"'))
        self.assertTrue(self.changed("app/Cargo.toml"))

    def test_package_overrides_in_cargo_config(self):
        path = ".cargo/config.toml"
        config = self.base / path
        config.parent.mkdir()
        for spec, expected in (("other", False), ("leaf@0.1.0", True)):
            with self.subTest(spec=spec):
                config.write_text(f'[profile.release.package."{spec}"]\nopt-level = 2\n')
                self.assertEqual(self.changed(path), expected)

    def test_dependency_rename(self):
        manifest = self.head / "app/Cargo.toml"
        manifest.write_text(manifest.read_text().replace(
            'middle = {path', 'renamed = {package = "middle", path'))
        self.assertTrue(self.changed("app/Cargo.toml"))

    def test_dependency_added_on_base(self):
        # The merge base now links the source changed by the PR.
        self.assertFalse(self.changed("other/src/lib.rs"))
        for checkout in (self.base, self.head):
            with (checkout / "app/Cargo.toml").open("a") as stream:
                stream.write('\nother = {path = "../other"}\n')
            subprocess.run(["cargo", "generate-lockfile", "--offline"], cwd=checkout, check=True)
        self.assertTrue(self.changed("other/src/lib.rs"))

    def test_proc_macro_host_dependencies(self):
        for checkout in (self.base, self.head):
            manifest = checkout / "middle/Cargo.toml"
            manifest.write_text(manifest.read_text().replace("[dependencies]", """[lib]
proc-macro = true
[target.'cfg(windows)'.dependencies]
other = {path = "../other"}
[target.'cfg(not(windows))'.dependencies]"""))
            subprocess.run(["cargo", "generate-lockfile", "--offline"], cwd=checkout, check=True)
        self.assertEqual(self.changed("other/src/lib.rs"), os.name == "nt")
        self.assertEqual(self.changed("leaf/src/lib.rs"), os.name != "nt")

    def test_second_root_and_transitive_version(self):
        self.assertFalse(self.changed("other/src/lib.rs"))
        self.assertTrue(self.changed("other/src/lib.rs", roots=("app", "other")))
        manifest = self.head / "leaf/Cargo.toml"
        manifest.write_text(manifest.read_text().replace('version = "0.1.0"', 'version = "0.2.0"'))
        subprocess.run(["cargo", "generate-lockfile", "--offline"], cwd=self.head, check=True)
        self.assertTrue(self.changed("leaf/Cargo.toml", "Cargo.lock"))

    def test_reviewed_release_inputs(self):
        for checkout in (self.base, self.head):
            create_workspace(checkout)
            (checkout / "scripts").mkdir()
            (checkout / "scripts/review-build-flags.rs").write_text("const LEVEL: u8 = 1;")
            (checkout / "crates/touch/build.rs").write_text(
                'include!("../../scripts/review-build-flags.rs");\nfn main() {}\n')
            subprocess.run(["cargo", "generate-lockfile", "--offline"], cwd=checkout, check=True)
        roots = ("crossglide-ui", "crossglide-agent")
        path = "scripts/review-build-flags.rs"
        (self.head / path).write_text("const LEVEL: u8 = 2;")
        with self.subTest(path=path):
            self.assertTrue(self.changed(path, roots=roots))
        with self.subTest(path="unrelated Rust script"):
            self.assertFalse(self.changed("scripts/unrelated.rs", roots=roots))
        (self.head / path).write_text((self.base / path).read_text())
        for package, expected in (("crossglide-spike", False), ("crossglide-touch", True)):
            with self.subTest(package=package):
                (self.head / "Cargo.toml").write_text((self.base / "Cargo.toml").read_text()
                    + f"\n[profile.release.package.{package}]\nopt-level = 1\n")
                self.assertEqual(self.changed("Cargo.toml", roots=roots), expected)


if __name__ == "__main__":
    unittest.main()
