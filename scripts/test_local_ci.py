"""Exercise the configured command in clean, disposable Git repositories."""

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


SCRIPT = Path(__file__).with_name("local-ci.py").resolve()


class LocalCI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Gate test")
        self.git("config", "user.email", "test@example.invalid")
        self.write("README.md", "Base\n")
        self.write("child.rs", "fn child(){ }\n")
        self.write("parent.rs", "mod child;\n")
        (self.repo / "fixture.toml").symlink_to("README.md")
        self.pin_path = self.root / "pr-version.json"
        self.pin = {"repository": "nyaaorick/crossglide", "number": 46, "base_ref": "main"}
        self.base = self.commit("README.md", "child.rs", "parent.rs", "fixture.toml")
        self.git("update-ref", "refs/remotes/origin/main", self.base)
        self.request = {"SPEC_REPO": "nyaaorick/crossglide", "PR": 46,
                        "BASE_SHA": self.base, "HEAD_SHA": self.base}
        self.pin["base_sha"] = self.base
        self.record_pin()
        self.env = {**os.environ, "PWF_REVIEW_DIR": str(self.root)}

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def write(self, name, contents):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)

    def commit(self, *paths):
        self.git("add", "--", *paths)
        self.git("commit", "-qm", "Fixture")
        head = self.git("rev-parse", "HEAD")
        self.pin["head_sha"] = head
        self.record_pin()
        return head

    def record_pin(self):
        self.pin_path.write_text(json.dumps(self.pin))

    def gate(self, case, exit_code, message):
        (self.root / "request.json").write_text(json.dumps(self.request))
        start = time.monotonic()
        result = subprocess.run([sys.executable, "-I", SCRIPT], cwd=self.repo, env=self.env,
                                capture_output=True, text=True, timeout=11)
        seconds = time.monotonic() - start
        output = result.stdout + result.stderr
        print(f"{case}: exit {result.returncode} in {seconds:.2f}s")
        self.assertEqual(result.returncode, exit_code, output)
        self.assertIn(message, output)
        self.assertLess(seconds, 10)

    def test_request_identity(self):
        self.write("bad.toml", "[\n")
        head = self.commit("bad.toml")
        unrelated = self.git("commit-tree", "HEAD^{tree}", "-m", "Unrelated root")
        for key, invalid in (("HEAD_SHA", None), ("HEAD_SHA", self.base), ("BASE_SHA", None),
                             ("BASE_SHA", "f" * 40), ("BASE_SHA", unrelated), ("BASE_SHA", head)):
            with self.subTest(key=key, invalid=invalid):
                self.request.update(BASE_SHA=self.base, HEAD_SHA=head)
                if invalid is None:
                    del self.request[key]
                else:
                    self.request[key] = invalid
                self.gate(f"{key}={invalid}", 1, key)

    def test_version_record(self):
        self.pin_path.unlink()
        self.gate("missing pin", 1, "pr-version.json")
        for key, value in (("repository", "other/crossglide"), ("base_ref", "other"),
                           ("number", 47), ("head_sha", "f" * 40), ("base_sha", None)):
            with self.subTest(key=key):
                self.pin_path.write_text(json.dumps({**self.pin, key: value}))
                self.gate(f"pin {key} mismatch", 1, "Local CI failed")
        self.write("pin.json", json.dumps(self.pin))
        self.pin_path.unlink()
        self.pin_path.symlink_to(self.repo / "pin.json")
        self.gate("checkout-supplied pin", 1, "outside the checkout")

    def test_pinned_base_must_resolve_and_share_history(self):
        unrelated = self.git("commit-tree", "HEAD^{tree}", "-m", "Unrelated")
        for base in ("f" * 40, unrelated):
            self.pin["base_sha"] = self.request["BASE_SHA"] = base
            self.record_pin()
            self.gate(f"invalid pinned base {base}", 1, "Local CI failed")

    def test_clean_head(self):
        self.write("README.md", "Docs\n")
        self.request["HEAD_SHA"] = self.commit("README.md")
        self.git("update-ref", "refs/remotes/origin/main", self.request["HEAD_SHA"])
        self.gate("documentation after main advanced", 0, "1 changed file")
        self.write("extra", "Untracked\n")
        self.gate("untracked", 1, "clean worktree")
        (self.repo / "extra").unlink()
        self.write("README.md", "Local edit\n")
        self.gate("tracked edit", 1, "clean worktree")

    def test_sparse_checkout(self):
        self.write("config/bad.toml", "[\n")
        self.request["HEAD_SHA"] = self.commit("config/bad.toml")
        self.gate("malformed TOML in full checkout", 1, "Local CI failed")
        self.git("sparse-checkout", "set", "--cone", "docs")
        self.assertFalse((self.repo / "config/bad.toml").exists())
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.gate("malformed TOML omitted by sparse checkout", 1, "full checkout")

    def test_assume_unchanged(self):
        self.write("config.toml", "valid = true\n")
        self.request["HEAD_SHA"] = self.commit("config.toml")
        self.git("update-index", "--assume-unchanged", "config.toml")
        self.write("config.toml", "[\n")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.gate("tracked edit hidden by assume-unchanged", 1, "index flags")

    def test_malformed_inputs(self):
        for name, content in (("invalid.py", "if\n"), ("installer.wxs", "<Wix>\n"),
                              (".github/workflows/invalid.yml", "jobs: [\n"),
                              (".github/workflows/stream.yml", "name: package\n---\njobs: [\n")):
            with self.subTest(name=name):
                self.write(name, content)
                self.request["HEAD_SHA"] = self.commit(name)
                self.gate(name, 1, "Local CI failed")
                # Each diff contains only this subtest's input.
                self.git("update-ref", "refs/remotes/origin/main", self.request["HEAD_SHA"])
                self.pin["base_sha"] = self.request["BASE_SHA"] = self.request["HEAD_SHA"]
                self.record_pin()

    def test_type_change(self):
        (self.repo / "fixture.toml").unlink()
        self.write("fixture.toml", "[\n")
        self.request["HEAD_SHA"] = self.commit("fixture.toml")
        self.assertEqual(self.git("diff", "--name-status", self.base), "T\tfixture.toml")
        self.gate("malformed regular TOML replacing symlink", 1, "Local CI failed")

    def test_rust_parent(self):
        self.write("parent.rs", "// Changed parent\nmod child;\n")
        self.request["HEAD_SHA"] = self.commit("parent.rs")
        self.gate("formatted parent", 0, "1 changed file")
        self.write("parent.rs", "mod child;\nfn parent(){ }\n")
        self.request["HEAD_SHA"] = self.commit("parent.rs")
        self.gate("unformatted parent", 1, "parent.rs")

    def test_large_toml(self):
        self.write("slow.toml", "values = [\n" + ("true," * 100 + "\n") * 80_000 + "]\n")
        self.request["HEAD_SHA"] = self.commit("slow.toml")
        self.gate("8 million TOML booleans", 1, "32 MiB")

    def test_parser_uses_remaining_git_budget(self):
        self.write("slow.toml", "values = [\n" + ("true," * 100 + "\n") * 60_000 + "]\n")
        self.request["HEAD_SHA"] = self.commit("slow.toml")
        # Leave less than a second for the parser after Git returns the file list.
        git_path = shlex.quote(shutil.which("git"))
        shim = self.root / "git"
        shim.write_text(f'#!/bin/sh\nif [ "$2" = "--name-only" ]; then sleep 8; fi\nexec {git_path} "$@"\n')
        shim.chmod(0o755)
        self.env["PATH"] = os.pathsep.join([str(self.root), self.env["PATH"]])
        self.gate("Git delay followed by TOML parsing", 1, "budget expired")

    def test_selected_command(self):
        workflow = ".github/workflows/package.yml"
        self.write(workflow, "name: package\n")
        self.request["HEAD_SHA"] = self.commit(workflow)
        self.gate("workflow YAML", 0, "1 changed file")
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        self.env["PATH"] = os.pathsep.join([str(bin_dir), self.env["PATH"]])
        ruby = bin_dir / "ruby"
        ruby.write_text("#!/bin/sh\nexit 71\n")
        ruby.chmod(0o755)
        self.gate("failing Ruby", 1, "exit 71")
        ruby.write_text("#!/bin/sh\nexec sleep 30\n")
        self.gate("stalled Ruby", 1, "budget expired")


if __name__ == "__main__":
    unittest.main()
