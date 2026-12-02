# Install a Windows personal preview

Use Windows 11 x64 and the Windows account that will run Crossglide. Each approved version builds on that PC. The owner authorizes the source with a signed Git tag. A separate, local Authenticode certificate signs the resulting EXE and MSI.

## Bootstrap once

1. Install native x64 Python 3.11 or newer, Git, OpenSSH with `ssh-keygen -Y verify`, and the [Windows release build prerequisites](../packaging/windows/README.md). Run the helper from a trusted environment as the current user.
2. Obtain reviewed copies of `packaging/preview/trust/preview_source.py` and `packaging/preview/windows/{preview.py,native.py,build.py}` from a trusted bootstrap. Put the four files together in a private directory outside the application and source checkouts. From the root of the reviewed bootstrap copy, run these commands once.

   ```powershell
   $preview = Join-Path $env:LOCALAPPDATA 'CrossglidePreview'
   New-Item -ItemType Directory -Path $preview -ErrorAction Stop | Out-Null
   Copy-Item -LiteralPath 'packaging/preview/trust/preview_source.py' -Destination $preview
   foreach ($name in 'preview.py', 'native.py', 'build.py') {
       Copy-Item -LiteralPath "packaging/preview/windows/$name" -Destination $preview
   }
   ```

3. Install the owner's Ed25519 public key there as `owner.pub`. Compare the **full fingerprint** against the one obtained independently from the owner's signing machine. The [source approval guide](personal-preview-source.md) gives the tag format, signing commands and pin rotation procedure.
4. Create and select the [local personal preview signing certificate](../packaging/preview/windows/signing.md). Use the same PowerShell session for the build.
5. On a fresh preview installation, initialize the version marker. Existing source-run pairing and configuration can stay in place. Quit a source-run tray before starting the installed tray, since both use the same per-user tray lock.

```powershell
ssh-keygen -lf "$preview\owner.pub" -E sha256
# Continue only after the fingerprint matches the independently obtained one.
$marker = New-Item -Path "$preview\installed-version" -ItemType File -ErrorAction Stop
Set-Content -LiteralPath $marker.FullName -Encoding ascii -Value 'uninstalled'
```

Keep this directory across upgrades. If the PC already has a Crossglide MSI installation, the helper requires its matching preview journal and retained MSI. It refuses to take over an unrelated installation. Preserve a backup of the helper directory, including the pin, version marker, journal and packages.

## Prepare and apply

Choose a build that includes the tray startup check added with this helper. On an unpaired PC, fill in the peer fingerprint in the generated `agent.toml` before retrying a failed first install. Replace the example version with one the owner approved for `x86_64-pc-windows-msvc`. In a new PowerShell, set `$preview` as above and select the preview signing thumbprint before preparing.

```powershell
py -3 -I "$preview\preview.py" prepare 0.1.10
if ($LASTEXITCODE -eq 0) { py -3 -I "$preview\preview.py" apply-on-exit }
```

`prepare` may run while the tray is serving a session. It checks the signed version and target, builds from the temporary verified checkout, and records the commit, target, version and MSI digest in `windows-preview.json`. A rejected preparation leaves the installed tray and any previously staged update usable.

`apply-on-exit` waits for the installed executable to exit naturally. Return keyboard and pointer control to the Mac, stop any active display reception, then quit the Windows tray when ready. The command rechecks the installed version, applies the MSI and launches `%LOCALAPPDATA%\Crossglide\crossglide.exe`. The version commits after the tray loads its settings and reports that its agent has been running in listen or reconnect mode for five seconds. The Mac can be offline. If settings or agent startup fails, the tray exits. If the trial launch gives no readiness signal within 30 seconds, the helper stops that launch and restores the prior installation. The Start menu shortcut, per-user MSI upgrade identity, login preference and files in `%APPDATA%\crossglide` carry forward. Driver installation remains a separate tray action.

P31 can invoke these same two commands from the installed session. It owns the handoff and display activity decisions before requesting tray exit. The helper waits for the active session to exit before installing. Commands take an exclusive lock. Retry a busy command after the active one finishes.

## Recover or return to the previous build

```powershell
py -3 -I "$preview\preview.py" recover
```

Run this after a power loss or interrupted apply. If an installed tray has restarted at login, quit it when the session is idle. Recovery restores the installation recorded before the transaction, its login entry and version marker, then starts the restored tray. A failed first install returns to the uninstalled state. Apply attempts the same recovery automatically after an MSI or startup error. If recovery itself fails, keep the journal and cached packages, resolve the reported error and repeat the command. For tray startup diagnostics, inspect `%APPDATA%\crossglide\agent.log`.

After a successful upgrade, use the following command to switch back to the retained previous MSI. It uses the same exit and startup checks.

```powershell
py -3 -I "$preview\preview.py" rollback
```

## Repeat verification

On a Mac, run the host decision tests from the repository root. They use disposable source, package and installation paths.

```sh
python3 -B packaging/preview/trust/test_preview_source.py -v
python3 -B packaging/preview/windows/test_preview.py -v
```

For native feedback, select the [Windows packaging workflow](../.github/workflows/package-windows.yml) in Actions, choose **Run workflow**, select the branch and enable the personal preview check. The workflow uses disposable signing material and distinct build versions. Owner-approved versions and hands-on Mac acceptance are tracked in #40.
