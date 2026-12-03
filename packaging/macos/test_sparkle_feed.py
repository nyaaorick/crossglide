"""Verify the signed appcast and its release handoff with disposable Ed25519 keys."""

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "release"))
import sparkle
import sparkle_feed as feed


class SignedFeed(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.stage = self.root / "release"
        self.stage.mkdir()
        self.xml = self.stage / "appcast.xml"
        self.key = self.root / "private.pem"
        subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", self.key], check=True)
        self.pin = sparkle.public_key(self.key)
        self.archive = self.stage / feed.asset_name("2.0.0", "arm64")
        self.archive.write_bytes(b"local release bytes")
        self.record = dict(repository="nyaaorick/crossglide", distribution="fixture", version="2.0.0",
                           assets=[dict(platform="macos", architecture="arm64", target="aarch64-apple-darwin",
                                        file=self.archive.name, sha256=self.digest(self.archive))])
        self.write_fixture()

    @staticmethod
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def write_fixture(self):
        (self.stage / "updater-assets.json").write_text(json.dumps(self.record))
        sparkle.generate(self.stage, self.key, self.xml, fixture=True)

    def select(self, current="1.0.0", arch="arm64"):
        return feed.select(self.xml.as_uri(), self.pin, current, arch, fixture=True)

    def test_fixture_round_trip(self):
        self.assertIsNone(self.select("2.0.0"))
        self.assertIsNone(self.select("2.0.1"))
        self.assertIsNone(self.select(arch="x86_64"))
        selected = self.select()
        self.assertEqual(selected.version, "2.0.0")
        self.assertEqual(selected.url, self.archive.as_uri())
        installed = self.root / "verified.zip"
        feed.download(selected, self.pin, installed, fixture=True)
        self.assertEqual(installed.read_bytes(), self.archive.read_bytes())

    def test_signature_boundaries(self):
        other_pin = base64.b64encode(b"z" * 32)
        with self.assertRaisesRegex(ValueError, "verification failed"):
            feed.select(self.xml.as_uri(), other_pin, "1.0.0", "arm64", fixture=True)
        with self.assertRaisesRegex(ValueError, "stable appcast URL"):
            feed.select(self.xml.as_uri(), self.pin, "1.0.0", "arm64")
        pristine = self.xml.read_bytes()
        for invalid in (pristine.split(feed.SIGNING_PREFIX)[0], pristine + b"text",
                        pristine.replace(b"2.0.0", b"2.0.1")):
            self.xml.write_bytes(invalid)
            with self.assertRaises(ValueError):
                self.select()
        self.xml.write_bytes(pristine)
        candidate = self.select()
        unsigned = self.root / "verified.zip"
        self.archive.write_bytes(b"!" * candidate.length)
        with self.assertRaisesRegex(ValueError, "verification failed"):
            feed.download(candidate, self.pin, unsigned, fixture=True)
        self.assertFalse(unsigned.exists())
        self.archive.write_bytes(b"truncated")
        with self.assertRaisesRegex(ValueError, "Interrupted"):
            feed.download(candidate, self.pin, unsigned, fixture=True)
        self.assertFalse(unsigned.exists())
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.write_fixture()

    def test_filter_mixed_signed_feed(self):
        content = self.xml.read_bytes().split(feed.SIGNING_PREFIX)[0]
        rss = ET.fromstring(content)
        channel = rss.find("channel")
        template = ET.tostring(channel.find("item"))
        for version, arch, platform, name in [
                ("11.0.3", "arm64", "macos", "test"), ("11.0.12", "arm64", "macos", "test"),
                ("21.0.0", "arm64", "windows", "test"), ("21.0.1", "x86_64", "macos", "test"),
                ("21.0.2", "arm64", "macos", "beta"), ("21.0.3-rc.1", "arm64", "macos", "test")]:
            item = ET.fromstring(template)
            item.find(feed.SPARKLE + "version").text = version
            item.find(feed.SPARKLE + "hardwareRequirements").text = arch
            item.find(feed.SPARKLE + "channel").text = name
            item.find("enclosure").set(feed.SPARKLE + "os", platform)
            item.find("enclosure").set("url", (self.stage / feed.asset_name(version, arch)).as_uri())
            channel.append(item)
        content = ET.tostring(rss)
        self.xml.write_bytes(content)
        signature = sparkle.sign(self.xml, self.key)
        self.xml.write_bytes(content + feed.SIGNING_PREFIX
                             + f"edSignature: {signature}\nlength: {len(content)}\n-->\n".encode())
        self.assertEqual(self.select().version, "11.0.12")

    def test_candidate_handoff_and_pinned_bundle(self):
        # Use the real P14 manifest builder with an isolated candidate asset directory.
        root = HERE.parents[1]
        commit = subprocess.check_output(["git", "-C", root, "rev-parse", "HEAD"], text=True).strip()
        env = dict(GITHUB_SHA=commit, GITHUB_REPOSITORY="nyaaorick/crossglide", DISTRIBUTION="candidate",
                   GITHUB_RUN_ID="1", GITHUB_RUN_ATTEMPT="1", MAC_ID="2", WINDOWS_ID="3", MAC_ARCH="arm64")
        with patch.dict(os.environ, env):
            version = sparkle.assets.source()[0]
            filename = feed.asset_name(version, "arm64")
            directory = self.root / "candidate"
            directory.mkdir()
            msi = directory / f"Crossglide-{version}-windows-x86_64.msi"
            msi.write_bytes(b"MSI fixture")
            archive = directory / filename
            for channel in ("test", "stable"):
                info = dict(SUPublicEDKey=self.pin, SUFeedURL=feed.STABLE_FEED,
                            CrossglideUpdateChannel=channel, SURequireSignedFeed=True)
                with zipfile.ZipFile(archive, "w") as bundle:
                    bundle.writestr("Crossglide.app/Contents/Info.plist", plistlib.dumps(info))
                with patch.dict(os.environ, MAC_SHA256=self.digest(archive), WINDOWS_SHA256=self.digest(msi)):
                    record = sparkle.assets.manifest()
                    (directory / "updater-assets.json").write_text(json.dumps(record))
                    if channel == "test":
                        with self.assertRaisesRegex(ValueError, "pin"):
                            sparkle.generate(directory, self.key, self.xml)
                    else:
                        sparkle.generate(directory, self.key, self.xml)
            with patch.object(feed, "open_asset", return_value=io.BytesIO(self.xml.read_bytes())):
                candidate = feed.select(feed.STABLE_FEED, self.pin, "0.0.1", "arm64")
            self.assertEqual(candidate.url, f"{feed.RELEASES}/download/v{version}/{filename}")
            with patch.object(feed, "open_asset", return_value=archive.open("rb")):
                feed.download(candidate, self.pin, self.root / "candidate.zip")
            self.assertEqual(archive.read_bytes(), (self.root / "candidate.zip").read_bytes())


if __name__ == "__main__":
    unittest.main()
