# AirPlay discovery on macOS

With no arguments, `crossglide-airplay` prints usage and exits. To start the discovery listener from the workspace, run the following command. Append a state directory after `start` to isolate a test run. By default the command uses `crossglide/airplay` under the user's local data directory.

```sh
cargo run --locked -p crossglide-airplay -- start
```

Start allocates a free IPv4 TCP port and announces one `Crossglide._airplay._tcp.local.` service. The TXT record contains the persisted six-byte `deviceid` and `features=0x0`. The command prints each accepted peer's address and closes the stream. Press Ctrl+C to stop. On Unix, SIGTERM also withdraws the service. Restart with the same state directory to retain the device ID.

## What the tray can use

| Component | Interface and ownership |
| --- | --- |
| Crossglide (`GPL-2.0-only`) | A tray can hold a default, inactive `Receiver`. On a Tokio runtime, `start(dir).await` locks the directory, creates or loads the ID and waits for the publisher's announcement. A second start on the same instance returns the active port. The directory lock excludes another process until teardown finishes. |
| [Tokio 1.54.1](https://docs.rs/tokio/1.54.1/tokio/net/struct.TcpListener.html) (MIT) | `TcpListener::bind` opens the socket in the caller's process. `Receiver::accept` returns the stream and peer address from `TcpListener::accept`. Dropping the listener releases the port. |
| [mdns-sd 0.22.1](https://docs.rs/mdns-sd/0.22.1/mdns_sd/struct.ServiceDaemon.html) (MIT option of `Apache-2.0 OR MIT`) | `ServiceInfo::new` carries the port and TXT. `register` queues publication and `monitor` reports the announcement. `stop` calls `unregister` and waits for its reply. On drop or failed startup, `shutdown` sends goodbyes for registrations still owned by the daemon. |

Discovery supplies the address and port at which a sender can open a connection. A future pairing handler must take the accepted stream, handle the system's pairing setup and verification exchanges, persist the pairing keys and authorize the session before delivering media. The device ID is a discovery identifier. The current entry point has no pairing handler, key store or media decoder. It publishes neither pairing flags nor a public key, and registers no audio service. The agent's fingerprint-based UDP discovery is independent of this listener.

The screened versions of `cidermill-airplay` (0.2.8), `rairplay` (1.0.0), `rust-airplay` (0.3.2) and `shairplay` (0.13.0) are excluded from the delivery dependencies.

## In-process test on the current Mac

On December 2, 2026, an Apple M4 running macOS 27.2.1 (26B131) ran the debug command with a temporary home and state directory and `PATH=/usr/bin:/bin:/usr/sbin:/sbin`. UxPlay was absent from that path. With no arguments the command exited successfully, wrote no state and left the Bonjour list without a Crossglide entry.

During three runs of `target/debug/crossglide-airplay start <state-directory>`, a continuous `dns-sd -B _airplay._tcp local.` browser observed one Crossglide name. Each time, `dns-sd -L Crossglide _airplay._tcp local.` resolved the same hostname and device ID (`96:3F:81:47:18:66`) with `features=0x0`. A second process using that directory failed to acquire the lock. For each resolved port, `lsof -nP -iTCP:<port> -sTCP:LISTEN` identified the command's own PID.

| TCP port | Stop or fault | Independent observation |
| --- | --- | --- |
| 52435 | SIGINT after a loopback TCP connection | CLI logged the peer port, exited 0 and the browser reported removal. |
| 52441 | SIGTERM after a loopback TCP connection | Same ID after restart, matching peer port in the CLI, exit 0 and removal. |
| 52448 | Closed the CLI's stdout reader after resolution, then connected | Writing the peer event returned `Broken pipe (os error 32)`. The CLI exited 1 and the browser reported removal. |

After each removal a fresh socket with `SO_REUSEADDR` bound and listened on the same wildcard address and port. The system browser reported these entries on interface 1 (loopback). A separate 20-second browse did not show Crossglide on interface 11. Discovery from another LAN device and the native Screen Mirroring list remain unverified.

To repeat the library regression on a host with local multicast, run:

```sh
cargo test --locked -p crossglide-airplay live_restart -- --ignored
```

An independent browser resolves the service before the test injects a startup error. The test observes removal and rebinds the port, then reuses the same receiver and directory for two start/stop cycles. It checks repeated calls, directory contention, the resolved name, ID, feature bits and port, accepted peer address, withdrawal and rebinding. The regular suite also covers an invalid identity file and release of the directory lock.

## Earlier UxPlay comparison

An earlier local prototype launched a separately built [UxPlay 1.73.6](https://github.com/FDH2/UxPlay/tree/v1.73.6) (main program GPL-3.0-or-later) with GStreamer 1.28.9. On the same Mac, Bonjour added and removed its service on interfaces 1 and 11. Across two starts, ports changed from 64782 to 64878 while `deviceid` and `pk` stayed stable. A local probe received `RTSP/1.0 200 OK` for `GET /info` and, in a separate run, for `POST /pair-pin-start`. Those protocol responses came from UxPlay.

The earlier Control Center automation returned `osascript is not allowed assistive access. (-1719)`. Issue #28 tracks native list appearance, selection with a corresponding receiver event, disappearance on stop, and a single entry after restart. Issue #12 tracks the first authorized frame and #13 tracks extended desktop operation.
