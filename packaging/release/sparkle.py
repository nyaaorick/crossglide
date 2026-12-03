"""Sign the verified macOS release ZIP and write a Sparkle 2.9 signed appcast."""

import argparse
import base64
import json
import os
import plistlib
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile
from xml.etree import ElementTree as ET

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import assets

sys.path.insert(0, str(HERE.parent / "macos"))
import sparkle_feed as feed


def sign(path, key):
    signature = subprocess.check_output(["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", key,
                                         "-in", path])
    if len(signature) != 64:
        raise ValueError("Expected an Ed25519 release signing key")
    return base64.b64encode(signature).decode("ascii")


def public_key(key):
    der = subprocess.check_output(["openssl", "pkey", "-in", key, "-pubout", "-outform", "DER"])
    if len(der) != 44 or not der.startswith(feed.ED25519_SPKI):
        raise ValueError("Expected an Ed25519 private key")
    return base64.b64encode(der[-32:]).decode("ascii")


def verify_stable_pin(archive, pin):
    with zipfile.ZipFile(archive) as bundle:
        info = plistlib.loads(bundle.read("Crossglide.app/Contents/Info.plist"))
    if (info.get("SUPublicEDKey") != pin or info.get("SUFeedURL") != feed.STABLE_FEED
            or info.get("CrossglideUpdateChannel") != "stable" or info.get("SURequireSignedFeed") is not True):
        raise ValueError("Release ZIP must pin this signing key and stable feed")


def generate(directory, key, output, *, fixture=False):
    if fixture:
        record = json.loads((directory / "updater-assets.json").read_bytes())
    else:
        # Use the producer receipts as signing authority throughout the operation.
        record = assets.manifest()
        assets.verify_handoffs(directory, record)
    if record["distribution"] != ("fixture" if fixture else "candidate"):
        raise ValueError("Release distribution differs from the requested feed")
    if record["repository"] != "nyaaorick/crossglide":
        raise ValueError("Unexpected release repository")
    version = record["version"]
    feed.version_tuple(version)
    ET.register_namespace("sparkle", feed.NAMESPACE)
    xml = ET.Element("rss", version="2.0")
    channel = ET.SubElement(xml, "channel")
    ET.SubElement(channel, "title").text = "Crossglide updates"
    pin = public_key(key)
    seen = set()
    for asset in record["assets"]:
        if asset["platform"] != "macos":
            continue
        arch = asset["architecture"]
        filename = feed.asset_name(version, arch)
        if (arch not in feed.TARGETS or asset["target"] != feed.TARGETS[arch]
                or asset["file"] != filename or arch in seen):
            raise ValueError("Unexpected macOS release target or filename")
        seen.add(arch)
        archive = directory / filename
        # Hash, inspect and sign the very same bytes, even if the input is replaced.
        if archive.is_symlink() or not archive.is_file():
            raise ValueError("Expected a regular macOS release ZIP")
        with tempfile.NamedTemporaryFile() as snapshot:
            with archive.open("rb") as source:
                shutil.copyfileobj(source, snapshot)
            snapshot.flush()
            path = Path(snapshot.name)
            assets.check_file(path, asset["sha256"])
            if not fixture:
                verify_stable_pin(path, pin)
            signature = sign(path, key)
            length = path.stat().st_size
        url = ((output.resolve().parent / filename).as_uri() if fixture
               else f"{feed.RELEASES}/download/v{version}/{filename}")
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = f"Crossglide {version} ({arch})"
        ET.SubElement(item, feed.SPARKLE + "version").text = version
        ET.SubElement(item, feed.SPARKLE + "hardwareRequirements").text = arch
        if fixture:
            ET.SubElement(item, feed.SPARKLE + "channel").text = "test"
        ET.SubElement(item, "enclosure", {
            "url": url, "type": "application/octet-stream", "length": str(length),
            feed.SPARKLE + "os": "macos", feed.SPARKLE + "edSignature": signature,
        })
    if not seen:
        raise ValueError("No macOS release ZIP")
    ET.indent(xml)
    payload = ET.tostring(xml, encoding="utf-8", xml_declaration=True) + b"\n"
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            signature = sign(temporary, key)
            stream.write(feed.SIGNING_PREFIX + f"edSignature: {signature}\nlength: {len(payload)}\n-->\n".encode())
            stream.flush()
            os.replace(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--key", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--fixture", action="store_true")
    args = parser.parse_args()
    generate(args.directory, args.key, args.output, fixture=args.fixture)
