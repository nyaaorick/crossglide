//! Both controls resolve clicks against the live directory and the configured pin.

use std::path::Path;
use std::time::{Duration, Instant};

use crossglide_agent::config::Role;
use crossglide_agent::discover::{self, Candidate};
use crossglide_agent::identity::Fingerprint;
use crossglide_agent::link::Mode;

use super::Agent;

#[derive(Clone, Debug, Eq, PartialEq)]
pub(super) struct PeerRow {
    pub identity: Fingerprint,
    pub label: String,
    pub selectable: bool,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Selection {
    Incompatible,
    Connected,
    Pair,
    Listen,
    Dial,
}

fn selection(
    mode: &Mode,
    pin: Option<Fingerprint>,
    connected: bool,
    peer: &Candidate,
) -> Selection {
    let role = match mode {
        Mode::Listen(_) => Role::Listen,
        Mode::Connect { .. } => Role::Connect,
    };
    if peer.role == role {
        Selection::Incompatible
    } else if pin != Some(peer.identity) {
        Selection::Pair
    } else if connected
        && !matches!(
            mode,
            Mode::Connect {
                server: Some(_),
                ..
            }
        )
    {
        Selection::Connected
    } else if role == Role::Listen {
        Selection::Listen
    } else {
        Selection::Dial
    }
}

impl Agent {
    fn peer_candidates(&self) -> impl Iterator<Item = (Candidate, Selection)> {
        let status = self.status();
        let connected = status.peer.is_some_and(|p| p.conn.close_reason().is_none());
        let settings = self.settings.as_ref().ok();
        status
            .directory
            .peers()
            .into_iter()
            .filter_map(move |peer| {
                let settings = settings?;
                let action = selection(&settings.mode, settings.peer, connected, &peer);
                Some((peer, action))
            })
    }

    pub(super) fn peer_rows(&self) -> Vec<PeerRow> {
        self.peer_candidates()
            .map(|(peer, action)| {
                let availability = match action {
                    Selection::Incompatible => "Unavailable (same role)",
                    Selection::Connected => "Connected",
                    Selection::Pair => "Available · Set up pairing",
                    Selection::Listen => "Available · Wait for PC",
                    Selection::Dial => "Available · Connect over LAN",
                };
                PeerRow {
                    identity: peer.identity,
                    label: format!(
                        "{} ({}) · {} · {availability}",
                        peer.name, peer.platform, peer.route.address
                    ),
                    selectable: !matches!(action, Selection::Incompatible | Selection::Connected),
                }
            })
            .collect()
    }

    pub(super) fn refresh_peers(&mut self) {
        let (Some(running), Ok(settings)) = (&mut self.running, &self.settings) else {
            return;
        };
        if running.refresh.as_ref().is_some_and(|r| !r.is_finished()) {
            return;
        }
        let port = match settings.mode {
            Mode::Listen(addr) => addr.port(),
            Mode::Connect { port, .. } => port,
        };
        let directory = running.status.borrow().directory.clone();
        let ours = settings.identity.fingerprint;
        running.refresh = Some(self.runtime.spawn(async move {
            if let Err(error) = directory
                .refresh(discover::port(port), ours, Duration::from_secs(1))
                .await
            {
                tracing::warn!("LAN device refresh failed: {error:#}");
            }
        }));
    }

    pub(super) fn select_peer(&mut self, identity: Fingerprint, dir: &Path) {
        let Some((peer, action)) = self.peer_candidates().find(|(p, _)| p.identity == identity)
        else {
            return;
        };
        tracing::info!(
            name = %peer.name, fingerprint = %identity, address = %peer.route.address,
            interface = %peer.route.interface, source = %peer.route.source, ?action,
            "LAN device selected"
        );
        let message = match action {
            Selection::Connected | Selection::Incompatible => return,
            Selection::Pair => {
                super::open(dir);
                format!(
                    "Verify {}'s fingerprint, set peer_fingerprint in agent.toml, then restart.",
                    peer.name
                )
            }
            Selection::Listen => {
                format!("Selected {}. The PC initiates the connection.", peer.name)
            }
            Selection::Dial => {
                // Switch only this tray session to the pinned LAN discovery path.
                if let Ok(settings) = &mut self.settings
                    && let Mode::Connect { server, .. } = &mut settings.mode
                {
                    *server = None;
                }
                self.status().select_lan_peer(peer);
                self.peer_notice = None;
                return;
            }
        };
        self.peer_notice = Some((Instant::now() + Duration::from_secs(6), message));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crossglide_agent::discover::Route;

    #[test]
    fn both_controls_require_a_matching_role_and_pin_for_connection() {
        let identity = Fingerprint::from_bytes([1; 32]);
        let addr = "192.0.2.7:24800".parse().unwrap();
        let mut peer = Candidate {
            identity,
            role: Role::Listen,
            name: "Laptop".into(),
            platform: "macos".into(),
            route: Route {
                address: addr,
                interface: "wifi".into(),
                index: 1,
                source: "192.0.2.8".parse().unwrap(),
            },
            expires_at: tokio::time::Instant::now() + Duration::from_secs(15),
        };
        let pc = Mode::Connect {
            server: None,
            port: 24800,
        };
        let manual = Mode::Connect {
            server: Some("example.test".into()),
            port: 24800,
        };
        let mac = Mode::Listen(addr);
        let pin = Some(identity);
        assert_eq!(selection(&pc, None, false, &peer), Selection::Pair);
        assert_eq!(
            selection(&pc, Some(Fingerprint::from_bytes([2; 32])), true, &peer),
            Selection::Pair
        );
        assert_eq!(selection(&pc, pin, false, &peer), Selection::Dial);
        assert_eq!(selection(&pc, pin, true, &peer), Selection::Connected);
        assert_eq!(selection(&manual, pin, true, &peer), Selection::Dial);
        assert_eq!(selection(&mac, pin, false, &peer), Selection::Incompatible);
        peer.role = Role::Connect;
        assert_eq!(selection(&mac, pin, false, &peer), Selection::Listen);
        assert_eq!(selection(&pc, pin, false, &peer), Selection::Incompatible);
    }
}
