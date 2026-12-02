use std::sync::mpsc as std_mpsc;
use std::thread;
use std::time::{Duration, Instant};

use crossglide_touch::edge::{Edge, Rect, ReturnDetector};
use crossglide_touch::report::FEED_REPORT_LEN;
use crossglide_touch::win::{self, Keyboard, Touchpad};
use tokio::sync::mpsc;
use tokio_util::bytes::Bytes;
use tracing::{info, warn};

use super::injection::{EdgeReturn, InjectedInput, Injection, InjectionSession, InputOutput};
use super::{ACTIVITY, Activity, HandoffPermit, Session};
use crate::audio::AbortOnDrop;
use crate::control::Handled;
use crate::proto::Response;

/// With fingers down and no frame for this long, the Mac is gone or its last frames were
/// lost: lift everything.
const STALE: Duration = Duration::from_millis(250);
/// How long the monitor layout is trusted before it's read again.
const DISPLAYS_FOR: Duration = Duration::from_secs(1);

/// Windows 是否正在接收 Mac 输入，包括释放已按下的按键和触点的时间。
pub fn injection_active() -> bool {
    *ACTIVITY.lock().unwrap() == Activity::Handoff
}

enum Input {
    Datagram(Bytes),
    Request(Handled),
}

/// Runs touch for one connection until its control stream closes.
pub async fn serve(session: Session, mut requests: mpsc::Receiver<Handled>, rounds: bool) {
    let touchpad = match Touchpad::open() {
        Ok(touchpad) => Some(touchpad),
        Err(e) => {
            warn!("touch: {e}; the Mac's trackpad can't control this PC");
            None
        }
    };
    let (inputs, received) = std_mpsc::channel();
    let (returns, mut returned) = mpsc::unbounded_channel::<EdgeReturn>();
    let peer = session.peer.clone();
    thread::Builder::new()
        .name("crossglide-touch".into())
        .spawn(move || inject(touchpad, received, returns, &peer, rounds))
        .expect("can start a thread");

    let _reader = AbortOnDrop(tokio::spawn({
        let conn = session.conn.clone();
        let inputs = inputs.clone();
        async move {
            while let Ok(datagram) = conn.read_datagram().await {
                if inputs.send(Input::Datagram(datagram)).is_err() {
                    break;
                }
            }
        }
    }));

    let _sender = AbortOnDrop(tokio::spawn(async move {
        while let Some(back) = returned.recv().await {
            if let Err(e) = back.send(&session.control).await {
                warn!("touch: {} 未确认边缘返回: {e}", session.peer);
            }
        }
    }));
    while let Some(request) = requests.recv().await {
        if inputs.send(Input::Request(request)).is_err() {
            break;
        }
    }
    // Dropping `inputs` (the reader's copy goes with it) ends the injector, which lets go
    // of everything still pressed.
}

/// The injector thread: writes frames to the touchpad and types keys while the PC has
/// control, and notices the pointer pushed back through an edge.
fn inject(
    touchpad: Option<Touchpad>,
    inputs: std_mpsc::Receiver<Input>,
    returns: mpsc::UnboundedSender<EdgeReturn>,
    peer: &str,
    rounds: bool,
) {
    win::per_monitor_dpi();
    let mut session = InjectionSession::new(Injector::new(touchpad), rounds);
    let mut lift_at = Instant::now() + STALE;
    loop {
        // 只有通过轮次和序号校验的帧才延长触点的有效期。
        let now = Instant::now();
        if now >= lift_at {
            session.device.input.lift();
            lift_at = now + STALE;
        }
        match inputs.recv_timeout(lift_at - now) {
            Ok(Input::Datagram(packet)) => {
                if !session.datagram(&packet) {
                    continue;
                }
                lift_at = Instant::now() + STALE;
                if let Some((edge, along)) = session.device.detect_return() {
                    let back = session.edge_return(edge, along);
                    info!("touch: pushed through the {edge:?} edge; control is back on {peer}");
                    let _ = returns.send(back);
                }
            }
            Ok(Input::Request((request, reply))) => {
                let response = session.request(request, peer);
                let _ = reply.send(response);
            }
            Err(std_mpsc::RecvTimeoutError::Timeout) => continue,
            Err(std_mpsc::RecvTimeoutError::Disconnected) => break,
        }
    }
}

struct WindowsOutput {
    touchpad: Option<Touchpad>,
    keyboard: Keyboard,
    write_failed: bool,
}

struct Injector {
    input: InjectedInput<WindowsOutput>,
    active: Option<HandoffPermit<'static>>,
    detector: ReturnDetector,
    displays: Vec<Rect>,
    displays_read: Option<Instant>,
    key_failed: bool,
}

impl Drop for Injector {
    fn drop(&mut self) {
        self.leave();
    }
}

impl Injector {
    fn new(touchpad: Option<Touchpad>) -> Self {
        Self {
            input: InjectedInput::new(WindowsOutput {
                touchpad,
                keyboard: Keyboard::default(),
                write_failed: false,
            }),
            active: None,
            detector: ReturnDetector::default(),
            displays: Vec::new(),
            displays_read: None,
            key_failed: false,
        }
    }

    fn activate(&mut self, entry: Option<(Edge, f64)>, returns: Vec<Edge>) -> Response {
        if self.active.is_some() {
            return Response::Ok;
        }
        let Some(permit) = HandoffPermit::acquire(&ACTIVITY) else {
            return Response::Error {
                message: "another touch session is active or the tray is exiting".into(),
            };
        };
        self.active = Some(permit);
        self.detector = ReturnDetector::new(returns);
        if let Some((edge, along)) = entry {
            win::place_pointer(edge, along);
        }
        Response::Ok
    }

    fn detect_return(&mut self) -> Option<(Edge, f64)> {
        let frame = self.input.last.as_ref()?;
        if self
            .displays_read
            .is_none_or(|read| read.elapsed() > DISPLAYS_FOR)
        {
            self.displays = win::displays();
            self.displays_read = Some(Instant::now());
        }
        let displays = &self.displays;
        self.detector
            .update(frame, |edge| win::pointer_at_edge(displays, edge))
    }
}

impl InputOutput for WindowsOutput {
    fn release_keys(&mut self) {
        self.keyboard.release_all();
    }

    fn report(&mut self, report: &[u8; FEED_REPORT_LEN]) {
        let Some(touchpad) = &self.touchpad else {
            return;
        };
        match touchpad.send(report) {
            Ok(()) => self.write_failed = false,
            Err(e) if !self.write_failed => {
                warn!("touch: can't write to the virtual touchpad: {e}");
                self.write_failed = true;
            }
            Err(_) => {}
        }
    }
}

impl Injection for Injector {
    type Output = WindowsOutput;

    fn input(&mut self) -> &mut InjectedInput<Self::Output> {
        &mut self.input
    }

    fn enter(&mut self, entry: Option<(Edge, f64)>, returns: Vec<Edge>) -> Response {
        if self.input.output.touchpad.is_none() {
            return Response::Error {
                message:
                    "the PC's virtual touchpad isn't installed (tray menu: Install touchpad driver)"
                        .into(),
            };
        }
        self.activate(entry, returns)
    }

    fn leave(&mut self) {
        if let Some(_permit) = self.active.take() {
            self.input.release();
        }
    }

    fn key(&mut self, code: u16, down: bool) {
        if self.active.is_none() {
            return;
        }
        match self.input.output.keyboard.key(code, down) {
            Ok(()) => self.key_failed = false,
            Err(e) if !self.key_failed => {
                warn!(
                    "touch: Windows refused a key ({e}); keys don't reach apps running as \
                     administrator unless crossglide does too"
                );
                self.key_failed = true;
            }
            Err(_) => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crossglide_touch::frame::{self, Frame};

    #[test]
    fn activity_tracks_the_injector_until_return_or_disconnect() {
        let mut first = Injector::new(None);
        let mut next = Injector::new(None);
        assert!(!injection_active());
        assert!(matches!(first.activate(None, vec![]), Response::Ok));
        assert!(matches!(first.activate(None, vec![]), Response::Ok));
        assert!(injection_active());
        assert!(!crate::touch::with_idle_update_exit(|| panic!("injecting")).unwrap());
        assert!(matches!(
            next.activate(None, vec![]),
            Response::Error { .. }
        ));
        first.input.frame(Frame {
            button: true,
            contacts: vec![frame::Contact {
                tip: true,
                ..Default::default()
            }],
            ..Default::default()
        });
        let mut first = InjectionSession::new(first, true);
        let _queued = first.edge_return(Edge::Right, 0.5);
        assert!(first.device.input.last.is_none());
        assert!(!injection_active());
        assert!(crate::touch::update_idle());
        assert!(matches!(next.activate(None, vec![]), Response::Ok));
        drop(first);
        assert!(injection_active());
        drop(next);
        assert!(!injection_active());
    }
}
