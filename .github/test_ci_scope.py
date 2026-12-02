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


if __name__ == "__main__":
    unittest.main()
