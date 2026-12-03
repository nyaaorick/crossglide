# Find Crossglide peers on the LAN

Start Crossglide on both machines. Open the connection panel from the Mac menu bar or the LAN device list in the Windows tray. Refresh the list and choose the other machine by name, platform and availability.

- On Windows, selecting the paired Mac dials its advertised address from the interface that discovered it. If the connection drops, the PC looks up the pinned Mac again on the LAN. Crossglide keeps the manual `server` setting in `agent.toml` for the next launch.
- On the Mac, selecting the paired PC leaves the listener ready for the PC to connect.
- Selecting a new device opens the config folder. On each machine, run `just dev fingerprint`, verify the fingerprint on the other machine, and put that value in the local `agent.toml` as `peer_fingerprint`. Restart both trays to load the pins. A discovery reply alone cannot authorize a connection.

The agent exposes live candidates through `link::Status::directory.peers()`. Each reply updates the record for that certificate, including the peer address, local interface and source address. Records expire 15 seconds after the last reply. Wi-Fi and Ethernet can both participate. The agent probes the directed broadcast address of each active IPv4 subnet with a usable broadcast range, skipping loopback and point-to-point adapters.

Leave `server = ""` on the PC for automatic connection. On each automatic attempt the PC sends the original fingerprint probe for the paired Mac, including after a drop or a change of address. Discovery uses **24801/UDP** by default. The PC opens a fresh QUIC socket on the responding interface and source address and dials the advertised side-channel port, normally **24800/UDP**. Both sides check their configured certificate pins and exchange their supported features on each new connection.

## Check the path with a VPN

On the Mac, run `route -n get <PC-LAN-IP>` and note the interface. Capture traffic on the physical interface with `sudo tcpdump -ni <interface> 'udp port 24800 or udp port 24801'` (substitute your configured ports if needed). Refresh the list, select the peer, stop and restart the peer, then repeat after the peer gets a different LAN address. Compare the name and availability in the UI with the discovery packets. The tray’s “LAN device selected” log entry records the advertised fingerprint, peer address, interface and source address. Compare that route with the capture and the PC agent’s “connecting to … via … from …” entries.

Repeat with Clash Verge Rev / Mihomo TUN enabled. Record the physical interface, source address, subnet and TUN settings on each host. If TUN auto-routing captures traffic for the peer’s LAN, add the observed physical subnet to the existing Mihomo `tun.route-exclude-address` list on the affected host. For example, a Wi-Fi interface on `192.168.50.0/24` would use the following entry.

```yaml
tun:
  route-exclude-address:
    - 192.168.50.0/24
```

Replace the example CIDR with your interface’s subnet, reload the profile and repeat the capture to check both UDP ports. See the [Mihomo TUN settings](https://wiki.metacubex.one/en/config/inbound/tun/#route-exclude-address) and [Clash Verge Rev bypass guide](https://www.clashverge.dev/guide/bypass.html).

| P7 device observation | Result |
| --- | --- |
| Mac and Windows PC on an ordinary LAN | Skipped on the Linux runner. Physical interface, route, source address and packet flow on 24801/UDP and 24800/UDP during discovery, connect, drop and reconnect were unavailable. |
| Same devices with Clash Verge Rev / Mihomo TUN enabled | Skipped on the Linux runner. The TUN route, LAN traffic and any need for a subnet exception remain unobserved. |

For P11, the Mac panel and Windows tray observations on an ordinary LAN and with TUN enabled were **skipped** on Linux. No native host was available to compare UI refresh, selection, disconnect, reconnect or a changed address against P7’s interface and packet checks. Neither host’s TUN configuration or LAN subnet was observed.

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
