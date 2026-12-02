"""Windows operations for the per-user MSI preview transaction."""

import os
from pathlib import Path
import platform
import struct
import subprocess
import tempfile
import time

UPGRADE_CODE = "A8132CED-9A3B-417D-8A2D-7F701079F952"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
INSTALL_KEY = r"Software\Crossglide\Installer"


def host_check():
    if (platform.system() != "Windows" or platform.machine().lower() != "amd64"
            or struct.calcsize("P") != 8):
        raise ValueError("The Windows preview requires native x64 Windows Python")


def _exe():
    return Path(os.environ["LOCALAPPDATA"]) / "Crossglide" / "crossglide.exe"


def _system32():
    return Path(os.environ["SystemRoot"]) / "System32"


def _powershell(script, *, env=None):
    powershell = _system32() / "WindowsPowerShell/v1.0/powershell.exe"
    return subprocess.check_output(
        [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
         "$ErrorActionPreference = 'Stop'\n" + script], env=env)


def _registry_value(key, name):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as opened:
            data, kind = winreg.QueryValueEx(opened, name)
    except FileNotFoundError:
        return None
    if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
        raise ValueError(f"Unexpected registry type for HKCU\\{key}\\{name}")
    return {"text": data, "type": kind}


def installed_version():
    # RelatedProducts also sees per-machine products. Refuse to take one over.
    version = _powershell("""
        $installer = New-Object -ComObject WindowsInstaller.Installer
        $products = @($installer.RelatedProducts('{%s}'))
        if ($products.Count -gt 1) { throw 'Multiple registered Crossglide products' }
        if ($products.Count -eq 1) {
            if ($installer.ProductInfo($products[0], 'AssignmentType') -ne '0') {
                throw 'Expected a per-user Crossglide installation'
            }
            $installer.ProductInfo($products[0], 'VersionString')
        }
    """ % UPGRADE_CODE).decode("ascii").strip()
    marker = _registry_value(INSTALL_KEY, "Executable")
    exe = _exe()
    if not version and marker is None and not exe.exists():
        return "uninstalled"
    if not version or not marker or Path(marker["text"]) != exe or not exe.is_file():
        raise ValueError("The MSI registration and installed Crossglide executable disagree")
    return version


# Both the tray preflight and the final wait must identify the same executable.
_INSTALLED_PROCESS = r"""
    $exe = Join-Path $env:LOCALAPPDATA 'Crossglide\crossglide.exe'
    function Test-InstalledProcess($p) {
        if (!$p.ExecutablePath) {
            throw "Cannot verify the executable path of Crossglide PID $($p.ProcessId)"
        }
        return $p.ExecutablePath -eq $exe
    }
"""


def installed_pids():
    output = _powershell(_INSTALLED_PROCESS + """
        foreach ($p in @(Get-CimInstance Win32_Process -Filter "Name='crossglide.exe'")) {
            if (Test-InstalledProcess $p) { $p.ProcessId }
        }
    """)
    return {int(pid) for pid in output.splitlines()}


def wait_for_exit():
    # An interrupted Python helper can leave its msiexec client alive. Wait
    # through that transaction before inspecting registration or starting one.
    packages = Path(__file__).resolve().parent / "packages"
    env = dict(os.environ, CROSSGLIDE_PREVIEW_CACHE=str(packages))
    _powershell(_INSTALLED_PROCESS + r"""
        $cache = $env:CROSSGLIDE_PREVIEW_CACHE + '\'
        $filter = "Name='crossglide.exe' OR Name='msiexec.exe'"
        do {
            $busy = $false
            foreach ($p in @(Get-CimInstance Win32_Process -Filter $filter)) {
                if ($p.Name -eq 'msiexec.exe') {
                    if ($p.CommandLine -and
                        $p.CommandLine.IndexOf($cache, [StringComparison]::OrdinalIgnoreCase) -ge 0) {
                        $busy = $true
                    }
                    continue
                }
                if (Test-InstalledProcess $p) { $busy = $true }
            }
            if ($busy) { Start-Sleep -Milliseconds 500 }
        } while ($busy)
    """, env=env)


def _msi(operation, msi):
    wait_for_exit()
    subprocess.run([_system32() / "msiexec.exe", operation, msi.resolve(), "/qn", "/norestart",
                    "MSIRESTARTMANAGERCONTROL=DisableShutdown", "MSIDISABLERMRESTART=1"],
                   check=True)


def install(msi):
    _msi("/i", msi)


def uninstall(msi):
    _msi("/x", msi)


STARTUP_TIMEOUT = 30


def start():
    exe = _exe()
    with tempfile.TemporaryDirectory(prefix="crossglide-start-") as directory:
        ready = Path(directory) / "ready"
        process = subprocess.Popen([exe, "--preview-ready-file", ready], cwd=exe.parent,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + STARTUP_TIMEOUT
            while time.monotonic() < deadline:
                if ready.is_file() and process.poll() is None:
                    return
                try:
                    code = process.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    continue
                raise RuntimeError(f"The installed tray exited during startup (exit code {code})")
            raise RuntimeError("The installed tray did not confirm agent startup")
        except Exception:
            # Recovery needs this particular trial launch to release the installed EXE.
            if process.poll() is None:
                process.kill()
            process.wait()
            raise


def read_login():
    return _registry_value(RUN_KEY, "Crossglide")


def restore_login(value):
    import winreg

    if value == read_login():
        return
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, access=winreg.KEY_SET_VALUE) as key:
        if value is None:
            winreg.DeleteValue(key, "Crossglide")
        else:
            if value["type"] not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                raise ValueError("Unexpected saved login registry type")
            winreg.SetValueEx(key, "Crossglide", 0, value["type"], value["text"])
