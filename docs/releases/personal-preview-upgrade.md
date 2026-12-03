# Personal preview 0.1.2 source candidate

**Status: local-only source candidate.** The 0.1.2 candidate is [`3de17f26779eff7c093a6469d87b45ff5a71624b`](https://github.com/nyaaorick/crossglide/commit/3de17f26779eff7c093a6469d87b45ff5a71624b). Its sole parent, `3ab0bf0e7758111afa1b9f8fe4b07b33e2f1390f`, is the approved source for the owner's installed Apple silicon Mac and Windows 11 x64 previews. [Installed 0.1.1 baseline](personal-preview-baseline.md)

The workspace version in `Cargo.toml` and the six Crossglide package versions in `Cargo.lock` changed from 0.1.1 to 0.1.2. All other bytes and file modes match the baseline. [Compare the installed source with the candidate](https://github.com/nyaaorick/crossglide/compare/3ab0bf0e7758111afa1b9f8fe4b07b33e2f1390f...3de17f26779eff7c093a6469d87b45ff5a71624b)

## Local verification

P47 verified the locked versions of all six workspace members on Linux. The candidate passed the agent's handoff and update-exit test, 17 Windows updater fixture tests and 11 source-verification tests for each simulated platform identity. The nine native macOS directory-exchange tests were skipped on Linux. [P47 results in PR #86](https://github.com/nyaaorick/crossglide/pull/86) · [Updater verification in #38](https://github.com/nyaaorick/crossglide/issues/38) · [Baseline comparison and upgrade checks in #40](https://github.com/nyaaorick/crossglide/issues/40)

## Publication and device checks

- **Publisher steps — skipped.** External signing of the 0.1.2 tag, publication and release download checks were unavailable. [Issue #70 remains open for publisher evidence](https://github.com/nyaaorick/crossglide/issues/70).
- **Stock Mac and Windows uptake — skipped.** Neither installed device was available on the Linux runner to observe automatic discovery, background staging, idle apply and restart, the running version, reconnection with the existing pairing, retained preferences or startup from the existing login entry.
