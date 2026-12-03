"""Sign the verified macOS release ZIP and write a Sparkle 2.9 signed appcast."""

import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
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


def generate(directory, key, output, *, fixture=False):
    record = json.loads((directory / "updater-assets.json").read_bytes())
    if record["distribution"] != ("fixture" if fixture else "candidate"):
        raise ValueError("Release distribution differs from the requested feed")
    if record["repository"] != "nyaaorick/crossglide":
        raise ValueError("Unexpected release repository")
    if not fixture:
        # Bind signing to the verified producer IDs, digests, commit and run.
        assets.verify(directory, assets.manifest())
    version = record["version"]
    feed.version_tuple(version)
    ET.register_namespace("sparkle", feed.NAMESPACE)
    xml = ET.Element("rss", version="2.0")
    channel = ET.SubElement(xml, "channel")
    ET.SubElement(channel, "title").text = "Crossglide updates"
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
        assets.check_file(archive, asset["sha256"])
        url = ((output.resolve().parent / filename).as_uri() if fixture
               else f"{feed.RELEASES}/download/v{version}/{filename}")
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = f"Crossglide {version} ({arch})"
        ET.SubElement(item, feed.SPARKLE + "version").text = version
        ET.SubElement(item, feed.SPARKLE + "hardwareRequirements").text = arch
        if fixture:
            ET.SubElement(item, feed.SPARKLE + "channel").text = "test"
        ET.SubElement(item, "enclosure", {
            "url": url, "type": "application/octet-stream", "length": str(archive.stat().st_size),
            feed.SPARKLE + "os": "macos", feed.SPARKLE + "edSignature": sign(archive, key),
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
