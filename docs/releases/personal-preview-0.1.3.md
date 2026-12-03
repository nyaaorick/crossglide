# Personal preview 0.1.3 source candidate

**Local-only source candidate** [`5828c9e55d255bec3b862df74aa95e66fb136652`](https://github.com/nyaaorick/crossglide/commit/5828c9e55d255bec3b862df74aa95e66fb136652) carries the Mac panel and menu actions to hand input to Windows and return it to the Mac. Its parent is the mainline commit that recorded the [version-only 0.1.2 candidate](personal-preview-upgrade.md). The 0.1.3 commit changes only the workspace version and six local package versions. [Candidate diff against its parent](https://github.com/nyaaorick/crossglide/compare/57b37b14e1c622f871ffd57a20bf0b969ac8f03c...5828c9e55d255bec3b862df74aa95e66fb136652)

## Merged features and Linux checks

On the Linux arm64 host, 86 tests passed in the locked workspace suite. Both multicast tests that the suite ignores by default also passed when run explicitly.

| Included change | Evidence on the candidate |
| --- | --- |
| Confirmed input ownership [#17](https://github.com/nyaaorick/crossglide/pull/17), reusable GPUI panel [#48](https://github.com/nyaaorick/crossglide/pull/48), and directed handoff and return [#78](https://github.com/nyaaorick/crossglide/pull/78) | Panel-state tests exercised window reuse, pending requests, retry after an unconfirmed takeover, confirmed ownership, stale actions, disconnect and reconnect. |
| Handoff display selection [#60](https://github.com/nyaaorick/crossglide/pull/60) and four-edge glow [#73](https://github.com/nyaaorick/crossglide/pull/73) | Geometry tests located the display under the pointer and placed all four glow strips on that display with its center clear. |
| Paired tailnet address [#75](https://github.com/nyaaorick/crossglide/pull/75), LAN discovery and reconnect [#80](https://github.com/nyaaorick/crossglide/pull/80), and peer selection [#85](https://github.com/nyaaorick/crossglide/pull/85) | Agent and UI tests exercised explicit and discovered destinations, reconnect, and role and fingerprint checks for peer selection. |
| Tray-owned AirPlay receiver [#87](https://github.com/nyaaorick/crossglide/pull/87) | The tray lifecycle and live multicast restart tests passed. They exercised receiver start, accept, stop, cleanup and restart, and dispatched panel input requests while the receiver was active. [Tray lifecycle check](../airplay.md#tray-lifecycle-verification-on-linux) |
| Windows updater executable-holder check [#67](https://github.com/nyaaorick/crossglide/pull/67) and interrupted Mac preparation [#74](https://github.com/nyaaorick/crossglide/pull/74) | All 17 Windows transaction fixtures and seven Mac interrupted-preparation tests passed. Nine native Mac directory-exchange tests were skipped on Linux. |
| Windows release identity [#66](https://github.com/nyaaorick/crossglide/pull/66) | Both identity fixture tests passed, including rejection of mismatched product properties and hashes. |

## Reproduce the version check

At the candidate commit, run the preview verifier’s version check from the repository root.

```sh
PYTHONPATH=packaging/preview/trust python3 -B -c "from pathlib import Path; from preview_source import check_version; check_version(Path.cwd(), '0.1.3')"
```

It passed on Linux. The verifier ran `cargo metadata --locked --offline --no-deps --format-version 1` and checked each member manifest and its local lockfile entry. Every workspace member inherits 0.1.3 and has exactly one local lockfile entry at that version.

## Publication and device observations

- **External signing, publication and release downloads — skipped.** The publisher was unavailable. [#70 remains open for signed-tag and published-asset evidence](https://github.com/nyaaorick/crossglide/issues/70).
- **Stock Mac and Windows uptake — skipped.** Neither installed device was available to observe discovery, staging, idle apply, restart into 0.1.3, retained pairing and preferences, or launch at login. Native panel actions, quit during handoff and the visible glow on the selected display also remain unobserved for this candidate.
