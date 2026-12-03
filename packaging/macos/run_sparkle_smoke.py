"""Build a second installed test version from HEAD and run the native Sparkle smoke."""

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib


ROOT = Path(__file__).resolve().parents[2]


def run(baseline):
    with tempfile.TemporaryDirectory() as temporary:
        checkout = Path(temporary) / "source"
        subprocess.run(["git", "clone", "--quiet", "--local", "--no-tags", ROOT, checkout], check=True)
        manifest = checkout / "Cargo.toml"
        source = manifest.read_text()
        old = tomllib.loads(source)["workspace"]["package"]["version"]
        series, patch = old.rsplit(".", 1)
        new = f"{series}.{int(patch) + 1}"
        if not baseline.name.startswith(f"Crossglide-{old}-macos-"):
            raise ValueError("Pass the downloaded ad-hoc ZIP built from the current checkout")
        manifest.write_text(source.replace(f'version = "{old}"', f'version = "{new}"', 1))
        lock = checkout / "Cargo.lock"
        lock.write_text(re.sub(r'(name = "crossglide-[^"]+"\nversion = ")' + re.escape(old) + '"',
                               lambda m: m[1] + new + '"', lock.read_text()))
        env = dict(os.environ, CARGO_TARGET_DIR=str(ROOT / "target"), CROSSGLIDE_SIGN_IDENTITY="-")
        env.pop("CROSSGLIDE_NOTARY_PROFILE", None)
        subprocess.run([sys.executable, "-B", "packaging/macos/package.py"], cwd=checkout, env=env, check=True)
        candidate, = (checkout / "target/package-macos").glob("*.zip")
        subprocess.run([sys.executable, "-B", ROOT / "packaging/macos/test_sparkle_installed.py",
                        "--native", baseline, candidate], check=True)


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve(strict=True))
