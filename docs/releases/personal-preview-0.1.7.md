# Personal preview 0.1.7 source candidate

**Local-only source candidate** [`fb94beea8baca400c0d732a7f7ff844946cf581a`](https://github.com/nyaaorick/crossglide/commit/fb94beea8baca400c0d732a7f7ff844946cf581a) includes the AirPlay separate-display procedure and receiver checks from [#98](https://github.com/nyaaorick/crossglide/pull/98). That PR merged after the [0.1.6 candidate](personal-preview-0.1.6.md) and before its record landed in [#99](https://github.com/nyaaorick/crossglide/pull/99). The candidate changes only the workspace version and six local package versions relative to #99. [Candidate diff](https://github.com/nyaaorick/crossglide/compare/e4b177620aa2a0590688b87fb6c36100ae21b747...fb94beea8baca400c0d732a7f7ff844946cf581a)

## Locked versions

Both checks passed on Linux arm64 at the candidate revision. Cargo reported 0.1.7 for agent, airplay, audio, spike, touch and ui. The preview verifier confirmed that each crate inherits the workspace version and has exactly one local entry at 0.1.7 in `Cargo.lock`.

```sh
cargo metadata --locked --offline --no-deps --format-version 1
PYTHONPATH=packaging/preview/trust python3 -B -c "from pathlib import Path; from preview_source import check_version; check_version(Path.cwd(), '0.1.7')"
```

## AirPlay checks on Linux

| Merged change | Result on the 0.1.7 candidate |
| --- | --- |
| [#98 — Separate Mac display](https://github.com/nyaaorick/crossglide/pull/98) | Four loopback clients on Debian 12 arm64 read the same display UUID and 1920 × 1080 dimensions from `GET /info` across two receiver launches. Each client canceled its authorization challenge. SIGTERM and SIGINT both reaped the receiver child, withdrew the Bonjour service and freed the dynamic port for reuse. |
| [#95 — Authorized mirroring](https://github.com/nyaaorick/crossglide/pull/95) and [#97 — Windows tray controls](https://github.com/nyaaorick/crossglide/pull/97) | The locked workspace suite exercised fresh authorization after disconnect and receiver restart in windowed and fullscreen modes. The live tray test started reception, dispatched an input switch, stopped reception from the menu, restarted it and shut down with the second receiver active. |

The foreground check used a separately installed UxPlay 1.73.6 with GStreamer 1.22.0, Avahi and Xvfb. The locked workspace suite and both opt-in live tests passed. Run the live checks one at a time on a LAN with no other Crossglide receiver.

```sh
cargo test --workspace --locked --offline
export CROSSGLIDE_UXPLAY="$(command -v uxplay)"
cargo build --locked --offline -p crossglide-airplay
xvfb-run -a python3 scripts/verify_uxplay_linux.py target/debug/crossglide-airplay
xvfb-run -a cargo test --locked --offline -p crossglide-ui tray_receiver_lifecycle -- --ignored
cargo test --locked --offline -p crossglide-airplay live_restart -- --ignored
```

## Publication and device observations

- **External signing, publication and release downloads — skipped.** The publisher was unavailable. [#70 remains open for signed-tag and published-asset evidence](https://github.com/nyaaorick/crossglide/issues/70).
- **Stock Mac and Windows uptake — skipped.** The installed devices were unavailable to observe discovery, staging, idle apply, restart into 0.1.7, retained pairing and preferences, or launch at login.
- **Native separate-display operation — skipped.** A stock Mac sender and Windows desktop were unavailable to observe authorization, independent content on the two screens, switching back to mirroring, restoration of the display arrangement on disconnect, or extension after reconnect. [Native observation procedure](../airplay.md#use-crossglide-as-a-separate-mac-display)

## Candidate records for #81

| Preview | Source record and feature |
| --- | --- |
| 0.1.2 | [Version-only candidate compared with the installed 0.1.1 baseline](personal-preview-upgrade.md) |
| 0.1.3 | [Input handoff from the Mac panel and menu](personal-preview-0.1.3.md) |
| 0.1.4 | [LAN discovery and reconnect](personal-preview-0.1.4.md) |
| 0.1.5 | [LAN peer selection from the Mac panel and Windows tray](personal-preview-0.1.5.md) |
| 0.1.6 | [Authorized mirroring and Windows tray controls](personal-preview-0.1.6.md) |
| 0.1.7 | [Separate-display receiver checks](#airplay-checks-on-linux) |

The locked-version check passed on a Git archive of each recorded candidate. Each comparison with its recorded parent contained only the workspace version and the six matching lockfile edits. For 0.1.2, the parent was the installed 0.1.1 baseline at `3ab0bf0e7758111afa1b9f8fe4b07b33e2f1390f`. [Baseline evidence](personal-preview-baseline.md)
