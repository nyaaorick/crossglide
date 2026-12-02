"""Project review gate. Run with prepare REQUEST or conclude REQUEST REPORT."""

import json
import re
import subprocess
import sys
from pathlib import Path


LOCAL_VERDICTS = ("PASS", "FAIL")
LOCAL_REPORT_KEYS = {"head_sha", "spec_sha", "verdict", "summary", "blockers", "evidence"}


def evidence_names_path(path, evidence):
    """Match a path in prose or a complete Markdown code span.

    >>> evidence_names_path("docs/review.py", ["Ran tests for `archived docs/review.py`."])
    False
    >>> evidence_names_path("docs/review.py", ["Inspected docs/review.py:13-20 and checked quoted paths."])
    True
    """
    location = r"(?:\./)?" + re.escape(path) + r"(?::\d+(?::\d+|-\d+)?)?"
    prose = re.compile(r"""(?:^|[\s'"(\[])""" + location + r"""(?=$|[\s'")\]]|[.,:;!?](?:\s|$))""")
    code_span = re.compile(r"(?<!`)(`+)(?!`)(.*?)(?<!`)\1(?!`)", re.DOTALL)
    for item in evidence:
        start = 0
        for span in code_span.finditer(item):
            if prose.search(item, start, span.start()) or re.fullmatch(location, span[2].strip()):
                return True
            start = span.end()
        if prose.search(item, start):
            return True
    return False


def validate(req, rep):
    if not isinstance(rep, dict) or set(rep) != LOCAL_REPORT_KEYS:
        raise ValueError(f"report must have exactly the fields {sorted(LOCAL_REPORT_KEYS)}")
    if rep["head_sha"] != req.get("HEAD_SHA"):
        raise ValueError(f"report is for head {rep['head_sha']!r}, the request for {req.get('HEAD_SHA')!r}")
    if rep["spec_sha"] != req.get("SPEC_SHA"):
        raise ValueError(f"report is for Spec {rep['spec_sha']!r}, the request for {req.get('SPEC_SHA')!r}")
    if rep["verdict"] not in LOCAL_VERDICTS:
        raise ValueError(f"verdict must be one of {LOCAL_VERDICTS}")
    if not isinstance(rep["summary"], str) or not rep["summary"].strip():
        raise ValueError("summary must be a non-empty string")
    for key in ("blockers", "evidence"):
        if not isinstance(rep[key], list) or not all(isinstance(x, str) and x.strip() for x in rep[key]):
            raise ValueError(f"{key} must be a list of non-empty strings")
    if not rep["evidence"]:
        raise ValueError("evidence needs at least one item")
    if rep["verdict"] == "FAIL" and not rep["blockers"]:
        raise ValueError("a FAIL needs at least one blocker")
    if rep["verdict"] == "PASS" and rep["blockers"]:
        raise ValueError("a PASS has no blockers")


def main(args):
    request = json.loads(Path(args[1]).read_text(encoding="utf-8"))
    if args[0] == "prepare" and len(args) == 2:
        print("Review in English. Follow the normal entry point through the one or two highest-risk changed "
              "behaviors or interfaces and their nearest affected callers. Support each finding with a concrete "
              "changed file path and observed behavior or focused check. Scope structural feedback to the changed paths.")
        if request.get("REPAIR"):
            print("Use the two repair endpoints and previously reported findings in the review instructions.")
        print("On Linux, run the portable checks and record unavailable physical device observations "
              "as skipped in the report evidence. Submit the report when the portable review is complete.")
        if request.get("QUESTION_FILE"):
            print("If an unresolved question about the goal prevents review, write it to " + request["QUESTION_FILE"]
                  + " and stop without a report.")
        return
    if args[0] == "conclude" and len(args) == 3:
        report = json.loads(Path(args[2]).read_text(encoding="utf-8"))
        validate(request, report)
        # Read committed paths in the review range, including deleted paths. Untracked checkout files are irrelevant.
        base = (request["REPAIR"]["previous_head"] if request.get("REPAIR") else
                subprocess.check_output(["git", "merge-base", request["BASE_SHA"], request["HEAD_SHA"]],
                                        text=True).strip())
        paths = subprocess.check_output(["git", "diff", "--name-only", "-z", base, request["HEAD_SHA"], "--"])
        changed = [name.decode("utf-8", "replace") for name in paths.split(b"\0") if name]
        if changed and not any(evidence_names_path(path, report["evidence"]) for path in changed):
            raise ValueError("evidence must name a changed file and describe the behavior inspected or check run")
        print(json.dumps({"verdict": report["verdict"]}))
        return
    raise ValueError("usage: review.py prepare REQUEST | conclude REQUEST REPORT")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (ValueError, OSError, IndexError, KeyError, TypeError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
