# Update an installed Crossglide preview on macOS

The personal updater builds an approved version on this Mac and restarts the menu bar app from its existing path. The helper runs outside the app, so an installation that predates the updater can use the same commands.

## Bootstrap once

Use a native Apple silicon or Intel Python 3.11 or newer, Git with HTTPS, OpenSSH with `ssh-keygen -Y verify`, the repository's Rust toolchain with its standard library documentation, CMake, and the Xcode Command Line Tools. Cargo needs access to the locked dependencies. Run the helper in the logged-in user's graphical session with that user's normal home directory. The account needs write access to the installed bundle's parent directory on a volume supporting macOS directory exchange, and space for a release build and both app bundles.

1. Start with a working Crossglide.app in `/Applications` or `~/Applications`. For an initial installation, follow the [Mac package guide](../packaging/macos/README.md).
2. Bootstrap the verifier, pin the owner key through the independently authenticated channel, and set `installed-version` to the trusted installed version. The helper checks this record against the signed installed bundle. [Source approval and pinning](personal-preview-source.md)
3. Place reviewed copies of `packaging/preview/macos/preview.py` and `packaging/preview/macos/build.py` alongside the trusted `preview_source.py`, `owner.pub` and `installed-version`. Keep this directory private, outside both the app bundle and any candidate checkout. Use the same directory on each invocation.

## Prepare while the tray is running

Set the helper and app paths for this installation. Set `version` to the newer numeric version approved by the owner.

```sh
helper="$HOME/Library/Application Support/Crossglide Preview/preview.py"
app="$HOME/Applications/Crossglide.app"  # Or /Applications/Crossglide.app
python3 -I "$helper" --app "$app" prepare "$version"
```

Preparation calls the pinned source verifier, builds the locked release from its temporary checkout with the existing Mac packaging recipe, checks the manifest and ZIP digest, then verifies the extracted app's identifier, executable, versions, native architecture and ad-hoc signature. The prepared bundle lives in a private directory beside the installed app. The helper records the approved commit, both code directory hashes and the installed path in its journal. Preparation can run in the background.

## Apply after quitting

Return keyboard and pointer control to the Mac, stop any active display receiver, and quit Crossglide from the menu bar. Run the following from the same account.

```sh
python3 -I "$helper" --app "$app" apply-on-exit
```

The command returns an error and leaves the preview staged if the executable is in use or a tray owns the configuration lock. For automatic preparation and restart from the menu bar app, [enable background updates](personal-preview.md). Recheck failures also leave the staged transaction available for inspection or cancellation.

The helper rechecks the installed version and both bundle signatures, then exchanges the two directories atomically. It starts the executable at the original path with a fresh, private readiness-file path. The candidate creates that file once its menu bar item is visible and the agent confirms startup. In listen mode, this requires a successful UDP bind. The peer can be offline. The helper also checks that the launched PID uses the installed executable and tray lock and stays alive with the lock for two more seconds. An early exit or a missed startup deadline triggers rollback. After a successful startup check, the helper records the new version and removes the old bundle. Pairing keys, agent settings and the Start at login target stay in their existing locations.

## Recover or cancel

```sh
python3 -I "$helper" --app "$app" recover
```

A failed launch triggers an immediate attempt to exchange the old app back and restart it. The previous working build can restart without readiness-file support. After an interruption, run `recover` with the original app path. If a replacement is still running, quit it safely and run recovery again. Recovery cancels an unapplied build, restores and starts the previous app for an uncommitted exchange, or finishes cleanup after a confirmed start. It can be repeated after another interruption. If recovery reports a changed installation or a restart error, retain the journal and staging directory. The tray's runtime log is in `~/Library/Application Support/crossglide/agent.log`.

See the [isolated Mac upgrade and rollback record](personal-preview-macos-evidence.md) for the host exercise. Issue #40 tracks the owner's separately authorized preview.
