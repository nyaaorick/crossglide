"""Resolve a personal preview for a trusted, locally installed build consumer."""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import tempfile
import tomllib


INSTALL = Path(__file__).resolve().parent
REPOSITORY = "nyaaorick/crossglide"
REMOTE = f"https://github.com/{REPOSITORY}.git"
HOSTS = {
    ("Darwin", "arm64"): "aarch64-apple-darwin",
    ("Darwin", "x86_64"): "x86_64-apple-darwin",
    ("Windows", "amd64"): "x86_64-pc-windows-msvc",
}


class Rejected(ValueError):
    pass


@dataclass(frozen=True)
class Source:
    checkout: Path
    version: str
    target: str
    commit: str


def version_tuple(value):
    if not re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", value):
        raise Rejected("Expected a numeric major.minor.patch version")
    return tuple(map(int, value.split(".")))


def git(directory, *args):
    # A fresh repository and empty Git config exclude URL rewrites, filters,
    # hooks, replacement objects and alternative signature verification programs.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_ATTR_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    return subprocess.check_output(
        ["git", "-c", "core.attributesFile=" + os.devnull, "-c", "core.autocrlf=false",
         "-c", "fetch.fsckObjects=true", *args], cwd=directory, env=env)


def newest_version(installed):
    """Find the highest numeric personal tag. Only verified_source authorizes a build."""
    current = version_tuple(installed)
    with tempfile.TemporaryDirectory(prefix="crossglide-discover-") as tmp:
        refs = git(tmp, "ls-remote", "--refs", REMOTE, "refs/tags/personal/v*")
    versions = []
    for line in refs.splitlines():
        match = re.fullmatch(rb"[0-9a-f]{40}\trefs/tags/personal/v([0-9.]+)", line)
        if match:
            version = match[1].decode("ascii")
            try:
                parts = version_tuple(version)
            except ValueError:
                continue
            if parts > current:
                versions.append((parts, version))
    return max(versions)[1] if versions else None


def approved_commit(db, tag, version, target, signers):
    raw = git(db, "cat-file", "tag", tag)
    signed, marker, armor = raw.partition(b"-----BEGIN SSH SIGNATURE-----\n")
    if not marker:
        raise Rejected("Expected an SSH-signed annotated tag")
    signature = signers.parent / "tag.sig"
    signature.write_bytes(marker + armor)
    subprocess.run(["ssh-keygen", "-Y", "verify", "-f", str(signers), "-I", "owner",
                    "-n", "git", "-s", str(signature)], input=signed,
                   stdout=subprocess.DEVNULL, check=True)
    header, message = signed.decode("utf-8").split("\n\n", 1)
    name = f"personal/v{version}"
    match = re.fullmatch(
        rf"object ([0-9a-f]{{40}})\ntype commit\ntag {re.escape(name)}\ntagger [^\n]+", header)
    if not match:
        raise Rejected("Tag must directly approve a commit under the requested name")
    # The signed Git headers already carry the exact commit and version.
    fields = message.splitlines()
    if (len(fields) != 3 or fields[:2] != [f"repository {REPOSITORY}", "channel personal"]
            or not fields[2].startswith("targets ")):
        raise Rejected("Unexpected repository, channel or approval format")
    targets = fields[2].removeprefix("targets ").split(" ")
    if target not in targets or not set(targets) <= set(HOSTS.values()):
        raise Rejected("Approval does not cover this host target")
    return match[1]


def check_tree(db, checkout, commit):
    expected = {}
    directories = set()
    for entry in git(db, "ls-tree", "-rtz", commit).split(b"\0"):
        if entry:
            header, name = entry.split(b"\t", 1)
            mode, kind, oid = header.split()
            if kind == b"tree":
                directories.add(name)
                continue
            if kind != b"blob" or mode not in (b"100644", b"100755"):
                raise Rejected("Preview sources must contain ordinary files")
            expected[name] = (mode, oid.decode("ascii"))

    for path in checkout.rglob("*"):
        # Git names are case-sensitive even when the host's Path objects are not.
        name = os.fsencode(path.relative_to(checkout).as_posix())
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode) and name in directories and not path.is_symlink():
            directories.remove(name)
            continue
        if name not in expected or not stat.S_ISREG(info.st_mode):
            raise Rejected(f"Unexpected checkout entry: {path}")
        mode, oid = expected.pop(name)
        if os.name != "nt" and bool(info.st_mode & stat.S_IXUSR) != (mode == b"100755"):
            raise Rejected(f"Executable bit changed: {path}")
        digest = hashlib.sha1(f"blob {info.st_size}\0".encode())
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
        if digest.hexdigest() != oid:
            raise Rejected(f"Checkout bytes differ from signed source: {path}")
    if expected or directories:
        raise Rejected("Checkout is missing signed entries")


def check_version(checkout, version):
    def read(path):
        with (checkout / path).open("rb") as stream:
            return tomllib.load(stream)

    workspace = read("Cargo.toml")["workspace"]
    if workspace["package"]["version"] != version:
        raise Rejected("Signed version differs from the workspace version")

    local_versions = {}
    for package in read("Cargo.lock")["package"]:
        if "source" not in package:
            local_versions.setdefault(package["name"], []).append(package["version"])

    # Start outside the checkout so Cargo does not load candidate .cargo config
    # or rustup toolchain overrides. Metadata reads manifests without building.
    metadata = json.loads(subprocess.check_output(
        ["cargo", "metadata", "--locked", "--offline", "--no-deps", "--format-version", "1",
         "--manifest-path", str(checkout / "Cargo.toml")], cwd=checkout.parent))
    packages = {package["id"]: package for package in metadata["packages"]}
    ui_found = False
    for member in metadata["workspace_members"]:
        package = packages[member]
        manifest = Path(package["manifest_path"]).resolve()
        if not manifest.is_relative_to(checkout.resolve()):
            raise Rejected("Workspace members must be inside the signed checkout")
        name = package["name"]
        if manifest == (checkout / "crates/ui/Cargo.toml").resolve() and name == "crossglide-ui":
            ui_found = True
        if (package["version"] != version or local_versions.get(name) != [version]
                or read(manifest)["package"]["version"] != {"workspace": True}):
            raise Rejected(f"Workspace member {name} must inherit and lock version {version}")
    if not ui_found:
        raise Rejected("Expected the Crossglide UI workspace member")


@contextmanager
def verified_source(version):
    """Yield an exact checkout for the duration of one local preparation."""
    requested = version_tuple(version)
    installed = (INSTALL / "installed-version").read_text("ascii").strip()
    if installed != "uninstalled" and requested <= version_tuple(installed):
        raise Rejected("Upgrade requires a newer version")
    target = HOSTS.get((platform.system(), platform.machine().lower()))
    if not target:
        raise Rejected("Unsupported personal preview host")
    key = (INSTALL / "owner.pub").read_text("ascii").strip()
    match = re.fullmatch(r"(ssh-ed25519 [A-Za-z0-9+/]+=*)(?: [^\r\n]*)?", key)
    if not match:
        raise Rejected("Expected one pinned Ed25519 public key")

    with tempfile.TemporaryDirectory(prefix="crossglide-preview-") as tmp:
        root = Path(tmp)
        db = root / "repository"
        checkout = root / "source"
        checkout.mkdir()
        signers = root / "allowed_signers"
        signers.write_text(f"owner {match[1]}\n", encoding="ascii")
        git(root, "init", "-q", "--bare", "--template=", str(db))
        ref = f"refs/tags/personal/v{version}"
        advertised = git(db, "ls-remote", "--refs", "--exit-code", REMOTE, ref).decode()
        result = re.fullmatch(rf"([0-9a-f]{{40}})\t{re.escape(ref)}\n", advertised)
        if not result:
            raise Rejected("Expected one immutable tag object")
        tag = result[1]
        git(db, "fetch", "--quiet", "--no-tags", "--depth=1", REMOTE, tag)
        commit = approved_commit(db, tag, version, target, signers)
        git(db, f"--work-tree={checkout}", "checkout", "--quiet", "--detach", commit)
        check_tree(db, checkout, commit)
        check_version(checkout, version)
        yield Source(checkout, version, target, commit)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    try:
        with verified_source(parser.parse_args().version) as source:
            print(f"Verified {source.version} for {source.target} at {source.commit}")
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Preview rejected: {error}\n")
