"""Run the file-based Crossglide merge checks within a single time budget."""

import argparse
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import tomllib
from xml.etree import ElementTree


def run(*args):
    result = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL)
    if result.returncode:
        output = (result.stdout + result.stderr).decode(errors="replace").strip()
        raise ValueError(output or f"{args[0]} failed with exit {result.returncode}")
    return result.stdout


def review_record(directory, name, root):
    path = (directory / name).resolve(strict=True)
    if path.is_relative_to(root):
        raise ValueError(f"{name} must be outside the checkout")
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise ValueError(f"Expected a JSON object in {name}")
    return record


def review_base(directory, root, head):
    if directory.is_relative_to(root):
        raise ValueError("The review directory must be outside the checkout")
    request = review_record(directory, "request.json", root)
    version = review_record(directory, "pr-version.json", root)
    repository = "nyaaorick/crossglide"
    if request.get("SPEC_REPO") != repository or version.get("repository") != repository:
        raise ValueError(f"The request and PR version must identify {repository}")
    if version.get("base_ref") != "main":
        raise ValueError("The PR version must target main")
    number = version.get("number")
    if type(number) is not int or number <= 0 or type(request.get("PR")) is not int or request["PR"] != number:
        raise ValueError("PR must match the recorded PR number")
    if request.get("HEAD_SHA") != head or version.get("head_sha") != head:
        raise ValueError(f"HEAD_SHA and the PR version must match the checked-out commit {head}")
    base = version.get("base_sha")
    if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{40}", base) or request.get("BASE_SHA") != base:
        raise ValueError("BASE_SHA must match the full commit SHA in the PR version")
    return base


def check(base, directory):
    root = Path(os.fsdecode(run("git", "rev-parse", "--show-toplevel").strip())).resolve()
    os.chdir(root)
    head = run("git", "rev-parse", "HEAD").decode().strip()
    if directory is not None:
        if base is not None:
            raise ValueError("--base cannot override a review request")
        base = review_base(directory, root, head)
    base_sha = run("git", "rev-parse", "--verify", "--end-of-options",
                   f"{base or 'origin/main'}^{{commit}}").decode().strip()
    if directory is not None and base != base_sha:
        raise ValueError("BASE_SHA must identify the commit itself")
    # Only ordinary cached entries let status inspect the whole checkout.
    entries = run("git", "ls-files", "-v", "-z").split(b"\0")
    for entry in entries:
        if entry and not entry.startswith(b"H "):
            raise ValueError(f"Review requires a full checkout with ordinary index flags: {os.fsdecode(entry)}")
    if run("git", "status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none"):
        raise ValueError("The review requires a clean worktree, including untracked files")
    comparison = f"{base_sha}...{head}"
    run("git", "diff", "--check", comparison, "--")
    changed = run("git", "diff", "--name-only", "-z", "--diff-filter=ACMRT", comparison, "--")
    files = [Path(os.fsdecode(name)) for name in changed.split(b"\0") if name]
    regular = [path for path in files if path.is_file() and not path.is_symlink()]

    for path in regular:
        if path.suffix == ".toml":
            if path.stat().st_size > 32 * 1024 * 1024:
                raise ValueError(f"{path} exceeds the local gate's 32 MiB TOML limit")
            with path.open("rb") as source:
                tomllib.load(source)
        elif path.suffix == ".py":
            compile(path.read_bytes(), str(path), "exec")
        elif path.suffix in {".wxs", ".xml", ".plist"}:
            ElementTree.parse(path)

    rust = [str(path) for path in regular if path.suffix == ".rs"]
    if rust:
        run("rustfmt", "--edition", "2024", "--check", "--config", "skip_children=true", "--", *rust)

    workflows = [str(path) for path in regular if path.parent == Path(".github/workflows")]
    if workflows:
        run("ruby", "-ryaml", "-e", "ARGV.each { |path| File.open(path) { |io| YAML.parse_stream(io) } }", *workflows)

    if any(path.name in {"Cargo.toml", "Cargo.lock", "rust-toolchain.toml"}
           or path in (Path(".cargo/config.toml"), Path(".cargo/config")) for path in files):
        compiler = run("rustc", "-vV").decode()
        target = next(line.removeprefix("host: ") for line in compiler.splitlines() if line.startswith("host: "))
        run("cargo", "metadata", "--locked", "--offline", "--format-version", "1", "--filter-platform", target)

    scope_inputs = {Path(".github/ci-scope.py"), Path(".github/test_ci_scope.py")}
    if scope_inputs.intersection(files):
        run(sys.executable, ".github/test_ci_scope.py")

    print(f"Local CI passed on {head[:12]} for {len(files)} changed files")


def supervise():
    # Reserve one second of the launch-to-exit budget for startup and cleanup.
    deadline = time.monotonic() + 9
    command = [sys.executable, "-I", __file__, "--worker", *sys.argv[1:]]
    with subprocess.Popen(command, start_new_session=os.name == "posix") as worker:
        try:
            return worker.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                os.killpg(worker.pid, signal.SIGKILL)
            else:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(worker.pid)], check=False)
                worker.kill()
            print("Local CI failed: the local CI budget expired", file=sys.stderr)
            return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="Compare the commit with this branch or commit")
    args = parser.parse_args(sys.argv[2:])
    request_dir = os.environ.get("PWF_REVIEW_DIR")
    try:
        directory = Path(request_dir).resolve() if request_dir is not None else None
        check(args.base, directory)
    except (OSError, SyntaxError, ValueError, ElementTree.ParseError, StopIteration) as error:
        print(f"Local CI failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main() if sys.argv[1:2] == ["--worker"] else supervise())
