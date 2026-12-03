"""在两个隔离的用户目录验收下载到本机的 macOS 测试包。"""

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import plistlib
import signal
import socket
import subprocess
import sys
import tempfile
import time

from package import FIXTURE_NOTICE, ROOT, notices


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def wait(check):
    for _ in range(200):
        result = check()
        if result:
            return result
        time.sleep(0.1)
    raise RuntimeError(f"等待超时：{check}")


def free_port():
    while True:
        with socket.socket(type=socket.SOCK_DGRAM) as first, socket.socket(type=socket.SOCK_DGRAM) as second:
            first.bind(("127.0.0.1", 0))
            port = first.getsockname()[1]
            if port < 65535:
                try:
                    second.bind(("127.0.0.1", port + 1))
                except OSError:
                    continue
                return port


class Installation:
    def __init__(self, home, archive):
        self.home = home
        self.app = home / "Applications/Crossglide.app"
        self.exe = self.app / "Contents/MacOS/crossglide"
        self.config = home / "Library/Application Support/crossglide"
        self.plist = home / "Library/LaunchAgents/com.crossglide.tray.plist"
        self.app.parent.mkdir(parents=True)
        run("ditto", "-x", "-k", archive, self.app.parent)
        run("codesign", "--verify", "--strict", "--verbose=2", self.app)

    def pid(self):
        result = subprocess.run(["/usr/sbin/lsof", "-t", self.config / "crossglide.lock"],
                                capture_output=True, text=True)
        return int(result.stdout.splitlines()[0]) if result.stdout else None

    def log(self):
        log = self.config / "agent.log"
        return log.read_text() if log.exists() else ""

    def start(self):
        run("open", "-n", "-g", "--env", f"HOME={self.home}", self.app)
        wait(self.pid)

    def stop(self):
        pid = self.pid()
        if pid:
            os.kill(pid, signal.SIGTERM)
            wait(lambda: not self.pid())

    def first_launch(self):
        assert not self.config.exists() and not self.plist.exists()
        self.start()
        wait(lambda: "fingerprint is " in self.log())
        fingerprint = self.log().split("fingerprint is ")[-1].splitlines()[0].strip()
        assert len(fingerprint.split(":")) == 32 and (self.config / "agent.toml").is_file()
        self.stop()
        return fingerprint

    def pair(self, fingerprint, role, port):
        (self.config / "agent.toml").write_text(
            f'role="{role}"\npeer_fingerprint="{fingerprint}"\nport={port}\n'
            'server="127.0.0.1"\n[touch]\nenabled=false\n')


def check_resource(resource, expected):
    if not resource.is_file():
        raise ValueError(f"Missing resource: {resource.name}")
    if resource.read_bytes() != expected.read_bytes():
        raise ValueError(f"Resource differs from expected contents: {resource.name}")


def verify_resources(resources, target):
    check_resource(resources / "LICENSE", ROOT / "LICENSE")
    sysroot = Path(output("rustc", "--print", "sysroot"))
    check_resource(resources / "COPYRIGHT-library.html", sysroot / "share/doc/rust/COPYRIGHT-library.html")
    metadata = json.loads(output("cargo", "metadata", "--locked", "--format-version", "1",
                                 "--filter-platform", target))
    with tempfile.TemporaryDirectory() as work:
        expected = Path(work)
        notices(expected, metadata["packages"], target)
        check_resource(resources / "THIRD-PARTY.txt", expected / "THIRD-PARTY.txt")


def verify_bundle(mac, manifest, fixture, production=False):
    info = plistlib.loads((mac.app / "Contents/Info.plist").read_bytes())
    assert info["CFBundleShortVersionString"] == manifest["version"]
    assert info["CFBundleIdentifier"] == manifest["bundle_id"] == "com.crossglide.tray"
    assert output("lipo", "-archs", mac.exe) == manifest["architecture"] == output("uname", "-m")
    assert "host: " + manifest["target"] in output("rustc", "-vV").splitlines()
    signature = run("codesign", "-dvv", mac.app, capture_output=True, text=True).stderr
    print(signature, flush=True)
    assert "Identifier=com.crossglide.tray" in signature
    if production:
        requirement = ("anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6] exists"
                       " and certificate leaf[field.1.2.840.113635.100.6.1.13] exists")
        run("codesign", "--verify", "--strict", "-R=" + requirement, mac.app)
        assert "(runtime)" in signature and "Timestamp=" in signature
        run("xcrun", "stapler", "validate", mac.app)
        run("spctl", "--assess", "--type", "execute", "--verbose=4", mac.app)
    else:
        assert "adhoc" in signature
    resources = mac.app / "Contents/Resources"
    if fixture:
        check_resource(resources / "LICENSE", ROOT / "LICENSE")
        assert (resources / "THIRD-PARTY.txt").read_text() == FIXTURE_NOTICE
        assert output(mac.exe) == "Crossglide macOS release handoff fixture"
    else:
        verify_resources(resources, manifest["target"])


def verify(directory, fixture=False, production=False):
    if production and fixture:
        raise ValueError("Developer ID signing is restricted to release candidates")
    manifest_path, = directory.glob("*.json")
    manifest = json.loads(manifest_path.read_text())
    archive = directory / manifest["file"]
    run("shasum", "-a", "256", "-c", archive.name + ".sha256", cwd=directory)
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == manifest["sha256"]
    print(manifest, flush=True)
    if fixture:
        with tempfile.TemporaryDirectory(dir=directory) as work:
            verify_bundle(Installation(Path(work), archive), manifest, fixture=True)
        return
    build = output("cargo", "test", "--locked", "-p", "crossglide-ui", "--no-run",
                   "--message-format=json")
    test_bin, = [row["executable"] for row in map(json.loads, build.splitlines())
                 if row.get("executable") and row["profile"]["test"]]
    with tempfile.TemporaryDirectory(dir=directory) as work, ExitStack() as cleanup:
        mac = Installation(Path(work) / "mac", archive)
        peer = Installation(Path(work) / "peer", archive)
        cleanup.callback(mac.stop)
        cleanup.callback(peer.stop)
        verify_bundle(mac, manifest, fixture=False, production=production)
        own, remote = mac.first_launch(), peer.first_launch()
        port = free_port()
        mac.pair(remote, "listen", port)
        peer.pair(own, "connect", port)
        toggle = [test_bin, "--ignored", "--exact", "autostart::platform::tests::toggle_installed_login"]
        env = {**os.environ, "HOME": str(mac.home), "CROSSGLIDE_TEST_HOME": str(mac.home)}
        assert not mac.plist.exists()
        run(*toggle, env=env)
        job = plistlib.loads(mac.plist.read_bytes())
        assert job["ProgramArguments"] == [str(mac.exe)] and job["RunAtLoad"]
        print("首次启用登录项", mac.exe, flush=True)
        # 在当前图形会话中隔离作业名称和配置目录，避免碰触用户已有的登录项。
        job["Label"] += f".test.{os.getpid()}"
        job["EnvironmentVariables"] = {"HOME": str(mac.home)}
        test_job = Path(work) / "login.plist"
        test_job.write_bytes(plistlib.dumps(job))
        domain = f"gui/{os.getuid()}"
        run("launchctl", "bootstrap", domain, test_job)
        with ExitStack() as login:
            login.callback(run, "launchctl", "bootout", domain + "/" + job["Label"])
            wait(mac.pid)
            peer.start()
            wait(lambda: all("connected to " in app.log() for app in (mac, peer)))
            print("登录启动成功，双方均已建立配对连接", flush=True)
        wait(lambda: not mac.pid())
        run(test_bin, "--ignored", "--exact", "autostart::platform::tests::repair_source_login", env=env)
        run(*toggle, env=env)
        assert not mac.plist.exists()
    assert not Path(work).exists()
    print("测试应用和用户目录已卸载")


if __name__ == "__main__":
    verify(Path(sys.argv[1]).resolve())
