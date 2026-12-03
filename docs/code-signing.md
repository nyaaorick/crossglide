# Code signing policy

This policy covers the Crossglide Windows tray executable and MSI installer. The project has no recorded acceptance from the SignPath Foundation. [Issue #44](https://github.com/nyaaorick/crossglide/issues/44) tracks the application, the Foundation's decision and the first approved production signing. The project will add the required attribution upon acceptance. [SignPath Foundation terms](https://signpath.org/terms)

## Who can authorize a release

| Role | Responsibility |
| --- | --- |
| Authors | The repository owner (`nyaaorick`) and collaborators the owner grants write access may commit project source and build scripts. Anyone can propose changes by pull request. |
| Reviewers | Project members with repository write access review changes from outside that group before merge, including changes to dependencies, packaging scripts and GitHub Actions workflows. |
| Signing approver | The repository owner is the trusted project member responsible for deciding whether each production signing request may proceed. |

All project members must use multi-factor authentication for GitHub source control and for SignPath access. Each production signing request requires the approver's explicit manual approval in SignPath, including requests made by a release workflow. Merging a PR, pushing a tag or passing a build grants no signing approval.

## What the approver checks

For the 0.1.5 release window or a later eligible GitHub Release, trace the Windows candidate to the reviewed commit and its GitHub Actions build run. Check the target, Cargo version and SHA-256 digests against the run's manifest. Both the installed EXE and the MSI must report **Crossglide** as their product name and the same release version. Sign the EXE before packaging it, then sign the MSI that contains that exact executable. Check the installed EXE digest against the signed packaging input. Match native packages and update metadata to the same release commit and version before publication. [Windows build and verification instructions](../packaging/windows/README.md)

The Windows verification workflow uses a runner-local test certificate. The embedded touchpad driver has its own signing and installation process. Personal previews use owner-approved source tags and local builds, and can ship independently while the public MSI awaits approval. [Driver installation](../drivers/touchpad/README.md) · [Personal preview updates](personal-preview.md)

## Network traffic and privacy

- **Finding the Mac.** With automatic discovery enabled (`server = ""`), the PC broadcasts the Mac's pinned certificate fingerprint on IPv4 networks over UDP (default port 24801). The matching Mac replies with its fingerprint and QUIC port (default 24800). Other devices on the LAN can see the probe. Setting a server address makes the PC dial that destination directly, including over a user-configured Tailscale connection. [Connection settings](lan-discovery.md)
- **Paired session.** Both machines check the peer's certificate against the fingerprint in their local configuration before exchanging application data over encrypted QUIC. They exchange host name, OS, versions, capabilities and timing messages. While Windows has input control, the Mac sends trackpad contacts and button state as datagrams and key press/release events on a reliable stream. When audio is enabled, Windows sends Opus-encoded system playback audio to the Mac. These streams go directly to the paired device.
- **AirPlay mirroring.** Starting the receiver launches a local UxPlay process. It advertises the Crossglide service on the LAN and requests an access code from the sender before rendering its desktop. Crossglide displays this code on the receiver and omits it from its logs. Opening the tray leaves mirroring off. [AirPlay commands](airplay.md)
- **Personal preview updates.** Automatic checks are opt-in on installed trays. After the user configures the external helper, it queries `https://github.com/nyaaorick/crossglide.git` via Git for `personal/v*` tags, normally 30 seconds after startup and then hourly. For a newer candidate it queries the exact tag and fetches its source. The helper verifies the tag with the pinned owner's key and checks the commit, version and target before building locally. Build tools may download missing dependencies. GitHub receives ordinary request information, including the connecting IP address and the repository requested. Input, audio and agent logs are never part of an update request. Remove the helper's `background-python` file to disable future automatic checks. [Setup and timing](personal-preview.md) · [GitHub privacy statement](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement)
- **Local diagnostics.** The agent writes to stderr and appends to `agent.log` beside `agent.toml` in `%APPDATA%\crossglide` on Windows or `~/Library/Application Support/crossglide` on macOS. Entries can include host names, addresses, certificate fingerprints, versions, connection errors, handoffs, audio device names and latency statistics. Ordinary logs do not record typed text, contact frames or audio recordings. The tray logs updater errors there, and the helper writes verification, build and restart diagnostics to its local `background.log`. Crossglide has no automatic telemetry or log upload from the installed app.
