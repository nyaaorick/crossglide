# AirPlay mirroring and separate displays

Crossglide runs UxPlay 1.73.6 as a separate, locally installed executable.

| Component | Interface and ownership |
| --- | --- |
| Crossglide (`0BSD`) | Starts and stops one receiver process, reports session state and displays the access code locally. |
| [UxPlay 1.73.6](https://github.com/FDH2/UxPlay/tree/v1.73.6) (main program GPL-3.0-or-later) | Owns Bonjour publication, sender authorization and the network sockets. Its GStreamer pipeline decodes and renders the mirror window. The user installs UxPlay separately. |

The screened versions of `cidermill-airplay` (0.2.8), `rairplay` (1.0.0), `rust-airplay` (0.3.2) and `shairplay` (0.13.0) remain excluded.

## Set up the receiver on Windows

1. Install Apple's Bonjour SDK for Windows 3.0 and the Bonjour service. Install MSYS2, run `pacman -Syu` and open its UCRT64 shell.
2. Follow the upstream 1.73.6 instructions for GCC, CMake, Ninja, libplist and GStreamer. Use the UCRT64 packages throughout. Install the GStreamer libav, good and bad plugin packages for playback.
3. From the UxPlay 1.73.6 source, create a build directory and run `cmake ..` and `ninja` inside it. Install the executable in the UCRT64 bin directory as described upstream. Allow the receiver through Windows Firewall on the test LAN. [Upstream Windows build and runtime instructions](https://github.com/FDH2/UxPlay/blob/v1.73.6/README.md#building-uxplay-on-microsoft-windows-using-msys2-with-the-mingw-64-compiler)

For the installed Windows tray, point the user environment variable at the executable. Substitute your actual UCRT64 bin directory. The executable and its GStreamer runtime must be installed together as described upstream. Check that the Direct3D 11 video sink is available.

```powershell
$bin = 'C:\msys64\ucrt64\bin'
& "$bin\gst-inspect-1.0.exe" d3d11videosink
[Environment]::SetEnvironmentVariable('CROSSGLIDE_UXPLAY', "$bin\uxplay.exe", 'User')
```

Sign out and back in so the tray inherits the new environment. In the Windows tray choose **Start AirPlay receiver**. Reception and fullscreen both default to off. To open in fullscreen, check **Fullscreen mirroring** before starting. In windowed mode the Direct3D 11 sink supports Alt+Enter in the mirror window. To change the startup mode, stop the receiver first. If startup fails, use **Open log** and check the executable path, Bonjour service and GStreamer installation before retrying.

For a foreground diagnostic in the same PowerShell, set `$env:CROSSGLIDE_UXPLAY = "$bin\uxplay.exe"` and run `cargo run --locked -p crossglide-airplay -- start` from the checkout with tray reception off.

On a Mac receiver, install UxPlay and its GStreamer dependencies, then choose **Start AirPlay receiver** in the Crossglide menu. You can also run the installed app in Terminal.

```sh
/Applications/Crossglide.app/Contents/MacOS/crossglide airplay start
```

Crossglide uses `CROSSGLIDE_UXPLAY` when set and otherwise looks for `uxplay` on its process search path. A tray launched by the desktop may have a different search path from your shell. The foreground commands take an optional state directory after `start`. The default is `crossglide/airplay` under the user's local data directory. Use one receiver on the test LAN.

The ready status means UxPlay has opened its listening sockets. Confirm LAN visibility from the sender's mirroring list. A connection indicates a TCP client. The video status indicates that a decrypted video buffer reached the GStreamer pipeline. The renderer window provides the evidence of successful decoding.

## Connect, observe and stop

1. Place an ordinary text document showing “First desktop” on the sending Mac. Select **Control Center → Screen Mirroring → Crossglide**. Cancel the first authorization prompt and check that the receiver shows no desktop.
2. Select Crossglide again. When macOS prompts for the password, read the code from the foreground terminal or open the Crossglide menu on the receiving PC or Mac. Enter that code on the sending Mac. UxPlay's `-pw` option requests a new code for each connection. Keep codes, keys and raw protocol output out of logs, screenshots and reports. [UxPlay authorization options](https://github.com/FDH2/UxPlay/blob/v1.73.6/README.md#usage)
3. Verify that the receiver window shows “First desktop”. Change the text to “Changed desktop” and verify the change on the receiver. Record the negotiated video format, the first and changed images cropped to the document, the sender OS build, receiver OS, UxPlay and GStreamer versions, Crossglide revision and executable paths. A connection or video-pipeline status alone is insufficient evidence of a displayed frame.
4. Disconnect from Screen Mirroring. Change the document to “Reconnected desktop”, reconnect with the new code, and verify the first visible image in the new session. Repeat after interrupting the sender connection.
5. On Windows, close the mirror window. Check that the desktop disappears and that the tray reflects the resulting session state. Reconnect from the Mac, restarting reception from the tray if the backend exited. Repeat with **Fullscreen mirroring** selected. Record whether the desktop updates and the window closes in each mode.
6. Choose **Stop AirPlay receiver** in the tray or press Ctrl+C in the foreground command. Check that the renderer and child exit, the service disappears, and the receiver ports can be reused. Start again and check for one Crossglide entry.

**Native observations for #4 and #12 — skipped on Linux.** This runner has no Mac Control Center sender or Windows graphical desktop. Sender cancellation, authorized first frame and format, changed desktop, first frame after reconnect, closing the mirror window, and windowed and fullscreen playback with the Windows Direct3D 11 sink remain unobserved.

## Use Crossglide as a separate Mac display

UxPlay exposes a display to the sending Mac, which chooses which desktop to stream. Keep the same Crossglide receiver running when you switch between mirroring and extension. **Fullscreen mirroring** on Windows controls the size of the playback window in either mode.

1. **Record the baseline.** Before connecting, open **System Settings → Displays** on the sender. Record the main display, the arrangement of all attached displays and their resolutions. Run `sw_vers` for the sender version and build. On the receiver, record the OS build, the Crossglide version or Git revision, the path of the running tray or foreground executable, the UxPlay executable path and its `-v` output, and `gst-inspect-1.0 --version`. Identify which machine ran each command.
2. **Connect and extend.** Start the receiver and authorize from the Mac as described above. Open **Control Center → Screen Mirroring**, select **Use as Separate Display** for Crossglide, or select Crossglide in **System Settings → Displays** and choose **Extended display** under **Use as**. Check the arrangement for an additional desktop and note which edge joins it to the primary display.
3. **Identify both desktops.** Leave a document reading “Mac primary” on the primary display. Drag a second document reading “Crossglide extended” across the shared edge. Edit it on the extended desktop and check that only the receiver shows the edit while the primary document stays visible on the Mac. Save the Displays arrangement and a photo showing both screens together, or simultaneous captures of each screen. Crop out private content and pairing codes.
4. **Switch back to mirroring.** Choose the option to mirror the main display. Verify that the receiver now shows “Mac primary” and follows an edit there. Record the mirrored topology and receiver image.
5. **Disconnect and reconnect.** Select separate display again, then disconnect Crossglide from Screen Mirroring. Compare the remaining arrangement and main display with the baseline. Check that the receiver stops showing the desktop and the tray returns to **Stop AirPlay receiver** with no session suffix. Reconnect, enter the new code, select separate display and move the second document again. Capture both screens with fresh text in the receiver document.

For a comparable topology record, run `system_profiler SPDisplaysDataType` on the Mac before connection, after extension, after switching back to mirroring, after disconnection and after reconnecting in extended mode. Keep the relevant display names, resolutions, main display and mirroring state alongside the pictures for each stage.

**Native compatibility for #13 (personal/v0.1.7 target).** Skipped on the Linux runner. No sending macOS version or receiving Windows build was exercised for extension. The system UI, independent window contents, mirror switch, topology restoration and extension after reconnect have no native captures from this run. The earlier packaged Mac discovery check below covers a different operation.

### Linux receiver observations for #13

On Debian 12 aarch64 (kernel `6.1.0-56-cloud-arm64`), both the RTSP client and receiver ran in this checkout on the Linux host. Crossglide 0.1.5 at `d9854a004c63` ran from `target/debug/crossglide-airplay` and launched upstream UxPlay 1.73.6 from `target/p13/build/uxplay`, with GStreamer 1.22.0, Xvfb and Avahi 0.8. To repeat with a local UxPlay build, substitute its absolute executable path.

```sh
cargo build --locked -p crossglide-airplay
CROSSGLIDE_UXPLAY="$PWD/target/p13/build/uxplay" xvfb-run -a python3 scripts/verify_uxplay_linux.py target/debug/crossglide-airplay
```

Four loopback clients across two receiver launches read the same display UUID and 1920 × 1080 pixel dimensions from `GET /info`. Each client received `401 Unauthorized` on setup and disconnected. On SIGTERM (port 41157) and SIGINT (port 39911), the child exited, the Bonjour service disappeared and a fresh socket bound the port. These are receiver-side observations. The Mac topology and two-screen content checks above require an authorized graphical session.

## Linux verification for personal/v0.1.6

On Debian 12 aarch64 (kernel 6.1.0-56-cloud-arm64), the foreground command ran from `target/debug/crossglide-airplay` with upstream UxPlay 1.73.6 built from source, GStreamer 1.22.0 and Avahi 0.8. Debian’s installed UxPlay 1.62 lacks the required per-connection password option. For this run, `CROSSGLIDE_UXPLAY` pointed to the 1.73.6 executable in the test build’s `target/p8/build` directory. A private D-Bus and Avahi instance served the test LAN.

With these dependencies available, run the check from the checkout.

```sh
cargo build --locked -p crossglide-airplay
python3 scripts/verify_uxplay_linux.py target/debug/crossglide-airplay
```

The check independently resolved Crossglide on a dynamic port. Two successive RTSP clients received `401 Unauthorized` and closed without supplying credentials. Crossglide reported the challenge and disconnect for each, with no video state or code in redirected output. SIGTERM removed the child and the service, and a wildcard socket rebound the port. A second start repeated the checks with SIGINT. Native rendering observations are listed above.

The Windows tray change was also exercised with UxPlay 1.73.6 on the Linux runner using GStreamer 1.22.0, Xvfb and Avahi 0.8. The tray worker started the receiver, stopped it from the menu, started it again and waited for shutdown with the second receiver running. The foreground check repeated the two canceled challenges on each launch and confirmed service withdrawal and port reuse. On a configured Linux desktop, run the tray worker check with `cargo test --locked -p crossglide-ui tray_receiver_lifecycle -- --ignored`. Headless Linux needs a working display and video sink for UxPlay startup.

The Windows MSI verification script drives the installed tray menu with a receiver fixture. It checks the Direct3D 11 launch arguments for both modes, per-connection password enforcement in the launch settings, reconnect, and child and port cleanup on stop and quit. Native sender and playback observations are tracked above.

## Packaged discovery check on macOS

`crossglide airplay discover [state-directory]` runs the earlier in-process Bonjour and TCP diagnostic. It publishes `Crossglide._airplay._tcp.local.` with `features=0x0`, reports accepted peer addresses and closes their streams. Stop it before running the mirroring receiver.

On an Apple silicon Mac with an active IPv4 Wi-Fi or Ethernet connection, pass a verified release ZIP or extracted app to the packaged discovery check.

```sh
python3 packaging/macos/verify_airplay.py /Applications/Crossglide.app
```

The check uses an isolated home and verifies that the tray starts with the receiver off. It runs `airplay discover` three times, checking stable identity, socket ownership, LAN resolution, acceptance, withdrawal and port reuse. To also exercise the supervised receiver, install UxPlay, give System Events Accessibility and Automation access in the graphical session, and enable the menu check.

```sh
CROSSGLIDE_UXPLAY="$(command -v uxplay)" python3 packaging/macos/verify_airplay.py --tray-menu /Applications/Crossglide.app
```

The menu check causes a startup failure, retries, verifies the UxPlay child's Bonjour announcement and listening PID, opens the connection panel, connects and disconnects a TCP probe, then stops the receiver and checks withdrawal and port reuse.

### Earlier installed app observations

On December 2, 2026, an Apple M4 running macOS 27.2.1 (26B131) ran the arm64 app extracted from the locally built release ZIP. The macOS packaging recipe at `5f21af00` built the tray executable, staged it in the bundle, ad-hoc signed it and verified the extracted signature. Runtime checks used a temporary home and `PATH=/usr/bin:/bin:/usr/sbin:/sbin`, without Cargo or UxPlay. Starting the tray normally produced its tray lock and no receiver identity, lock or Wi-Fi announcement. Running `crossglide airplay` printed usage and left an empty home unchanged.

Across three runs of the installed `crossglide airplay start <state-directory>`, `dns-sd -B _airplay._tcp local.` showed one Crossglide entry on Wi-Fi (`en0`, interface 11). Each time, `dns-sd -L Crossglide _airplay._tcp local.` resolved `MacBook-Air-2.local.` on interface 11 with the current port, `deviceid=76:3B:D0:97:52:78` and `features=0x0`. A second process using that directory failed to acquire the lock. For each port, `lsof -nP -iTCP:<port> -sTCP:LISTEN` identified the installed executable's PID. A local client connected to the Mac's Wi-Fi IPv4 address.

| TCP port | Stop or fault | Independent observation |
| --- | --- | --- |
| 57219 | SIGINT after connection | The command logged the client's port and exited 0. The browser reported removal on interface 11. |
| 57226 | SIGTERM after connection | The restarted command logged the client's port and exited 0. The browser reported removal on interface 11. |
| 57234 | Closed the command's stdout reader, then connected | Writing the peer event returned `Broken pipe (os error 32)`. The command exited 1 and the browser reported removal on interface 11. |

After each removal a fresh wildcard socket with `SO_REUSEADDR` rebound and listened on the original port. These observations came from the publishing Mac. Cross-device discovery and native Screen Mirroring selection remain for #28.

To repeat the library regression on a host with local multicast, run:

```sh
cargo test --locked -p crossglide-airplay live_restart -- --ignored
```

On macOS the test scopes the system browser and resolver to a non-loopback IPv4 interface. The browser resolves the service before the test injects a startup error. The test observes removal and rebinds the port, then reuses the same receiver and directory for two start/stop cycles. It checks repeated calls, directory contention, the resolved name, ID, feature bits and port, accepted peer address, withdrawal and rebinding. The regular suite also covers an invalid identity file and release of the directory lock.

## Earlier UxPlay comparison

An earlier local prototype launched a separately built [UxPlay 1.73.6](https://github.com/FDH2/UxPlay/tree/v1.73.6) (main program GPL-3.0-or-later) with GStreamer 1.28.9. On the same Mac, Bonjour added and removed its service on interfaces 1 and 11. Across two starts, ports changed from 64782 to 64878 while `deviceid` and `pk` stayed stable. A local probe received `RTSP/1.0 200 OK` for `GET /info` and, in a separate run, for `POST /pair-pin-start`. Those protocol responses came from UxPlay.

The earlier Control Center automation returned `osascript is not allowed assistive access. (-1719)`. Issue #28 tracks native list appearance, selection with a corresponding receiver event, disappearance on stop, and a single entry after restart. Issue #12 tracks the first authorized frame and the separate-display procedure above covers #13.
