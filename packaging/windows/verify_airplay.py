"""Exercise installed Windows tray receiver launches with a local fixture."""

import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

import win32api
import win32con
import win32event

from tray_menu import click_item


def wait_until(predicate, description):
    deadline = time.monotonic() + 20
    while not predicate():
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Timed out waiting for {description}")
        time.sleep(0.05)


def exercise(tray, fixture, log):
    record = fixture.with_suffix(".launch")
    for fullscreen in (False, True):
        if record.exists():
            raise RuntimeError("Receiver launched before selecting Start")
        if fullscreen:
            click_item(tray.pid, "Fullscreen mirroring")
        offset = log.stat().st_size
        click_item(tray.pid, "Start AirPlay receiver")
        wait_until(record.exists, "fixture launch")
        pid, port, *args = record.read_text(encoding="utf-8").splitlines()
        backend = win32api.OpenProcess(win32con.SYNCHRONIZE | win32con.PROCESS_TERMINATE,
                                       False, int(pid))
        try:
            if (("-fs" in args) != fullscreen or "-pw" not in args
                    or args[args.index("-vs") + 1] != "d3d11videosink"
                    or args[args.index("-as") + 1] != "0" or "-nofreeze" not in args):
                raise RuntimeError(f"Unexpected receiver launch options: {args!r}")

            def wait_state(state):
                nonlocal offset
                expected = f"AirPlay session: {state}".encode()

                def logged():
                    nonlocal offset
                    with log.open("rb") as file:
                        file.seek(offset)
                        events = file.read()
                    index = events.find(expected)
                    if index < 0:
                        return False
                    offset += index + len(expected)
                    return True

                wait_until(logged, state)

            wait_state("Ready")
            with socket.create_connection(("127.0.0.1", int(port)), timeout=3):
                wait_state("Connected")
            wait_state("Disconnected")
            with socket.create_connection(("127.0.0.1", int(port)), timeout=3) as reconnected:
                wait_state("Connected")
                if fullscreen:
                    click_item(tray.pid, "Quit Crossglide")
                else:
                    click_item(tray.pid, "Stop AirPlay receiver (connected)")
                if win32event.WaitForSingleObject(backend, 10000) != win32event.WAIT_OBJECT_0:
                    raise RuntimeError("Active receiver survived tray shutdown or stop")
                try:
                    if reconnected.recv(1):
                        raise RuntimeError("Unexpected data from the stopped receiver")
                except ConnectionResetError:
                    pass
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(("127.0.0.1", int(port)))
            record.unlink()
            if fullscreen:
                if tray.wait(timeout=10):
                    raise RuntimeError("Tray quit with a failure")
            else:
                wait_until(lambda: b"AirPlay receiver stopped" in log.read_bytes()[offset:],
                           "receiver stop completion")
        finally:
            if win32event.WaitForSingleObject(backend, 0) == win32event.WAIT_TIMEOUT:
                win32api.TerminateProcess(backend, 1)
                win32event.WaitForSingleObject(backend, 5000)
            backend.Close()


def main(exe, log):
    with tempfile.TemporaryDirectory() as temp:
        fixture = Path(temp) / "uxplay-fixture.exe"
        subprocess.run(["rustc", "--edition=2024", Path(__file__).with_name("airplay_fixture.rs"),
                        "-o", fixture], check=True)
        tray = subprocess.Popen([exe], env={**os.environ, "CROSSGLIDE_UXPLAY": str(fixture)})
        try:
            exercise(tray, fixture, log)
        finally:
            if tray.poll() is None:
                tray.kill()
                tray.wait()


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]))
