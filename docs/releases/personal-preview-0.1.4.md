# Personal preview 0.1.4 source candidate

**Local-only candidate** [`618a50705581c3b39ffc5e4ea598cf46ddede779`](https://github.com/nyaaorick/crossglide/commit/618a50705581c3b39ffc5e4ea598cf46ddede779) carries LAN discovery before pairing and reconnect through the responding adapter. Its parent is the merge of the [0.1.3 candidate record (#91)](https://github.com/nyaaorick/crossglide/pull/91). The [candidate diff](https://github.com/nyaaorick/crossglide/compare/28de0ff2d1955b67e3a6f50140dbc135ff6e0f06...618a50705581c3b39ffc5e4ea598cf46ddede779) changes the workspace version and the six corresponding local lockfile entries.

## Merged features and Linux checks

The [0.1.3 source tree](personal-preview-0.1.3.md) already included LAN discovery and reconnect. At merge time, the Linux network-namespace check observed the paired PC reconnect after the listener changed address and then moved to another virtual adapter. [Feature PR and host check (#80)](https://github.com/nyaaorick/crossglide/pull/80)

Since the 0.1.3 candidate, [#90](https://github.com/nyaaorick/crossglide/pull/90) added verification that the Mac helper waits for the tray lock and agent startup.

| Merged change | Evidence on the 0.1.4 candidate (Linux arm64) |
| --- | --- |
| LAN discovery and reconnect [#80](https://github.com/nyaaorick/crossglide/pull/80) | Agent tests browsed both unpaired roles, matched paired probes by fingerprint, replaced stale addresses and expired peers. Link tests checked the discovery reply’s source address, rejected incorrect certificate pins and reconnected after a peer restart with changed touch capabilities. |
| Explicit paired address [#75](https://github.com/nyaaorick/crossglide/pull/75) and LAN peer selection [#85](https://github.com/nyaaorick/crossglide/pull/85) | Agent and panel tests exercised explicit destinations, switching to a selected listener and checking its role and certificate identity. |
| Directed handoff [#78](https://github.com/nyaaorick/crossglide/pull/78), display hint [#60](https://github.com/nyaaorick/crossglide/pull/60) and four-edge glow [#73](https://github.com/nyaaorick/crossglide/pull/73) | Panel-state and geometry tests exercised ownership changes, pointer-display selection and placement of four strips around the selected display. |
| Tray-owned AirPlay listener [#87](https://github.com/nyaaorick/crossglide/pull/87) | The opt-in multicast tests exercised listener restart and panel input requests while the receiver was active. |
| Mac preview readiness and busy apply [#90](https://github.com/nyaaorick/crossglide/pull/90) | Rust tests checked startup failure and an initialized agent with an offline peer. Five busy-apply fixtures and eight transaction tests passed. Nine native directory-exchange tests were skipped on Linux. |
| Windows preview replacement [#67](https://github.com/nyaaorick/crossglide/pull/67) and release identity [#66](https://github.com/nyaaorick/crossglide/pull/66) | All 17 updater transaction fixtures and both release identity fixtures passed. The identity fixtures exercised the verifier with sample product properties and artifact hashes. |

The locked workspace suite (`cargo test --locked --workspace --offline`) passed 87 tests. The two multicast tests were run separately with the `tray_receiver_lifecycle` and `live_restart` filters and `-- --ignored`.

## Reproduce the version check

From the candidate checkout, run the preview verifier’s version check.

```sh
PYTHONPATH=packaging/preview/trust python3 -B -c "from pathlib import Path; from preview_source import check_version; check_version(Path.cwd(), '0.1.4')"
```

The verifier passed. It ran `cargo metadata --locked --offline --no-deps --format-version 1` and checked each workspace manifest and local lockfile entry. The agent, airplay, audio, spike, touch and ui crates all inherit 0.1.4 and each has exactly one local entry at that version.

## Publication and device observations

- **External signing, publication and release downloads — skipped.** The publisher was unavailable. [#70 remains open for signed-tag and published-asset evidence](https://github.com/nyaaorick/crossglide/issues/70).
- **Stock Mac and Windows uptake — skipped.** Neither installed device was available to observe update discovery, staging, idle apply, restart into 0.1.4, pairing and settings retention, or launch at login.
- **Physical LAN checks — skipped.** Discovery, packet paths, disconnect and reconnect on the paired Mac and PC remain unobserved for this candidate, both on the ordinary LAN and with Clash Verge Rev / Mihomo TUN enabled. [Device check procedure](../lan-discovery.md#check-the-path-with-a-vpn)
