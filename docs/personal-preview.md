# Background updates for an installed personal preview

The owner's Mac and Windows PC already run 0.1.1 with background updates enabled. Keep both installations and their external helpers in place for the first automatic upgrade. See the [installed 0.1.1 baseline and native build records](releases/personal-preview-baseline.md) and the [local-only 0.1.2 source candidate and verification results](releases/personal-preview-upgrade.md).

For a new installation, install the current reviewed helper files, pin the owner's public key and set up the installed version record before enabling updates. Use the helper directory shown below. Follow the platform guide for the initial installation, toolchain and signing setup. [macOS bootstrap](personal-preview-macos.md) · [Windows bootstrap](personal-preview-windows.md)

## Enable on macOS

From a shell that can run the release build, save the absolute path to native Python 3.11 or later and the search path for Git, Cargo, CMake and the other build tools. Use only trusted absolute directories in the search path. Finder and Start at login can then launch the updater with the same tools.

```sh
helper="$HOME/Library/Application Support/Crossglide Preview"
printf '%s\n' "$PATH" > "$helper/background-path"
python3 -c 'import sys; print(sys.executable)' > "$helper/background-python"
```

Restart the menu bar app from `/Applications/Crossglide.app` or `~/Applications/Crossglide.app`.

## Enable on Windows

Use the PowerShell session in which the [local signing certificate](../packaging/preview/windows/signing.md) and the release build tools have been configured. Save the certificate thumbprint and WiX runtime selection for future login sessions. The two path files use UTF-8 without a byte order mark.

```powershell
$helper = Join-Path $env:LOCALAPPDATA 'CrossglidePreview'
$python = py -3 -c 'import sys; print(sys.executable)'
$utf8 = [Text.UTF8Encoding]::new($false)
[IO.File]::WriteAllText("$helper\background-path", $env:Path.TrimEnd(';'), $utf8)
[IO.File]::WriteAllText("$helper\background-python", $python, $utf8)
[Environment]::SetEnvironmentVariable('CROSSGLIDE_PREVIEW_SIGN_THUMBPRINT', $env:CROSSGLIDE_PREVIEW_SIGN_THUMBPRINT, 'User')
[Environment]::SetEnvironmentVariable('DOTNET_ROLL_FORWARD', $env:DOTNET_ROLL_FORWARD, 'User')
```

Sign out and back in. Start the installed tray from the Start menu if Start at login is off.

## What happens during an update

The tray checks 30 seconds after a normal startup and hourly thereafter. Following an automatic restart or recovery it waits an hour before checking again. Discovery selects the highest numeric `personal/vMAJOR.MINOR.PATCH` tag newer than the recorded version. The verifier checks the exact version, signed commit and target before the helper runs the locked release build. A rejected candidate leaves the installed tray running. The private `cargo-target` directory next to the helper retains compatible build outputs between approved versions.

A prepared update survives a tray restart. While input is pending or handed to Windows, the tray continues serving it and checks for release every two seconds. The final exit decision excludes new handoffs. AirPlay receiver startup and connected clients also defer the restart. A listening receiver becomes idle when its last client disconnects. The tray checks receiver activity again after the helper finishes preflight. AirPlay discovery also runs in a separate command. On the Mac, running that command from the installed bundle also prevents the helper from replacing it.

The helper rechecks the staged installation before the tray quits, then applies it and starts the app at its installed path. It owns the startup check and recovery. The tray records updater errors in its ordinary `agent.log`. The helper writes verification, build, apply and restart diagnostics to `background.log` beside `background-python`. Use the platform guide's recovery command for an interrupted transaction.

To disable future automatic updates, remove `background-python`. A build already in progress may finish staging. To change tools, update the path files and restart the installed tray.
