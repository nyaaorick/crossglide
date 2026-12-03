<div align="center">

# Crossglide

**Use your MacBook's trackpad, keyboard and speakers with your Windows PC.**

Glide the pointer off the edge of your Mac's screen and it lands on the PC, driven by the real MacBook trackpad.
The PC's audio plays out of the Mac. All of it runs over one encrypted connection on your local network, and it's written in Rust.

[![Local merge checks](https://img.shields.io/badge/merge_checks-local-blue.svg)](docs/CONTRIBUTING.md#before-you-open-a-pull-request)
[![License: 0BSD](https://img.shields.io/badge/license-0BSD-blue.svg)](LICENSE)
![Rust](https://img.shields.io/badge/rust-2024-orange.svg)
![Status](https://img.shields.io/badge/status-alpha-yellow.svg)

</div>

---

## Why Crossglide

Software KVMs move a mouse pointer. Crossglide moves a **touchpad**.

- **A real precision touchpad on Windows.** The Mac's raw finger contacts are sent to a small virtual touchpad driver on the PC. Windows sees a genuine Precision Touchpad and does its own gesture recognition: two-finger scroll, pinch to zoom, three- and four-finger swipes, tap to click. There's no gesture code to maintain or get wrong.
- **Your Mac's sound, from the PC.** The PC's system audio is captured, encoded with Opus and played on the MacBook's speakers, with an adaptive jitter buffer and clock-drift correction. Measured **41–76 ms** end to end on Wi-Fi.
- **Switch by gliding.** Push the pointer through a screen edge to hand control to the PC, and a soft red glow surrounds the Mac display where you handed off control. A hotkey (`ctrl+option+cmd+space`) switches either way, always.
- **One private peer connection.** Input, control and audio travel over QUIC with pinned certificate fingerprints: touch as low-latency datagrams, keys on a reliable stream, audio as datagrams. No cloud, no account.
- **A tray app on both machines.** Status at a glance, an audio switch, *Start at login*, and on Windows a one-click **Install touchpad driver**.
- **Rust all the way down** (apart from the ~500-line Windows driver, which has to be C for now).

## Status

Crossglide is in alpha. To install a verified build, match the version and architecture in the release manifest to your machine, then follow the [macOS installation steps](packaging/macos/README.md) or [Windows installation steps](packaging/windows/README.md). The [release guide](docs/RELEASING.md) explains which packages are eligible for public download and how to verify them.

On update-enabled macOS and Windows installations, the tray shows the running version and checks for newer stable releases. Use **Automatic updates** to turn periodic checks on or off, or **Check Now** for a one-time check. The tray keeps serving input during downloads and waits for input to return and active AirPlay sessions to finish before restarting. The Mac updater requires native Python 3.11+ and OpenSSL 3. [Installed Mac update setup](docs/RELEASING.md#prepare-an-installed-mac-update)

For Windows release signing, approval and privacy, see the [Code signing policy](docs/code-signing.md).

For locally built personal previews, the installed tray can check for owner-approved versions in the background and restart when input is idle. [Enable personal preview updates](docs/personal-preview.md).

| Feature | Status |
| --- | --- |
| Encrypted side channel (QUIC, pinned fingerprints, reconnect, clock sync) | Working |
| PC audio → Mac speakers | Working. Long-run drift and Ethernet numbers still to be measured |
| Tray app: status, audio switch, start at login | Working |
| Trackpad → virtual Windows Precision Touchpad | Working: pointer, switching by edge and hotkey, keyboard. Full gesture set being tested |
| Handoff glow | All four edges glow while Windows has control. The hotkey uses the display under the pointer |
| Install touchpad driver from the tray (Windows) | Working, checked on the PC |
| Pairing code (fingerprints are copied by hand today) | Planned |
| Clipboard sharing | Not started |
| Logs and config in one place, MCP server | Planned |

Tested on a MacBook Air (macOS 26) and a Windows 11 PC (build 26200), both on the same Wi-Fi network. The [roadmap](ROADMAP.md) has the measurements and what's next.

## Quick start

You need a **MacBook** and a **Windows 11 PC** on the same LAN or connected through Tailscale.

**On both machines**

1. Install [Rust](https://rustup.rs), [`just`](https://github.com/casey/just), CMake and git. On Windows also install the Visual Studio C++ Build Tools (Rust's installer offers them).
2. `git clone https://github.com/nyaaorick/crossglide.git && cd crossglide`
3. Run `just dev fingerprint` and note this machine's fingerprint.
4. Run `just dev` once. It writes a commented `agent.toml` and starts LAN discovery. Press Ctrl+C. In each file, set `peer_fingerprint` to the *other* machine's fingerprint. Leave `server` empty for automatic LAN discovery (UDP ports 24800 and 24801). To connect across networks, [set the PC’s destination to the Mac’s Tailscale address](docs/lan-discovery.md).

**Then start the tray app**

| Mac | Windows PC |
| --- | --- |
| `just tray`, or double-click `scripts/tray.command` | drag `scripts\tray.ps1` into PowerShell |
| Allow **Accessibility** when asked (System Settings → Privacy & Security): for Terminal, and for **crossglide** if you use *Start at login*. Touch starts by itself once it's allowed | In the tray menu choose **Install touchpad driver** (once) |

On the Mac, choose **Open connection panel** from the menu bar to see the connection, audio status and which machine has the trackpad and keyboard. Choose **Hand input to Windows** or **Return input to Mac** in the panel or menu. The panel shows Mac until Windows accepts the handoff. If Windows declines or times out, you can retry. If the PC disconnects, the panel shows Mac and disables switching until it reconnects.

To select a LAN device, open the connection panel on the Mac or the tray menu on Windows. Refresh the device list and choose the other machine by name and platform. If you use Clash Verge Rev with TUN enabled, see [how to check the LAN route and exclude your subnet if needed](docs/lan-discovery.md#check-the-path-with-a-vpn).

Choose **Open connection panel** again to bring the same window forward. Closing the panel keeps the tray and agent running. **Quit Crossglide** stops both.

Both tray icons turn green when they're connected, and PC audio starts playing on the Mac. Push the pointer through the left or right edge of the Mac's screen, or press `ctrl+option+cmd+space`, and the MacBook's trackpad and keyboard drive the PC.

Settings live in `agent.toml` in `~/Library/Application Support/crossglide` on the Mac and `%APPDATA%\crossglide` on the PC (`[touch] edges`, `hotkey`, and whether the Command key acts as Windows or Ctrl). Logs are in `agent.log` beside it.

## AirPlay mirroring and extended desktop

AirPlay reception starts off. Install UxPlay 1.73.6 on the receiver, then choose **Start AirPlay receiver** in the Windows tray or Mac menu. For fullscreen on Windows, check **Fullscreen mirroring** before starting. On the sending Mac choose **Control Center → Screen Mirroring → Crossglide** and enter the code from the receiver’s tray menu. Choose **Stop AirPlay receiver** to end reception. The Linux checks cover receiver lifecycle and authorization challenges. Native Mac-to-Windows playback and fullscreen viewing are pending. [Windows installation and verification steps](docs/airplay.md).

To use the receiver for a second desktop, choose **Use as Separate Display** on the sending Mac, then drag a window across the shared display edge. Native extended-desktop verification is pending. [Separate-display setup and verification](docs/airplay.md#use-crossglide-as-a-separate-mac-display).

## Repository

| Path | What's there |
| --- | --- |
| `crates/agent` | The agent: QUIC link, control messages, audio and touch sessions |
| `crates/touch` | Trackpad capture and input tap (Mac), virtual touchpad reports and installer (Windows) |
| `crates/audio` | Capture, Opus, jitter buffer, drift-compensating playback |
| `crates/ui` | The tray app |
| `drivers/touchpad` | The virtual Precision Touchpad driver (UMDF 2, C), with a signed build in `package/` |
| `docs/DESIGN.md` | Architecture and decisions · [ROADMAP.md](ROADMAP.md): milestones and measurements |

## Contributing

Issues and pull requests are welcome, especially reports from other Macs and PCs. [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md) has the setup, the command list and a checklist. Before sending a change:

```sh
just lint   # rustfmt and clippy, warnings are errors
just test
just deny   # dependency advisories, bans, sources
```

## Thanks

Crossglide is an independent, pure-Rust project. The idea of gliding a pointer off one screen onto another machine comes from software KVMs such as [Deskflow](https://github.com/deskflow/deskflow) and Synergy, but no code or protocol is shared with them. It stands on [`quinn`](https://github.com/quinn-rs/quinn), [`cpal`](https://github.com/RustAudio/cpal), [`opus`](https://crates.io/crates/opus), [`rubato`](https://github.com/HEnquist/rubato), [`tao`](https://github.com/tauri-apps/tao) and [`tray-icon`](https://github.com/tauri-apps/tray-icon).

## License

Crossglide's own code is licensed under [0BSD](LICENSE). Third-party components are governed by their respective licenses.
