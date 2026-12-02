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
    def test_target_build_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            base, head = (Path(directory) / name for name in ("base", "head"))
            for checkout in (base, head):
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

            def changed(*paths):
                return scope["package_changed"](paths, base, head, "x86_64-pc-windows-msvc",
                                                ["app"], ["packaging/windows"])

            self.assertFalse(changed("Cargo.lock", "other/src/lib.rs", "app/README.md"))
            self.assertTrue(changed(".cargo/config.toml"))
            self.assertTrue(changed("leaf/src/lib.rs"))
            (head / "leaf/build.rs").touch()
            self.assertTrue(changed("leaf/build.rs"))
            (head / "leaf/build.rs").unlink()
            manifest = head / "Cargo.toml"
            manifest.write_text(manifest.read_text().replace('path = "leaf"',
                                                             'path = "leaf", features = ["extra"]'))
            self.assertTrue(changed("Cargo.toml"))


if __name__ == "__main__":
    unittest.main()
