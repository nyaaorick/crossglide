"""Exercise published project documentation through the ordinary lint recipe."""

import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from textwrap import indent

ROOT = Path(__file__).resolve().parents[1]
README = "README.md"
GUIDE = "docs/CONTRIBUTING.md"
GATE = "python3 scripts/local-ci.py --base origin/main"
AIRPLAY = "docs/airplay.md"


def examples(line):
    yield "no example", ""
    yield "HTML comment", f"<!--\n{line}\n-->\n\n"
    for fence in ["```", "~~~"]:
        block = f"{fence}md\n{line}\n{fence}\n"
        yield fence, block + "\n"
        yield f"list {fence}", "1. Markdown example\n\n" + indent(block, "    ") + "\n"
        yield f"quote {fence}", indent(block, "> ") + "\n"


class ProjectDocsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temporary.cleanup)
        self.copy = Path(temporary.name)
        for name in ["scripts/check_project_docs.py", "justfile", "Cargo.toml",
                     "rust-toolchain.toml", "LICENSE", README, GUIDE, AIRPLAY]:
            target = self.copy / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        # Let the real Cargo steps finish on passing controls without building the app.
        member = self.copy / "crates/fixture"
        (member / "src").mkdir(parents=True)
        (member / "Cargo.toml").write_text(
            '[package]\nname = "fixture"\nversion = "0.1.0"\nedition.workspace = true\n',
            encoding="utf-8")
        (member / "src/lib.rs").write_text("\n", encoding="utf-8")

    def lint(self, diagnostic=None):
        result = subprocess.run(["just", "lint"], cwd=self.copy, capture_output=True,
                                encoding="utf-8")
        if diagnostic is None:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stderr)
            self.assertIn(diagnostic + ":", result.stderr)
            self.assertNotIn("cargo fmt", result.stderr)

    def test_published_fields(self):
        with (self.copy / "Cargo.toml").open("rb") as source:
            license_id = tomllib.load(source)["workspace"]["package"]["license"]
        image_id = license_id.replace("-", "--")
        license_link = f"[{license_id}](LICENSE)"
        lines = (self.copy / README).read_text(encoding="utf-8").splitlines()
        badge, = [line for line in lines if line.startswith("[![Local merge checks]")]
        actions = "https://github.com/nyaaorick/crossglide/actions/workflows/ci.yml"
        cases = [
            (README, badge, f"[![CI]({actions}/badge.svg)]({actions})", "merge-check badge"),
            (README, f"License: {license_id}", "License: GPL v2", "license badge label"),
            (README, f"license-{image_id}-blue.svg", "license-GPL--2.0-blue.svg",
             "license badge image URL"),
            (README, "blue.svg)](LICENSE)", "blue.svg)](README.md)", "license badge link"),
            (README, license_link, "[GPL-2.0-only](LICENSE)", "License section identifier"),
            (README, license_link, f"[{license_id}](README.md)", "License section link"),
            (AIRPLAY, f"Crossglide (`{license_id}`)", "Crossglide (`GPL-2.0-only`)",
             "Crossglide row license"),
        ]
        for name, old, new, field in cases:
            path = self.copy / name
            original = (ROOT / name).read_text(encoding="utf-8")
            line, = [line for line in original.splitlines() if old in line]
            # Inserting a block between table rows would terminate the published table.
            before = original.index("| Component |") if name == AIRPLAY else original.index(line)
            for context, example in examples(line):
                for stale in (False, True):
                    with self.subTest(field=field, context=context, stale=stale):
                        published = original[before:]
                        if stale:
                            published = published.replace(old, new, 1)
                        path.write_text(original[:before] + example + published, encoding="utf-8")
                        self.lint(f"{name}: {field}" if stale else None)
            path.write_text(original, encoding="utf-8")

    def test_merge_badge_destination(self):
        fragment = "#before-you-open-a-pull-request"
        heading = "## Before you open a pull request"
        cases = [
            (README, GUIDE + "#", "README.md#", " destination"),
            (README, GUIDE + "#", "docs/missing.md#", " destination"),
            (README, fragment, "#missing-heading", " heading"),
            (README, fragment, "#contributing-to-crossglide", ""),
            (GUIDE, f"`{GATE}`", "`just test`", ""),
        ]
        for _, example in examples(heading):
            cases.append((GUIDE, heading, example + "## Pull requests", " heading"))
        for name, old, new, field in cases:
            with self.subTest(replacement=new):
                path = self.copy / name
                original = (ROOT / name).read_text(encoding="utf-8")
                self.assertEqual(original.count(old), 1)
                path.write_text(original.replace(old, new), encoding="utf-8")
                try:
                    self.lint("README.md: merge-check badge" + field)
                finally:
                    path.write_text(original, encoding="utf-8")

    def test_gate_command_in_shell_example(self):
        path = self.copy / GUIDE
        guide = path.read_text(encoding="utf-8")
        paragraph, = [line for line in guide.splitlines() if f"`{GATE}`" in line]
        example = f"```sh\n# Run the gate\n{GATE}\n```"
        for block in [example, "1. Run the gate\n\n" + indent(example, "    ")]:
            with self.subTest(block=block):
                path.write_text(guide.replace(paragraph, block), encoding="utf-8")
                self.lint()


if __name__ == "__main__":
    unittest.main()
