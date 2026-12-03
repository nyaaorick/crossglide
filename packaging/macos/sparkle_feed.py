"""Read a signed Sparkle 2.9 appcast and verify its selected release ZIP."""

import base64
from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib import parse, request
from xml.etree import ElementTree as ET


RELEASES = "https://github.com/nyaaorick/crossglide/releases"
STABLE_FEED = RELEASES + "/latest/download/appcast.xml"
NAMESPACE = "http://www.andymatuschak.org/xml-namespaces/sparkle"
SPARKLE = "{" + NAMESPACE + "}"
TARGETS = {"arm64": "aarch64-apple-darwin", "x86_64": "x86_64-apple-darwin"}
VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")
SIGNING_PREFIX = b"<!-- sparkle-signatures:\n"
ED25519_SPKI = bytes.fromhex("302a300506032b6570032100")
MAX_FEED = 4 * 1024 * 1024


@dataclass(frozen=True)
class Candidate:
    version: str
    url: str
    length: int
    signature: str


def version_tuple(version):
    if not VERSION.fullmatch(version):
        raise ValueError("Expected a stable MAJOR.MINOR.PATCH version")
    return tuple(int(part) for part in version.split("."))


def asset_name(version, arch):
    return f"Crossglide-{version}-macos-{arch}.zip"


def verify(path, public_key, signature):
    key = base64.b64decode(public_key, validate=True)
    sig = base64.b64decode(signature, validate=True)
    if len(key) != 32 or len(sig) != 64:
        raise ValueError("Invalid Ed25519 public key or signature size")
    # RFC 8410 SubjectPublicKeyInfo for a raw Ed25519 public key.
    with tempfile.TemporaryDirectory() as temporary:
        key_file = Path(temporary) / "public.der"
        sig_file = Path(temporary) / "signature"
        key_file.write_bytes(ED25519_SPKI + key)
        sig_file.write_bytes(sig)
        result = subprocess.run(["openssl", "pkeyutl", "-verify", "-rawin", "-pubin",
                                 "-keyform", "DER", "-inkey", key_file, "-sigfile", sig_file,
                                 "-in", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode:
            raise ValueError("Sparkle Ed25519 verification failed (requires OpenSSL 3)")


class HTTPSRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if parse.urlsplit(newurl).scheme != "https":
            raise ValueError("Insecure release redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_asset(url, fixture):
    parts = parse.urlsplit(url)
    if fixture:
        if parts.scheme != "file" or parts.netloc or not parts.path.startswith("/") or parts.query or parts.fragment:
            raise ValueError("Fixture feed requires an absolute local file URL")
        return Path(request.url2pathname(parts.path)).open("rb")
    if parts.scheme != "https":
        raise ValueError("Release asset requires HTTPS")
    return request.build_opener(HTTPSRedirect()).open(url, timeout=30)


def select(feed_url, public_key, current, arch, *, fixture=False):
    installed = version_tuple(current)
    if arch not in TARGETS:
        raise ValueError("Unsupported installed architecture")
    if not fixture and feed_url != STABLE_FEED:
        raise ValueError("Unexpected stable appcast URL")
    with open_asset(feed_url, fixture) as stream:
        signed = stream.read(MAX_FEED + 1)
    if len(signed) > MAX_FEED:
        raise ValueError("Appcast is too large")
    content, _, trailer = signed.rpartition(SIGNING_PREFIX)
    match = re.fullmatch(rb"edSignature: ([A-Za-z0-9+/=]+)\nlength: ([0-9]+)\n-->\n?", trailer)
    if not content or not match or int(match[2]) != len(content):
        raise ValueError("Invalid Sparkle feed signature block")
    with tempfile.NamedTemporaryFile() as xml:
        xml.write(content)
        xml.flush()
        verify(xml.name, public_key, match[1])
    try:
        root = ET.fromstring(content)
    except ET.ParseError as error:
        raise ValueError("Malformed Sparkle appcast") from error
    if root.tag != "rss" or root.find("channel") is None:
        raise ValueError("Invalid Sparkle RSS feed")

    candidates = {}
    for item in root.findall("./channel/item"):
        version = item.findtext(SPARKLE + "version", "")
        if not VERSION.fullmatch(version) or version_tuple(version) <= installed:
            continue
        if item.findtext(SPARKLE + "channel") != ("test" if fixture else None):
            continue
        enclosure = item.find("enclosure")
        if (enclosure is None or enclosure.get(SPARKLE + "os") != "macos"
                or item.findtext(SPARKLE + "hardwareRequirements") != arch):
            continue
        filename = asset_name(version, arch)
        url = enclosure.get("url")
        expected = (parse.urljoin(feed_url, filename) if fixture
                    else f"{RELEASES}/download/v{version}/{filename}")
        if url != expected:
            raise ValueError("Enclosure differs from the release asset for this version and target")
        length = int(enclosure.get("length", "0"))
        if length <= 0 or version in candidates:
            raise ValueError("Invalid length or duplicate update for this version and target")
        candidates[version] = Candidate(version, url, length, enclosure.attrib[SPARKLE + "edSignature"])
    if candidates:
        return candidates[max(candidates, key=version_tuple)]
    return None


def download(candidate, public_key, destination, *, fixture=False):
    """Make a new file available only after its length and signature pass."""
    with tempfile.NamedTemporaryFile(dir=destination.parent) as archive:
        remaining = candidate.length
        with open_asset(candidate.url, fixture) as stream:
            while remaining:
                chunk = stream.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ValueError("Interrupted release download")
                archive.write(chunk)
                remaining -= len(chunk)
            if stream.read(1):
                raise ValueError("Release download exceeds its signed length")
        archive.flush()
        verify(archive.name, public_key, candidate.signature)
        os.link(archive.name, destination)
