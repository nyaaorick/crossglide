# Personal preview upgrade on the test Mac

On December 2, 2026, an Apple M4 running macOS 27.2.1 (26B131) built and ran the arm64 tray in two temporary homes. Each home had its own Applications, Application Support and LaunchAgents directories. The trays exchanged certificate fingerprints and used a free UDP port. The updater targeted the first home's `Applications/Crossglide.app` throughout the run.

## Local prerequisites and reproduction

Use a logged-in macOS graphical session with Python 3.11 or newer, Git, OpenSSH with `ssh-keygen -Y verify`, stable Rust with its standard-library documentation, CMake, and Xcode Command Line Tools. The exercise uses the system `codesign`, `lipo`, `ditto`, `lsof`, `open` and `launchctl`. This Mac had Python 3.15.0, Apple Git 2.50.1, OpenSSH 10.5p1, Rust and Cargo 1.100.1, and CMake 4.4.3.

Run the three checks from the repository root.

```sh
python3 -B packaging/macos/package.py
python3 -B packaging/macos/verify.py target/package-macos
python3 -B packaging/preview/macos/test_installed.py
```

The host test creates a disposable Git publisher and SSH keys. Its subprocess launcher points the installed P28 verifier at the fixture's file URL. The verifier checks the tag signature, commit, version and native target before each build. Authorizing and exercising the owner's published version is tracked in #40.

## Observations

The 0.1.0 baseline ZIP had SHA-256 `331cb02f3437cea0cd9d58c516394e386584d217c20171e640926514ceda4d09`. The release build, archive extraction and strict code-signature verification succeeded. The baseline came from `2bed99bbaf71` and predated the readiness signal. The candidate fixtures included the repair from `50c100b`.

| Operation | Host observation |
| --- | --- |
| Prepare 0.1.1 | The paired 0.1.0 tray (PID 92752) kept running while the helper built commit `a915a5ee2e7888d5c26cf5ebca82a41e7c57d0c5` in its verified checkout. Applying while it held the tray lock returned an error and left 0.1.1 staged. |
| Upgrade and restart | After the baseline exited, the helper started the locally signed 0.1.1 executable (PID 592) at the original path. The peer logged a fresh connection. A separately labeled LaunchAgent then started the same executable as PID 1006 in the temporary home and reconnected. |
| Reject or fail preparation | A request for 0.1.0 failed the version check. A 0.1.4 tag signed by a different key failed SSH verification. The signed 0.1.3 fixture passed source verification and its packaging process exited 1. All three left the running 0.1.1 PID and installed-version record intact. |
| Fail at startup | The signed 0.1.2 fixture at `ad3a41dc8fb91c17e5b3f6d81708bb3d027e462d` held the tray lock for five seconds and exited 73 (PID 9814) before creating its menu bar item or acknowledging startup. Applying it returned an error, restored 0.1.1, and started the restored tray from the same path (PID 10106). Both trays logged a new connection. A subsequent recovery call kept the restored PID. |

The test compares SHA-256 digests of `cert.pem`, `key.pem`, `agent.toml` and `com.crossglide.tray.plist` after each restart. All four matched the paired baseline. The certificate file digest was `63fb8167facb4b5248866cdb58e2ac7d5be977fb9854893e386cf0a8932ceef3`. The enabled login job still pointed directly to `Crossglide.app/Contents/MacOS/crossglide`.

## GPUI adapter and startup readiness (#62)

At adapter revision `c44c4c47090833109ebc7fa0d43ecd65a00c0b91`, the arm64 0.1.0 baseline ZIP had SHA-256 `4864123d914bf49e4485aafcb81d242ae48c966c001488b89d0a708e585e67ff`. The first Mac run refused the early apply, upgraded to 0.1.1 and reconnected after the LaunchAgent restarted it. That run stopped during the delayed-start fixture build. On retry, the fixture paired baseline PID 95769 and staged 0.1.1. The helper then printed `Started 0.1.1` where the fixture expected a busy refusal. Lock ownership at that call is unknown. [Issue #62](https://github.com/nyaaorick/crossglide/issues/62)

On Linux, the tray test exercises a settings error before the agent starts. The tray can show its setup status and reports preview startup failure. The link test occupies a UDP port to force a listener bind failure, then checks healthy listen and reconnect loops with the peer offline. The failed bind leaves `Status::started` clear. Both healthy loops set it while the peer is absent. The Mac menu callback at `737525aa24cd` checks this flag before creating the launch-specific readiness file.

The busy-apply tests use a child process and an exclusive file lock with controlled Mac process listings and helper responses. The installed fixture now checks the original PID, executable mapping and exclusive lock immediately before apply. After a busy refusal it checks the same tray, installed version, bundle inode, prepared journal and staged bundle inode.

New logged-in Mac installation, offline upgrade, delayed-start rollback, login, settings preservation and paired reconnection were skipped on Linux.
