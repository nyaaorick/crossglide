# Personal preview 0.1.5 source candidate

**Local-only source candidate** [`e730d4a78c455a2fb310a6cd8d69bc42e653f6d3`](https://github.com/nyaaorick/crossglide/commit/e730d4a78c455a2fb310a6cd8d69bc42e653f6d3) carries LAN device selection from the Mac connection panel and Windows tray. That feature was already present in the [0.1.4 candidate](personal-preview-0.1.4.md). The parent of the 0.1.5 candidate is the merge of the 0.1.4 record in [#92](https://github.com/nyaaorick/crossglide/pull/92). Only the workspace version and six local lockfile versions changed. [Candidate diff against its parent](https://github.com/nyaaorick/crossglide/compare/c3a4cb532c59d7c192899c38f1afab57cc7fa3e1...e730d4a78c455a2fb310a6cd8d69bc42e653f6d3)

## Locked versions

From the candidate checkout, run the preview verifier’s version check.

```sh
PYTHONPATH=packaging/preview/trust python3 -B -c "from pathlib import Path; from preview_source import check_version; check_version(Path.cwd(), '0.1.5')"
```

The check passed on Linux arm64. Cargo reported 0.1.5 for all six workspace members with `cargo metadata --locked --offline --no-deps --format-version 1`. The verifier confirmed that agent, airplay, audio, spike, touch and ui each inherit the workspace version and have exactly one local lockfile entry at 0.1.5.

## Merged features and Linux checks

On Linux arm64, `cargo test --workspace --locked --offline` passed 87 tests. Both multicast tests ignored by default also passed when run separately with the `tray_receiver_lifecycle` and `live_restart` filters and `-- --ignored`.

| Merged change | Evidence on this candidate |
| --- | --- |
| LAN device selection [#85](https://github.com/nyaaorick/crossglide/pull/85) | Tray tests covered reordered, removed and disabled entries, peer roles and pairing pins. The agent switched from a manual destination to a selected LAN listener, rejected a mismatched certificate and connected to the pinned peer. |
| LAN discovery and reconnect [#80](https://github.com/nyaaorick/crossglide/pull/80) and explicit paired addresses [#75](https://github.com/nyaaorick/crossglide/pull/75) | Tests checked that the QUIC endpoint bound the source address of the interface that received the discovery reply, replacement of a stale peer address, expiry, explicit dialing and reconnect after the listener restarted. |
| GPUI panel [#48](https://github.com/nyaaorick/crossglide/pull/48), input ownership [#17](https://github.com/nyaaorick/crossglide/pull/17) and handoff actions [#78](https://github.com/nyaaorick/crossglide/pull/78) | Panel-state tests covered window reuse, pending and confirmed handoffs, retry and disconnect. |
| Handoff display [#60](https://github.com/nyaaorick/crossglide/pull/60) and four-edge glow [#73](https://github.com/nyaaorick/crossglide/pull/73) | Geometry tests selected the display under the pointer and placed the glow around its edges with the center clear. |
| AirPlay listener [#23](https://github.com/nyaaorick/crossglide/pull/23) and tray control [#87](https://github.com/nyaaorick/crossglide/pull/87) | The opt-in Linux multicast tests exercised listener restart and panel input requests while the tray receiver was active. |
| Mac preview readiness [#90](https://github.com/nyaaorick/crossglide/pull/90) and Windows preview replacement [#67](https://github.com/nyaaorick/crossglide/pull/67) | Five Mac busy-apply fixtures, eight Mac transaction tests and 17 Windows transaction fixtures passed. Nine native macOS directory-exchange tests were skipped on Linux. |
| Windows release identity [#66](https://github.com/nyaaorick/crossglide/pull/66) | Two tests passed. The production verifier checked sample MSI and EXE properties and digests against fixture metadata. Actual installer and installed executable verification belongs at release handoff. |

## Publication and device observations

- **External signing, publication and release downloads — skipped.** The publisher was unavailable. [#70 remains open for signed-tag and published-asset evidence](https://github.com/nyaaorick/crossglide/issues/70).
- **Stock Mac and Windows uptake — skipped.** Neither installed device was available to observe update discovery, staging, idle apply, restart into 0.1.5, retained pairing and preferences, or launch at login.
- **Native LAN selection and routing — skipped.** Mac panel and Windows tray refresh, selection, disconnect and reconnect after an address change remain unobserved on the physical LAN, both with and without Clash Verge Rev / Mihomo TUN. The device check compares the selected interface and source address with captured discovery and QUIC traffic. [LAN routing check](../lan-discovery.md#check-the-path-with-a-vpn)
