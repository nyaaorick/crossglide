use std::sync::atomic::Ordering::Relaxed;
use std::sync::atomic::{AtomicBool, AtomicU64};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use crossglide_touch::edge::{self, Edge, Rect};
use crossglide_touch::frame::Frame;
use crossglide_touch::keymap;
use crossglide_touch::mac::{self, Shared, TapEvent};
use quinn::Connection;
use tokio::sync::{mpsc, oneshot};
use tokio_util::sync::CancellationToken;
use tracing::{info, warn};

use super::{
    ACTIVITY, HINT, HandoffPermit, Hint, InputOwner, OWNER, OwnerTarget, Session, TouchSettings,
};
use crate::control::{Handled, Reply, Reserved};
use crate::proto::{Request, Response};

/// How long the PC gets to take control before the Mac keeps it.
const ENTER_TIMEOUT: Duration = Duration::from_secs(1);
/// 等待权限或触控设备恢复后的重试间隔。
const CAPTURE_RECHECK: Duration = Duration::from_secs(2);

const NO_PERMISSION: &str = "the Mac needs Accessibility permission for the trackpad and \
    keyboard to control the PC: in System Settings → Privacy & Security → Accessibility, turn \
    on crossglide (when it starts at login) or Terminal (when it's started from a terminal). \
    Touch starts by itself once it's allowed";

const RECONNECT_FOR_TOUCH: &str =
    "reconnect to use touch again, or upgrade both agents for repeated handoffs on this connection";

struct FrameDestination {
    conn: Connection,
    round: Option<u64>,
}

impl FrameDestination {
    fn send(&self, frame: Frame) {
        let _ = self
            .conn
            .send_datagram(frame.encode_for_round(self.round).into());
    }
}

type EventSender = mpsc::UnboundedSender<TapEvent>;
type OpenCapture = dyn Fn(EventSender) -> Result<Box<dyn Capture>, String> + Send + Sync;

/// 事件监听由整个进程共用，每次打开采集设备时分配独立的事件队列。
pub struct Local {
    settings: TouchSettings,
    open_capture: Box<OpenCapture>,
}

struct MacCapture {
    capture: mac::Capture,
    input: Arc<mac::TapInput>,
    shared: Arc<Shared>,
}

/// Started once; a failed start isn't kept, so it's tried again once the permission is there.
static LOCAL: Mutex<Option<Arc<Local>>> = Mutex::new(None);
/// Whether macOS has already been asked to show its permission dialog, which it does once.
static PROMPTED: AtomicBool = AtomicBool::new(false);

impl Local {
    /// 首次成功安装的监听器保留启动时的设置。
    pub fn get(settings: &TouchSettings) -> Result<Arc<Self>, String> {
        let mut local = LOCAL.lock().unwrap();
        if let Some(local) = &*local {
            return Ok(local.clone());
        }
        let started = Arc::new(Self::start(settings.clone())?);
        *local = Some(started.clone());
        Ok(started)
    }

    fn start(settings: TouchSettings) -> Result<Self, String> {
        if !mac::accessibility_trusted(!PROMPTED.swap(true, Relaxed)) {
            return Err(NO_PERMISSION.into());
        }
        let shared = Arc::new(Shared::default());
        mac::start_tap(settings.hotkey, settings.edges.clone(), shared.clone())?;
        info!(
            "touch: push the pointer through the {} side of the screen, or press the \
             hotkey, to control the PC",
            sides(&settings.edges)
        );
        Ok(Self {
            settings,
            open_capture: Box::new(move |events| {
                Ok(Box::new(MacCapture::open(shared.clone(), events)?))
            }),
        })
    }
}

impl MacCapture {
    fn open(shared: Arc<Shared>, events: EventSender) -> Result<Self, String> {
        let input = mac::TapInput::new(move |event| {
            let _ = events.send(event);
        });
        let capture = mac::open_capture(|_, _| {})?;
        shared.attach(&input);
        Ok(Self {
            input,
            capture,
            shared,
        })
    }
}

trait Capture: Send + Sync {
    fn is_running(&self) -> bool;
    fn generation(&self) -> Option<u64>;
    fn location(&self) -> Option<Rect>;
    fn activate(&self, conn: &Connection, round: Option<u64>);
    fn deactivate(&self);
    fn place_pointer(&self, edge: Edge, along: f64);
    fn edge_handled(&self);
}

impl Capture for MacCapture {
    fn is_running(&self) -> bool {
        self.capture.is_running()
    }

    fn generation(&self) -> Option<u64> {
        let generation = self.shared.interruptions();
        (mac::accessibility_trusted(false)
            && self.shared.tap_enabled()
            && self.capture.is_running())
        .then_some(generation)
    }

    fn location(&self) -> Option<Rect> {
        let displays = mac::displays();
        let (x, y) = mac::pointer();
        edge::display_at(&displays, x, y)
    }

    fn activate(&self, conn: &Connection, round: Option<u64>) {
        self.input.button.store(false, Relaxed);
        let destination = FrameDestination {
            conn: conn.clone(),
            round,
        };
        let input = self.input.clone();
        let mut seq = 0u16;
        self.capture.replace_sink(move |contacts, time| {
            seq = seq.wrapping_add(1);
            destination.send(Frame {
                seq,
                time,
                button: input.button.load(Relaxed),
                contacts,
            });
        });
        self.input.active.store(true, Relaxed);
        mac::freeze_pointer(true);
    }

    fn deactivate(&self) {
        self.capture.replace_sink(|_, _| {});
        self.input.active.store(false, Relaxed);
        self.input.button.store(false, Relaxed);
        mac::freeze_pointer(false);
    }

    fn place_pointer(&self, edge: Edge, along: f64) {
        mac::place_pointer(edge, along);
    }

    fn edge_handled(&self) {
        self.input.switching.store(false, Relaxed);
    }
}

fn publish(owner: InputOwner) {
    OWNER.send_replace(owner);
    if let Some(observer) = HINT.get() {
        observer(match owner {
            InputOwner::Windows { display, edge } => Some(Hint {
                display,
                edge: edge.unwrap_or(Edge::Top),
            }),
            InputOwner::Mac => None,
        });
    }
}

fn sides(edges: &[Edge]) -> String {
    if edges.is_empty() {
        return "no".into();
    }
    edges
        .iter()
        .map(|e| format!("{e:?}").to_lowercase())
        .collect::<Vec<_>>()
        .join(" or ")
}

type Answer = oneshot::Sender<anyhow::Result<()>>;

struct Route {
    commands: mpsc::Sender<(OwnerTarget, Answer)>,
    replaced: CancellationToken,
}

static CURRENT: Mutex<Option<Arc<Route>>> = Mutex::new(None);
// 新会话等待旧会话恢复光标并撤去提示后才能接管。
static CAPTURE_IN_USE: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

enum TouchRounds {
    Negotiated,
    Legacy,
    ReconnectRequired,
}

impl TouchRounds {
    fn next(&self) -> anyhow::Result<Option<u64>> {
        static NEXT: AtomicU64 = AtomicU64::new(1);
        match self {
            Self::Negotiated => NEXT
                .try_update(Relaxed, Relaxed, |id| id.checked_add(1))
                .map(Some)
                .map_err(|_| anyhow::anyhow!("touch round identifiers exhausted")),
            Self::Legacy => Ok(None),
            Self::ReconnectRequired => anyhow::bail!(RECONNECT_FOR_TOUCH),
        }
    }
}

struct Registration {
    rounds: TouchRounds,
    route: Arc<Route>,
    commands: mpsc::Receiver<(OwnerTarget, Answer)>,
}

impl Registration {
    fn new(conn: &Connection, rounds: bool) -> Self {
        let (commands, rx) = mpsc::channel(16);
        let route = Arc::new(Route {
            commands,
            replaced: CancellationToken::new(),
        });
        let mut current = CURRENT.lock().unwrap();
        if conn.close_reason().is_some() {
            route.replaced.cancel();
        } else if let Some(old) = current.replace(route.clone()) {
            old.replaced.cancel();
        }
        Self {
            route,
            commands: rx,
            rounds: if rounds {
                TouchRounds::Negotiated
            } else {
                TouchRounds::Legacy
            },
        }
    }
}

impl Drop for Registration {
    fn drop(&mut self) {
        let mut current = CURRENT.lock().unwrap();
        if current
            .as_ref()
            .is_some_and(|r| Arc::ptr_eq(r, &self.route))
        {
            current.take();
        }
    }
}

pub(super) async fn request_owner(target: OwnerTarget) -> anyhow::Result<()> {
    let route = CURRENT.lock().unwrap().clone();
    let Some(route) = route else {
        anyhow::ensure!(target == OwnerTarget::Mac, "no touch session is connected");
        return Ok(());
    };
    let (reply, answer) = oneshot::channel();
    route
        .commands
        .send((target, reply))
        .await
        .map_err(|_| anyhow::anyhow!("touch session ended"))?;
    answer
        .await
        .map_err(|_| anyhow::anyhow!("touch session ended"))?
}

pub async fn serve_when_ready(
    settings: &TouchSettings,
    session: Session,
    mut requests: mpsc::Receiver<Handled>,
    rounds: bool,
) {
    let mut registration = Registration::new(&session.conn, rounds);
    let local = loop {
        match Local::get(settings) {
            Ok(local) => break local,
            Err(why) => {
                if !wait_to_retry(&session, &mut requests, &mut registration, &why).await {
                    return;
                }
            }
        }
    };
    let _exclusive = CAPTURE_IN_USE.lock().await;
    while !registration.route.replaced.is_cancelled() && session.conn.close_reason().is_none() {
        let (sender, mut events) = mpsc::unbounded_channel();
        match (local.open_capture)(sender) {
            Ok(capture) => {
                if run(
                    &*capture,
                    &local.settings,
                    &session,
                    &mut requests,
                    &mut events,
                    &mut registration,
                )
                .await
                    == CaptureExit::SessionEnded
                {
                    return;
                }
            }
            Err(why) => {
                if !wait_to_retry(&session, &mut requests, &mut registration, &why).await {
                    return;
                }
            }
        }
    }
}

async fn wait_to_retry(
    session: &Session,
    requests: &mut mpsc::Receiver<Handled>,
    registration: &mut Registration,
    why: &str,
) -> bool {
    let retry = tokio::time::sleep(CAPTURE_RECHECK);
    tokio::pin!(retry);
    loop {
        tokio::select! {
            _ = registration.route.replaced.cancelled() => return false,
            _ = session.conn.closed() => return false,
            _ = &mut retry => return true,
            command = registration.commands.recv() => {
                let Some((target, reply)) = command else { return false };
                let _ = reply.send(match target {
                    OwnerTarget::Mac => Ok(()),
                    OwnerTarget::Windows => Err(anyhow::anyhow!(why.to_owned())),
                });
            }
            request = requests.recv() => {
                let Some((request, reply)) = request else { return false };
                // 对端可能在采集停止时已发起返回，仍需确认本机已释放。
                let response = match request {
                    Request::TouchReturn { .. } => Response::Ok,
                    _ => Response::Error { message: why.to_owned() },
                };
                let _ = reply.send(response);
            }
        }
    }
}

struct Pending {
    round: Option<u64>,
    answer: oneshot::Receiver<Reply>,
    deadline: tokio::time::Instant,
    owner: InputOwner,
    generation: u64,
    callers: Vec<Answer>,
}

impl Pending {
    async fn response(&mut self) -> anyhow::Result<Response> {
        let reply = tokio::time::timeout_at(self.deadline, &mut self.answer)
            .await
            .map_err(|_| anyhow::anyhow!("TouchEnter timed out"))?
            .map_err(|_| anyhow::anyhow!("control stream closed"))?;
        anyhow::ensure!(
            tokio::time::Instant::now() < self.deadline,
            "TouchEnter timed out"
        );
        Ok(reply.body)
    }
}

struct Handoff<'a> {
    rounds: &'a mut TouchRounds,
    capture: &'a dyn Capture,
    session: &'a Session,
    active: bool,
    permit: Option<HandoffPermit<'static>>,
    // 在 TouchEnter 前预留释放消息的位置，队列满时取消任务也可以通知对端。
    leave: Option<Reserved>,
    pending: Option<Pending>,
}

impl Handoff<'_> {
    fn release_local(&mut self) {
        if self.active {
            self.capture.deactivate();
            self.active = false;
            publish(InputOwner::Mac);
            if matches!(self.rounds, TouchRounds::ReconnectRequired) {
                warn!("touch: {RECONNECT_FOR_TOUCH}");
            }
        }
    }

    fn release(&mut self) {
        self.release_local();
        if let Some(pending) = self.pending.take() {
            self.capture.edge_handled();
            for caller in pending.callers {
                let _ = caller.send(Err(anyhow::anyhow!("touch handoff cancelled")));
            }
        }
        if let Some(leave) = self.leave.take() {
            leave.send(Request::TouchLeave);
        }
        self.permit.take();
    }

    fn enter(
        &mut self,
        settings: &TouchSettings,
        edge_push: Option<(Edge, f64, Rect)>,
        caller: Option<Answer>,
    ) {
        let Some(generation) = self.capture.generation() else {
            self.release();
            if let Some(reply) = caller {
                let _ = reply.send(Err(anyhow::anyhow!("Mac input capture is unavailable")));
            }
            return;
        };
        if self.active {
            if let Some(reply) = caller {
                let _ = reply.send(Ok(()));
            }
            return;
        }
        if let Some(pending) = &mut self.pending {
            pending.callers.extend(caller);
            return;
        }
        match self.start(settings, edge_push, generation) {
            Ok(mut pending) => {
                pending.callers.extend(caller);
                self.pending = Some(pending);
            }
            Err(e) => {
                warn!("touch: {e}");
                if let Some(reply) = caller {
                    let _ = reply.send(Err(e));
                }
            }
        }
    }

    fn start(
        &mut self,
        settings: &TouchSettings,
        edge_push: Option<(Edge, f64, Rect)>,
        generation: u64,
    ) -> anyhow::Result<Pending> {
        let round = self.rounds.next()?;
        let (entry, edge, display) = match edge_push {
            Some((edge, along, display)) => (Some((edge.opposite(), along)), Some(edge), display),
            None => (
                None,
                settings.edges.first().copied(),
                self.capture
                    .location()
                    .ok_or_else(|| anyhow::anyhow!("no Mac display at the pointer"))?,
            ),
        };
        let returns = settings.edges.iter().map(|e| e.opposite()).collect();
        let leave = self.session.control.reserve()?;
        let permit = HandoffPermit::acquire(&ACTIVITY)
            .ok_or_else(|| anyhow::anyhow!("input is busy or the tray is exiting"))?;
        let answer = self.session.control.reserve()?.send(Request::TouchEnter {
            entry,
            returns,
            round,
        });
        self.leave = Some(leave);
        self.permit = Some(permit);
        Ok(Pending {
            round,
            answer,
            owner: InputOwner::Windows { display, edge },
            deadline: tokio::time::Instant::now() + ENTER_TIMEOUT,
            generation,
            callers: Vec::new(),
        })
    }

    fn confirm(&mut self, result: anyhow::Result<Response>, route: &Arc<Route>) {
        let pending = self.pending.take().expect("waiting for TouchEnter");
        let result = result.and_then(|response| {
            match response {
                Response::Ok => {
                    // 在同一把锁内检查会话并接管，防止旧确认覆盖刚注册的新会话。
                    let current = CURRENT.lock().unwrap();
                    anyhow::ensure!(
                        current.as_ref().is_some_and(|r| Arc::ptr_eq(r, route))
                            && self.session.conn.close_reason().is_none()
                            && self.capture.generation() == Some(pending.generation),
                        "touch capture or session ended"
                    );
                    self.capture.activate(&self.session.conn, pending.round);
                    if pending.round.is_none() {
                        *self.rounds = TouchRounds::ReconnectRequired;
                    }
                    self.active = true;
                    publish(pending.owner);
                    info!("touch: {} has control", self.session.peer);
                    Ok(())
                }
                Response::Error { message } => {
                    self.leave.take();
                    Err(anyhow::anyhow!(message))
                }
                _ => anyhow::bail!("unexpected reply to TouchEnter"),
            }
        });
        if let Err(e) = &result {
            warn!("touch: {e}");
            self.release();
        }
        self.capture.edge_handled();
        for caller in pending.callers {
            let _ = caller.send(result.as_ref().copied().map_err(|e| anyhow::anyhow!("{e}")));
        }
    }
}

impl Drop for Handoff<'_> {
    fn drop(&mut self) {
        self.release();
        self.capture.edge_handled();
    }
}

#[derive(PartialEq)]
enum CaptureExit {
    Stopped,
    SessionEnded,
}

async fn run(
    capture: &dyn Capture,
    settings: &TouchSettings,
    session: &Session,
    requests: &mut mpsc::Receiver<Handled>,
    events: &mut mpsc::UnboundedReceiver<TapEvent>,
    registration: &mut Registration,
) -> CaptureExit {
    let mut handoff = Handoff {
        rounds: &mut registration.rounds,
        capture,
        session,
        active: false,
        permit: None,
        leave: None,
        pending: None,
    };
    let mut health = tokio::time::interval(Duration::from_millis(250));
    loop {
        tokio::select! {
            _ = registration.route.replaced.cancelled() => break,
            _ = session.conn.closed() => break,
            _ = health.tick() => {
                if !capture.is_running() { return CaptureExit::Stopped; }
                if handoff.leave.is_some() && capture.generation().is_none() { handoff.release(); }
            }
            request = requests.recv() => {
                let Some((request, reply)) = request else { break };
                let response = match request {
                    Request::TouchReturn { edge, along } => {
                        let active = handoff.active;
                        if active { handoff.leave.take(); } // 对端已释放本次接管的输入。
                        handoff.release();
                        if active { capture.place_pointer(edge.opposite(), along); }
                        Response::Ok
                    }
                    _ => Response::Error { message: "the Mac doesn't take that request".into() }
                };
                let _ = reply.send(response);
            }
            event = events.recv() => {
                match event {
                    None => break,
                    Some(TapEvent::CaptureLost) => handoff.release(),
                    Some(TapEvent::Hotkey) if handoff.leave.is_some() => handoff.release(),
                    Some(TapEvent::Hotkey) => handoff.enter(settings, None, None),
                    Some(TapEvent::Edge {edge, along, display}) => {
                        handoff.enter(settings, Some((edge, along, display)), None);
                        if handoff.pending.is_none() { capture.edge_handled(); }
                    }
                    Some(TapEvent::Key {code, down}) => {
                        if handoff.active && let Some(code) = keymap::scancode(code, settings.command) {
                            match session.control.reserve() {
                                Ok(slot) => { slot.send(Request::Key {code, down}); }
                                Err(_) => handoff.release(),
                            }
                        }
                    }
                }
            }
            command = registration.commands.recv() => {
                let Some((target, reply)) = command else { break };
                match target {
                    OwnerTarget::Windows => handoff.enter(settings, None, Some(reply)),
                    OwnerTarget::Mac => {
                        handoff.release();
                        let _ = reply.send(Ok(()));
                    }
                }
            }
            result = async {
                handoff.pending.as_mut().expect("waiting for TouchEnter").response().await
            }, if handoff.pending.is_some() => {
                handoff.confirm(result, &registration.route);
            }
        }
    }
    CaptureExit::SessionEnded
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::{AtomicBool, AtomicU64, Ordering::SeqCst};
    use std::sync::{Arc, Mutex};
    use std::time::Duration;

    use crossglide_touch::edge::{Edge, Rect};
    use crossglide_touch::frame::{Contact, Frame};
    use crossglide_touch::keymap::{CommandKey, Hotkey};
    use crossglide_touch::mac::{QuartzEdge, Shared, TapEvent, TapInput};
    use crossglide_touch::report::{self, FEED_REPORT_LEN};
    use quinn::{Connection, Endpoint};
    use tokio::sync::{mpsc, oneshot, watch};
    use tokio::task::JoinHandle;
    use tokio::time::timeout;

    use super::{Capture, FrameDestination, LOCAL, Local};
    use crate::clock::SessionClock;
    use crate::config::Role;
    use crate::control::{self, Control, Handled};
    use crate::identity::Identity;
    use crate::proto::{Hello, Request, Response};
    use crate::tls;
    use crate::touch::injection::{
        EdgeReturn, InjectedInput, Injection, InjectionSession, InputOutput,
    };
    use crate::touch::{
        Hint, InputOwner, OwnerTarget, Session, TouchSettings, on_hint, request_owner,
        subscribe_owner,
    };

    const DISPLAY: Rect = Rect {
        x: -1440.0,
        y: 0.0,
        w: 1440.0,
        h: 900.0,
    };

    struct DelayedEdge {
        selected: oneshot::Sender<()>,
        resume: std::sync::mpsc::Receiver<()>,
        delivered: oneshot::Sender<bool>,
    }

    struct TestCapture {
        delayed_edge: Arc<Mutex<Option<DelayedEdge>>>,
        destination: Mutex<Option<FrameDestination>>,
        input: Arc<TapInput>,
        tap: mpsc::UnboundedSender<TapEvent>,
        running: AtomicBool,
        available: AtomicBool,
        interruptions: AtomicU64,
        active: AtomicBool,
    }

    impl Capture for Arc<TestCapture> {
        fn is_running(&self) -> bool {
            self.running.load(SeqCst)
        }
        fn generation(&self) -> Option<u64> {
            (self.is_running() && self.available.load(SeqCst))
                .then(|| self.interruptions.load(SeqCst))
        }
        fn location(&self) -> Option<Rect> {
            Some(DISPLAY)
        }
        fn activate(&self, conn: &Connection, round: Option<u64>) {
            *self.destination.lock().unwrap() = Some(FrameDestination {
                conn: conn.clone(),
                round,
            });
            self.input.active.store(true, SeqCst);
            self.active.store(true, SeqCst);
        }
        fn deactivate(&self) {
            self.input.active.store(false, SeqCst);
            self.destination.lock().unwrap().take();
            self.active.store(false, SeqCst);
        }
        fn place_pointer(&self, _: Edge, _: f64) {}
        fn edge_handled(&self) {
            self.input.switching.store(false, SeqCst);
        }
    }

    struct TestMac {
        shared: Arc<Shared>,
        settings: TouchSettings,
        allow_open: Arc<AtomicBool>,
        opened: watch::Receiver<Option<Arc<TestCapture>>>,
    }

    impl TestMac {
        fn new(edges: Vec<Edge>) -> Self {
            let (started, opened) = watch::channel(None);
            let allow_open = Arc::new(AtomicBool::new(true));
            let allowed = allow_open.clone();
            let shared = Arc::new(Shared::default());
            let tap_shared = shared.clone();
            let local = Arc::new(Local {
                settings: TouchSettings {
                    edges,
                    hotkey: Hotkey::DEFAULT.parse().unwrap(),
                    command: CommandKey::Win,
                },
                open_capture: Box::new(move |events| {
                    if !allowed.load(SeqCst) {
                        started.send_replace(None);
                        return Err("触控板暂不可用".into());
                    }
                    let delayed_edge: Arc<Mutex<Option<DelayedEdge>>> = Arc::default();
                    let delay = delayed_edge.clone();
                    let sink = events.clone();
                    let input = TapInput::new(move |event| {
                        if let Some(delay) = delay.lock().unwrap().take() {
                            assert!(matches!(event, TapEvent::Edge { .. }));
                            let _ = delay.selected.send(());
                            if delay.resume.recv().is_ok() {
                                let _ = delay.delivered.send(sink.send(event).is_ok());
                            }
                        } else {
                            let _ = sink.send(event);
                        }
                    });
                    tap_shared.attach(&input);
                    let capture = Arc::new(TestCapture {
                        delayed_edge,
                        input,
                        destination: Mutex::default(),
                        tap: events,
                        running: AtomicBool::new(true),
                        available: AtomicBool::new(true),
                        interruptions: AtomicU64::new(0),
                        active: AtomicBool::new(false),
                    });
                    started.send_replace(Some(capture.clone()));
                    Ok(Box::new(capture))
                }),
            });
            let settings = local.settings.clone();
            *LOCAL.lock().unwrap() = Some(local);
            Self {
                shared,
                settings,
                allow_open,
                opened,
            }
        }
    }

    struct Peer {
        pc: InjectionSession<TestInjector>,
        conn: Connection,
        control: Control,
        requests: mpsc::Receiver<Handled>,
        mac_requests: mpsc::Receiver<Handled>,
        mac_handler: mpsc::Sender<Handled>,
        mac_control: Control,
        rounds: bool,
        tap: mpsc::UnboundedSender<TapEvent>,
        task: JoinHandle<()>,
        capture: Arc<TestCapture>,
    }

    impl Peer {
        async fn connect(edges: Vec<Edge>) -> Self {
            Self::on_mac(&mut TestMac::new(edges)).await
        }

        async fn on_mac(mac_input: &mut TestMac) -> Self {
            Self::with_features(mac_input, true, true).await
        }

        async fn with_features(mac_input: &mut TestMac, mac_rounds: bool, pc_rounds: bool) -> Self {
            let address = "127.0.0.1:0".parse().unwrap();
            let [mac, pc] = std::array::from_fn(|_| Identity::generate().unwrap());
            let server = Endpoint::server(tls::server_config(&mac).unwrap(), address).unwrap();
            let client = Endpoint::client(address).unwrap();
            let connect = client
                .connect_with(
                    tls::client_config(&pc).unwrap(),
                    server.local_addr().unwrap(),
                    tls::SERVER_NAME,
                )
                .unwrap();
            let (mac_conn, pc_conn) =
                tokio::try_join!(async { server.accept().await.unwrap().await }, connect).unwrap();
            assert_eq!(tls::peer_fingerprint(&mac_conn), Some(pc.fingerprint));
            assert_eq!(tls::peer_fingerprint(&pc_conn), Some(mac.fingerprint));
            let hello = |rounds: bool| {
                let mut hello = Hello::ours();
                if !rounds {
                    hello.features.retain(|f| f != crate::touch::ROUND_FEATURE);
                }
                hello
            };
            let mac_hello = hello(mac_rounds);
            let pc_hello = hello(pc_rounds);
            let ((mac_stream, remote_pc), (pc_stream, remote_mac)) = tokio::try_join!(
                control::open_with_hello(&mac_conn, Role::Listen, &mac_hello),
                control::open_with_hello(&pc_conn, Role::Connect, &pc_hello),
            )
            .unwrap();
            let has_rounds = |ours: &Hello, peer: &Hello| {
                ours.shared_features(peer)
                    .iter()
                    .any(|f| f == crate::touch::ROUND_FEATURE)
            };
            let rounds = has_rounds(&mac_hello, &remote_pc);
            let receiver_rounds = has_rounds(&pc_hello, &remote_mac);
            assert_eq!(rounds, mac_rounds && pc_rounds);
            assert_eq!(receiver_rounds, rounds);
            let (control, mac_requests, mac_io) = control::serve(mac_stream, SessionClock::start());
            let (peer_control, peer_requests, pc_io) =
                control::serve(pc_stream, SessionClock::start());
            tokio::spawn(mac_io);
            tokio::spawn(pc_io);

            let (mac_handler, requests) = mpsc::channel(8);
            let session = Session {
                conn: mac_conn.clone(),
                control: control.clone(),
                peer: "回环对端".into(),
            };
            let settings = mac_input.settings.clone();
            mac_input.opened.borrow_and_update();
            let task = tokio::spawn(async move {
                crate::touch::serve(session, Some(&settings), true, requests, rounds).await;
            });
            timeout(Duration::from_secs(5), mac_input.opened.changed())
                .await
                .expect("会话应打开采集设备")
                .unwrap();
            let capture = mac_input.opened.borrow_and_update().clone().unwrap();
            let tap = capture.tap.clone();
            Self {
                pc: InjectionSession::new(
                    TestInjector {
                        active: false,
                        input: InjectedInput::new(RecordedOutput::default()),
                    },
                    receiver_rounds,
                ),
                conn: pc_conn,
                control: peer_control,
                requests: peer_requests,
                mac_requests,
                mac_handler,
                mac_control: control,
                rounds,
                tap,
                task,
                capture,
            }
        }

        async fn receive(&mut self, mut request: Request) -> Handled {
            let (received, reply) = timeout(Duration::from_secs(5), self.requests.recv())
                .await
                .unwrap_or_else(|_| panic!("等待对端收到 {request:?} 超时"))
                .unwrap();
            if let (
                Request::TouchEnter {
                    round: expected, ..
                },
                Request::TouchEnter { round, .. },
            ) = (&mut request, &received)
            {
                assert_eq!(round.is_some(), self.rounds);
                *expected = *round;
            }
            assert_eq!(received, request);
            (received, reply)
        }

        async fn expect(&mut self, request: Request) -> oneshot::Sender<Response> {
            self.receive(request).await.1
        }

        // 经真实控制流收取返回，由 Mac 会话处理后，把回执留给测试放行。
        async fn hold_return(&mut self) -> oneshot::Sender<Response> {
            let (request, wire_reply) = self.mac_requests.recv().await.unwrap();
            assert_eq!(
                request,
                Request::TouchReturn {
                    edge: Edge::Right,
                    along: 0.5
                }
            );
            let (reply, answer) = oneshot::channel();
            self.mac_handler.send((request, reply)).await.unwrap();
            assert_eq!(answer.await.unwrap(), Response::Ok);
            wire_reply
        }

        async fn handle(&mut self, expected: Request) -> Response {
            let (request, reply) = self.receive(expected).await;
            let body = self.pc.request(request, "回环 Mac");
            reply.send(body.clone()).unwrap();
            body
        }

        async fn refuse_takeover(&mut self, returns: Vec<Edge>) {
            let retry = tokio::spawn(request_owner(OwnerTarget::Windows));
            let response = self
                .handle(Request::TouchEnter {
                    round: None,
                    entry: None,
                    returns,
                })
                .await;
            let Response::Error { message } = response else {
                panic!("等待返回回执时应拒绝新接管")
            };
            assert_eq!(retry.await.unwrap().unwrap_err().to_string(), message);
            assert!(!self.pc.device.active);
        }

        async fn press_input(&mut self, id: u8) -> Frame {
            let frame = Frame {
                button: true,
                contacts: vec![Contact {
                    id,
                    tip: true,
                    ..Default::default()
                }],
                ..Default::default()
            };
            let packet = self.capture_packet(&self.capture, &frame).await;
            assert!(self.pc.datagram(&packet));
            assert_eq!(
                self.pc.device.input.output.reports.as_slice(),
                &[report::touchpad(&frame)]
            );
            self.tap
                .send(TapEvent::Key {
                    code: 0,
                    down: true,
                })
                .unwrap();
            assert_eq!(
                self.handle(Request::Key {
                    code: 0x1e,
                    down: true
                })
                .await,
                Response::Ok
            );
            assert!(self.pc.device.active);
            assert_eq!(self.pc.device.input.output.keys, [(0x1e, true)]);
            frame
        }

        async fn capture_packet(&self, capture: &TestCapture, frame: &Frame) -> Vec<u8> {
            capture
                .destination
                .lock()
                .unwrap()
                .as_ref()
                .unwrap()
                .send(frame.clone());
            timeout(Duration::from_secs(2), self.conn.read_datagram())
                .await
                .unwrap()
                .unwrap()
                .to_vec()
        }

        async fn check_late_press(&mut self, capture: &TestCapture, old: &[u8], new: &Frame) {
            let first = self.capture_packet(capture, new).await;
            assert!(!self.pc.datagram(old));
            assert!(self.pc.device.input.output.reports.is_empty());
            assert!(self.pc.datagram(&first));
            assert_eq!(self.pc.device.input.output.reports, [report::touchpad(new)]);
        }

        fn assert_released(&mut self, frame: Frame) {
            assert!(!self.pc.device.active);
            let output = &mut self.pc.device.input.output;
            assert_eq!(
                std::mem::take(&mut output.keys),
                [(0x1e, true), (0x1e, false)]
            );
            let reports = std::mem::take(&mut output.reports);
            assert_eq!(reports.len(), 2);
            let mut released = frame;
            released.button = false;
            released.contacts[0].tip = false;
            assert_eq!(reports[1], report::touchpad(&released));
        }

        async fn edge_return(&mut self, id: u8) -> EdgeReturn {
            let frame = self.press_input(id).await;
            let back = self.pc.edge_return(Edge::Right, 0.5);
            self.assert_released(frame);
            back
        }

        async fn resume_after_deadline(
            &mut self,
            back: EdgeReturn,
            late_reply: bool,
        ) -> anyhow::Result<()> {
            use std::task::{Context, Wake, Waker};

            struct Wakeup(tokio::sync::Notify);
            impl Wake for Wakeup {
                fn wake(self: Arc<Self>) {
                    self.0.notify_one();
                }
            }

            let control = self.control.clone();
            let mut sending = std::pin::pin!(back.send(&control));
            let wakeup = Arc::new(Wakeup(tokio::sync::Notify::new()));
            let waker = Waker::from(wakeup.clone());
            let started = tokio::time::Instant::now();
            assert!(
                sending
                    .as_mut()
                    .poll(&mut Context::from_waker(&waker))
                    .is_pending()
            );
            let held = self.hold_return().await;
            if late_reply {
                // 等生产计时器唤醒发送任务后才放行回执。
                wakeup.0.notified().await;
                assert!(started.elapsed() >= Duration::from_secs(2));
            }
            held.send(Response::Ok).unwrap();
            wakeup.0.notified().await;
            // 收到回执的唤醒后，再让同一控制流处理一条消息。
            self.mac_control.send(Request::TouchLeave).await.unwrap();
            assert_eq!(self.handle(Request::TouchLeave).await, Response::Ok);
            if !late_reply {
                assert!(started.elapsed() < Duration::from_secs(2));
                // 回执已读，继续暂停，直到生产计时器也已唤醒发送任务。
                wakeup.0.notified().await;
                assert!(started.elapsed() >= Duration::from_secs(2));
            }
            sending.await
        }

        fn send_return(&self, back: EdgeReturn) -> JoinHandle<anyhow::Result<()>> {
            let control = self.control.clone();
            tokio::spawn(async move { back.send(&control).await })
        }

        async fn enter(&mut self) -> oneshot::Sender<Response> {
            self.expect(Request::TouchEnter {
                round: None,
                entry: None,
                returns: vec![],
            })
            .await
        }

        async fn leave(&mut self) {
            self.expect(Request::TouchLeave)
                .await
                .send(Response::Ok)
                .unwrap();
        }

        async fn takeover(&mut self) {
            let request = tokio::spawn(request_owner(OwnerTarget::Windows));
            self.enter().await.send(Response::Ok).unwrap();
            request.await.unwrap().unwrap();
            assert!(self.capture.active.load(SeqCst));
        }
    }

    #[derive(Default)]
    struct RecordedOutput {
        reports: Vec<[u8; FEED_REPORT_LEN]>,
        keys: Vec<(u16, bool)>,
        pressed: Option<u16>,
    }

    impl InputOutput for RecordedOutput {
        fn report(&mut self, report: &[u8; FEED_REPORT_LEN]) {
            self.reports.push(*report);
        }

        fn release_keys(&mut self) {
            if let Some(code) = self.pressed.take() {
                self.keys.push((code, false));
            }
        }
    }

    struct TestInjector {
        active: bool,
        input: InjectedInput<RecordedOutput>,
    }

    impl Injection for TestInjector {
        type Output = RecordedOutput;

        fn input(&mut self) -> &mut InjectedInput<Self::Output> {
            &mut self.input
        }

        fn enter(&mut self, _: Option<(Edge, f64)>, _: Vec<Edge>) -> Response {
            self.active = true;
            Response::Ok
        }

        fn leave(&mut self) {
            self.input.release();
            self.active = false;
        }

        fn key(&mut self, code: u16, down: bool) {
            if self.active {
                self.input.output.keys.push((code, down));
                self.input.output.pressed = down.then_some(code);
            }
        }
    }

    async fn wait_owner(owner: &mut watch::Receiver<InputOwner>, expected: InputOwner) {
        timeout(Duration::from_secs(5), owner.wait_for(|o| *o == expected))
            .await
            .unwrap_or_else(|_| panic!("等待输入归属变为 {expected:?} 超时"))
            .unwrap();
    }

    // 归属、提示和当前会话均为进程状态。两个回环测试各自独占这些入口。
    static SESSION_TEST: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

    fn hints() -> watch::Receiver<Option<Hint>> {
        static HINTS: std::sync::LazyLock<watch::Receiver<Option<Hint>>> =
            std::sync::LazyLock::new(|| {
                let (tx, rx) = watch::channel(None);
                on_hint(move |value| {
                    tx.send_replace(value);
                });
                rx
            });
        HINTS.clone()
    }

    #[tokio::test]
    async fn stopped_trackpad_recovers_across_sessions() {
        let _exclusive = SESSION_TEST.lock().await;
        let hint = hints();
        let mut owner = subscribe_owner();
        let mut mac = TestMac::new(vec![Edge::Left]);
        let mut peer = Peer::on_mac(&mut mac).await;
        let push = TapEvent::Edge {
            edge: Edge::Left,
            along: 0.25,
            display: DISPLAY,
        };
        let enter = Request::TouchEnter {
            round: None,
            entry: Some((Edge::Right, 0.25)),
            returns: vec![Edge::Right],
        };
        let windows = InputOwner::Windows {
            edge: Some(Edge::Left),
            display: DISPLAY,
        };
        let expected_hint = Some(Hint {
            edge: Edge::Left,
            display: DISPLAY,
        });
        peer.tap.send(push).unwrap();
        assert_eq!(peer.handle(enter.clone()).await, Response::Ok);
        wait_owner(&mut owner, windows).await;
        assert_eq!(*hint.borrow(), expected_hint);

        let pressed = peer.press_input(1).await;
        let old_packet = peer.capture_packet(&peer.capture, &pressed).await;
        mac.allow_open.store(false, SeqCst);
        // 先中断采集使输入归还，但旧句柄仍在监听，随后模拟设备永久停止。
        peer.capture.available.store(false, SeqCst);
        assert_eq!(peer.handle(Request::TouchLeave).await, Response::Ok);
        wait_owner(&mut owner, InputOwner::Mac).await;
        peer.assert_released(pressed.clone());
        assert!(!peer.capture.active.load(SeqCst));
        assert_eq!(*hint.borrow(), None);

        let (selected, reached) = oneshot::channel();
        let (resume, paused) = std::sync::mpsc::channel();
        let (delivered, delivery) = oneshot::channel();
        *peer.capture.delayed_edge.lock().unwrap() = Some(DelayedEdge {
            selected,
            resume: paused,
            delivered,
        });
        let shared = mac.shared.clone();
        let callback =
            tokio::task::spawn_blocking(move || QuartzEdge::left(DISPLAY).deliver(shared));
        timeout(Duration::from_secs(2), reached)
            .await
            .unwrap()
            .unwrap();
        assert!(peer.capture.input.switching.load(SeqCst));
        peer.capture.running.store(false, SeqCst);
        timeout(Duration::from_secs(5), mac.opened.changed())
            .await
            .expect("会话应尝试重开设备")
            .unwrap();
        assert!(mac.opened.borrow_and_update().is_none());
        let error = request_owner(OwnerTarget::Windows).await.unwrap_err();
        assert_eq!(error.to_string(), "触控板暂不可用");
        let (reply, answer) = oneshot::channel();
        peer.mac_handler
            .send((
                Request::TouchReturn {
                    edge: Edge::Right,
                    along: 0.5,
                },
                reply,
            ))
            .await
            .unwrap();
        assert_eq!(answer.await.unwrap(), Response::Ok);

        // 原连接内重试，旧句柄保持停止，新句柄必须等到新的确认才能接管。
        let queued_edge = QuartzEdge::left(DISPLAY);
        mac.allow_open.store(true, SeqCst);
        timeout(Duration::from_secs(5), mac.opened.changed())
            .await
            .expect("旧句柄停止后应重新打开设备")
            .unwrap();
        let replacement = mac.opened.borrow_and_update().clone().unwrap();
        // 旧回调在设置 switching 后暂停，等新句柄就绪才继续投递。
        resume.send(()).unwrap();
        callback.await.unwrap();
        assert!(!delivery.await.unwrap(), "迟到回调应该投向已关闭的旧队列");
        queued_edge.deliver(mac.shared.clone());
        assert!(!replacement.input.switching.load(SeqCst));
        assert_eq!(*owner.borrow(), InputOwner::Mac);
        assert_eq!(*hint.borrow(), None);
        QuartzEdge::left(DISPLAY).deliver(mac.shared.clone());
        let (request, reply) = peer.receive(enter).await;
        assert_eq!(*owner.borrow(), InputOwner::Mac);
        assert!(!replacement.active.load(SeqCst));
        let response = peer.pc.request(request, "回环 Mac");
        assert_eq!(response, Response::Ok);
        reply.send(response).unwrap();
        wait_owner(&mut owner, windows).await;
        assert!(replacement.active.load(SeqCst));
        assert!(!peer.capture.active.load(SeqCst));
        assert_eq!(*hint.borrow(), expected_hint);

        let new_frame = Frame {
            contacts: vec![Contact {
                id: 2,
                tip: true,
                ..Default::default()
            }],
            ..pressed.clone()
        };
        peer.check_late_press(&replacement, &old_packet, &new_frame)
            .await;
        let second_packet = peer.capture_packet(&replacement, &new_frame).await;

        // 再次停止后，通过同一份 Local 缓存重连并使用原有快捷键。
        mac.allow_open.store(false, SeqCst);
        replacement.running.store(false, SeqCst);
        assert_eq!(peer.handle(Request::TouchLeave).await, Response::Ok);
        assert_eq!(
            peer.pc.device.input.output.reports.last(),
            Some(&report::touchpad(&new_frame.lifted()))
        );
        wait_owner(&mut owner, InputOwner::Mac).await;
        assert_eq!(*hint.borrow(), None);
        peer.conn.close(0u32.into(), b"disconnect");
        peer.task.await.unwrap();
        mac.allow_open.store(true, SeqCst);
        let mut next = Peer::on_mac(&mut mac).await;
        next.tap.send(TapEvent::Hotkey).unwrap();
        let (request, reply) = next
            .receive(Request::TouchEnter {
                round: None,
                entry: None,
                returns: vec![Edge::Right],
            })
            .await;
        assert_eq!(*owner.borrow(), InputOwner::Mac);
        let response = next.pc.request(request, "回环 Mac");
        assert_eq!(response, Response::Ok);
        reply.send(response).unwrap();
        wait_owner(&mut owner, windows).await;
        assert!(next.capture.active.load(SeqCst));
        assert!(!replacement.active.load(SeqCst));
        assert_eq!(*hint.borrow(), expected_hint);
        let capture = next.capture.clone();
        next.check_late_press(&capture, &second_packet, &pressed)
            .await;
        next.conn.close(0u32.into(), b"disconnect");
        next.task.await.unwrap();
        assert_eq!(*hint.borrow(), None);
    }

    #[tokio::test]
    async fn legacy_touch_recovers_only_on_a_new_connection() {
        let _exclusive = SESSION_TEST.lock().await;
        let hint = hints();
        let mut owner = subscribe_owner();
        for (mac_rounds, pc_rounds) in [(true, false), (false, true)] {
            let mut mac = TestMac::new(vec![Edge::Left, Edge::Bottom]);
            let mut peer = Peer::with_features(&mut mac, mac_rounds, pc_rounds).await;
            let enter = Request::TouchEnter {
                entry: None,
                returns: vec![Edge::Right, Edge::Top],
                round: None,
            };
            let windows = InputOwner::Windows {
                edge: Some(Edge::Left),
                display: DISPLAY,
            };
            peer.tap.send(TapEvent::Hotkey).unwrap();
            assert_eq!(peer.handle(enter.clone()).await, Response::Ok);
            wait_owner(&mut owner, windows).await;
            let pressed = peer.press_input(1).await;
            let late = peer.capture_packet(&peer.capture, &pressed).await;
            peer.capture.running.store(false, SeqCst);
            assert_eq!(peer.handle(Request::TouchLeave).await, Response::Ok);
            wait_owner(&mut owner, InputOwner::Mac).await;
            peer.assert_released(pressed);
            assert_eq!(*hint.borrow(), None);

            if mac_rounds {
                // 新 Mac 在重建后仍拒绝本连接的第二轮，也不会向旧 PC 发送接管。
                timeout(Duration::from_secs(5), mac.opened.changed())
                    .await
                    .unwrap()
                    .unwrap();
                let error = request_owner(OwnerTarget::Windows)
                    .await
                    .unwrap_err()
                    .to_string();
                assert!(
                    error.contains("reconnect") && error.contains("upgrade"),
                    "{error}"
                );
                assert!(matches!(
                    peer.requests.try_recv(),
                    Err(mpsc::error::TryRecvError::Empty)
                ));
            } else {
                // 旧 Mac 会再发送无轮次的接管。新 PC 必须在生产控制处理路径拒绝。
                let control = peer.mac_control.clone();
                let old_enter = enter.clone();
                let attempt =
                    tokio::spawn(async move { control.request(old_enter).await.unwrap().body });
                let response = peer.handle(enter.clone()).await;
                let Response::Error { message } = &response else {
                    panic!("旧连接不能再次接管");
                };
                assert!(
                    message.contains("重新连接") && message.contains("升级"),
                    "{message}"
                );
                assert_eq!(attempt.await.unwrap(), response);
            }
            assert!(!peer.pc.datagram(&late));
            assert!(peer.pc.device.input.output.reports.is_empty());
            assert_eq!(*owner.borrow(), InputOwner::Mac);
            assert_eq!(*hint.borrow(), None);
            assert!(matches!(
                peer.mac_control
                    .request(Request::Time { t1: 0 })
                    .await
                    .unwrap()
                    .body,
                Response::Time { .. }
            ));
            peer.conn.close(0u32.into(), b"reconnect");
            peer.task.await.unwrap();

            let mut next = Peer::with_features(&mut mac, mac_rounds, pc_rounds).await;
            next.tap.send(TapEvent::Hotkey).unwrap();
            assert_eq!(next.handle(enter).await, Response::Ok);
            wait_owner(&mut owner, windows).await;
            assert_eq!(
                *hint.borrow(),
                Some(Hint {
                    edge: Edge::Left,
                    display: DISPLAY,
                })
            );
            next.press_input(2).await;
            next.conn.close(0u32.into(), b"disconnect");
            next.task.await.unwrap();
        }
    }

    #[tokio::test]
    async fn ownership_follows_only_the_current_confirmed_session() {
        let _exclusive = SESSION_TEST.lock().await;
        timeout(Duration::from_secs(30), async {
            let mut hint = hints();
            let mut owner = subscribe_owner();
            assert_eq!(*owner.borrow_and_update(), InputOwner::Mac);
            assert!(request_owner(OwnerTarget::Windows).await.is_err());
            let mut first = Peer::connect(vec![]).await;
            first.capture.available.store(false, SeqCst);
            assert!(request_owner(OwnerTarget::Windows).await.is_err());
            first.capture.available.store(true, SeqCst);

            let request = tokio::spawn(request_owner(OwnerTarget::Windows));
            first
                .enter()
                .await
                .send(Response::Error {
                    message: "拒绝接管".into(),
                })
                .unwrap();
            assert!(request.await.unwrap().is_err());
            assert_eq!(*hint.borrow(), None);
            assert!(!owner.has_changed().unwrap());
            assert!(!first.capture.active.load(SeqCst));

            let request = tokio::spawn(request_owner(OwnerTarget::Windows));
            let late = first.enter().await;
            assert!(!crate::touch::update_idle());
            assert!(!crate::touch::with_idle_update_exit(|| panic!("pending")).unwrap());
            assert!(request.await.unwrap().is_err());
            first.leave().await;
            late.send(Response::Ok).unwrap();
            assert!(!owner.has_changed().unwrap());

            // 确认返回前 Quartz 曾禁用又恢复事件监听，本次接管仍须作废。
            let interrupted = tokio::spawn(request_owner(OwnerTarget::Windows));
            let reply = first.enter().await;
            first.capture.interruptions.fetch_add(1, SeqCst);
            reply.send(Response::Ok).unwrap();
            assert!(interrupted.await.unwrap().is_err());
            first.leave().await;
            assert!(!owner.has_changed().unwrap());

            let request = tokio::spawn(request_owner(OwnerTarget::Windows));
            let reply = first.enter().await;
            let duplicate = tokio::spawn(request_owner(OwnerTarget::Windows));
            assert!(!owner.has_changed().unwrap());
            assert!(!first.capture.active.load(SeqCst));
            assert_eq!(*hint.borrow(), None);
            reply.send(Response::Ok).unwrap();
            request.await.unwrap().unwrap();
            duplicate.await.unwrap().unwrap();
            let windows = InputOwner::Windows {
                display: DISPLAY,
                edge: None,
            };
            let top = Some(Hint {
                display: DISPLAY,
                edge: Edge::Top,
            });
            wait_owner(&mut owner, windows).await;
            hint.wait_for(|value| *value == top).await.unwrap();
            request_owner(OwnerTarget::Windows).await.unwrap();
            assert!(!crate::touch::with_idle_update_exit(|| panic!("handed off")).unwrap());
            assert!(!owner.has_changed().unwrap());
            first.tap.send(TapEvent::Hotkey).unwrap();
            first.leave().await;
            wait_owner(&mut owner, InputOwner::Mac).await;
            assert!(!first.capture.active.load(SeqCst));

            first.tap.send(TapEvent::Hotkey).unwrap();
            first.enter().await.send(Response::Ok).unwrap();
            wait_owner(&mut owner, windows).await;
            hint.wait_for(|value| *value == top).await.unwrap();
            first.tap.send(TapEvent::CaptureLost).unwrap();
            first.leave().await;
            wait_owner(&mut owner, InputOwner::Mac).await;
            hint.wait_for(Option::is_none).await.unwrap();

            first.takeover().await;
            first.capture.available.store(false, SeqCst);
            first.leave().await;
            wait_owner(&mut owner, InputOwner::Mac).await;
            assert!(!first.capture.active.load(SeqCst));
            first.capture.available.store(true, SeqCst);

            let old_request = tokio::spawn(request_owner(OwnerTarget::Windows));
            let stale = first.enter().await;
            let mut second = Peer::connect(vec![Edge::Bottom, Edge::Left]).await;
            let edge_display = Rect { x: 0.0, ..DISPLAY };
            second
                .tap
                .send(TapEvent::Edge {
                    edge: Edge::Left,
                    along: 0.25,
                    display: edge_display,
                })
                .unwrap();
            let edge_enter = Request::TouchEnter {
                round: None,
                entry: Some((Edge::Right, 0.25)),
                returns: vec![Edge::Top, Edge::Right],
            };
            assert_eq!(second.handle(edge_enter.clone()).await, Response::Ok);
            let at_edge = InputOwner::Windows {
                display: edge_display,
                edge: Some(Edge::Left),
            };
            wait_owner(&mut owner, at_edge).await;
            assert_eq!(
                *hint.borrow(),
                Some(Hint {
                    display: edge_display,
                    edge: Edge::Left
                })
            );
            stale.send(Response::Ok).unwrap();
            assert!(old_request.await.unwrap().is_err());
            first.leave().await;
            first.task.await.unwrap();
            assert!(!owner.has_changed().unwrap());
            assert!(!first.capture.active.load(SeqCst));
            assert!(second.capture.active.load(SeqCst));

            // 第一轮已在注入线程决定返回，但网络任务尚未从队列取走它。
            let queued = second.edge_return(1).await;
            request_owner(OwnerTarget::Mac).await.unwrap();
            assert_eq!(second.handle(Request::TouchLeave).await, Response::Ok);
            wait_owner(&mut owner, InputOwner::Mac).await;
            second.refuse_takeover(vec![Edge::Top, Edge::Right]).await;
            let sending = second.send_return(queued);
            let held = second.hold_return().await;
            second.refuse_takeover(vec![Edge::Top, Edge::Right]).await;
            assert!(!second.capture.active.load(SeqCst));
            assert!(!owner.has_changed().unwrap());
            assert_eq!(*hint.borrow(), None);

            held.send(Response::Ok).unwrap();
            sending.await.unwrap().unwrap();
            let push = || TapEvent::Edge {
                edge: Edge::Left,
                along: 0.25,
                display: edge_display,
            };
            second.tap.send(push()).unwrap();
            assert_eq!(second.handle(edge_enter.clone()).await, Response::Ok);
            wait_owner(&mut owner, at_edge).await;
            // 同归属请求完成后，第二轮接管和原屏幕上的提示仍有效。
            request_owner(OwnerTarget::Windows).await.unwrap();
            assert!(!owner.has_changed().unwrap());
            assert!(second.pc.device.active && second.capture.active.load(SeqCst));
            assert_eq!(
                *hint.borrow(),
                Some(Hint {
                    display: edge_display,
                    edge: Edge::Left
                })
            );

            let back = second.edge_return(3).await;
            second.resume_after_deadline(back, false).await.unwrap();
            wait_owner(&mut owner, InputOwner::Mac).await;
            assert!(!second.pc.device.active && !second.capture.active.load(SeqCst));
            assert_eq!(*hint.borrow(), None);

            second.tap.send(push()).unwrap();
            assert_eq!(second.handle(edge_enter).await, Response::Ok);
            wait_owner(&mut owner, at_edge).await;
            second.task.abort();
            assert!((&mut second.task).await.unwrap_err().is_cancelled());
            assert_eq!(second.handle(Request::TouchLeave).await, Response::Ok);
            assert!(!second.pc.device.active);
            wait_owner(&mut owner, InputOwner::Mac).await;
            assert!(!second.capture.active.load(SeqCst));
            assert_eq!(*hint.borrow(), None);

            let mut third = Peer::connect(vec![]).await;
            third.takeover().await;
            request_owner(OwnerTarget::Mac).await.unwrap();
            third.leave().await;
            request_owner(OwnerTarget::Mac).await.unwrap();
            third.takeover().await;
            let mut fourth = Peer::connect(vec![]).await;
            third.leave().await;
            third.task.await.unwrap();
            wait_owner(&mut owner, InputOwner::Mac).await;
            assert!(!third.capture.active.load(SeqCst));
            fourth.takeover().await;
            fourth.conn.close(0u32.into(), b"disconnect");
            fourth.task.await.unwrap();
            wait_owner(&mut owner, InputOwner::Mac).await;
            assert!(!fourth.capture.active.load(SeqCst));
            hint.wait_for(Option::is_none).await.unwrap();

            // 回执出错或超时后，即使后来收到 Ok，同一连接也保持释放。
            for response in [
                Some(Response::Error {
                    message: "返回失败".into(),
                }),
                None,
                Some(Response::Ok),
            ] {
                let mut peer = Peer::connect(vec![Edge::Left]).await;
                let enter = tokio::spawn(request_owner(OwnerTarget::Windows));
                assert_eq!(
                    peer.handle(Request::TouchEnter {
                        round: None,
                        entry: None,
                        returns: vec![Edge::Right],
                    })
                    .await,
                    Response::Ok
                );
                enter.await.unwrap().unwrap();
                let back = peer.edge_return(2).await;
                if response == Some(Response::Ok) {
                    assert_eq!(
                        peer.resume_after_deadline(back, true)
                            .await
                            .unwrap_err()
                            .to_string(),
                        "TouchReturn 回执超时"
                    );
                } else {
                    let sending = peer.send_return(back);
                    let held = peer.hold_return().await;
                    if let Some(error) = response {
                        held.send(error).unwrap();
                        assert!(sending.await.unwrap().is_err());
                    } else {
                        assert_eq!(
                            sending.await.unwrap().unwrap_err().to_string(),
                            "TouchReturn 回执超时"
                        );
                        held.send(Response::Ok).unwrap();
                    }
                }
                peer.refuse_takeover(vec![Edge::Right]).await;
                assert_eq!(*owner.borrow(), InputOwner::Mac);
                assert_eq!(*hint.borrow(), None);
                assert!(!peer.capture.active.load(SeqCst));
                peer.conn.close(0u32.into(), b"disconnect");
                peer.task.await.unwrap();
            }
        })
        .await
        .expect("回环触控会话测试超时");
    }
}
