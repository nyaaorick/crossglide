import os
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path

scope = runpy.run_path(Path(__file__).with_name("ci-scope.py"))
select_jobs = scope["select"]
MAC = "macos-latest"
WINDOWS = "windows-latest"


def select(paths):
    # 固定成员和依赖关系，使范围自测独立于当前 checkout 的 Cargo 清单。
    crates = Path.cwd() / "crates"
    dependencies = {
        "touch": [],
        "audio": [],
        "agent": ["audio", "touch"],
        "ui": ["agent"],
        "spike": ["audio"],
        "new": ["spike"],
    }
    packages = [
        {"name": f"crossglide-{name}",
         "manifest_path": str(crates / name / "Cargo.toml"),
         "dependencies": [{"path": str(crates / dep)} for dep in deps]}
        for name, deps in dependencies.items()
    ]
    return select_jobs(paths, {"packages": packages})


def job(os, *crates, audit=False):
    packages = " ".join(f"-p crossglide-{crate}" for crate in crates)
    return {"os": os, "packages": packages, "audit": audit}


class ScopeTests(unittest.TestCase):
    def test_documents_and_packaging(self):
        self.assertEqual(select(["drivers/touchpad/README.md", "crates/touch/README.md",
                                 "packaging/windows/Crossglide.wxs", "packaging/macos/package.py"]), [])
        self.assertEqual(select(["drivers/touchpad/package/crossglide-touchpad.inf"]),
                         [job(WINDOWS, "ui")])

    def test_touch_callers_on_affected_platforms(self):
        for module, platforms in [("install", [WINDOWS]), ("win", [WINDOWS]),
                                  ("mac", [MAC]), ("edge", [MAC, WINDOWS])]:
            with self.subTest(module=module):
                self.assertEqual(select([f"crates/touch/src/{module}.rs"]),
                                 [job(os, "agent", "touch", "ui") for os in platforms])
        for module, platform in [("mac", MAC), ("pc", WINDOWS)]:
            with self.subTest(agent_module=module):
                self.assertEqual(select([f"crates/agent/src/touch/{module}.rs"]),
                                 [job(platform, "agent", "ui")])

    def test_shared_audio_callers(self):
        self.assertEqual(select(["crates/audio/src/lib.rs"]),
                         [job(os, "agent", "audio", "new", "spike", "ui") for os in (MAC, WINDOWS)])

    def test_dependency_changes(self):
        self.assertEqual(select(["deny.toml"]), [])
        self.assertEqual(select(["Cargo.lock"]), [job(MAC, audit=True)])
        self.assertEqual(select(["crates/touch/Cargo.toml", "Cargo.lock", "deny.toml"]),
                         [job(MAC, "agent", "touch", "ui", audit=True),
                          job(WINDOWS, "agent", "touch", "ui")])

    def test_workspace_configuration(self):
        crates = ("agent", "audio", "new", "spike", "touch", "ui")
        for path in ("Cargo.toml", "rust-toolchain.toml", ".cargo/config.toml"):
            with self.subTest(path=path):
                self.assertEqual(select([path]), [job(MAC, *crates, audit=path == "Cargo.toml"),
                                                  job(WINDOWS, *crates)])


class PackageScopeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(temp.cleanup)
        self.base, self.head = (Path(temp.name) / name for name in ("base", "head"))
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

    def changed(self, *paths, target="x86_64-pc-windows-msvc"):
        return scope["package_changed"](paths, self.base, self.head, target,
                                        ["app"], ["packaging/windows"])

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

    def test_dependency_rename(self):
        manifest = self.head / "app/Cargo.toml"
        manifest.write_text(manifest.read_text().replace(
            'middle = {path', 'renamed = {package = "middle", path'))
        self.assertTrue(self.changed("app/Cargo.toml"))

    def test_dependency_added_on_base(self):
        # PR 只改 other 的源码。基线前进后，安装版开始依赖 other。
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


if __name__ == "__main__":
    unittest.main()
