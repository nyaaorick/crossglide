"""Exercise the checked-in workflow selections on a POSIX verification host."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import gate


def yaml(path):
    command = ["ruby", "-ryaml", "-rjson", "-e", "puts YAML.safe_load_file(ARGV[0]).to_json", path]
    return json.loads(subprocess.check_output(command))


PACKAGE = gate.ROOT / ".github/workflows/package-windows.yml"
PREVIEW = gate.ROOT / ".github/workflows/windows-preview.yml"
RECEIVE = gate.ROOT / ".github/actions/verify-windows-handoff/action.yml"
CHECK = gate.ROOT / "packaging/release/windows/check-upload.rb"


class WindowsWorkflow(unittest.TestCase):
    def setUp(self):
        package = yaml(PACKAGE)
        self.preview = yaml(PREVIEW)
        self.job = package["jobs"]["package"]
        self.steps = self.job["steps"]
        self.select = next(step for step in self.steps if step.get("id") == "select")
        self.upload = next(step for step in self.steps if step.get("id") == "upload")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "python").symlink_to(sys.executable)
        self.stage = self.root / "staging"
        self.env = dict(os.environ, GITHUB_REPOSITORY="nyaaorick/crossglide",
                        GITHUB_SHA=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                        GITHUB_RUN_ID="126", GITHUB_RUN_ATTEMPT="1",
                        PATH=str(self.root) + os.pathsep + os.environ["PATH"],
                        STAGE=str(self.stage), MODE="fixture", GITHUB_OUTPUT=str(self.root / "outputs"),
                        GITHUB_STEP_SUMMARY=str(self.root / "summary"), **self.select["env"])
        fixture = next(step for step in self.steps if step.get("if") == "env.MODE == 'fixture'")
        self.shell(fixture["run"])

    def shell(self, script, *, check=True):
        return subprocess.run(["bash", "-eo", "pipefail", "-c", script], env=self.env, cwd=gate.ROOT,
                              capture_output=True, text=True, check=check)

    def test_default_and_broadened_selection(self):
        self.assertEqual(self.preview["true"]["workflow_dispatch"]["inputs"]["distribution"]["default"],
                         "metadata")
        self.assertNotIn("distribution", yaml(PACKAGE)["true"]["workflow_dispatch"]["inputs"])
        self.assertEqual(self.job["env"]["MODE"], "${{ inputs.distribution || 'metadata' }}")
        self.assertEqual(self.job["if"], "${{ !startsWith(github.event_name, 'pull_request') && github.event_name != 'merge_group' }}")
        self.assertEqual(set(yaml(PACKAGE)["true"]), {"workflow_dispatch", "workflow_call"})
        self.assertEqual(set(self.preview["true"]), {"workflow_dispatch", "workflow_call"})
        self.env["MODE"] = "metadata"
        record = json.loads(self.shell(self.select["run"]).stdout)
        self.assertEqual(sorted(Path(s).suffix for s in record["paths"]), [".json", ".sha256"])
        self.env["UPLOAD_PATTERNS"] += "\n*.msi"
        rejected = self.shell(self.select["run"], check=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("Unexpected upload selection", rejected.stderr)
        self.assertIn(record["file"], rejected.stderr)

    def test_action_path_mutation(self):
        subprocess.run(["ruby", CHECK, PACKAGE], check=True)
        bad = self.root / "bad.yml"
        bad.write_text(PACKAGE.read_text().replace(self.upload["with"]["path"], "target/package-windows/*"))
        bad_run = subprocess.run(["ruby", CHECK, bad], capture_output=True, text=True)
        self.assertNotEqual(bad_run.returncode, 0)
        self.assertIn("target/package-windows/*", bad_run.stderr)

    def test_fixture_through_release_entry(self):
        jobs = self.preview["jobs"]
        self.assertEqual(jobs["package"]["uses"], "./.github/workflows/package-windows.yml")
        self.assertEqual(jobs["handoff"]["needs"], "package")
        action = next(s for s in jobs["handoff"]["steps"] if s["uses"].startswith("./"))
        self.assertEqual(action["with"]["artifact_id"], "${{ needs.package.outputs.artifact_id }}")
        receive = yaml(RECEIVE)["runs"]["steps"]
        download = next(s for s in receive if s.get("uses", "").startswith("actions/download-artifact@"))
        self.assertEqual(download["with"]["artifact-ids"], "${{ inputs.artifact_id }}")
        self.assertEqual(self.upload["with"]["path"], "${{ steps.select.outputs.paths }}")
        record = json.loads(self.shell(self.select["run"]).stdout)
        download_dir = self.root / download["with"]["path"]
        artifact_id = "456"
        artifact = self.root / "artifacts" / artifact_id
        artifact.mkdir(parents=True)
        step_outputs = Path(self.env["GITHUB_OUTPUT"]).read_text()
        checked_paths = step_outputs.split("paths<<END_PATHS\n")[1].split("\nEND_PATHS")[0].splitlines()
        for source in checked_paths:
            shutil.copy2(source, artifact)
        shutil.copytree(self.root / "artifacts" / artifact_id, download_dir)
        verify = next(s for s in receive if s.get("id") == "verify")["run"]
        self.env.update(PRODUCER_SHA256=record["sha256"], PRODUCER_MANIFEST_SHA256=record["manifest_sha256"],
                        ARTIFACT_ID=artifact_id)
        # The Actions workspace on the receiving runner contains its own target directory.
        (self.root / "packaging").symlink_to(gate.ROOT / "packaging", target_is_directory=True)
        result = subprocess.run(["bash", "-eo", "pipefail", "-c", verify], cwd=self.root, env=self.env,
                                capture_output=True, check=True, text=True)
        receipt = json.loads(result.stdout)
        self.assertEqual((receipt["sha256"], receipt["artifact_id"]), (record["sha256"], "456"))
        self.assertIn("inputs.distribution == 'candidate'", jobs["prerelease"]["if"])


class SignPathWorkflow(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml(gate.ROOT / ".github/workflows/signpath-windows.yml")
        self.build = self.workflow["jobs"]["build"]
        self.sign = self.workflow["jobs"]["sign"]

    def test_only_protected_dispatch_can_reach_submitter(self):
        self.assertEqual(set(self.workflow["true"]), {"workflow_dispatch"})
        self.assertEqual(set(self.workflow["true"]["workflow_dispatch"]["inputs"]), {"commit"})
        for condition in ("github.event_name == 'workflow_dispatch'",
                          "github.repository == 'nyaaorick/crossglide'",
                          "github.ref == 'refs/heads/main'", "github.ref_protected",
                          "github.sha == inputs.commit", "vars.SIGNPATH_RELEASE_COMMIT == github.sha"):
            self.assertIn(condition, self.build["if"].split(" && "))
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertNotIn("environment", self.build)
        self.assertNotIn("secrets.", json.dumps(self.build))
        self.assertEqual(self.sign["needs"], "build")
        self.assertEqual(self.sign["environment"], "signpath-release")
        self.assertEqual(self.sign["permissions"], {"contents": "read", "actions": "read"})
        for job in (self.build, self.sign):
            checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
            self.assertEqual(checkout["with"]["ref"], "${{ github.sha }}")

    def test_requests_use_checked_ids_and_wait_before_consuming_outputs(self):
        sequence = []
        for step in self.sign["steps"]:
            action = step.get("uses", "").split("@")[0]
            run = step.get("run", "")
            if action == "signpath/github-action-submit-signing-request":
                options = step["with"]
                sequence.append(step["id"])
                self.assertTrue(options["wait-for-completion"] is True)
                self.assertEqual(options["api-token"], "${{ secrets.SIGNPATH_API_TOKEN }}")
                ref = ("needs.build.outputs.artifact_id" if step["id"] == "exe"
                       else "steps.msi_input.outputs.artifact-id")
                self.assertEqual(options["github-artifact-id"], "${{ " + ref + " }}")
                self.assertNotIn("continue-on-error", step)
            else:
                self.assertNotIn("secrets.SIGNPATH_API_TOKEN", json.dumps(step))
                if action == "actions/download-artifact":
                    self.assertEqual(step["with"]["artifact-ids"], "${{ needs.build.outputs.artifact_id }}")
                    sequence.append("download-exe")
                elif action == "actions/upload-artifact":
                    self.assertEqual(step["with"]["path"], "target/signpath/package/Crossglide.msi")
                    sequence.append("upload-msi")
                elif "packaging/release/windows/signing.py" in run:
                    sequence.append(run.split()[-1])
        self.assertEqual(sequence, ["download-exe", "prepare-exe", "exe", "accept-exe",
                                    "upload-msi", "prepare-msi", "msi", "accept-msi"])


class ApprovalSource(unittest.TestCase):
    def test_only_current_main_can_supply_the_decision(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "review"
            checkout = Path(temp) / "runner"
            git = ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@invalid",
                   "-c", "commit.gpgsign=false"]
            subprocess.run([*git, "init", "-qb", "main", source], check=True)
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "Fixture"], cwd=source, check=True)
            subprocess.run([*git, "clone", "-q", source.as_uri(), checkout], check=True)
            record = Path("packaging/release/windows/approvals/126-1.json")
            for repo in (source, checkout):
                (repo / record).parent.mkdir(parents=True)
            (checkout / record).write_text('{"decision":"approved"}')
            command = ["bash", gate.ROOT / "packaging/release/windows/approval.sh"]
            env = dict(os.environ, GITHUB_RUN_ID="126", GITHUB_RUN_ATTEMPT="1")
            missing = subprocess.run(command, cwd=checkout, env=env, capture_output=True, text=True)
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("No decision on main", missing.stderr)
            for decision in ("approved", "withdrawn"):
                (source / record).write_text(json.dumps({"decision": decision}))
                subprocess.run([*git, "add", record], cwd=source, check=True)
                subprocess.run([*git, "commit", "-qm", decision], cwd=source, check=True)
                read = subprocess.run(command, cwd=checkout, env=env, capture_output=True, text=True, check=True)
                self.assertEqual(json.loads(read.stdout), {"decision": decision})


if __name__ == "__main__":
    unittest.main()
