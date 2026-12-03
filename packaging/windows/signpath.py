"""Build and inspect native inputs and signed results for the protected release."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

from package import ROOT, build_msi, build_tray, cargo_metadata, source_commit, write_notices
from verify_identity import verify_exe_properties, verify_msi_properties


def signed_properties(kind, path):
    script = ROOT / "packaging/windows/read-product.ps1"
    return json.loads(subprocess.check_output(
        ["pwsh", "-NoProfile", "-NonInteractive", "-File", script,
         "-" + kind, path.resolve(strict=True), "-VerifyPublisher"]))


def verify_signed_image(unsigned, signed):
    """Compare all input bytes except the PE32+ fields changed by Authenticode."""
    if unsigned[:2] != b"MZ" or len(unsigned) < 64:
        raise ValueError("Missing DOS image header")
    pe = struct.unpack_from("<I", unsigned, 0x3C)[0]
    optional = pe + 24
    if unsigned[pe:pe + 6] != b"PE\0\0\x64\x86" or len(unsigned) < optional:
        raise ValueError("Expected an x86_64 PE image")
    header_size = struct.unpack_from("<H", unsigned, pe + 20)[0]
    # PE32+ optional header: checksum at 64, directories at 112, certificate table at index 4.
    checksum = optional + 64
    directory = optional + 112 + 4 * 8
    if (header_size < 152 or len(unsigned) < optional + header_size
            or unsigned[optional:optional + 2] != b"\x0b\x02"
            or struct.unpack_from("<I", unsigned, optional + 108)[0] < 5):
        raise ValueError("Missing PE32+ certificate directory")
    if unsigned[directory:directory + 8] != bytes(8):
        raise ValueError("The release build must produce an unsigned EXE")

    if len(signed) < len(unsigned):
        raise ValueError("Truncated signed EXE")
    cert_start, cert_size = struct.unpack_from("<II", signed, directory)
    aligned_end = (len(unsigned) + 7) & ~7
    if (cert_start != aligned_end or cert_size < 8 or cert_size % 8
            or cert_start + cert_size != len(signed) or any(signed[len(unsigned):cert_start])):
        raise ValueError("Expected an appended and aligned PE certificate table")
    if (signed[:checksum] != unsigned[:checksum]
            or signed[checksum + 4:directory] != unsigned[checksum + 4:directory]
            or signed[directory + 8:len(unsigned)] != unsigned[directory + 8:]):
        raise ValueError("Signed EXE differs from the approved unsigned build")


def msi_contents(database, *, signed):
    # MSI signing may rearrange compound-file sectors and add two root streams.
    signature = ("\x05DigitalSignature",)
    signature_ex = ("\x05MsiDigitalSignatureEx",)
    streams = {tuple(path) for path in database.listdir()}
    if (signature in streams) != signed or (not signed and signature_ex in streams):
        raise ValueError("Unexpected MSI signature streams")
    storages = database.listdir(streams=False, storages=True)
    contents = {tuple(path): database.getclsid(path) for path in [[], *storages]}
    for path in streams - {signature, signature_ex}:
        with database.openstream(path) as stream:
            contents[path] = hashlib.file_digest(stream, "sha256").digest()
    return contents


def compare_signed_msi(unsigned, signed):
    import olefile  # Installed by the protected release workflow.

    with olefile.OleFileIO(str(unsigned), raise_defects=olefile.DEFECT_INCORRECT) as source:
        expected = msi_contents(source, signed=False)
    with olefile.OleFileIO(str(signed), raise_defects=olefile.DEFECT_INCORRECT) as result:
        if msi_contents(result, signed=True) != expected:
            raise ValueError("Signed MSI differs from the submitted WiX package")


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
    image = commands.add_parser("verify-exe")
    image.add_argument("exe", type=Path)
    image.add_argument("unsigned", type=Path)
    check = commands.add_parser("verify-msi")
    check.add_argument("msi", type=Path)
    check.add_argument("exe", type=Path)
    check.add_argument("unsigned", type=Path)
    args = parser.parse_args()

    os.chdir(ROOT)
    version, target_directory = cargo_metadata()
    if args.command == "build":
        commit = source_commit(ROOT)
        if commit != os.environ["GITHUB_SHA"]:
            raise ValueError("Build checkout differs from the selected release commit")
        tray = build_tray(target_directory, stable=True)
        args.exe.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(tray, args.exe)
    elif args.command == "verify-msi":
        compare_signed_msi(args.unsigned, args.msi)
        verify_signed_msi(args.msi, args.exe, version)
    else:
        verify_exe_properties(signed_properties("Exe", args.exe), version)
        if args.command == "verify-exe":
            verify_signed_image(args.unsigned.read_bytes(), args.exe.read_bytes())
        else:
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
