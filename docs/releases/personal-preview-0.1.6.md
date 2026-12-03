# Personal preview 0.1.6 source candidate

**Local-only source candidate** [`d2050c026ad0c7646dd62fb39e825cd6e9b91402`](https://github.com/nyaaorick/crossglide/commit/d2050c026ad0c7646dd62fb39e825cd6e9b91402) includes authorized AirPlay mirroring and Windows tray controls. The candidate follows the merge of [#97](https://github.com/nyaaorick/crossglide/pull/97). Its only changes to that parent are the workspace version in `Cargo.toml` and six local package versions in `Cargo.lock`. [Candidate diff](https://github.com/nyaaorick/crossglide/compare/d9854a004c63a3854ff4477b173abda230ca342f...d2050c026ad0c7646dd62fb39e825cd6e9b91402)

## Locked versions

Both commands passed on Linux arm64 at the candidate commit.

```sh
cargo metadata --locked --offline --no-deps --format-version 1
PYTHONPATH=packaging/preview/trust python3 -B -c "from pathlib import Path; from preview_source import check_version; check_version(Path.cwd(), '0.1.6')"
```

Cargo reported 0.1.6 for agent, airplay, audio, spike, touch and ui. The preview verifier checked that each crate inherits the workspace version and has exactly one local lockfile entry at 0.1.6.

## Changes since 0.1.5

The [0.1.5 record](personal-preview-0.1.5.md) covers the earlier AirPlay listener and Mac tray controls, including [#23](https://github.com/nyaaorick/crossglide/pull/23) and [#87](https://github.com/nyaaorick/crossglide/pull/87). Four PRs merged after that record landed in [#93](https://github.com/nyaaorick/crossglide/pull/93).

| Merged change | Linux checks on the candidate |
| --- | --- |
| [#95 — Authorized AirPlay mirroring](https://github.com/nyaaorick/crossglide/pull/95) | Session tests checked that video state requires successful authorization and that disconnect requires fresh authorization on reconnect. |
| [#97 — Windows tray mirroring controls](https://github.com/nyaaorick/crossglide/pull/97) | A receiver fixture checked per-connection password arguments in windowed and fullscreen modes, restart after child exit and lock release on stop. Tray-state tests exercised startup failure, retry availability and menu state during stop. |
| [#94 — Windows MSI distribution verification](https://github.com/nyaaorick/crossglide/pull/94) | Fixtures checked the installed payload inventory, locked dependency notices and transfer of the approved artifact to the release entry. |
| [#96 — Member-approved SignPath release path](https://github.com/nyaaorick/crossglide/pull/96) | Signing fixtures checked pending approval, substituted EXE or MSI bytes, and agreement between the signed executable and the copy extracted from the installer. |

On Linux arm64, `cargo test --workspace --locked --offline` passed 91 tests. Both tests ignored by default passed separately. The in-process listener's `live_restart` test checked service resolution, withdrawal and port reuse across restarts. The two Windows fixture suites passed 10 packaging tests and 26 release tests.

Crossglide supervises a separately installed UxPlay 1.73.6 for mirroring. With GStreamer 1.22.0, Avahi 0.8 and Xvfb, the foreground check observed two canceled authorization challenges on each launch. Both SIGTERM and SIGINT reaped the child, withdrew the advertisement and freed the dynamic port. The tray lifecycle test started reception, dispatched an input switch, stopped reception from the menu, restarted it and shut down with the second receiver active. [AirPlay verification procedure](../airplay.md#linux-verification-for-personalv016)

To repeat the two live mirroring checks, stop other Crossglide receivers on the test LAN and run these commands from the candidate checkout.

```sh
export CROSSGLIDE_UXPLAY="$(command -v uxplay)"
cargo build --locked --offline -p crossglide-airplay
xvfb-run -a python3 scripts/verify_uxplay_linux.py target/debug/crossglide-airplay
xvfb-run -a cargo test --locked --offline -p crossglide-ui tray_receiver_lifecycle -- --ignored
```

## Publication and device observations

- **External signing, publication and release downloads — skipped.** The publisher was unavailable. [#70 remains open for signed-tag and published-asset evidence](https://github.com/nyaaorick/crossglide/issues/70).
- **Stock Mac and Windows uptake — skipped.** Neither installed device was available to observe discovery, staging, idle apply, restart into 0.1.6 or retention of pairing and preferences.
- **Native mirroring — skipped.** A stock Mac sender and Windows desktop were unavailable to observe authorization, the first and changed desktop frames, playback after reconnect, or closing the mirror window in windowed and fullscreen modes. [Device observation procedure](../airplay.md#connect-observe-and-stop)
