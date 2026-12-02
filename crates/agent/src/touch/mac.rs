use std::sync::atomic::Ordering::Relaxed;
use std::sync::atomic::{AtomicBool, AtomicU16};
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

use super::{HINT, Hint, InputOwner, OWNER, OwnerTarget, Session, TouchSettings};
use crate::control::{Handled, Reply};
use crate::proto::{Request, Response};

/// How long the PC gets to take control before the Mac keeps it.
const ENTER_TIMEOUT: Duration = Duration::from_secs(1);
/// How often a connection without Accessibility permission checks for it again.
const PERMISSION_RECHECK: Duration = Duration::from_secs(2);

const NO_PERMISSION: &str = "the Mac needs Accessibility permission for the trackpad and \
    keyboard to control the PC: in System Settings → Privacy & Security → Accessibility, turn \
    on crossglide (when it starts at login) or Terminal (when it's started from a terminal). \
    Touch starts by itself once it's allowed";

/// The Mac's trackpad capture and input tap. They start once and run for the life of the
/// process, across connections (and agent restarts from the tray); each connection's
/// session takes their events in turn.
pub struct Local {
    capture: mac::Capture,
    shared: Arc<Shared>,
    /// Where frames go while the PC has control.
    conn: Arc<Mutex<Option<Connection>>>,
    events: tokio::sync::Mutex<mpsc::UnboundedReceiver<TapEvent>>,
}

/// Started once; a failed start isn't kept, so it's tried again once the permission is there.
static LOCAL: Mutex<Option<Arc<Local>>> = Mutex::new(None);
/// Whether macOS has already been asked to show its permission dialog, which it does once.
static PROMPTED: AtomicBool = AtomicBool::new(false);

impl Local {
    /// Starts the capture and tap the first time it succeeds; later calls return the same
    /// ones, with the first start's settings (changed settings need a restart).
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
        let conn: Arc<Mutex<Option<Connection>>> = Arc::default();
        let (events, receiver) = mpsc::unbounded_channel();
        let seq = AtomicU16::new(0);
        let capture = mac::start_capture({
            let shared = shared.clone();
            let conn = conn.clone();
            move |contacts, time| {
                if !shared.active.load(Relaxed) {
                    return;
                }
                let frame = Frame {
                    seq: seq.fetch_add(1, Relaxed).wrapping_add(1),
                    time,
                    button: shared.button.load(Relaxed),
                    contacts,
                };
                // Straight from the trackpad's thread to the network: no queue to wait in.
                if let Ok(conn) = conn.lock()
                    && let Some(conn) = conn.as_ref()
                {
                    let _ = conn.send_datagram(frame.encode().into());
                }
            }
        })?;
        mac::start_tap(
            settings.hotkey,
            settings.edges.clone(),
            shared.clone(),
            move |event| {
                let _ = events.send(event);
            },
        )?;
        info!(
            "touch: push the pointer through the {} side of the screen, or press the \
             hotkey, to control the PC",
            sides(&settings.edges)
        );
        Ok(Self {
            capture,
            shared,
            conn,
            events: tokio::sync::Mutex::new(receiver),
        })
    }

}

trait Capture: Send + Sync {
    fn ready(&self) -> bool;
    fn location(&self) -> Option<Rect>;
    fn activate(&self, conn: &Connection);
    fn deactivate(&self);
    fn place_pointer(&self, edge: Edge, along: f64);
    fn edge_handled(&self);
}

impl Capture for Local {
    fn ready(&self) -> bool {
        mac::accessibility_trusted(false) && self.shared.tap_enabled() && self.capture.is_running()
    }

    fn location(&self) -> Option<Rect> {
        let displays = mac::displays();
        let (x, y) = mac::pointer();
        edge::display_at(&displays, x, y).or_else(|| displays.first().copied())
    }

    fn activate(&self, conn: &Connection) {
        *self.conn.lock().unwrap() = Some(conn.clone());
        self.shared.button.store(false, Relaxed);
        self.shared.active.store(true, Relaxed);
        mac::freeze_pointer(true);
    }

    fn deactivate(&self) {
        self.shared.active.store(false, Relaxed);
        self.shared.button.store(false, Relaxed);
        mac::freeze_pointer(false);
        *self.conn.lock().unwrap() = None;
    }

    fn place_pointer(&self, edge: Edge, along: f64) {
        mac::place_pointer(edge, along);
    }

    fn edge_handled(&self) {
        self.shared.switching.store(false, Relaxed);
    }
}

fn publish(owner: InputOwner) {
    OWNER.send_replace(owner);
    if let Some(observer) = HINT.get() {
        observer(match owner {
            InputOwner::Windows { display, edge: Some(edge) } => Some(Hint { edge, display }),
            _ => None,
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
// A replacement waits for the previous session to unfreeze the pointer and clear its hint.
static CAPTURE_IN_USE: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

struct Registration {
    route: Arc<Route>,
    commands: mpsc::Receiver<(OwnerTarget, Answer)>,
}

impl Registration {
    fn new(conn: &Connection) -> Self {
        let (commands, rx) = mpsc::channel(16);
        let route = Arc::new(Route { commands, replaced: CancellationToken::new() });
        let mut current = CURRENT.lock().unwrap();
        if conn.close_reason().is_some() {
            route.replaced.cancel();
        } else if let Some(old) = current.replace(route.clone()) {
            old.replaced.cancel();
        }
        Self { route, commands: rx }
    }
}

impl Drop for Registration {
    fn drop(&mut self) {
        let mut current = CURRENT.lock().unwrap();
        if current.as_ref().is_some_and(|r| Arc::ptr_eq(r, &self.route)) {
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
    route.commands.send((target, reply)).await.map_err(|_| anyhow::anyhow!("touch session ended"))?;
    answer.await.map_err(|_| anyhow::anyhow!("touch session ended"))?
}

pub async fn serve_when_ready(
    settings: &TouchSettings,
    session: Session,
    mut requests: mpsc::Receiver<Handled>,
) {
    let mut registration = Registration::new(&session.conn);
    let local = loop {
        let why = match Local::get(settings) {
            Ok(local) => break local,
            Err(e) => e,
        };
        let retry = tokio::time::sleep(PERMISSION_RECHECK);
        tokio::pin!(retry);
        loop {
            tokio::select! {
                _ = registration.route.replaced.cancelled() => return,
                _ = session.conn.closed() => return,
                _ = &mut retry => break,
                command = registration.commands.recv() => {
                    let Some((target, reply)) = command else { return };
                    let _ = reply.send(match target {
                        OwnerTarget::Mac => Ok(()),
                        OwnerTarget::Windows => Err(anyhow::anyhow!(why.clone())),
                    });
                }
                request = requests.recv() => {
                    let Some((_, reply)) = request else { return };
                    let _ = reply.send(Response::Error { message: why.clone() });
                }
            }
        }
    };
    let mut events = local.events.lock().await;
    if registration.route.replaced.is_cancelled() {
        return;
    }
    while events.try_recv().is_ok() {}
    local.edge_handled();
    run(&*local, settings, session, requests, &mut events, registration).await;
}

struct Pending {
    answer: oneshot::Receiver<Reply>,
    deadline: tokio::time::Instant,
    owner: InputOwner,
    callers: Vec<Answer>,
}

struct Handoff<'a, C: Capture> {
    capture: &'a C,
    session: &'a Session,
    active: bool,
    // Also true between sending TouchEnter and receiving an unambiguous refusal.
    owes_leave: bool,
    pending: Option<Pending>,
}

impl<C: Capture> Handoff<'_, C> {
    fn release_local(&mut self) {
        if self.active {
            self.capture.deactivate();
            self.active = false;
            publish(InputOwner::Mac);
        }
    }

    async fn release(&mut self) {
        self.release_local();
        self.pending.take();
        if self.owes_leave {
            let _ = self.session.control.send(Request::TouchLeave).await;
            self.owes_leave = false;
        }
    }

    async fn enter(&mut self, settings: &TouchSettings, edge_push: Option<(Edge, f64, Rect)>, caller: Option<Answer>) {
        if self.active {
            if let Some(reply) = caller { let _ = reply.send(Ok(())); }
            return;
        }
        if let Some(pending) = &mut self.pending {
            pending.callers.extend(caller);
            return;
        }
        let (entry, edge, display) = match edge_push {
            Some((edge, along, display)) => (Some((edge.opposite(), along)), Some(edge), Some(display)),
            None => (None, settings.edges.first().copied(), self.capture.location()),
        };
        let start = async {
            anyhow::ensure!(self.capture.ready(), "Mac input capture is unavailable");
            let display = display.ok_or_else(|| anyhow::anyhow!("no Mac display at the pointer"))?;
            let returns = settings.edges.iter().map(|e| e.opposite()).collect();
            self.owes_leave = true;
            let answer = self.session.control.begin_request(Request::TouchEnter { entry, returns }).await?;
            Ok((answer, InputOwner::Windows { display, edge }))
        }.await;
        match start {
            Ok((answer, owner)) => {
                self.pending = Some(Pending { answer, deadline: tokio::time::Instant::now() + ENTER_TIMEOUT, owner, callers: caller.into_iter().collect() });
            }
            Err(e) => {
                warn!("touch: {e}");
                if let Some(reply) = caller { let _ = reply.send(Err(e)); }
            }
        }
    }
}

impl<C: Capture> Drop for Handoff<'_, C> {
    fn drop(&mut self) {
        self.release_local();
        if self.owes_leave && self.session.conn.close_reason().is_none() {
            let control = self.session.control.clone();
            tokio::spawn(async move { let _ = control.send(Request::TouchLeave).await; });
        }
        self.capture.edge_handled();
    }
}

async fn run(
    capture: &impl Capture,
    settings: &TouchSettings,
    session: Session,
    mut requests: mpsc::Receiver<Handled>,
    events: &mut mpsc::UnboundedReceiver<TapEvent>,
    mut registration: Registration,
) {
    let _exclusive = CAPTURE_IN_USE.lock().await;
    let mut handoff = Handoff { capture, session: &session, active: false, owes_leave: false, pending: None };
    let mut health = tokio::time::interval(Duration::from_millis(250));
    loop {
        tokio::select! {
            biased;
            _ = registration.route.replaced.cancelled() => break,
            _ = session.conn.closed() => break,
            _ = health.tick() => {
                if handoff.owes_leave && !capture.ready() { handoff.release().await; }
            }
            request = requests.recv() => {
                let Some((request, reply)) = request else { break };
                let response = match request {
                    Request::TouchReturn { edge, along } => {
                        let active = handoff.active;
                        handoff.owes_leave = false; // The PC has already released its inputs.
                        handoff.release().await;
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
                    Some(TapEvent::CaptureLost) => handoff.release().await,
                    Some(TapEvent::Hotkey) if handoff.owes_leave => handoff.release().await,
                    Some(TapEvent::Hotkey) => handoff.enter(settings, None, None).await,
                    Some(TapEvent::Edge {edge, along, display}) => {
                        handoff.enter(settings, Some((edge, along, display)), None).await;
                        capture.edge_handled();
                    }
                    Some(TapEvent::Key {code, down}) => {
                        if handoff.active && let Some(code) = keymap::scancode(code, settings.command) {
                            let _ = session.control.send(Request::Key {code, down}).await;
                        }
                    }
                }
            }
            command = registration.commands.recv() => {
                let Some((target, reply)) = command else { break };
                match target {
                    OwnerTarget::Windows => handoff.enter(settings, None, Some(reply)).await,
                    OwnerTarget::Mac => {
                        handoff.release().await;
                        let _ = reply.send(Ok(()));
                    }
                }
            }
            result = async {
                let pending = handoff.pending.as_mut().unwrap();
                tokio::time::timeout_at(pending.deadline, &mut pending.answer).await
            }, if handoff.pending.is_some() => {
                let pending = handoff.pending.take().unwrap();
                let error = match result {
                    Ok(Ok(Reply { body: Response::Ok, .. })) => {
                        // Registration and activation must be ordered even across runtime threads.
                        let current = CURRENT.lock().unwrap();
                        if current.as_ref().is_some_and(|r| Arc::ptr_eq(r, &registration.route))
                            && session.conn.close_reason().is_none() && capture.ready() {
                            capture.activate(&session.conn);
                            handoff.active = true;
                            publish(pending.owner);
                            info!("touch: {} has control", session.peer);
                            None
                        } else { Some("touch capture or session ended".into()) }
                    }
                    Ok(Ok(Reply { body: Response::Error {message}, .. })) => {
                        handoff.owes_leave = false;
                        Some(message)
                    }
                    Ok(Ok(_)) => Some("unexpected reply to TouchEnter".into()),
                    Ok(Err(_)) => Some("control stream closed".into()),
                    Err(_) => Some("TouchEnter timed out".into()),
                };
                if let Some(error) = &error {
                    warn!("touch: {error}");
                    handoff.release().await;
                }
                for reply in pending.callers {
                    let _ = reply.send(match &error {
                        Some(message) => Err(anyhow::anyhow!(message.clone())),
                        None => Ok(()),
                    });
                }
            }
        }
    }
}
