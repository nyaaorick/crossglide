//! Touch over the side channel: while the PC has control, the Mac's trackpad contacts go to the
//! PC as QUIC datagrams and drive its virtual precision touchpad, and the Mac's keys go over the
//! control stream. The Mac decides who has control: pushing the pointer through one of its
//! `[touch] edges` or pressing the hotkey moves control to the PC; pushing through the PC's
//! opposite edge, or the hotkey again, brings it back.

use std::sync::{LazyLock, OnceLock};

use crossglide_touch::edge::{Edge, Rect};
use crossglide_touch::keymap::{CommandKey, Hotkey};
use quinn::Connection;
use tokio::sync::{mpsc, watch};

use crate::control::{Control, Handled};
use crate::proto::{Request, Response};

/// Listed in the hello by agents that can do touch: the Mac's capture, or the PC's injection.
pub const FEATURE: &str = "touch";

/// What the Mac shows while the PC has control: a strip over `edge` of `display`.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Hint {
    pub edge: Edge,
    pub display: Rect,
}

/// Confirmed input ownership and the Mac display where the handoff started.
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

/// Includes the current value even before the first connection or with no configured edges.
pub fn subscribe_owner() -> watch::Receiver<InputOwner> {
    OWNER.subscribe()
}

/// Ask the current Mac session to switch. Success means the requested owner is confirmed.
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

/// On the Mac: starts the trackpad capture and input tap now, so a missing permission shows up
/// at startup rather than at the first connection.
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
) {
    if listening {
        #[cfg(target_os = "macos")]
        if let Some(settings) = settings {
            return mac::serve_when_ready(settings, session, requests).await;
        }
        let _ = (settings, session);
        return idle(requests, "touch is off on the Mac").await;
    }
    #[cfg(windows)]
    return pc::serve(session, requests).await;
    #[cfg(not(windows))]
    {
        let _ = session;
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

#[cfg(windows)]
mod pc;

#[cfg(windows)]
pub use pc::injection_active;
