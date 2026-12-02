# Connect a paired PC to a Mac over Tailscale

Connect both devices to Tailscale. On the Mac, copy its Tailscale IPv4 address. The Crossglide listener accepts IPv4 connections on all interfaces. The tailnet access rules and the Mac firewall must allow the PC to reach the Mac on the configured UDP port (24800 by default).

On the Windows PC, edit the top-level settings in `%APPDATA%\crossglide\agent.toml`. Replace the example address with the Mac’s Tailscale IPv4 address and use the same port as the Mac.

```toml
role = "connect"
server = "100.80.70.60"
port = 24800
```

Keep the Mac in the `listen` role and keep each device’s existing `peer_fingerprint`. Quit and restart the PC tray or agent to load the change. The PC dials the configured address directly. The OS picks the route for that destination, and Crossglide checks the remote certificate against the paired fingerprint before starting input or audio.

After a connection drops, the PC retries the configured destination with backoff. To resume automatic LAN discovery, set `server = ""` on the PC and restart it. In that mode the PC looks for the paired Mac on the LAN again on each attempt.
