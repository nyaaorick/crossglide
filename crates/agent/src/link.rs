//! The side channel's QUIC connection. The Mac listens and the PC connects; the PC reconnects
//! with backoff when either side restarts or the network drops, resolving the configured server
//! or discovering the Mac on the LAN again on each attempt.

use std::net::{Ipv4Addr, Ipv6Addr, SocketAddr};
use std::sync::Arc;
use std::time::Duration;

use anyhow::{Context, Result, bail};
use crossglide_audio::device::Source;
use quinn::{ClientConfig, Connection, ConnectionError, Endpoint, Incoming, ServerConfig};
use tokio::sync::{mpsc, watch};
use tokio::time::{Instant, sleep, timeout};
use tokio_util::sync::CancellationToken;
use tracing::{debug, info, warn};

use crate::audio::{self, AbortOnDrop, AudioStatus};
use crate::clock::{self, Sample, SessionClock};
use crate::config::Role;
use crate::control::{self, Handled};
use crate::discover;
use crate::identity::{Fingerprint, Identity};
use crate::proto::{Hello, PROTOCOL};
use crate::tls;
use crate::touch::{self, TouchSettings};

/// This machine's end of the side channel.
#[derive(Clone, Debug)]
pub enum Mode {
    /// Accept connections on this address (the Mac).
    Listen(SocketAddr),
    /// Connect to the configured server, or discover the paired Mac when no server is set.
    Connect { server: Option<String>, port: u16 },
}

#[derive(Clone)]
pub struct Settings {
    pub mode: Mode,
    pub identity: Identity,
    /// Fingerprint of the one certificate the peer may use. An unpaired agent only discovers.
    pub peer: Option<Fingerprint>,
    /// Audio on or off, and what to send when this side sends (the PC).
    pub audio: Option<Source>,
    /// The Mac's `[touch]` settings, `None` with touch off. The PC takes touch whenever its
    /// virtual touchpad is installed.
    pub touch: Option<TouchSettings>,
}

/// What the rest of the agent sees of the side channel.
#[derive(Clone, Debug, Default)]
pub struct Status {
    /// Live LAN candidates, including while this machine is awaiting pairing.
    pub directory: discover::Directory,
    lan_selection: watch::Sender<Option<discover::Candidate>>,
    /// Initial setup completed and the agent entered its listen or reconnect loop.
    pub started: bool,
    pub peer: Option<Peer>,
    /// Why the last attempt or connection failed; cleared on connect.
    pub problem: Option<String>,
}

impl Status {
    /// Wake the PC dialer with a directory hint. Only the configured pin can authorize a peer.
    pub fn select_lan_peer(&self, candidate: discover::Candidate) {
        self.lan_selection.send_replace(Some(candidate));
    }
}

#[derive(Clone, Debug)]
pub struct Peer {
    pub conn: Connection,
    pub hello: Hello,
    /// Clock offset and RTT, once the first probes are back.
    pub clock: Option<Sample>,
    pub audio: AudioStatus,
}

/// QUIC application close codes: why this side closed a connection.
mod code {
    use quinn::VarInt;

    /// The agent is stopping.
    pub const STOPPING: VarInt = VarInt::from_u32(0);
    /// A newer connection from the same peer replaced this one.
    pub const REPLACED: VarInt = VarInt::from_u32(1);
    /// The peer's certificate isn't the pinned one.
    pub const NOT_TRUSTED: VarInt = VarInt::from_u32(2);
    /// The peer speaks another protocol version.
    pub const INCOMPATIBLE: VarInt = VarInt::from_u32(3);
    /// The control stream failed, or the peer sent no hello.
    pub const CONTROL: VarInt = VarInt::from_u32(4);
}

const HELLO_TIMEOUT: Duration = Duration::from_secs(5);
/// Reconnect delays double from `BACKOFF_MIN` up to `BACKOFF_MAX`. An attempt that gets no
/// answer also waits `tls::IDLE_TIMEOUT` before it fails.
const BACKOFF_MIN: Duration = Duration::from_millis(500);
const BACKOFF_MAX: Duration = Duration::from_secs(10);
/// How long each discovery attempt looks for the Mac on the local network.
const DISCOVER_WAIT: Duration = Duration::from_secs(1);
const REFRESH_INTERVAL: Duration = Duration::from_secs(5);
/// How long a stopping agent waits for its close to reach the peer.
const CLOSE_GRACE: Duration = Duration::from_secs(1);

/// Keeps the side channel up until `stop` is cancelled, publishing its state to `status`.
pub async fn run(
    settings: Settings,
    status: watch::Sender<Status>,
    stop: CancellationToken,
) -> Result<()> {
    run_with_hello(settings, status, stop, Hello::ours).await
}

async fn run_with_hello(
    settings: Settings,
    status: watch::Sender<Status>,
    stop: CancellationToken,
    hello: fn() -> Hello,
) -> Result<()> {
    let (role, addr) = match settings.mode {
        Mode::Listen(addr) => (Role::Listen, addr),
        Mode::Connect { port, .. } => (
            Role::Connect,
            SocketAddr::from((Ipv4Addr::UNSPECIFIED, port)),
        ),
    };
    let ours = settings.identity.fingerprint;
    let port = discover::port(addr.port());
    let _responder = AbortOnDrop(tokio::spawn(discover::answer(
        SocketAddr::new(addr.ip(), port),
        ours,
        addr.port(),
        role,
        stop.clone(),
    )));
    let directory = status.borrow().directory.clone();
    let _refresh = AbortOnDrop(tokio::spawn(async move {
        loop {
            if let Err(e) = directory.refresh(port, ours, DISCOVER_WAIT).await {
                debug!("LAN directory refresh failed: {e:#}");
            }
            sleep(REFRESH_INTERVAL).await;
        }
    }));
    let Some(peer) = settings.peer else {
        let message = format!(
            "Set peer_fingerprint in agent.toml and restart to connect. This machine's fingerprint is {ours}."
        );
        info!("{message}");
        status.send_modify(|s| s.problem = Some(message));
        stop.cancelled().await;
        return Ok(());
    };
    let ctx = Arc::new(Ctx {
        hello,
        role,
        peer,
        ours,
        audio: settings.audio,
        touch: settings.touch.clone(),
        status,
    });
    if role == Role::Listen
        && let Some(touch) = &settings.touch
    {
        touch::prepare(touch);
    }
    match settings.mode {
        Mode::Listen(addr) => {
            listen(addr, tls::server_config(&settings.identity)?, ctx, stop).await
        }
        Mode::Connect { server, port } => {
            let config = tls::client_config(&settings.identity)?;
            let mut selections = ctx.status.borrow().lan_selection.subscribe();
            let mut server = server.as_deref();
            let mut first_route = None;
            loop {
                let attempt = stop.child_token();
                let connection = connect(
                    server,
                    port,
                    first_route.take(),
                    &config,
                    &ctx,
                    attempt.clone(),
                );
                tokio::pin!(connection);
                tokio::select! {
                    result = &mut connection => return result,
                    route = next_selected_route(&mut selections, peer) => {
                        attempt.cancel();
                        connection.await?;
                        ctx.status.send_modify(|s| {
                            s.peer = None;
                            s.problem = None;
                        });
                        server = None;
                        first_route = Some(route);
                    }
                }
            }
        }
    }
}

/// What each connection's session needs.
struct Ctx {
    hello: fn() -> Hello,
    role: Role,
    peer: Fingerprint,
    ours: Fingerprint,
    audio: Option<Source>,
    touch: Option<TouchSettings>,
    status: watch::Sender<Status>,
}

impl Ctx {
    /// Logs a connection problem and keeps it in `Status`.
    fn problem(&self, message: String) {
        warn!("{message}");
        self.status.send_modify(|s| s.problem = Some(message));
    }
}

async fn listen(
    addr: SocketAddr,
    config: ServerConfig,
    ctx: Arc<Ctx>,
    stop: CancellationToken,
) -> Result<()> {
    // A port that's taken at startup is an error: another agent is probably running. Later, if
    // the socket fails, it's opened again.
    let mut endpoint = Endpoint::server(config.clone(), addr)
        .with_context(|| format!("can't listen on UDP {addr}"))?;
    let mut backoff = Backoff::default();
    ctx.status.send_modify(|status| status.started = true);
    loop {
        info!("listening on UDP {addr}");
        loop {
            tokio::select! {
                () = stop.cancelled() => {
                    close(&endpoint).await;
                    return Ok(());
                }
                incoming = endpoint.accept() => match incoming {
                    Some(incoming) => _ = tokio::spawn(accept(incoming, ctx.clone())),
                    None => break,
                },
            }
        }
        endpoint = loop {
            match Endpoint::server(config.clone(), addr) {
                Ok(endpoint) => break endpoint,
                Err(e) => ctx.problem(format!("can't listen on UDP {addr}: {e}")),
            }
            tokio::select! {
                () = sleep(backoff.next()) => {}
                () = stop.cancelled() => return Ok(()),
            }
        };
        backoff.reset();
    }
}

async fn accept(incoming: Incoming, ctx: Arc<Ctx>) {
    let addr = incoming.remote_address();
    match incoming.await {
        Ok(conn) => _ = session(conn, &ctx).await,
        Err(e) => ctx.problem(explain(addr, &e, ctx.ours)),
    }
}

async fn next_selected_route(
    selections: &mut watch::Receiver<Option<discover::Candidate>>,
    pin: Fingerprint,
) -> discover::Route {
    loop {
        selections
            .changed()
            .await
            .expect("the running agent owns the selection sender");
        if let Some(peer) = selections.borrow_and_update().as_ref()
            && peer.identity == pin
            && peer.role == Role::Listen
            && peer.expires_at > Instant::now()
        {
            return peer.route.clone();
        }
    }
}

async fn connect(
    server: Option<&str>,
    port: u16,
    mut first_route: Option<discover::Route>,
    config: &ClientConfig,
    ctx: &Ctx,
    stop: CancellationToken,
) -> Result<()> {
    let mut backoff = Backoff::default();
    let mut failures = Failures::default();
    ctx.status.send_modify(|status| status.started = true);
    loop {
        let started = Instant::now();
        let attempt = tokio::select! {
            () = stop.cancelled() => return Ok(()),
            attempt = dial(server, port, first_route.take(), config, ctx) => attempt,
        };
        match attempt {
            Ok((endpoint, conn)) => {
                if let Some((count, since)) = failures.recovered() {
                    info!(
                        "reached {} after {count} failed {} over {} s",
                        conn.remote_address(),
                        if count == 1 { "attempt" } else { "attempts" },
                        since.elapsed().as_secs()
                    );
                }
                tokio::select! {
                    up = session(conn.clone(), ctx) => if up { backoff.reset() },
                    () = stop.cancelled() => {
                        close(&endpoint).await;
                        return Ok(());
                    }
                }
            }
            Err(message) => failures.failed(ctx, started, message),
        }
        tokio::select! {
            () = sleep(backoff.next()) => {}
            () = stop.cancelled() => return Ok(()),
        }
    }
}

/// One connection attempt: find the Mac, then a QUIC handshake from a new UDP socket, so a
/// socket broken by a network change isn't reused. A failure comes back explained for the log.
async fn dial(
    server: Option<&str>,
    port: u16,
    first_route: Option<discover::Route>,
    config: &ClientConfig,
    ctx: &Ctx,
) -> Result<(Endpoint, Connection), String> {
    let discovery = async {
        match first_route {
            Some(route) => Ok(Some(route)),
            None => discover::find(discover::port(port), ctx.peer, DISCOVER_WAIT).await,
        }
    };
    let target = locate(server, port, discovery)
        .await
        .map_err(|e| format!("{e:#}"))?;
    let (endpoint, addr) = target.endpoint().map_err(|e| format!("{e:#}"))?;
    let conn = endpoint
        .connect_with(config.clone(), addr, tls::SERVER_NAME)
        .map_err(|e| format!("can't connect to {addr}: {e}"))?
        .await
        .map_err(|e| explain(addr, &e, ctx.ours))?;
    Ok((endpoint, conn))
}

#[derive(Debug, PartialEq)]
enum Target {
    Configured(SocketAddr),
    Discovered(discover::Route),
}

impl Target {
    fn endpoint(&self) -> Result<(Endpoint, SocketAddr)> {
        match self {
            Self::Configured(addr) => {
                // Explicit destinations, including tailnet addresses, use the system route.
                let local = if addr.is_ipv4() {
                    SocketAddr::from((Ipv4Addr::UNSPECIFIED, 0))
                } else {
                    SocketAddr::from((Ipv6Addr::UNSPECIFIED, 0))
                };
                Ok((
                    Endpoint::client(local).context("can't open a UDP socket")?,
                    *addr,
                ))
            }
            Self::Discovered(route) => {
                let socket = route.open_socket().with_context(|| {
                    format!(
                        "can't open a UDP socket on {} ({})",
                        route.interface, route.source
                    )
                })?;
                info!(
                    "connecting to {} via {} from {}",
                    route.address,
                    route.interface,
                    socket.local_addr()?
                );
                let endpoint = Endpoint::new(
                    quinn::EndpointConfig::default(),
                    None,
                    socket,
                    Arc::new(quinn::TokioRuntime),
                )
                .context("can't start the LAN QUIC endpoint")?;
                Ok((endpoint, route.address))
            }
        }
    }
}

/// Resolve an explicit server on each attempt. Only poll LAN discovery in automatic mode.
async fn locate(
    server: Option<&str>,
    port: u16,
    discovery: impl Future<Output = Result<Option<discover::Route>>>,
) -> Result<Target> {
    if let Some(host) = server {
        return tokio::net::lookup_host((host, port))
            .await
            .with_context(|| format!("can't resolve configured server {host}"))?
            .next()
            .map(Target::Configured)
            .with_context(|| format!("{host} has no address"));
    }
    match discovery.await? {
        Some(route) => Ok(Target::Discovered(route)),
        None => bail!(
            "the Mac didn't answer on the local network: is crossglide running there, on the \
             same network? (If it's on another network, set `server` to its address.)"
        ),
    }
}

/// Closes every connection on `endpoint`, telling peers the agent is stopping, and gives that a
/// moment to be sent.
async fn close(endpoint: &Endpoint) {
    endpoint.close(code::STOPPING, b"agent stopping");
    let _ = timeout(CLOSE_GRACE, endpoint.wait_idle()).await;
}

/// Runs one connection until it closes. Returns whether it got through the hello exchange,
/// i.e. whether the peer accepted it.
async fn session(conn: Connection, ctx: &Ctx) -> bool {
    let addr = conn.remote_address();

    // Pinning: nothing is sent to or read from the peer before its certificate is checked.
    let presented = tls::peer_fingerprint(&conn);
    if presented != Some(ctx.peer) {
        let presented = presented.map_or_else(|| "missing".to_string(), |f| f.to_string());
        ctx.problem(format!(
            "refused {addr}: its certificate fingerprint is {presented}, but peer_fingerprint \
             in agent.toml is {}",
            ctx.peer
        ));
        conn.close(code::NOT_TRUSTED, b"certificate not trusted");
        return false;
    }

    let ours = (ctx.hello)();
    let open = control::open_with_hello(&conn, ctx.role, &ours);
    let (stream, hello) = match timeout(HELLO_TIMEOUT, open).await {
        Ok(Ok(opened)) => opened,
        Ok(Err(e)) => {
            let message = match conn.close_reason() {
                Some(reason) => explain(addr, &reason, ctx.ours),
                None => format!("control stream to {addr} failed: {e:#}"),
            };
            ctx.problem(message);
            conn.close(code::CONTROL, b"control stream failed");
            return false;
        }
        Err(_) => {
            ctx.problem(format!("{addr} sent no hello within {HELLO_TIMEOUT:?}"));
            conn.close(code::CONTROL, b"no hello");
            return false;
        }
    };
    if hello.protocol != PROTOCOL {
        ctx.problem(format!(
            "refused {} at {addr}: it speaks protocol {} and this agent speaks {PROTOCOL}; \
             update crossglide on both machines",
            hello.host, hello.protocol
        ));
        conn.close(code::INCOMPATIBLE, b"incompatible protocol version");
        return false;
    }

    if hello.agent != ours.agent {
        warn!(
            "{} runs crossglide-agent {} and this machine runs {}",
            hello.host, hello.agent, ours.agent
        );
    }
    let features = ours.shared_features(&hello);
    info!(
        "connected to {} ({}, agent {}) at {addr}; max datagram {} bytes; shared features: {}",
        hello.host,
        hello.os,
        hello.agent,
        conn.max_datagram_size()
            .map_or_else(|| "none".to_string(), |n| n.to_string()),
        if features.is_empty() {
            "none".to_string()
        } else {
            features.join(", ")
        }
    );

    let id = conn.stable_id();
    ctx.status.send_modify(|s| {
        s.problem = None;
        let new = Peer {
            conn: conn.clone(),
            hello: hello.clone(),
            clock: None,
            audio: AudioStatus::Off,
        };
        if let Some(old) = s.peer.replace(new) {
            // The peer came back (a restart, or waking from sleep) before this side noticed the
            // old connection was dead.
            info!(
                "closing the previous connection from {} at {}",
                old.hello.host,
                old.conn.remote_address()
            );
            old.conn
                .close(code::REPLACED, b"replaced by a newer connection");
        }
    });

    let session_clock = SessionClock::start();
    let (control, requests, serve) = control::serve(stream, session_clock);
    let (requests, touch_requests, _route) = route(requests);
    let (peer_clock, peer_clock_rx) = watch::channel(None);
    let update_clock = |estimate| {
        peer_clock.send_replace(Some(estimate));
        ctx.status.send_modify(|s| {
            if let Some(peer) = &mut s.peer
                && peer.conn.stable_id() == id
            {
                peer.clock = Some(estimate);
            }
        })
    };
    let report_audio = |audio| {
        ctx.status.send_modify(|s| {
            if let Some(peer) = &mut s.peer
                && peer.conn.stable_id() == id
            {
                peer.audio = audio;
            }
        })
    };
    let audio = async {
        let session = audio::Session {
            conn: conn.clone(),
            control: control.clone(),
            clock: session_clock,
            peer_clock: peer_clock_rx,
            peer: hello.host.clone(),
        };
        match (ctx.audio, ctx.role) {
            _ if !features.iter().any(|f| f == audio::FEATURE) => {
                if ctx.audio.is_some() {
                    info!(
                        "audio: {} doesn't support audio; update crossglide there",
                        hello.host
                    );
                }
                drop(requests);
            }
            (None, _) => drop(requests),
            (Some(_), Role::Listen) => audio::play(session, requests, report_audio).await,
            (Some(source), Role::Connect) => {
                audio::send(session, source, requests, report_audio).await
            }
        }
        // Runs until the control stream closes, which `serve` reports.
        std::future::pending::<()>().await
    };
    let touch = async {
        let session = touch::Session {
            conn: conn.clone(),
            control: control.clone(),
            peer: hello.host.clone(),
        };
        if features.iter().any(|f| f == touch::FEATURE) {
            let listening = ctx.role == Role::Listen;
            let rounds = features.iter().any(|f| f == touch::ROUND_FEATURE);
            touch::serve(
                session,
                ctx.touch.as_ref(),
                listening,
                touch_requests,
                rounds,
            )
            .await;
        } else {
            if ctx.role == Role::Listen && ctx.touch.is_some() {
                info!(
                    "touch: {} doesn't support touch; update crossglide there",
                    hello.host
                );
            }
            touch::idle(touch_requests, "the other machine doesn't support touch").await;
        }
        // Runs until the control stream closes, which `serve` reports.
        std::future::pending::<()>().await
    };
    let served = tokio::select! {
        biased;
        served = serve => served,
        () = clock::probe(&control, &session_clock, &hello.host, update_clock) => Ok(()),
        () = audio => Ok(()),
        () = touch => Ok(()),
    };
    if conn.close_reason().is_none() {
        if let Err(e) = &served {
            warn!("control stream to {} failed: {e:#}", hello.host);
        }
        conn.close(code::CONTROL, b"control stream closed");
    }
    ctx.status.send_if_modified(|s| {
        let ours = s.peer.as_ref().is_some_and(|p| p.conn.stable_id() == id);
        if ours {
            s.peer = None;
        }
        ours
    });

    let reason = conn.close_reason().expect("closed above if not already");
    let (expected, why) = describe(&reason);
    if expected {
        info!("disconnected from {}: {why}", hello.host);
    } else {
        warn!("disconnected from {}: {why}", hello.host);
    }
    true
}

/// Splits the peer's requests between audio and touch. The returned task forwards them until
/// the control stream closes; a feature that's off has dropped its receiver, and a request it
/// can't take is answered with an error when its reply is dropped.
fn route(
    mut requests: mpsc::Receiver<Handled>,
) -> (
    mpsc::Receiver<Handled>,
    mpsc::Receiver<Handled>,
    AbortOnDrop,
) {
    let (audio, audio_requests) = mpsc::channel(64);
    let (touch, touch_requests) = mpsc::channel(64);
    let task = tokio::spawn(async move {
        while let Some(handled) = requests.recv().await {
            let to = if touch::handles(&handled.0) {
                &touch
            } else {
                &audio
            };
            let _ = to.send(handled).await;
        }
    });
    (audio_requests, touch_requests, AbortOnDrop(task))
}

/// A connection that failed or closed before the hellos, explained for the log.
fn explain(target: SocketAddr, reason: &ConnectionError, ours: Fingerprint) -> String {
    match reason {
        ConnectionError::ApplicationClosed(close) if close.error_code == code::NOT_TRUSTED => {
            format!(
                "{target} refused this machine's certificate: set peer_fingerprint in its \
                 agent.toml to {ours}"
            )
        }
        ConnectionError::ApplicationClosed(close) if close.error_code == code::INCOMPATIBLE => {
            format!(
                "{target} refused this agent's protocol version {PROTOCOL}; update crossglide on \
                 both machines"
            )
        }
        other => format!("can't connect to {target}: {}", describe(other).1),
    }
}

/// Why a connection closed, and whether that's expected: the peer stopping, or this agent
/// closing it.
fn describe(reason: &ConnectionError) -> (bool, String) {
    match reason {
        ConnectionError::ApplicationClosed(close) => (
            close.error_code == code::STOPPING,
            format!(
                "it closed the connection ({})",
                String::from_utf8_lossy(&close.reason)
            ),
        ),
        ConnectionError::LocallyClosed => (true, "closed by this agent".into()),
        ConnectionError::TimedOut => (
            false,
            format!(
                "nothing heard for {} s (asleep, or the network dropped)",
                tls::IDLE_TIMEOUT.as_secs()
            ),
        ),
        ConnectionError::Reset => (false, "it reset the connection (did it restart?)".into()),
        other => (false, other.to_string()),
    }
}

/// Delay before the next connection attempt.
struct Backoff {
    next: Duration,
}

impl Default for Backoff {
    fn default() -> Self {
        Self { next: BACKOFF_MIN }
    }
}

impl Backoff {
    fn next(&mut self) -> Duration {
        let delay = self.next;
        self.next = (delay * 2).min(BACKOFF_MAX);
        delay
    }

    fn reset(&mut self) {
        *self = Self::default();
    }
}

/// Consecutive failed attempts. A long outage (the Mac asleep) logs its error once, not once per
/// attempt.
#[derive(Default)]
struct Failures {
    count: u32,
    /// When the first failed attempt began.
    since: Option<Instant>,
    last: Option<String>,
}

impl Failures {
    fn failed(&mut self, ctx: &Ctx, started: Instant, message: String) {
        self.count += 1;
        self.since.get_or_insert(started);
        if self.last.as_ref() == Some(&message) {
            debug!("still failing to reach the Mac (attempt {})", self.count);
        } else {
            ctx.problem(message.clone());
            self.last = Some(message);
        }
    }

    /// Clears the record after a successful attempt; returns how many attempts failed and since
    /// when.
    fn recovered(&mut self) -> Option<(u32, Instant)> {
        let since = self.since.take()?;
        self.last = None;
        Some((std::mem::take(&mut self.count), since))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::task::JoinHandle;

    const WAIT: Duration = Duration::from_secs(20);

    struct Agent {
        status: watch::Receiver<Status>,
        stop: CancellationToken,
        task: JoinHandle<Result<()>>,
    }

    // 仅协商传输层，让测试独占两端的数据报接收队列。
    fn transport_hello() -> Hello {
        Hello {
            features: Vec::new(),
            ..Hello::ours()
        }
    }

    impl Agent {
        fn start(mode: Mode, identity: &Identity, peer: &Identity) -> Self {
            Self::with_hello(mode, identity, Some(peer.fingerprint), transport_hello)
        }

        fn with_hello(
            mode: Mode,
            identity: &Identity,
            peer: Option<Fingerprint>,
            hello: fn() -> Hello,
        ) -> Self {
            let (sender, status) = watch::channel(Status::default());
            let stop = CancellationToken::new();
            let settings = Settings {
                mode,
                identity: identity.clone(),
                peer,
                audio: None,
                touch: None,
            };
            let task = tokio::spawn(run_with_hello(settings, sender, stop.clone(), hello));
            Self { status, stop, task }
        }

        async fn wait_for(&mut self, what: &str, f: impl FnMut(&Status) -> bool) -> Status {
            timeout(WAIT, self.status.wait_for(f))
                .await
                .unwrap_or_else(|_| panic!("timed out waiting for {what}"))
                .expect("the agent stopped")
                .clone()
        }

        async fn stop(self) {
            self.stop.cancel();
            self.task.await.unwrap().unwrap();
        }
    }

    fn listen(port: u16) -> Mode {
        Mode::Listen(SocketAddr::from((Ipv4Addr::LOCALHOST, port)))
    }

    fn connect(port: u16) -> Mode {
        Mode::Connect {
            server: Some("127.0.0.1".into()),
            port,
        }
    }

    /// A UDP port that was free a moment ago.
    fn free_port() -> u16 {
        std::net::UdpSocket::bind("127.0.0.1:0")
            .unwrap()
            .local_addr()
            .unwrap()
            .port()
    }

    async fn wait_until_free(port: u16) {
        while std::net::UdpSocket::bind(("127.0.0.1", port)).is_err() {
            sleep(Duration::from_millis(20)).await;
        }
    }

    fn identities<const N: usize>() -> [Identity; N] {
        std::array::from_fn(|_| Identity::generate().unwrap())
    }

    fn measured(s: &Status) -> bool {
        s.peer.as_ref().is_some_and(|p| p.clock.is_some())
    }

    #[tokio::test]
    async fn explicit_server_bypasses_discovery_and_empty_server_uses_its_reply() {
        let tailnet = SocketAddr::from(([100, 80, 70, 60], 5000));
        let selected = locate(Some("100.80.70.60"), tailnet.port(), async {
            panic!("an explicit server must bypass LAN discovery")
        })
        .await
        .unwrap();
        assert_eq!(selected, Target::Configured(tailnet));

        let lan = discover::Route {
            address: SocketAddr::from(([192, 168, 1, 20], 5001)),
            interface: "en0".into(),
            index: 4,
            source: Ipv4Addr::new(192, 168, 1, 10),
        };
        assert_eq!(
            locate(None, 5000, async { Ok(Some(lan.clone())) })
                .await
                .unwrap(),
            Target::Discovered(lan)
        );
    }

    #[tokio::test]
    async fn discovered_endpoint_uses_the_reply_interfaces_source_address() {
        let route = lan_listener(Fingerprint::from_bytes([1; 32]), free_port()).route;
        let remote = route.address;
        let (endpoint, target) = Target::Discovered(route).endpoint().unwrap();
        assert_eq!(endpoint.local_addr().unwrap().ip(), Ipv4Addr::LOCALHOST);
        assert_eq!(target, remote);
    }

    fn lan_listener(identity: Fingerprint, port: u16) -> discover::Candidate {
        let interface = if_addrs::get_if_addrs()
            .unwrap()
            .into_iter()
            .find(|i| i.ip() == Ipv4Addr::LOCALHOST && i.index.is_some())
            .unwrap();
        discover::Candidate {
            identity,
            role: Role::Listen,
            name: "Mac".into(),
            platform: "macos".into(),
            expires_at: Instant::now() + Duration::from_secs(15),
            route: discover::Route {
                address: (Ipv4Addr::LOCALHOST, port).into(),
                interface: interface.name,
                index: interface.index.unwrap(),
                source: Ipv4Addr::LOCALHOST,
            },
        }
    }

    #[tokio::test]
    async fn selecting_a_listener_switches_from_manual_to_lan_and_checks_its_certificate() {
        let [mac, pc, stranger] = identities();
        let offline = std::net::UdpSocket::bind("127.0.0.1:0").unwrap();
        let mut client = Agent::start(connect(offline.local_addr().unwrap().port()), &pc, &mac);
        let status = client.wait_for("dialer startup", |s| s.started).await;

        let port = free_port();
        let mut wrong = Agent::start(listen(port), &stranger, &pc);
        wrong.wait_for("untrusted listener", |s| s.started).await;
        status.select_lan_peer(lan_listener(mac.fingerprint, port));
        let refusal = client
            .wait_for("certificate check", |s| {
                s.problem
                    .as_ref()
                    .is_some_and(|why| why.contains(&stranger.fingerprint.to_string()))
            })
            .await;
        assert!(refusal.peer.is_none());
        wrong.stop().await;

        let port = free_port();
        let mut listener = Agent::start(listen(port), &mac, &pc);
        listener.wait_for("paired listener", |s| s.started).await;
        status.select_lan_peer(lan_listener(mac.fingerprint, port));
        let session = client
            .wait_for("selected Mac", measured)
            .await
            .peer
            .unwrap();
        assert_eq!(session.conn.remote_address().port(), port);
        client.stop().await;
        listener.stop().await;
    }

    #[tokio::test]
    async fn unpaired_agent_waits_for_setup_without_opening_the_quic_port() {
        let [identity] = identities();
        let port = free_port();
        let mut agent = Agent::with_hello(listen(port), &identity, None, transport_hello);
        let status = agent
            .wait_for("pairing instructions", |s| s.problem.is_some())
            .await;
        assert!(!status.started);
        assert!(status.peer.is_none());
        assert!(status.problem.unwrap().contains("peer_fingerprint"));
        let _socket = std::net::UdpSocket::bind((Ipv4Addr::LOCALHOST, port)).unwrap();
        agent.stop().await;
    }

    #[tokio::test]
    async fn startup_readiness_requires_initialized_agent_but_allows_offline_peer() {
        let [mac, pc] = identities();
        let occupied = std::net::UdpSocket::bind("127.0.0.1:0").unwrap();
        let port = occupied.local_addr().unwrap().port();
        let listener = Agent::start(listen(port), &mac, &pc);
        assert!(listener.task.await.unwrap().is_err());
        assert!(!listener.status.borrow().started);

        let mut listener = Agent::start(listen(free_port()), &mac, &pc);
        let status = listener.wait_for("offline listener", |s| s.started).await;
        assert!(status.peer.is_none());
        listener.stop().await;

        let mut client = Agent::start(connect(port), &pc, &mac);
        let status = client
            .wait_for("offline agent startup", |s| s.started)
            .await;
        assert!(status.peer.is_none());
        client.stop().await;
    }

    #[tokio::test]
    async fn connects_measures_the_clock_and_carries_datagrams() {
        let [mac, pc] = identities();
        let port = free_port();
        let mut m = Agent::start(listen(port), &mac, &pc);
        let mut p = Agent::start(connect(port), &pc, &mac);
        let on_mac = m
            .wait_for("the Mac to measure the PC", measured)
            .await
            .peer
            .unwrap();
        let on_pc = p
            .wait_for("the PC to measure the Mac", measured)
            .await
            .peer
            .unwrap();

        assert_eq!(on_mac.hello, transport_hello());
        assert_eq!(on_pc.hello, transport_hello());
        // Both agents read the same clock here, so the offset is only measurement error.
        let clock = on_pc.clock.unwrap();
        assert!(clock.offset.abs() < 2_000_000, "{clock:?}");
        assert!(on_pc.conn.max_datagram_size().is_some());

        on_pc
            .conn
            .send_datagram(b"from the pc".to_vec().into())
            .unwrap();
        let got = timeout(WAIT, on_mac.conn.read_datagram())
            .await
            .unwrap()
            .unwrap();
        assert_eq!(&got[..], b"from the pc");
        on_mac
            .conn
            .send_datagram(b"from the mac".to_vec().into())
            .unwrap();
        let got = timeout(WAIT, on_pc.conn.read_datagram())
            .await
            .unwrap()
            .unwrap();
        assert_eq!(&got[..], b"from the mac");

        // A stopping agent says so, so the Mac notices well before the idle timeout.
        p.stop().await;
        timeout(
            Duration::from_secs(3),
            m.wait_for("the Mac to see the PC leave", |s| s.peer.is_none()),
        )
        .await
        .expect("the Mac noticed within 3 s");
        m.stop().await;
    }

    #[tokio::test]
    async fn the_mac_refuses_an_untrusted_pc() {
        let [mac, pc, stranger] = identities();
        let port = free_port();
        let mut m = Agent::start(listen(port), &mac, &stranger);
        let mut p = Agent::start(connect(port), &pc, &mac);

        let problem = m
            .wait_for("a refusal", |s| s.problem.is_some())
            .await
            .problem
            .unwrap();
        assert!(problem.starts_with("refused 127.0.0.1:"), "{problem}");
        assert!(problem.contains(&pc.fingerprint.to_string()), "{problem}");
        assert!(
            problem.contains(&stranger.fingerprint.to_string()),
            "{problem}"
        );

        let problem = p
            .wait_for("the refusal", |s| s.problem.is_some())
            .await
            .problem
            .unwrap();
        assert!(
            problem.contains("refused this machine's certificate"),
            "{problem}"
        );
        assert!(problem.contains(&pc.fingerprint.to_string()), "{problem}");

        assert!(m.status.borrow().peer.is_none());
        assert!(p.status.borrow().peer.is_none());
        p.stop().await;
        m.stop().await;
    }

    #[tokio::test]
    async fn the_pc_refuses_an_untrusted_mac() {
        let [mac, pc, stranger] = identities();
        let port = free_port();
        let mut m = Agent::start(listen(port), &mac, &pc);
        let mut p = Agent::start(connect(port), &pc, &stranger);

        let problem = p
            .wait_for("a refusal", |s| s.problem.is_some())
            .await
            .problem
            .unwrap();
        assert!(problem.contains(&mac.fingerprint.to_string()), "{problem}");
        assert!(
            problem.contains(&stranger.fingerprint.to_string()),
            "{problem}"
        );

        let problem = m
            .wait_for("the refusal", |s| s.problem.is_some())
            .await
            .problem
            .unwrap();
        assert!(
            problem.contains("refused this machine's certificate"),
            "{problem}"
        );
        assert!(problem.contains(&mac.fingerprint.to_string()), "{problem}");

        assert!(m.status.borrow().peer.is_none());
        p.stop().await;
        m.stop().await;
    }

    #[tokio::test]
    async fn the_pc_reconnects_to_the_configured_server_when_the_mac_restarts() {
        let [mac, pc] = identities();
        let port = free_port();
        let m = Agent::with_hello(listen(port), &mac, Some(pc.fingerprint), || Hello {
            features: vec![touch::FEATURE.into()],
            ..Hello::ours()
        });
        let mut p = Agent::with_hello(connect(port), &pc, Some(mac.fingerprint), Hello::ours);
        let first = p
            .wait_for("the first connection", |s| s.peer.is_some())
            .await
            .peer
            .unwrap();
        assert_eq!(
            Hello::ours().shared_features(&first.hello),
            [touch::FEATURE]
        );

        m.stop().await;
        p.wait_for("the PC to see the Mac leave", |s| s.peer.is_none())
            .await;
        wait_until_free(port).await;
        // The restarted peer now advertises the current touch capabilities.
        let m = Agent::with_hello(listen(port), &mac, Some(pc.fingerprint), Hello::ours);
        let reconnected = p
            .wait_for("the second connection", |s| s.peer.is_some())
            .await
            .peer
            .unwrap();
        assert_eq!(reconnected.hello.features, Hello::ours().features);
        assert_eq!(
            reconnected.conn.remote_address(),
            SocketAddr::from((Ipv4Addr::LOCALHOST, port))
        );
        assert_eq!(
            tls::peer_fingerprint(&reconnected.conn),
            Some(mac.fingerprint)
        );

        p.stop().await;
        m.stop().await;
    }

    #[tokio::test]
    async fn a_new_connection_from_the_pc_replaces_the_old_one() {
        let [mac, pc] = identities();
        let port = free_port();
        let mut m = Agent::start(listen(port), &mac, &pc);
        let first = Agent::start(connect(port), &pc, &mac);
        let old = m
            .wait_for("the first connection", |s| s.peer.is_some())
            .await;
        let old = old.peer.unwrap().conn;

        // Like the PC coming back from sleep while the Mac still holds the old connection.
        let second = Agent::start(connect(port), &pc, &mac);
        m.wait_for("the second connection", |s| {
            s.peer
                .as_ref()
                .is_some_and(|p| p.conn.remote_address() != old.remote_address())
        })
        .await;
        assert!(matches!(
            old.close_reason(),
            Some(ConnectionError::LocallyClosed)
        ));

        first.stop().await;
        second.stop().await;
        m.stop().await;
    }

    #[test]
    fn backoff_doubles_up_to_the_cap_and_resets() {
        let mut backoff = Backoff::default();
        let delays: Vec<_> = (0..7).map(|_| backoff.next().as_millis()).collect();
        assert_eq!(delays, [500, 1000, 2000, 4000, 8000, 10000, 10000]);
        backoff.reset();
        assert_eq!(backoff.next(), BACKOFF_MIN);
    }
}
