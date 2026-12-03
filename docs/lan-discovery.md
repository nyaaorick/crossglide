# Find Crossglide peers on the LAN

Start the tray or agent on each machine. With an empty `peer_fingerprint`, each side advertises its hostname, platform, role and certificate fingerprint and browses for other installations. To pair them, compare fingerprints with the output of `just dev fingerprint` on the respective machines, set each pin in `agent.toml`, then restart both agents.

The agent exposes live candidates through `link::Status::directory.peers()`. Each reply updates the record for that certificate, including the peer address, local interface and source address. Records expire 15 seconds after the last reply. Wi-Fi and Ethernet can both participate. The agent probes the directed broadcast address of each active IPv4 subnet with a usable broadcast range, skipping loopback and point-to-point adapters.

Leave `server = ""` on the PC for automatic connection. On each attempt the PC sends the original fingerprint probe for the paired Mac, including after a drop or a change of address. Discovery uses **24801/UDP** by default. The PC opens a fresh QUIC socket on the responding interface and source address and dials the advertised side-channel port, normally **24800/UDP**. Both sides check their configured certificate pins and exchange their supported features on each new connection.

## Check the path with a VPN

On the Mac, run `route -n get <PC-LAN-IP>` and note the interface. On that interface run `sudo tcpdump -ni <interface> 'udp port 24800 or udp port 24801'` while starting the agents, stopping the Mac agent and starting it again. Use the configured ports if you changed them. Compare source and destination IPs with the PC agent’s “connecting to … via … from …” log entries. Repeat with Clash Verge Rev / Mihomo TUN enabled. If a direct-route exception proves necessary, restrict it to the subnet on that physical interface.

| P7 device observation | Result |
| --- | --- |
| Mac and Windows PC on an ordinary LAN | Skipped on the Linux runner. Physical interface, route, source address and packet flow on 24801/UDP and 24800/UDP during discovery, connect, drop and reconnect were unavailable. |
| Same devices with Clash Verge Rev / Mihomo TUN enabled | Skipped on the Linux runner. The TUN route, LAN traffic and any need for a subnet exception remain unobserved. |

## Connect a paired PC to a Mac over Tailscale

Connect both devices to Tailscale. On the Mac, copy its Tailscale IPv4 address. The Crossglide listener accepts IPv4 connections on all interfaces. The tailnet access rules and the Mac firewall must allow the PC to reach the Mac on the configured UDP port (24800 by default).

On the Windows PC, edit the top-level settings in `%APPDATA%\crossglide\agent.toml`. Replace the example address with the Mac’s Tailscale IPv4 address and use the same port as the Mac.

```toml
role = "connect"
server = "100.80.70.60"
port = 24800
```

Keep the Mac in the `listen` role and keep each device’s existing `peer_fingerprint`. Quit and restart the PC tray or agent to load the change. The PC dials the configured address directly. The OS picks the route for that destination, and Crossglide checks the remote certificate against the paired fingerprint before starting input or audio.

After a connection drops, the PC retries the configured destination with backoff. To resume automatic LAN discovery, set `server = ""` on the PC and restart it. In that mode the PC looks for the paired Mac on the LAN again on each attempt.
