"""Build a Windows MSI inside the lifetime of an owner-approved checkout."""

import os
from pathlib import Path
import re
import subprocess
import sys


def build(source):
    if source.target != "x86_64-pc-windows-msvc":
        raise ValueError("The Windows packager requires an approved Windows x64 source")
    env = os.environ.copy()
    # The installed helper serializes access. CI supplies its warmed release cache.
    env.setdefault("CARGO_TARGET_DIR", str(Path(__file__).resolve().parent / "cargo-target"))
    thumbprint = env.get("CROSSGLIDE_PREVIEW_SIGN_THUMBPRINT", "")
    if not re.fullmatch("[a-fA-F0-9]{40}", thumbprint):
        raise ValueError("Set CROSSGLIDE_PREVIEW_SIGN_THUMBPRINT to the personal certificate thumbprint")

    def powershell(command):
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                        "$ErrorActionPreference = 'Stop'\n" + command], check=True, env=env)

    powershell(r"""
$cert = Get-Item "Cert:\CurrentUser\My\$env:CROSSGLIDE_PREVIEW_SIGN_THUMBPRINT"
if (!$cert.HasPrivateKey -or $cert.Subject -cne 'CN=Crossglide Personal Preview' -or
    $cert.Issuer -cne $cert.Subject) { throw 'Expected the local personal preview certificate' }
""")
    env["CROSSGLIDE_SIGN_THUMBPRINT"] = thumbprint
    env.pop("CROSSGLIDE_TIMESTAMP_URL", None)
    subprocess.run([sys.executable, "-I", "packaging/windows/package.py"],
                   cwd=source.checkout, check=True, env=env)
    stem = f"Crossglide-{source.version}-windows-x86_64"
    directory = source.checkout / "target/package-windows"
    env["CROSSGLIDE_PREVIEW_MSI"] = str(directory / (stem + ".msi"))
    powershell(r"""
$sig = Get-AuthenticodeSignature -LiteralPath $env:CROSSGLIDE_PREVIEW_MSI
if ($sig.Status -ne 'Valid' -or
    $sig.SignerCertificate.Thumbprint -ne $env:CROSSGLIDE_PREVIEW_SIGN_THUMBPRINT) {
    throw 'The built MSI does not have a valid signature from the local preview certificate'
}
""")
    return directory / (stem + ".json")
