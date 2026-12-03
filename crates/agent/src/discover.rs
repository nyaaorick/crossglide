//! IPv4 LAN discovery. Directory records are short-lived hints. The QUIC session checks the
//! certificate against the configured fingerprint before exchanging application data.

mod route;
mod wire;

use std::collections::HashMap;
use std::net::SocketAddr;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use anyhow::Result;
use socket_pktinfo::PktInfoUdpSocket;
use socket2::{Domain, SockRef};
use tokio::io::Interest;
use tokio::net::UdpSocket;
use tokio::task::JoinSet;
use tokio::time::{Instant, sleep, timeout_at};
use tokio_util::sync::CancellationToken;
use tracing::{debug, warn};

use crate::config::Role;
use crate::identity::Fingerprint;
pub use route::Route;
use route::{Network, networks, select_interface};
use wire::{MAX_PACKET, Message};

const RESEND: Duration = Duration::from_millis(250);
const LIFETIME: Duration = Duration::from_secs(15);

/// The discovery port follows the side channel's.
pub fn port(side_channel: u16) -> u16 {
    side_channel.checked_add(1).unwrap_or(u16::MAX - 1)
}

#[derive(Clone, Debug)]
pub struct Candidate {
    pub identity: Fingerprint,
    pub name: String,
    pub platform: String,
    pub role: Role,
    pub route: Route,
    pub expires_at: Instant,
}

/// Shared by both roles, including before pairing. Only live records appear in snapshots.
#[derive(Clone, Debug, Default)]
pub struct Directory {
    records: Arc<Mutex<HashMap<Fingerprint, Candidate>>>,
}

impl Directory {
    pub fn peers(&self) -> Vec<Candidate> {
        let now = Instant::now();
        let mut records = self.records.lock().unwrap();
        records.retain(|_, candidate| candidate.expires_at > now);
        let mut peers: Vec<_> = records.values().cloned().collect();
        peers.sort_by(|a, b| {
            a.name
                .cmp(&b.name)
                .then(a.identity.as_bytes().cmp(b.identity.as_bytes()))
        });
        peers
    }

    /// Browse all active IPv4 LANs concurrently for the duration of one refresh.
    pub async fn refresh(&self, port: u16, ours: Fingerprint, wait: Duration) -> Result<()> {
        let query = Query::Browse {
            ours,
            directory: self.clone(),
        };
        scan(networks(port)?, query, wait).await;
        self.records
            .lock()
            .unwrap()
            .retain(|_, candidate| candidate.expires_at > Instant::now());
        Ok(())
    }

    fn observe(&self, candidate: Candidate) {
        self.records
            .lock()
            .unwrap()
            .insert(candidate.identity, candidate);
    }
}

/// Resolve a paired listener afresh, including listeners that only implement the original probe.
pub async fn find(port: u16, wanted: Fingerprint, wait: Duration) -> Result<Option<Route>> {
    Ok(scan(networks(port)?, Query::Paired(wanted), wait).await)
}

#[derive(Clone)]
enum Query {
    Browse {
        ours: Fingerprint,
        directory: Directory,
    },
    Paired(Fingerprint),
}

async fn scan(networks: Vec<Network>, query: Query, wait: Duration) -> Option<Route> {
    let deadline = Instant::now() + wait;
    let mut scans = JoinSet::new();
    for network in networks {
        scans.spawn(scan_network(network, query.clone(), deadline));
    }
    while let Some(result) = scans.join_next().await {
        match result {
            Ok(Ok(Some(route))) => return Some(route),
            Ok(Ok(None)) => {}
            Ok(Err(e)) => debug!("LAN discovery socket: {e}"),
            Err(e) => warn!("LAN discovery task: {e}"),
        }
    }
    None
}

async fn scan_network(network: Network, query: Query, deadline: Instant) -> Result<Option<Route>> {
    let socket = UdpSocket::from_std(network.route.open_socket()?)?;
    socket.set_broadcast(true)?;
    let request = match &query {
        Query::Browse { ours, .. } => Message::Browse(*ours),
        Query::Paired(wanted) => Message::Probe(*wanted),
    }
    .encode();
    let mut buf = [0; MAX_PACKET + 1];
    let mut next_probe = Instant::now();
    while Instant::now() < deadline {
        if Instant::now() >= next_probe {
            socket.send_to(&request, network.route.address).await?;
            next_probe = Instant::now() + RESEND;
        }
        let Ok(received) = timeout_at(deadline.min(next_probe), socket.recv_from(&mut buf)).await
        else {
            continue;
        };
        let (size, sender) = received?;
        if !network.contains(sender.ip()) || size > MAX_PACKET {
            continue;
        }
        let route = |port| Route {
            address: SocketAddr::new(sender.ip(), port),
            ..network.route.clone()
        };
        match (&query, Message::decode(&buf[..size])) {
            (Query::Paired(wanted), Some(Message::Answer(identity, port)))
                if *wanted == identity && port != 0 =>
            {
                return Ok(Some(route(port)));
            }
            (
                Query::Browse { ours, directory },
                Some(Message::Service {
                    identity,
                    name,
                    platform,
                    role,
                    port,
                }),
            ) if identity != *ours => {
                directory.observe(Candidate {
                    identity,
                    name,
                    platform,
                    role,
                    route: route(port),
                    expires_at: Instant::now() + LIFETIME,
                });
            }
            _ => {}
        }
    }
    Ok(None)
}

pub async fn answer(
    addr: SocketAddr,
    ours: Fingerprint,
    side_channel: u16,
    role: Role,
    stop: CancellationToken,
) {
    // Read the ingress interface along with the datagram. Two adapters can share a subnet.
    let bind = || -> std::io::Result<_> {
        let packets = PktInfoUdpSocket::new(Domain::IPV4)?;
        packets.set_nonblocking(true)?;
        packets.bind(&addr.into())?;
        let socket = UdpSocket::from_std(packets.try_clone_std()?)?;
        Ok((packets, socket))
    };
    let (packets, socket) = match bind() {
        Ok(bound) => bound,
        Err(e) => {
            warn!("can't answer discovery probes on UDP {addr}: {e}");
            return;
        }
    };
    let service = Message::Service {
        identity: ours,
        name: crate::hostname(),
        platform: std::env::consts::OS.into(),
        role,
        port: side_channel,
    }
    .encode();
    let paired = Message::Answer(ours, side_channel).encode();
    let mut buf = [0; MAX_PACKET + 1];
    let mut interfaces = Vec::new();
    let mut refresh_at = Instant::now();
    loop {
        let received = tokio::select! {
            () = stop.cancelled() => return,
            result = socket.async_io(Interest::READABLE, || packets.recv(&mut buf)) => result,
        };
        let (n, info) = match received {
            Ok(packet) => packet,
            Err(e) => {
                debug!("discovery receive: {e}");
                sleep(Duration::from_millis(100)).await;
                continue;
            }
        };
        let reply = match Message::decode(&buf[..n]) {
            Some(Message::Browse(id)) if id != ours => &service,
            Some(Message::Probe(id)) if id == ours && role == Role::Listen => &paired,
            _ => continue,
        };
        let from = info.addr_src;
        if addr.ip().is_unspecified() {
            if Instant::now() >= refresh_at {
                interfaces = networks(addr.port()).unwrap_or_default();
                refresh_at = Instant::now() + Duration::from_secs(2);
            }
            let Some(network) = interfaces
                .iter()
                .find(|n| u64::from(n.route.index) == info.if_index && n.contains(from.ip()))
            else {
                continue;
            };
            if let Err(e) = select_interface(SockRef::from(&socket), network.route.index) {
                debug!(
                    "can't select {} for discovery reply: {e}",
                    network.route.interface
                );
                continue;
            }
        }
        // Reply from the discovery port so a peer's firewall can match the response.
        if let Err(e) = socket.send_to(reply, from).await {
            debug!("can't answer discovery probe from {from}: {e}");
        }
        if addr.ip().is_unspecified()
            && let Err(e) = select_interface(SockRef::from(&socket), 0)
        {
            warn!("can't resume discovery across interfaces: {e}");
            return;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::Ipv4Addr;

    fn loopback(addr: SocketAddr) -> Network {
        let index = if_addrs::get_if_addrs()
            .unwrap()
            .into_iter()
            .find(|i| i.ip() == Ipv4Addr::LOCALHOST)
            .unwrap()
            .index
            .unwrap();
        Network {
            route: Route {
                address: addr,
                interface: "loopback".into(),
                index,
                source: Ipv4Addr::LOCALHOST,
            },
            mask: 0xff000000,
        }
    }

    #[test]
    fn discovery_port_follows_the_side_channel() {
        assert_eq!(port(24800), 24801);
        assert_eq!(port(u16::MAX), u16::MAX - 1);
    }

    #[tokio::test]
    async fn browse_finds_either_role_but_only_a_matching_listener_answers_paired_probes() {
        let ours = Fingerprint::from_bytes([1; 32]);
        let other = Fingerprint::from_bytes([2; 32]);
        let wait = Duration::from_millis(600);
        for role in [Role::Connect, Role::Listen] {
            let addr = std::net::UdpSocket::bind("127.0.0.1:0")
                .unwrap()
                .local_addr()
                .unwrap();
            let network = loopback(addr);
            let stop = CancellationToken::new();
            let task = tokio::spawn(answer(addr, other, 24800, role, stop.clone()));
            let directory = Directory::default();
            scan(
                vec![network.clone()],
                Query::Browse {
                    ours,
                    directory: directory.clone(),
                },
                wait,
            )
            .await;
            let peers = directory.peers();
            assert_eq!(peers.len(), 1);
            let peer = &peers[0];
            assert_eq!((peer.identity, peer.role), (other, role));
            assert_eq!(peer.platform, std::env::consts::OS);
            assert_eq!(peer.name, crate::hostname());
            assert_eq!(peer.route.source, Ipv4Addr::LOCALHOST);
            assert_eq!(
                peer.route.address,
                SocketAddr::from((Ipv4Addr::LOCALHOST, 24800))
            );
            let found = scan(vec![network.clone()], Query::Paired(other), wait).await;
            assert_eq!(
                found.as_ref(),
                (role == Role::Listen).then_some(&peer.route)
            );
            assert!(
                scan(vec![network], Query::Paired(ours), wait)
                    .await
                    .is_none()
            );
            stop.cancel();
            task.await.unwrap();
        }
    }

    #[test]
    fn snapshots_replace_the_address_by_identity_and_remove_expired_peers() {
        let directory = Directory::default();
        let mut peer = Candidate {
            identity: Fingerprint::from_bytes([1; 32]),
            name: "Mac".into(),
            platform: "macos".into(),
            role: Role::Listen,
            route: loopback("127.0.0.1:1".parse().unwrap()).route,
            expires_at: Instant::now() + LIFETIME,
        };
        directory.observe(peer.clone());
        peer.route.address = "10.4.1.7:1234".parse().unwrap();
        directory.observe(peer.clone());
        let peers = directory.peers();
        assert_eq!(peers.len(), 1);
        assert_eq!(peers[0].route, peer.route);
        peer.expires_at = Instant::now();
        directory.observe(peer);
        assert!(directory.peers().is_empty());
    }
}
