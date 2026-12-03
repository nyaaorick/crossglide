"""Replace the runner package with the reviewed SignPath result before the installed audit."""

import argparse
import json
import os
from pathlib import Path
import shutil
from uuid import UUID

import gate


def stage_signed(stage, msi, receipt, publisher):
    identity = gate.identity()
    if not publisher.strip():
        raise ValueError("Missing approved Windows update publisher")
    gate.require_fields(receipt, {
        "repository": "nyaaorick/crossglide", "commit": identity["commit"],
        "version": identity["version"], "target": identity["target"],
        "file": "Crossglide.msi", "publisher": publisher, "sha256": gate.digest(msi),
    }, "Protected SignPath result")
    if UUID(receipt["exe_request_id"]) == UUID(receipt["msi_request_id"]):
        raise ValueError("Expected separate approved SignPath requests")
    exe_hash = gate.checked(receipt["exe_sha256"], r"[a-f0-9]{64}", "signed EXE hash")
    package, manifest, checksum = gate.paths(stage, identity)
    data = json.loads(manifest.read_bytes())
    gate.require_fields(data, {key: identity[key] for key in ("commit", "version", "target", "file")},
                        "Local package identity")
    data.update(sha256=receipt["sha256"], exe_sha256=exe_hash)
    shutil.copyfile(msi, package)
    manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    checksum.write_bytes(f"{data['sha256']}  {package.name}\n".encode())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path)
    parser.add_argument("msi", type=Path)
    parser.add_argument("receipt", type=Path)
    args = parser.parse_args()
    stage_signed(args.stage, args.msi, json.loads(args.receipt.read_bytes()), os.environ["SIGNPATH_PUBLISHER"])
