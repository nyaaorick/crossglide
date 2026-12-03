"""Build and inspect native inputs and signed results for the protected release."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from package import ROOT, build_msi, build_tray, cargo_metadata, source_commit, write_notices
from verify_identity import verify_exe_properties, verify_msi_properties


def signed_properties(kind, path):
    script = ROOT / "packaging/windows/read-product.ps1"
    return json.loads(subprocess.check_output(
        ["pwsh", "-NoProfile", "-NonInteractive", "-File", script,
         "-" + kind, path.resolve(strict=True), "-VerifyPublisher"]))


def verify_signed_msi(msi, approved_exe, version):
    verify_msi_properties(signed_properties("Msi", msi), version)
    with tempfile.TemporaryDirectory() as directory:
        subprocess.run(["msiexec.exe", "/a", msi.resolve(), "/qn", "/norestart",
                        f"TARGETDIR={directory}"], check=True)
        trays = list(Path(directory).rglob("crossglide.exe"))
        if len(trays) != 1:
            raise ValueError(f"Expected one extracted Crossglide tray, found {len(trays)}")
        verify_exe_properties(signed_properties("Exe", trays[0]), version)
        if trays[0].read_bytes() != approved_exe.read_bytes():
            raise ValueError("Extracted tray differs from the signed WiX input")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("build").add_argument("exe", type=Path)
    pack = commands.add_parser("package")
    pack.add_argument("exe", type=Path)
    pack.add_argument("msi", type=Path)
    commands.add_parser("verify-exe").add_argument("exe", type=Path)
    check = commands.add_parser("verify-msi")
    check.add_argument("msi", type=Path)
    check.add_argument("exe", type=Path)
    args = parser.parse_args()

    os.chdir(ROOT)
    version, target_directory = cargo_metadata()
    if args.command == "build":
        commit = source_commit(ROOT)
        if commit != os.environ["GITHUB_SHA"]:
            raise ValueError("Build checkout differs from the selected release commit")
        tray = build_tray(target_directory)
        args.exe.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(tray, args.exe)
    elif args.command == "verify-msi":
        verify_signed_msi(args.msi, args.exe, version)
    else:
        verify_exe_properties(signed_properties("Exe", args.exe), version)
        if args.command == "package":
            args.msi.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=args.msi.parent) as directory:
                stage = Path(directory).resolve()
                shutil.copyfile(args.exe, stage / "crossglide.exe")
                write_notices(stage)
                candidate = stage / args.msi.name
                build_msi(stage, candidate, version)
                candidate.replace(args.msi)


if __name__ == "__main__":
    main()
