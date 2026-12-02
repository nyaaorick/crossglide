"""Exercise published-document regressions through the ordinary lint recipe."""

import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from textwrap import indent

ROOT = Path(__file__).resolve().parents[1]
CHECK = "scripts/check_project_docs.py"
GUIDE = "docs/CONTRIBUTING.md"
AIRPLAY = "docs/airplay.md"
README = "README.md"


class ProjectDocsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temporary.cleanup)
        self.copy = Path(temporary.name)
        for name in [CHECK, "justfile", "Cargo.toml", "LICENSE", README, GUIDE, AIRPLAY]:
            target = self.copy / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)

    def test_merged_documents(self):
        subprocess.run([sys.executable, CHECK], cwd=self.copy, check=True)

    def test_correct_fields_with_fenced_copies(self):
        for name, prefix in [(README, "[![Local merge checks]"), (README, "[![License:"),
                             (README, "Crossglide's own code"), (AIRPLAY, "| Crossglide (")]:
            path = self.copy / name
            original = path.read_text(encoding="utf-8")
            line, = [line for line in original.splitlines() if line.startswith(prefix)]
            for fence in ["```", "~~~"]:
                with self.subTest(field=prefix, fence=fence):
                    example = f"{fence}md\n{line}\n{fence}\n"
                    path.write_text(original.replace(line, example + line), encoding="utf-8")
                    subprocess.run([sys.executable, CHECK], cwd=self.copy, check=True)
            path.write_text(original, encoding="utf-8")

    def test_gate_command_in_fenced_shell_example(self):
        path = self.copy / GUIDE
        command = "python3 scripts/local-ci.py --base origin/main"
        guide = path.read_text(encoding="utf-8")
        start = guide.index("Run the local merge gate")
        end = guide.index("\n", start)
        example = f"```sh\n# Run the gate\n{command}\n```"
        for block in [example, "1. Run the gate\n\n" + indent(example, "    ")]:
            with self.subTest(block=block):
                path.write_text(guide[:start] + block + guide[end:], encoding="utf-8")
                subprocess.run([sys.executable, CHECK], cwd=self.copy, check=True)

    def test_lint_rejects_stale_documents(self):
        actions = "https://github.com/nyaaorick/crossglide/actions/workflows/ci.yml"
        retired_badge = f"[![CI]({actions}/badge.svg)]({actions})"
        with (self.copy / "Cargo.toml").open("rb") as source:
            license_id = tomllib.load(source)["workspace"]["package"]["license"]
        image_id = license_id.replace("-", "--")
        license_link = f"[{license_id}](LICENSE)"
        lines = (self.copy / README).read_text(encoding="utf-8").splitlines()
        merge_badge = next(line for line in lines if line.startswith("[![Local merge checks]"))
        cases = [
            (README, f"License: {license_id}", "License: GPL v2", "README.md: license badge label"),
            (README, f"license-{image_id}-blue.svg", "license-GPL--2.0-blue.svg",
             "README.md: license badge image URL"),
            (README, "blue.svg)](LICENSE)", "blue.svg)](README.md)",
             "README.md: license badge link"),
            (README, license_link, "[GPL-2.0-only](LICENSE)",
             "README.md: License section identifier"),
            (README, license_link, f"[{license_id}](README.md)", "README.md: License section link"),
            (AIRPLAY, f"Crossglide (`{license_id}`)", "Crossglide (`GPL-2.0-only`)",
             "docs/airplay.md: Crossglide row license"),
            (README, merge_badge, retired_badge, "README.md: merge-check badge"),
        ]
        # Place a correct example immediately before each stale published field.
        for name, old, new, field in cases.copy():
            lines = (self.copy / name).read_text(encoding="utf-8").splitlines()
            line, = [line for line in lines if old in line]
            for opening, closing in [("<!--", "-->"), ("```md", "```"), ("~~~md", "~~~")]:
                example = f"{opening}\n{line}\n{closing}\n"
                cases.append((name, line, example + line.replace(old, new), field))
                if opening != "<!--":
                    example = "1. Markdown example\n\n" + indent(example, "    ") + "\n"
                    cases.append((name, line, example + line.replace(old, new), field))
        cases.extend([
            (README, GUIDE + "#", "README.md#", "README.md: merge-check badge destination"),
            (README, "#before-you-open-a-pull-request", "#missing-heading",
             "README.md: merge-check badge heading"),
            (README, "#before-you-open-a-pull-request", "#contributing-to-crossglide",
             "README.md: merge-check badge"),
            (GUIDE, "## Before you open a pull request", "## Pull requests",
             "README.md: merge-check badge heading"),
            (GUIDE, "## Before you open a pull request", "<!--\n## Before you open a pull request\n-->",
             "README.md: merge-check badge heading"),
            (GUIDE, "`python3 scripts/local-ci.py --base origin/main`", "`just test`",
             "README.md: merge-check badge"),
        ])
        guide = (self.copy / GUIDE).read_text(encoding="utf-8")
        start = guide.index("## Before you open a pull request")
        section = guide[start:guide.index("\n## ", start)]
        for opening, closing in [("```markdown", "```"), ("  ~~~~md\n~~~", "  ~~~~")]:
            cases.append((GUIDE, section, f"{opening}\n{section}\n{closing}\n",
                          "README.md: merge-check badge heading"))

        for name, old, new, field in cases:
            with self.subTest(field=field, replacement=new):
                path = self.copy / name
                original = (ROOT / name).read_text(encoding="utf-8")
                self.assertEqual(original.count(old), 1)
                path.write_text(original.replace(old, new), encoding="utf-8")
                try:
                    result = subprocess.run(["just", "lint"], cwd=self.copy, text=True,
                                            capture_output=True, encoding="utf-8")
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(field + ":", result.stderr)
                finally:
                    path.write_text(original, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
