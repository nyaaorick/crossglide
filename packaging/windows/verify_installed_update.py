"""Exercise installed MSI update and agent-start recovery on the Windows package runner."""

from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import runpy
import shutil
import ssl
import subprocess
import sys
import tempfile
from threading import Thread
import time
import tomllib

ROOT = Path(__file__).resolve().parents[2]
PREVIEW = ROOT / "packaging/preview/windows"
sys.path.insert(0, str(PREVIEW))
import native
from verify_ci import publish_fixtures

package = runpy.run_path(str(ROOT / "packaging/windows/package.py"))
assets = runpy.run_path(str(ROOT / "packaging/release/assets.py"))
BASE, UPDATE, BROKEN = "0.251.1", "0.251.2", "0.251.3"


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build_releases(directory):
    repo = publish_fixtures(directory, (BASE, UPDATE, BROKEN))
    target = Path(os.environ["CARGO_TARGET_DIR"])
    pin = os.environ["CROSSGLIDE_SIGN_THUMBPRINT"]
    os.chdir(repo)
    results = {}
    try:
        for version in (BASE, UPDATE, BROKEN):
            subprocess.run(["git", "checkout", "--quiet", "--detach", f"personal/v{version}"], check=True)
            env = dict(os.environ, CROSSGLIDE_UPDATE_TEST_THUMBPRINT=pin)
            if version == BROKEN:
                env["CROSSGLIDE_UPDATE_FIXTURE_AGENT_FAILURE"] = "1"
            subprocess.run(["cargo", "build", "--locked", "--release", "--target", package["TARGET"],
                            "-p", "crossglide-ui", "--features", "msi-update-fixture"], env=env, check=True)
            stage = directory / version
            stage.mkdir()
            exe = stage / "crossglide.exe"
            shutil.copyfile(target / package["TARGET"] / "release/crossglide.exe", exe)
            package["sign"](exe, pin, None)
            for notice in ("THIRD-PARTY.txt", "COPYRIGHT-library.html"):
                shutil.copyfile(Path(os.environ["TEMP"]) / "crossglide-upgrade" / notice, stage / notice)
            msi = stage / f"Crossglide-{version}-windows-x86_64.msi"
            package["build_msi"](stage, msi, version)
            package["sign"](msi, pin, None)
            # Produce the manifest via the same code as the GitHub Release assembly job.
            os.environ.update(GITHUB_SHA=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                              DISTRIBUTION="fixture", MAC_ARCH="arm64", MAC_SHA256="0" * 64,
                              MAC_ID="1", WINDOWS_ID="2", WINDOWS_SHA256=sha(msi))
            metadata = stage / "updater-assets.json"
            metadata.write_text(json.dumps(assets["manifest"]()), encoding="utf-8")
            results[version] = metadata, msi, sha(exe)
    finally:
        os.chdir(ROOT)
    return results


@contextmanager
def interrupted_feed(directory, manifest, msi):
    """Serve a valid manifest, then close the TLS connection partway through its MSI."""
    cert = directory / "localhost.pem"
    key = directory / "localhost.key"
    openssl = Path(os.environ["ProgramFiles"]) / "Git/usr/bin/openssl.exe"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=Crossglide loopback fixture", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-addext", "extendedKeyUsage=serverAuth", "-keyout", key, "-out", cert], check=True)
    fingerprint = hashlib.sha1(ssl.PEM_cert_to_DER_cert(cert.read_text("ascii"))).hexdigest()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in ("/updater-assets.json", "/" + msi.name):
                self.send_error(404)
                return
            source = manifest if self.path == "/updater-assets.json" else msi
            self.send_response(200)
            self.send_header("Content-Length", str(source.stat().st_size))
            self.end_headers()
            with source.open("rb") as stream:
                self.wfile.write(stream.read() if source == manifest else stream.read(4096))
            self.server.requests_seen.append(self.path)

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    subprocess.run(["certutil", "-addstore", "-f", "Root", cert], check=True)
    try:
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.requests_seen = []
            server.socket = context.wrap_socket(server.socket, server_side=True)
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                yield f"https://127.0.0.1:{server.server_port}/updater-assets.json"
                assert "/updater-assets.json" in server.requests_seen and "/" + msi.name in server.requests_seen
            finally:
                server.shutdown()
                worker.join()
    finally:
        subprocess.run(["certutil", "-delstore", "Root", fingerprint], check=True)


def wait(check, message, timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(.25)
    raise RuntimeError(message)


def running(version):
    # Read the path and product version through the actual running process.
    output = native._powershell(r"""
        $exe = Join-Path $env:LOCALAPPDATA 'Crossglide\crossglide.exe'
        foreach ($p in @(Get-Process crossglide -ErrorAction SilentlyContinue)) {
            if ($p.Path -eq $exe -and $p.MainModule.FileVersionInfo.ProductVersion -eq $env:CHECK_VERSION) {
                $p.Id
            }
        }
    """, env=dict(os.environ, CHECK_VERSION=version))
    pids = output.splitlines()
    return int(pids[0]) if len(pids) == 1 else None


def exercise(directory, releases):
    import winreg

    data = Path(os.environ["APPDATA"]) / "crossglide"
    log = data / "agent.log"
    exe = native._exe()
    state = Path(os.environ["LOCALAPPDATA"]) / "CrossglideUpdateTest/state.json"
    assert native.installed_version() == "uninstalled" and not state.exists()
    agent = Path(os.environ["CARGO_TARGET_DIR"]) / package["TARGET"] / "release/crossglide-agent.exe"
    peer_dir = Path(os.environ["TEMP"]) / "crossglide-peer"
    config = tomllib.loads((data / "agent.toml").read_text("utf-8"))
    assert config["touch"]["enabled"] is False
    peer_pin = subprocess.check_output([agent, "--config-dir", peer_dir, "fingerprint"], text=True).strip()
    assert config["peer_fingerprint"] == peer_pin
    preserved = {data / n: sha(data / n) for n in ("agent.toml", "cert.pem", "key.pem")}
    pattern = f':{config["port"]}; max datagram'.encode()
    native.install(releases[BASE][1])
    peer = subprocess.Popen([agent, "--config-dir", peer_dir, "run"])

    def paired(version, offset):
        pid = wait(lambda: running(version), f"No installed tray running version {version}")
        def connected():
            if peer.poll() is not None:
                raise RuntimeError("Paired peer stopped")
            with log.open("rb") as stream:
                stream.seek(offset)
                return any(b"connected to " in line and pattern in line for line in stream)
        wait(connected, f"No new pinned peer handshake after starting {version}")
        assert native.installed_pids() == {pid} and sha(exe) == releases[version][2]
        assert native.installed_version() == version and all(sha(p) == h for p, h in preserved.items())
        print(f"Verified paired PID {pid}, version {version}, path {exe}", flush=True)
        return pid

    def launch(version, login=False):
        offset = log.stat().st_size
        command = native.read_login()["text"] if login else [exe]
        process = subprocess.Popen(command)
        assert paired(version, offset) == process.pid
        return process.pid

    def quit(pid):
        subprocess.run([sys.executable, ROOT / "packaging/windows/tray_menu.py", str(pid), "Quit Crossglide"],
                       check=True, timeout=45)
        wait(lambda: pid not in native.installed_pids(), "Installed tray did not quit")

    def update(expected, *args):
        result = subprocess.run([exe, "update", *args], timeout=100)
        if result.returncode != expected:
            raise RuntimeError(f"update {args} exited with {result.returncode}, expected {expected}")

    def committed(version):
        if not state.exists():
            return False
        status = json.loads(state.read_bytes())
        return status["phase"] == "current" and status["current"]["version"] == version

    try:
        baseline, original, _ = releases[BASE]
        candidate, msi, _ = releases[UPDATE]
        # Keep the fault-injection cases independent of the periodic worker.
        disabled = data / "automatic-updates-disabled"
        disabled.touch(exist_ok=False)
        pid = launch(BASE)
        update(0, "prepare", baseline, original)
        with interrupted_feed(directory, candidate, msi) as url:
            update(1, "prepare", url, original)
        quit(pid)
        pid = launch(BASE)
        # The same origin now has no listener.
        faults = [("offline", url)]
        for case in ("corrupt", "wrong-publisher"):
            folder = directory / case
            folder.mkdir()
            altered = folder / msi.name
            shutil.copyfile(msi, altered)
            record = json.loads(candidate.read_bytes())
            if case == "wrong-publisher":
                package["sign"](altered, os.environ["CROSSGLIDE_OTHER_FIXTURE_THUMBPRINT"], None)
                # This input passes the download digest and system trust checks.
                windows = next(a for a in record["assets"] if a["platform"] == "windows")
                windows["sha256"] = sha(altered)
            else:
                with altered.open("rb+") as stream:
                    stream.write(b"BAD!")
            manifest = folder / "updater-assets.json"
            manifest.write_text(json.dumps(record), encoding="utf-8")
            faults.append((case, manifest))

        for case, manifest in faults:
            update(1, "prepare", manifest, original)
            quit(pid)
            pid = launch(BASE)
            print(f"Original paired tray restarted after {case}", flush=True)

        quit(pid)
        fixture = state.parent / "fixture"
        fixture.mkdir(parents=True)
        shutil.copyfile(candidate, fixture / "updater-assets.json")
        shutil.copyfile(msi, fixture / msi.name)
        shutil.copyfile(original, fixture / "installed.msi")
        disabled.unlink()
        pid = launch(BASE)
        native.restore_login({"text": '"C:\\Previous installation\\crossglide.exe"', "type": winreg.REG_SZ})
        offset = log.stat().st_size
        wait(lambda: committed(UPDATE), "Automatic update did not restart and commit the paired tray", 180)
        assert pid not in native.installed_pids()
        pid = paired(UPDATE, offset)
        assert native.read_login()["text"] == f'"{exe}"'
        quit(pid)
        pid = launch(UPDATE, login=True)

        saved = {"text": f'"{exe}" --login-recovery-fixture', "type": winreg.REG_SZ}
        native.restore_login(saved)
        update(10, "prepare", releases[BROKEN][0])
        update(0, "commit")
        quit(pid)
        failed_pid = wait(lambda: running(BROKEN), "The failing agent trial never launched")
        offset = log.stat().st_size
        wait(lambda: committed(UPDATE), "Updater did not automatically reinstall the working MSI", 140)
        restored_pid = paired(UPDATE, offset)
        assert restored_pid != failed_pid and native.read_login() == saved
        quit(restored_pid)
        quit(launch(UPDATE, login=True))
    finally:
        peer.terminate()
        peer.wait()
    native.uninstall(releases[UPDATE][1])
    assert native.installed_version() == "uninstalled"


if __name__ == "__main__":
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("Run after verify.ps1 on the disposable Windows package runner")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        try:
            exercise(root, build_releases(root))
        except Exception:
            log = Path(os.environ["LOCALAPPDATA"]) / "CrossglideUpdateTest/updater.log"
            if log.is_file():
                print(log.read_text("utf-8", errors="replace")[-8000:], file=sys.stderr)
            raise
