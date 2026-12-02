use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc as std_mpsc;
use std::thread;
use std::time::{Duration, Instant};

use crossglide_touch::edge::{Edge, Rect, ReturnDetector};
use crossglide_touch::frame::{self, Frame};
use crossglide_touch::report;
use crossglide_touch::win::{self, Keyboard, Touchpad};
use tokio::sync::mpsc;
use tracing::{info, warn};

use super::Session;
use crate::audio::AbortOnDrop;
use crate::control::Handled;
use crate::proto::{Request, Response};

/// With fingers down and no frame for this long, the Mac is gone or its last frames were
/// lost: lift everything.
const STALE: Duration = Duration::from_millis(250);
/// How long the monitor layout is trusted before it's read again.
const DISPLAYS_FOR: Duration = Duration::from_secs(1);

// 在最后一个按键和触点释放后才允许新会话接管。
static INJECTING: AtomicBool = AtomicBool::new(false);

/// Windows 是否正在接收 Mac 输入，包括释放已按下的按键和触点的时间。
pub fn injection_active() -> bool {
    INJECTING.load(Ordering::Acquire)
}

enum Input {
    Frame(Frame),
    Request(Handled),
}

/// Runs touch for one connection until its control stream closes.
pub async fn serve(session: Session, mut requests: mpsc::Receiver<Handled>) {
    let touchpad = match Touchpad::open() {
        Ok(touchpad) => Some(touchpad),
        Err(e) => {
            warn!("touch: {e}; the Mac's trackpad can't control this PC");
            None
        }
    };
    let (inputs, received) = std_mpsc::channel();
    let (returns, mut returned) = mpsc::unbounded_channel();
    let peer = session.peer.clone();
    thread::Builder::new()
        .name("crossglide-touch".into())
        .spawn(move || inject(touchpad, received, returns, &peer))
        .expect("can start a thread");

    let _reader = AbortOnDrop(tokio::spawn({
        let conn = session.conn.clone();
        let inputs = inputs.clone();
        async move {
            let mut refused = false;
            while let Ok(datagram) = conn.read_datagram().await {
                match Frame::decode(&datagram) {
                    Ok(frame) => {
                        if inputs.send(Input::Frame(frame)).is_err() {
                            break;
                        }
                    }
                    Err(e) if !refused => {
                        warn!("touch: dropping datagrams from the Mac: {e}");
                        refused = true;
                    }
                    Err(_) => {}
                }
            }
        }
    }));

    loop {
        tokio::select! {
            request = requests.recv() => {
                let Some(request) = request else { break };
                if inputs.send(Input::Request(request)).is_err() {
                    break;
                }
            }
            Some((edge, along)) = returned.recv() => {
                info!(
                    "touch: pushed through the {edge:?} edge; control is back on {}",
                    session.peer
                );
                let _ = session.control.send(Request::TouchReturn { edge, along }).await;
            }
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
    returns: mpsc::UnboundedSender<(Edge, f64)>,
    peer: &str,
) {
    win::per_monitor_dpi();
    let mut injector = Injector::new(touchpad);
    loop {
        match inputs.recv_timeout(STALE) {
            Ok(Input::Frame(frame)) => {
                if let Some(back) = injector.frame(frame) {
                    let _ = returns.send(back);
                }
            }
            Ok(Input::Request((request, reply))) => {
                let response = match request {
                    Request::TouchEnter { .. } if injector.touchpad.is_none() => Response::Error {
                        message: "the PC's virtual touchpad isn't installed (tray menu: Install touchpad driver)".into(),
                    },
                    Request::TouchEnter { entry, returns } => {
                        let response = injector.enter(entry, returns);
                        if matches!(response, Response::Ok) {
                            info!("touch: {peer} gave this PC control");
                        }
                        response
                    }
                    Request::TouchLeave => {
                        injector.leave();
                        info!("touch: control is back on {peer}");
                        Response::Ok
                    }
                    Request::Key { code, down } => {
                        injector.key(code, down);
                        Response::Ok
                    }
                    _ => Response::Error {
                        message: "the PC doesn't take that request".into(),
                    },
                };
                let _ = reply.send(response);
            }
            Err(std_mpsc::RecvTimeoutError::Timeout) => injector.lift(),
            Err(std_mpsc::RecvTimeoutError::Disconnected) => break,
        }
    }
}

struct Injector {
    touchpad: Option<Touchpad>,
    keyboard: Keyboard,
    active: bool,
    detector: ReturnDetector,
    /// The last frame written, while it has fingers down or the button pressed.
    last: Option<Frame>,
    last_seq: Option<u16>,
    displays: Vec<Rect>,
    displays_read: Option<Instant>,
    write_failed: bool,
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
            touchpad,
            keyboard: Keyboard::default(),
            active: false,
            detector: ReturnDetector::default(),
            last: None,
            last_seq: None,
            displays: Vec::new(),
            displays_read: None,
            write_failed: false,
            key_failed: false,
        }
    }

    fn enter(&mut self, entry: Option<(Edge, f64)>, returns: Vec<Edge>) -> Response {
        if self.active {
            return Response::Ok;
        }
        if INJECTING.swap(true, Ordering::AcqRel) {
            return Response::Error {
                message: "another touch session is active".into(),
            };
        }
        self.active = true;
        self.detector = ReturnDetector::new(returns);
        self.last_seq = None;
        if let Some((edge, along)) = entry {
            win::place_pointer(edge, along);
        }
        Response::Ok
    }

    fn leave(&mut self) {
        if self.active {
            self.lift();
            self.keyboard.release_all();
            self.active = false;
            INJECTING.store(false, Ordering::Release);
        }
    }

    /// Writes one frame; returns the edge and position if it pushed the pointer back to
    /// the Mac.
    fn frame(&mut self, frame: Frame) -> Option<(Edge, f64)> {
        let late = self
            .last_seq
            .is_some_and(|last| !frame::is_newer(frame.seq, last));
        if !self.active || late {
            return None;
        }
        self.last_seq = Some(frame.seq);
        self.write(&frame);
        if self
            .displays_read
            .is_none_or(|read| read.elapsed() > DISPLAYS_FOR)
        {
            self.displays = win::displays();
            self.displays_read = Some(Instant::now());
        }
        let displays = &self.displays;
        let back = self
            .detector
            .update(&frame, |edge| win::pointer_at_edge(displays, edge));
        self.last = (frame.touching() || frame.button).then_some(frame);
        if back.is_some() {
            self.leave();
        }
        back
    }

    /// Lets go of the last frame's fingers and button, if any are still down.
    fn lift(&mut self) {
        if let Some(last) = self.last.take() {
            self.write(&last.lifted());
        }
    }

    fn write(&mut self, frame: &Frame) {
        let Some(touchpad) = &self.touchpad else {
            return;
        };
        match touchpad.send(&report::touchpad(frame)) {
            Ok(()) => self.write_failed = false,
            Err(e) if !self.write_failed => {
                warn!("touch: can't write to the virtual touchpad: {e}");
                self.write_failed = true;
            }
            Err(_) => {}
        }
    }

    fn key(&mut self, code: u16, down: bool) {
        if !self.active {
            return;
        }
        match self.keyboard.key(code, down) {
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

    #[test]
    fn activity_tracks_the_injector_until_leave_or_disconnect() {
        let mut first = Injector::new(None);
        let mut next = Injector::new(None);
        assert!(!injection_active());
        assert!(matches!(first.enter(None, vec![]), Response::Ok));
        assert!(matches!(first.enter(None, vec![]), Response::Ok));
        assert!(injection_active());
        assert!(matches!(next.enter(None, vec![]), Response::Error { .. }));
        first.leave();
        assert!(!injection_active());
        assert!(matches!(next.enter(None, vec![]), Response::Ok));
        drop(first);
        assert!(injection_active());
        drop(next);
        assert!(!injection_active());
    }
}
