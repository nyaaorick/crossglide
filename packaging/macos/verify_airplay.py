"""Check the packaged receiver on the current Mac's physical IPv4 LAN."""

import argparse
from contextlib import contextmanager
from ipaddress import IPv4Address
import os
from pathlib import Path
import platform
import re
import shutil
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


def click_menu(pid, label):
    # Scope System Events to the instance running in the temporary home.
    script = f'''tell application "System Events"
        tell (first application process whose unix id is {pid})
            set statusItem to first menu bar item of last menu bar
            click statusItem
            repeat 80 times
                if exists menu item "{label}" of menu 1 of statusItem then
                    set entry to menu item "{label}" of menu 1 of statusItem
                    if enabled of entry then
                        click entry
                        return
                    end if
                end if
                delay 0.1
            end repeat
            error "Menu item unavailable: {label}"
        end tell
    end tell'''
    output("/usr/bin/osascript", "-e", script)


def require_no_listeners(pid):
    listeners = subprocess.run(["/usr/sbin/lsof", "-nP", "-a", "-p", str(pid),
                                "-iTCP", "-sTCP:LISTEN"], capture_output=True,
                               text=True, timeout=TIMEOUT)
    require(listeners.returncode == 1 and not listeners.stdout and not listeners.stderr,
            f"Expected no tray TCP listener: {listeners.stdout}{listeners.stderr}")


def check_rebind(port):
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("", port))
        probe.listen()


def check_tray(exe, env, config, state, browse, index, dns, address, tray_menu):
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
        require_no_listeners(tray.pid)
        print("Default tray startup held its lock with discovery off", flush=True)

        if not tray_menu:
            return []

        def log():
            tray_output()
            return (config / "agent.log").read_text()

        # A file where the state directory should be blocks the first launch.
        state.touch()
        click_menu(tray.pid, "Start AirPlay receiver")
        wait_for("the tray to report startup failure", lambda: "AirPlay receiver failed" in log())
        require_no_listeners(tray.pid)
        require(not browse_events(browse(), index), "Failed tray startup advertised a receiver")
        state.unlink()

        click_menu(tray.pid, "Start AirPlay receiver")
        expected = [("Add", "Crossglide")]
        wait_for("tray announcement", lambda: browse_events(browse(), index) == expected)
        with running([*dns, "-L", "Crossglide", SERVICE, "local."], env) as (_, lookup, _):
            srv = wait_for("UxPlay listener on the physical LAN", lambda: re.search(
                rf"can be reached at \S+:(\d+) \(interface {index}\)", lookup()))
            port = int(srv[1])
        owners = output("/usr/sbin/lsof", "-nP", "-t", f"-iTCP:{port}", "-sTCP:LISTEN")
        require(owners.isdigit(), f"Expected one listening PID, got {owners}")
        parent = output("/bin/ps", "-o", "ppid=", "-p", owners)
        require(parent == str(tray.pid), "The listening process is not owned by the tray")

        panel_query = ('tell application "System Events" to tell '
                       f'(first application process whose unix id is {tray.pid}) '
                       'to return exists window "Crossglide Connection"')
        require(output("/usr/bin/osascript", "-e", panel_query) == "false",
                "Connection panel was already open")
        click_menu(tray.pid, "Open connection panel")
        wait_for("connection panel while UxPlay is listening", lambda:
                 output("/usr/bin/osascript", "-e", panel_query) == "true")

        connect(address, port)
        wait_for("UxPlay connection and disconnect events", lambda:
                 "AirPlay session: Connected" in log() and
                 "AirPlay session: Disconnected" in log())
        click_menu(tray.pid, "Stop AirPlay receiver")
        wait_for("the tray to report stop completion", lambda: "AirPlay receiver stopped" in log())
        expected.append(("Rmv", "Crossglide"))
        wait_for("tray withdrawal", lambda: browse_events(browse(), index) == expected)
        check_rebind(port)
        print(f"Tray PID {tray.pid} recovered from a failed start, opened the connection panel "
              f"with receiver PID {owners} listening, withdrew and released port {port}", flush=True)
        return expected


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


def verify(app, home, tray_menu):
    exe = app / "Contents/MacOS/crossglide"
    output("/usr/bin/codesign", "--verify", "--strict", app)
    require(output("/usr/bin/lipo", "-archs", exe) == "arm64", "Expected the arm64 executable")
    env = {"HOME": str(home), "PATH": SYSTEM_PATH}
    if tray_menu:
        backend = os.environ.get("CROSSGLIDE_UXPLAY") or shutil.which("uxplay")
        require(backend and Path(backend).is_absolute() and os.access(backend, os.X_OK),
                "Set CROSSGLIDE_UXPLAY to the installed UxPlay executable")
        env["CROSSGLIDE_UXPLAY"] = backend
    config = home / "Library/Application Support/crossglide"
    state = config / "airplay"
    device, index, address = physical_lan()
    dns = ["/usr/bin/dns-sd", "-i", device]
    print(f"Checking {exe} on {device} (interface {index}, {address})", flush=True)
    with running([*dns, "-B", SERVICE, "local."], env) as (_, browse, _):
        wait_for("Bonjour browser startup", lambda: "...STARTING..." in browse())
        expected = check_tray(exe, env, config, state, browse, index, dns, address, tray_menu)
        previous_id = None
        for stop in ("SIGINT", "SIGTERM", "broken pipe"):
            with running([exe, "airplay", "discover", state], env) as (receiver, log, errors):
                ready = wait_for("installed airplay discover command to report its listener",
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
                rival = subprocess.run([exe, "airplay", "discover", state], env=env,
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
                check_rebind(port)
                print(f"{identity} at {host}:{port}, PID {receiver.pid} accepted {peer}. "
                      f"{stop} exited {code}, withdrew, and released port {port}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path, help="verified release ZIP or extracted Crossglide.app")
    parser.add_argument("--tray-menu", action="store_true",
                        help="exercise the menu in a graphical session with Accessibility access")
    args = parser.parse_args()
    package = args.package.resolve()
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
        verify(app, home, args.tray_menu)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error))
