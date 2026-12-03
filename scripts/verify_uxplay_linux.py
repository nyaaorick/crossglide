"""Exercise display advertisement, authorization cancellation and teardown with UxPlay 1.73.6 on Linux.

On a LAN without another Crossglide receiver, start Avahi, install avahi-utils
and point CROSSGLIDE_UXPLAY at the installed receiver. From the checkout run

    cargo build --locked -p crossglide-airplay
    python3 scripts/verify_uxplay_linux.py target/debug/crossglide-airplay
"""

import argparse
from http.client import parse_headers
from pathlib import Path
import plistlib
import queue
import signal
import socket
import subprocess
import tempfile
import threading
import time
from uuid import UUID


def endpoints():
    # avahi-browse also returns TXT fields containing pairing material.
    reply = subprocess.run(
        ["avahi-browse", "-trp", "_airplay._tcp"],
        check=True, capture_output=True, timeout=8,
    )
    services = set()
    for line in reply.stdout.splitlines():
        fields = line.split(b";")
        if fields[0] == b"=" and fields[3] == b"Crossglide":
            services.add((fields[6], int(fields[8])))
    return services


def wait_for_service(published):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        services = endpoints()
        if len(services) > 1:
            raise RuntimeError("More than one Crossglide receiver is advertised")
        if bool(services) == published:
            return services.pop()[1] if published else None
        time.sleep(0.1)
    raise RuntimeError("Timed out waiting for the Crossglide service")


def read_display(client, response):
    client.sendall(b"GET /info RTSP/1.0\r\nCSeq: 1\r\n\r\n")
    if response.readline() != b"RTSP/1.0 200 OK\r\n":
        raise RuntimeError("Receiver did not return its display information")
    headers = parse_headers(response)
    length = int(headers["Content-Length"])
    if not 0 < length <= 1024 * 1024:
        raise RuntimeError("Unexpected /info response size")
    # Other fields can contain pairing material. Only retain display properties.
    display, = plistlib.loads(response.read(length))["displays"]
    size = (display["widthPixels"], display["heightPixels"])
    if any(type(value) is not int or value <= 0 for value in size):
        raise RuntimeError("Invalid advertised display dimensions")
    return UUID(display["uuid"]), size


def cancel_setup(port, expect):
    # UxPlay challenges the first SETUP before using the media key fields.
    # Supply dummy bytes, decline the challenge and close the control socket.
    body = plistlib.dumps(
        {"deviceID": "02:00:00:00:00:01", "ekey": bytes(72), "eiv": bytes(16)},
        fmt=plistlib.FMT_BINARY,
    )
    request = (
        "SETUP rtsp://127.0.0.1/session RTSP/1.0\r\nCSeq: 2\r\n"
        "Content-Type: application/x-apple-binary-plist\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    ).encode() + body
    with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
        expect(b"AirPlay session: Connected")
        with client.makefile("rb") as response:
            display = read_display(client, response)
            client.sendall(request)
            if response.readline() != b"RTSP/1.0 401 Unauthorized\r\n":
                raise RuntimeError("Expected the receiver's authorization challenge")
        expect(b"AirPlay session: waiting for authorization.")
    expect(b"AirPlay session: Disconnected")
    return display


def run(cli, state, stop_signal):
    proc = subprocess.Popen(
        [cli, "start", state], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    output = queue.Queue()

    def read_output():
        for line in proc.stdout:
            output.put(line.rstrip())
        output.put(None)

    def expect(wanted):
        if output.get(timeout=25) != wanted:
            # Avoid including unexpected backend output or credentials in logs.
            raise RuntimeError(f"Expected foreground message {wanted!r}")

    threading.Thread(target=read_output, daemon=True).start()
    try:
        expect(b"Starting UxPlay. Press Ctrl+C to stop.")
        expect(b"AirPlay session: Ready")
        port = wait_for_service(True)
        child = Path(f"/proc/{proc.pid}/task/{proc.pid}/children").read_text().split()
        if len(child) != 1:
            raise RuntimeError("Expected one supervised receiver")
        display = cancel_setup(port, expect)
        if cancel_setup(port, expect) != display:
            raise RuntimeError("Advertised display changed after client disconnect")
        proc.send_signal(stop_signal)
        if proc.wait(timeout=15) != 0:
            raise RuntimeError("Foreground receiver failed during shutdown")
        expect(b"Receiver stopped.")
        expect(None)
        if Path(f"/proc/{child[0]}").exists():
            raise RuntimeError("Receiver process survived shutdown")
        wait_for_service(False)
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("", port))
            listener.listen()
        width, height = display[1]
        print(f"Advertised display: {width}x{height}, same UUID on reconnect")
        print(f"{stop_signal.name} on port {port}: both challenges canceled, no video, "
              "child reaped, advertisement withdrawn and port rebound")
        return display
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        proc.stdout.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path, help="built crossglide-airplay binary")
    cli = parser.parse_args().cli.resolve(strict=True)
    if endpoints():
        raise RuntimeError("Stop the existing Crossglide receiver before running this check")
    with tempfile.TemporaryDirectory() as state:
        display = run(cli, state, signal.SIGTERM)
        if run(cli, state, signal.SIGINT) != display:
            raise RuntimeError("Advertised display changed after receiver restart")


if __name__ == "__main__":
    main()
