import runpy
import unittest
from pathlib import Path

select_jobs = runpy.run_path(Path(__file__).with_name("ci-scope.py"))["select"]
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


if __name__ == "__main__":
    unittest.main()
