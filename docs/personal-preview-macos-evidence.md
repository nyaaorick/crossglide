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

The 0.1.0 baseline ZIP had SHA-256 `e492c9b81cbf3589f431fb2e6632f0d183a163a483bd8ad1c51c68b269e29dac`. The release build, archive extraction and strict code-signature verification succeeded. The external bootstrap operated on this existing installation.

| Operation | Host observation |
| --- | --- |
| Prepare 0.1.1 | The paired 0.1.0 tray (PID 52556) kept running while the helper built commit `e938bd9ca12f00d7bbfbeaeadc55f2c810771681` in its verified checkout. Applying while it held the tray lock returned an error and left 0.1.1 staged. |
| Upgrade and restart | After the baseline exited, the helper started the locally signed 0.1.1 executable (PID 58360) at the original path. The peer logged a fresh connection. A separately labeled LaunchAgent then started the same executable as PID 58382 in the temporary home and reconnected. |
| Reject or fail preparation | A request for 0.1.0 failed the version check. A 0.1.4 tag signed by a different key failed SSH verification. The signed 0.1.3 fixture passed source verification and its packaging process exited 1. All three left the running 0.1.1 PID and installed-version record intact. |
| Fail at startup | The signed 0.1.2 fixture at `8c7befdb079c43e5145bf54177e9be2ebf227934` produced a tray that exited 73 (PID 63827). Applying it returned an error, restored 0.1.1, and started the restored tray from the same path (PID 63854). Both trays logged a new connection. A subsequent recovery call kept the restored PID. |

The test compares SHA-256 digests of `cert.pem`, `key.pem`, `agent.toml` and `com.crossglide.tray.plist` after each restart. All four matched the paired baseline. The certificate file digest was `833cdd353b44c13aa3d82a89c0d269d402049b2ca54c62a438ebdcce88e87d7b`. The enabled login job still pointed directly to `Crossglide.app/Contents/MacOS/crossglide`.
