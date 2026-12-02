"""Check the packaged receiver on the current Mac's physical IPv4 LAN."""

import argparse
from contextlib import contextmanager
from ipaddress import IPv4Address
import os
from pathlib import Path
import platform
import re
import signal
import socket
import subprocess
import tempfile
import time


TIMEOUT = 15
SERVICE = "_airplay._tcp"
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def output(*args):
    return subprocess.check_output(args, text=True, timeout=TIMEOUT).strip()


def physical_lan():
    ports = output("/usr/sbin/networksetup", "-listallhardwareports")
    for device in re.findall(r"^Device: (en\d+)$", ports, re.M):
        config = output("/sbin/ifconfig", device)
        address = re.search(r"^\s*inet (\S+)", config, re.M)
        if address and "status: active" in config and not IPv4Address(address[1]).is_loopback:
            return device, socket.if_nametoindex(device), address[1]
    raise RuntimeError("An active physical LAN interface with IPv4 is required")


def wait_for(description, check):
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for {description}")


@contextmanager
def running(args, env):
    with tempfile.TemporaryFile() as errors:
        proc = subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=errors)
        try:
            os.set_blocking(proc.stdout.fileno(), False)
            captured = bytearray()

            def observation():
                data = proc.stdout.read()
                if data:
                    captured.extend(data)
                if proc.poll() is not None:
                    errors.seek(0)
                    raise RuntimeError(f"{args} exited {proc.returncode}: "
                                       + errors.read().decode(errors="replace"))
                return captured.decode(errors="replace")

            yield proc, observation, errors
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
            proc.stdout.close()


def browse_events(log, index):
    # Include Bonjour conflict names such as "Crossglide (2)" in the count.
    return re.findall(rf"^\S+\s+(Add|Rmv)\s+\S+\s+{index}\s+local\.\s+"
                      r"_airplay\._tcp\.\s+(Crossglide(?: \(\d+\))?)\s*$", log, re.M)


def connect(address, port):
    with socket.create_connection((address, port), timeout=3) as client:
        ip, source_port = client.getsockname()
        return f"{ip}:{source_port}"


def check_tray(exe, env, config, state, browse, index):
    with running([exe], env) as (tray, tray_output, _):
        def holds_lock():
            tray_output()
            lock = config / "crossglide.lock"
            return lock.exists() and output("/usr/sbin/lsof", "-t", lock) == str(tray.pid)

        wait_for("tray lock", holds_lock)
        time.sleep(2)
        tray_output()
        require(not state.exists(), "Default tray startup created AirPlay state")
        require(not browse_events(browse(), index), f"Crossglide already advertised on interface {index}")
        listeners = subprocess.run(["/usr/sbin/lsof", "-nP", "-a", "-p", str(tray.pid),
                                    "-iTCP", "-sTCP:LISTEN"], capture_output=True,
                                   text=True, timeout=TIMEOUT)
        require(listeners.returncode == 1 and not listeners.stdout and not listeners.stderr,
                f"Expected no default tray TCP listener: {listeners.stdout}{listeners.stderr}")
    print("Default tray startup held its lock with discovery off", flush=True)


def resolve(dns, env, state, index, port, device, address):
    with running([*dns, "-L", "Crossglide", SERVICE, "local."], env) as (_, lookup, _):
        srv = wait_for("LAN SRV record for the installed port", lambda: re.search(
            rf"can be reached at (\S+):{port} \(interface {index}\)", lookup()))
        identity = (state / "device-id").read_bytes().hex(":").upper()
        require(len(identity) == 17, "Expected a six-byte persisted device ID")
        wait_for("matching deviceid and features TXT fields", lambda:
                 {f"deviceid={identity}", "features=0x0"} <= set(lookup().split()))
    with running([*dns, "-G", "v4", srv[1]], env) as (_, addresses, _):
        wait_for(f"{srv[1]} to resolve to {address} on {device}", lambda: re.search(
            rf"\sAdd\s+\S+\s+{index}\s+{re.escape(srv[1])}\s+{re.escape(address)}\s",
            addresses(), re.I))
    return srv[1], identity


def stop_receiver(receiver, errors, stop, address, port):
    if stop == "broken pipe":
        receiver.stdout.close()
        connect(address, port)
        code = receiver.wait(timeout=TIMEOUT)
        errors.seek(0)
        require(code == 1 and b"Broken pipe" in errors.read(), "Expected broken pipe exit 1")
    else:
        receiver.send_signal(getattr(signal, stop))
        code = receiver.wait(timeout=TIMEOUT)
        require(code == 0, f"{stop} exited {code}")
    return code


def verify(app, home):
    exe = app / "Contents/MacOS/crossglide"
    output("/usr/bin/codesign", "--verify", "--strict", app)
    require(output("/usr/bin/lipo", "-archs", exe) == "arm64", "Expected the arm64 executable")
    env = {"HOME": str(home), "PATH": SYSTEM_PATH}
    config = home / "Library/Application Support/crossglide"
    state = config / "airplay"
    device, index, address = physical_lan()
    dns = ["/usr/bin/dns-sd", "-i", device]
    print(f"Checking {exe} on {device} (interface {index}, {address})", flush=True)
    with running([*dns, "-B", SERVICE, "local."], env) as (_, browse, _):
        wait_for("Bonjour browser startup", lambda: "...STARTING..." in browse())
        check_tray(exe, env, config, state, browse, index)
        expected = []
        previous_id = None
        for stop in ("SIGINT", "SIGTERM", "broken pipe"):
            with running([exe, "airplay", "start", state], env) as (receiver, log, errors):
                ready = wait_for("installed airplay start command to report its listener",
                                 lambda: re.search(r"is listening on TCP (\d+)\.", log()))
                port = int(ready[1])
                expected.append(("Add", "Crossglide"))
                wait_for(f"Crossglide announcement on {device}",
                         lambda: browse_events(browse(), index) == expected)
                host, identity = resolve(dns, env, state, index, port, device, address)
                require(previous_id in (None, identity), "Device identity changed on restart")
                previous_id = identity
                owners = output("/usr/sbin/lsof", "-nP", "-t", f"-iTCP:{port}", "-sTCP:LISTEN")
                require(owners == str(receiver.pid), f"Unexpected listening PID(s): {owners}")
                rival = subprocess.run([exe, "airplay", "start", state], env=env,
                                       capture_output=True, timeout=TIMEOUT)
                require(rival.returncode == 1 and b"state directory is in use" in rival.stderr,
                        "A competing start did not report the receiver directory lock")
                peer = connect(address, port)
                wait_for(f"installed receiver to accept {peer}",
                         lambda: f"Accepted a TCP connection from {peer}." in log())
                require(browse_events(browse(), index) == expected,
                        f"Expected one active Crossglide service on {device}")
                code = stop_receiver(receiver, errors, stop, address, port)
                expected.append(("Rmv", "Crossglide"))
                wait_for(f"withdrawal on {device}", lambda: browse_events(browse(), index) == expected)
                with socket.socket() as probe:
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    probe.bind(("", port))
                    probe.listen()
                print(f"{identity} at {host}:{port}, PID {receiver.pid} accepted {peer}. "
                      f"{stop} exited {code}, withdrew, and released port {port}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path, help="verified release ZIP or extracted Crossglide.app")
    package = parser.parse_args().package.resolve()
    require(platform.system() == "Darwin", "Run this check on the current Mac")
    with tempfile.TemporaryDirectory(prefix="crossglide-airplay-") as work:
        home = Path(work) / "home"
        home.mkdir()
        if package.suffix.lower() == ".zip":
            app = Path(work) / "Applications/Crossglide.app"
            subprocess.run(["/usr/bin/ditto", "-x", "-k", package, app.parent],
                           check=True, timeout=60)
        else:
            app = package
        verify(app, home)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error))
