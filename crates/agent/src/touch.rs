//! Touch over the side channel: while the PC has control, the Mac's trackpad contacts go to the
//! PC as QUIC datagrams and drive its virtual precision touchpad, and the Mac's keys go over the
//! control stream. The Mac decides who has control: pushing the pointer through one of its
//! `[touch] edges` or pressing the hotkey moves control to the PC; pushing through the PC's
//! opposite edge, or the hotkey again, brings it back.

use std::io;
use std::sync::{LazyLock, Mutex, OnceLock};

use crossglide_touch::edge::{Edge, Rect};
use crossglide_touch::keymap::{CommandKey, Hotkey};
use quinn::Connection;
use tokio::sync::{mpsc, watch};

use crate::control::{Control, Handled};
use crate::proto::{Request, Response};

/// Listed in the hello by agents that can do touch: the Mac's capture, or the PC's injection.
pub const FEATURE: &str = "touch";
pub const ROUND_FEATURE: &str = "touch-round";

/// The confirmed handoff display and the edge associated with the takeover.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Hint {
    pub edge: Edge,
    pub display: Rect,
}

/// Mac 会话已确认的输入归属，包含触发接管时的 Mac 屏幕。
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum InputOwner {
    Mac,
    Windows { display: Rect, edge: Option<Edge> },
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum OwnerTarget {
    Mac,
    Windows,
}

static OWNER: LazyLock<watch::Sender<InputOwner>> =
    LazyLock::new(|| watch::Sender::new(InputOwner::Mac));

#[derive(PartialEq, Eq)]
enum Activity {
    Idle,
    #[cfg(any(target_os = "macos", windows, test))]
    Handoff,
    Exiting,
}

static ACTIVITY: Mutex<Activity> = Mutex::new(Activity::Idle);

// Held from handoff admission through local input release, including a pending TouchEnter.
#[cfg(any(target_os = "macos", windows, test))]
struct HandoffPermit<'a>(&'a Mutex<Activity>);

#[cfg(any(target_os = "macos", windows, test))]
impl<'a> HandoffPermit<'a> {
    fn acquire(activity: &'a Mutex<Activity>) -> Option<Self> {
        let mut state = activity.lock().unwrap();
        if *state != Activity::Idle {
            return None;
        }
        *state = Activity::Handoff;
        Some(Self(activity))
    }
}

#[cfg(any(target_os = "macos", windows, test))]
impl Drop for HandoffPermit<'_> {
    fn drop(&mut self) {
        *self.0.lock().unwrap() = Activity::Idle;
    }
}

/// A preliminary check before starting an update helper.
pub fn update_idle() -> bool {
    *ACTIVITY.lock().unwrap() == Activity::Idle
}

/// Commit tray exit while handoffs are excluded. A failed launch reopens admission.
pub fn with_idle_update_exit(launch: impl FnOnce() -> io::Result<()>) -> io::Result<bool> {
    ACTIVITY.lock().unwrap().exit(launch)
}

impl Activity {
    fn exit(&mut self, launch: impl FnOnce() -> io::Result<()>) -> io::Result<bool> {
        if *self != Self::Idle {
            return Ok(false);
        }
        launch()?;
        *self = Self::Exiting;
        Ok(true)
    }
}

/// 订阅 Mac 会话的输入归属。未连接或未配置边缘时也可读取当前值。
pub fn subscribe_owner() -> watch::Receiver<InputOwner> {
    OWNER.subscribe()
}

/// 请求当前 Mac 会话切换到指定归属，等待会话确认结果。
pub async fn request_owner(target: OwnerTarget) -> anyhow::Result<()> {
    #[cfg(target_os = "macos")]
    return mac::request_owner(target).await;
    #[cfg(not(target_os = "macos"))]
    {
        let _ = target;
        anyhow::bail!("only the Mac can request input ownership")
    }
}

type HintObserver = Box<dyn Fn(Option<Hint>) + Send + Sync>;

static HINT: OnceLock<HintObserver> = OnceLock::new();

/// Sets what's told when the hint should show (`Some`) or go away (`None`), from any thread.
/// Only the tray app has a window to show it in; without an observer the hint is skipped.
pub fn on_hint(observer: impl Fn(Option<Hint>) + Send + Sync + 'static) {
    let _ = HINT.set(Box::new(observer));
}

/// The Mac's `[touch]` settings.
#[derive(Clone, Debug, PartialEq)]
pub struct TouchSettings {
    pub edges: Vec<Edge>,
    pub hotkey: Hotkey,
    pub command: CommandKey,
}

/// One connection's touch, on either side.
pub struct Session {
    pub conn: Connection,
    pub control: Control,
    pub peer: String,
}

/// Whether `request` is for touch rather than audio.
pub fn handles(request: &Request) -> bool {
    matches!(
        request,
        Request::TouchEnter { .. }
            | Request::TouchLeave
            | Request::TouchReturn { .. }
            | Request::Key { .. }
    )
}

/// 在 Mac 启动时安装事件监听器，以便在首次连接前提示缺少的权限。
pub fn prepare(settings: &TouchSettings) {
    #[cfg(target_os = "macos")]
    if let Err(e) = mac::Local::get(settings) {
        tracing::warn!("touch: {e}");
    }
    #[cfg(not(target_os = "macos"))]
    let _ = settings;
}

/// Runs touch for one connection until its control stream closes: the Mac's side when
/// `listening`, the PC's otherwise. `settings` is the Mac's `[touch]`, `None` when off.
pub async fn serve(
    session: Session,
    settings: Option<&TouchSettings>,
    listening: bool,
    requests: mpsc::Receiver<Handled>,
    rounds: bool,
) {
    if listening {
        #[cfg(target_os = "macos")]
        if let Some(settings) = settings {
            return mac::serve_when_ready(settings, session, requests, rounds).await;
        }
        let _ = (settings, session);
        return idle(requests, "touch is off on the Mac").await;
    }
    #[cfg(windows)]
    return pc::serve(session, requests, rounds).await;
    #[cfg(not(windows))]
    {
        let _ = (session, rounds);
        idle(requests, "only a Windows PC can take touch input").await
    }
}

/// Answers touch requests with an error until the control stream closes.
pub async fn idle(mut requests: mpsc::Receiver<Handled>, why: &str) {
    while let Some((_, reply)) = requests.recv().await {
        let _ = reply.send(Response::Error {
            message: why.to_string(),
        });
    }
}

#[cfg(target_os = "macos")]
mod mac;

#[cfg(any(windows, all(test, target_os = "macos")))]
mod injection;

#[cfg(windows)]
mod pc;

#[cfg(windows)]
pub use pc::injection_active;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn handoff_and_update_exit_exclude_each_other() {
        let activity = Mutex::new(Activity::Idle);
        let handoff = HandoffPermit::acquire(&activity).unwrap();
        assert!(!activity.lock().unwrap().exit(|| panic!("busy")).unwrap());
        drop(handoff);
        assert!(
            activity
                .lock()
                .unwrap()
                .exit(|| Err(io::Error::other("launch failed")))
                .is_err()
        );
        drop(HandoffPermit::acquire(&activity).unwrap());
        assert!(activity.lock().unwrap().exit(|| Ok(())).unwrap());
        assert!(HandoffPermit::acquire(&activity).is_none());
        assert!(
            !activity
                .lock()
                .unwrap()
                .exit(|| panic!("already exiting"))
                .unwrap()
        );
    }
}
