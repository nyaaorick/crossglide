# AirPlay discovery on macOS

Opening Crossglide leaves discovery off. Choose **Start AirPlay receiver** in the Mac menu. Once Bonjour confirms registration, the action changes to **Stop AirPlay receiver**. The tray logs its listening port and each accepted TCP peer in `agent.log` (choose **Open log**). Stop withdraws the service and releases the port. If startup fails, check the log, correct the cause, and choose **Start AirPlay receiver** again.

To run discovery from Terminal with Crossglide installed in Applications, use the foreground command below.

```sh
/Applications/Crossglide.app/Contents/MacOS/crossglide airplay start
```

The installed executable runs the receiver in the foreground. It requires neither Cargo nor UxPlay. Omit `start` to print usage and exit. Append a state directory after `start` to isolate a run. The default is `crossglide/airplay` under the user's local data directory. From a source checkout, `cargo run --locked -p crossglide-airplay -- start` calls the same implementation.

Start allocates a free IPv4 TCP port and announces one `Crossglide._airplay._tcp.local.` service. The TXT record contains the persisted six-byte `deviceid` and `features=0x0`. The command prints each accepted peer's address and closes the stream. Press Ctrl+C to stop. On Unix, SIGTERM also withdraws the service. Restart with the same state directory to retain the device ID.

## Receiver ownership

| Component | Interface and ownership |
| --- | --- |
| Crossglide (`0BSD`) | The Mac tray starts one receiver thread on the first request. Its current-thread Tokio runtime polls the same `Receiver` across starts, accepts and stops. `MacTray` applies completion events on the GPUI thread. On a Tokio runtime, `start(dir).await` locks the directory, creates or loads the ID and waits for LAN registration. A second start on the same instance returns the active port. The directory lock excludes another process until teardown finishes. |
| [Tokio 1.54.1](https://docs.rs/tokio/1.54.1/tokio/net/struct.TcpListener.html) (MIT) | `TcpListener::bind` opens the socket in the caller's process. `Receiver::accept` returns the stream and peer address from `TcpListener::accept`. Dropping the listener releases the port. |
| macOS Bonjour (system daemon 3111.40.45 on the test Mac) | The Rust process calls the system DNS-SD API in `libSystem`. The SDK's `dns_sd.h` (API 2881060004) carries Apple's three-clause BSD notice. `DNSServiceRegister` uses an explicit LAN interface index and the system hostname. `DNSServiceRefSockFD` and `DNSServiceProcessResult` deliver the registration reply. Startup requires success on every selected interface. Dropping each owned reference calls `DNSServiceRefDeallocate` to withdraw it, including during rollback. |
| [if-addrs 0.15.0](https://docs.rs/if-addrs/0.15.0/if_addrs/fn.get_if_addrs.html) (MIT option of `MIT OR BSD-3-Clause`) | On macOS, `get_if_addrs` supplies the indices of active IPv4 interfaces, excluding loopback and point-to-point links. Startup fails if none qualify. |
| [mdns-sd 0.22.1](https://docs.rs/mdns-sd/0.22.1/mdns_sd/struct.ServiceDaemon.html) (MIT option of `Apache-2.0 OR MIT`) | On Windows, the publisher disables IPv6 and IPv4 loopback. `ServiceInfo::new` carries the port and TXT. `register` queues publication and `monitor` reports the announcement. `stop` calls `unregister` and waits for its reply. On drop or failed startup, `shutdown` sends goodbyes for registrations still owned by the daemon. |

Discovery supplies the address and port at which a sender can open a connection. A future pairing handler must take the accepted stream, handle the system's pairing setup and verification exchanges, persist the pairing keys and authorize the session before delivering media. The device ID is a discovery identifier. The current entry point has no pairing handler, key store or media decoder. It publishes neither pairing flags nor a public key, and registers no audio service. The agent's fingerprint-based UDP discovery is independent of this listener.

The screened versions of `cidermill-airplay` (0.2.8), `rairplay` (1.0.0), `rust-airplay` (0.3.2) and `shairplay` (0.13.0) are excluded from the delivery dependencies.

## Tray lifecycle verification on Linux

For personal/v0.1.6, the Linux runner exercised the request and completion handlers used by the Mac menu with the in-process receiver and the Linux multicast publisher:

```sh
cargo test --locked -p crossglide-ui tray_receiver_lifecycle -- --ignored
```

The control started off. An empty `device-id` caused startup to fail, returned the action to **Start AirPlay receiver**, and released the state directory lock. After removing that file, the same control started successfully and reported the address of a loopback TCP client. The headless event queue dispatched a panel input-switch request both after the failure and while the receiver waited for the client. In each case the panel handler delivered the requested target to the test callback. Stop completed with the next accept pending. A new wildcard listener bound the released port. The check also restarted the receiver, requested tray shutdown while listening, and rebound that port.

The native menu click, visible GPUI panel and macOS Bonjour observations for this change were skipped on the Linux runner. The packaged Mac check below covers those observations. Native Screen Mirroring selection belongs to #28, and authorization and video belong to #12.

## Installed app test on the current Mac

On an Apple silicon Mac with an active IPv4 Wi-Fi or Ethernet connection, run the following command from the checkout with the verified release ZIP. You can pass the path to its extracted `Crossglide.app` in place of the ZIP. Stop any existing Crossglide AirPlay advertisement on the test LAN first.

```sh
python3 packaging/macos/verify_airplay.py target/package-macos/Crossglide-0.1.0-macos-arm64.zip
```

The check launches the bundled executable with a temporary home and a system-only PATH. It waits for the ordinary tray to hold its lock and checks for AirPlay state, TCP listeners and Bonjour announcements. It then starts the installed receiver three times using the same state directory. On the first active physical IPv4 interface, it checks the service count, resolves the hostname, port and TXT identity, checks the listening PID and connects to the resolved LAN address. The receiver must report the probe's source address and port.

Each run prints the identity, endpoint, PID, accepted peer and exit status after Bonjour withdrawal and a successful wildcard rebind. The third run closes the stdout reader and makes another connection to trigger the broken-pipe failure. Run this multicast check explicitly on the publishing Mac. Issue #28 covers selection in Control Center.

To include the Mac menu in this check, run it in a graphical session with Accessibility and Automation access for System Events:

```sh
python3 packaging/macos/verify_airplay.py --tray-menu target/package-macos/Crossglide-0.1.0-macos-arm64.zip
```

The check writes an invalid device ID in the isolated home and clicks **Start AirPlay receiver**. It checks the logged failure and the absence of a listener and announcement, removes the invalid ID, and retries from the same menu. While the tray is waiting to accept, the check opens **Crossglide Connection** and observes its window before making a TCP connection. It matches the listener to the tray PID and the accepted address to the client. After clicking Stop it waits for Bonjour removal and rebinds the port.

### Earlier installed app observations

On December 2, 2026, an Apple M4 running macOS 27.2.1 (26B131) ran the arm64 app extracted from the locally built release ZIP. The macOS packaging recipe at `5f21af00` built the tray executable, staged it in the bundle, ad-hoc signed it and verified the extracted signature. Runtime checks used a temporary home and `PATH=/usr/bin:/bin:/usr/sbin:/sbin`, without Cargo or UxPlay. Starting the tray normally produced its tray lock and no receiver identity, lock or Wi-Fi announcement. Running `crossglide airplay` printed usage and left an empty home unchanged.

Across three runs of the installed `crossglide airplay start <state-directory>`, `dns-sd -B _airplay._tcp local.` showed one Crossglide entry on Wi-Fi (`en0`, interface 11). Each time, `dns-sd -L Crossglide _airplay._tcp local.` resolved `MacBook-Air-2.local.` on interface 11 with the current port, `deviceid=76:3B:D0:97:52:78` and `features=0x0`. A second process using that directory failed to acquire the lock. For each port, `lsof -nP -iTCP:<port> -sTCP:LISTEN` identified the installed executable's PID. A local client connected to the Mac's Wi-Fi IPv4 address.

| TCP port | Stop or fault | Independent observation |
| --- | --- | --- |
| 57219 | SIGINT after connection | The command logged the client's port and exited 0. The browser reported removal on interface 11. |
| 57226 | SIGTERM after connection | The restarted command logged the client's port and exited 0. The browser reported removal on interface 11. |
| 57234 | Closed the command's stdout reader, then connected | Writing the peer event returned `Broken pipe (os error 32)`. The command exited 1 and the browser reported removal on interface 11. |

After each removal a fresh wildcard socket with `SO_REUSEADDR` rebound and listened on the original port. These observations came from the publishing Mac. Cross-device discovery and native Screen Mirroring selection remain for #28.

To repeat the library regression on a host with local multicast, run:

```sh
cargo test --locked -p crossglide-airplay live_restart -- --ignored
```

On macOS the test scopes the system browser and resolver to a non-loopback IPv4 interface. The browser resolves the service before the test injects a startup error. The test observes removal and rebinds the port, then reuses the same receiver and directory for two start/stop cycles. It checks repeated calls, directory contention, the resolved name, ID, feature bits and port, accepted peer address, withdrawal and rebinding. The regular suite also covers an invalid identity file and release of the directory lock.

## Earlier UxPlay comparison

An earlier local prototype launched a separately built [UxPlay 1.73.6](https://github.com/FDH2/UxPlay/tree/v1.73.6) (main program GPL-3.0-or-later) with GStreamer 1.28.9. On the same Mac, Bonjour added and removed its service on interfaces 1 and 11. Across two starts, ports changed from 64782 to 64878 while `deviceid` and `pk` stayed stable. A local probe received `RTSP/1.0 200 OK` for `GET /info` and, in a separate run, for `POST /pair-pin-start`. Those protocol responses came from UxPlay.

The earlier Control Center automation returned `osascript is not allowed assistive access. (-1719)`. Issue #28 tracks native list appearance, selection with a corresponding receiver event, disappearance on stop, and a single entry after restart. Issue #12 tracks the first authorized frame and #13 tracks extended desktop operation.
