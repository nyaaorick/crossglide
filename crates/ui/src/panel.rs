//! Connection panel state shared by the Mac menu and the GPUI window.

use super::peers::PeerRow;
use crossglide_agent::touch::{InputOwner, OwnerTarget};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum InputState {
    Disconnected,
    Unavailable,
    Mac,
    Windows,
}

impl InputState {
    pub(super) fn confirmed(connected: bool, available: bool, owner: InputOwner) -> Self {
        if !connected {
            return Self::Disconnected;
        }
        match owner {
            InputOwner::Windows { .. } => Self::Windows,
            InputOwner::Mac if available => Self::Mac,
            InputOwner::Mac => Self::Unavailable,
        }
    }

    pub(super) fn label(self) -> &'static str {
        match self {
            Self::Disconnected => "Input: Mac (no PC connected)",
            Self::Unavailable => "Input: Mac (sharing unavailable)",
            Self::Mac => "Input: Mac",
            Self::Windows => "Input: Windows",
        }
    }
}

pub(super) fn action_label(target: OwnerTarget) -> &'static str {
    match target {
        OwnerTarget::Windows => "Hand input to Windows",
        OwnerTarget::Mac => "Return input to Mac",
    }
}

#[derive(Clone, Debug, PartialEq)]
pub(super) struct PanelStatus {
    pub(super) headline: String,
    pub(super) detail: String,
    pub(super) input: InputState,
    pub(super) pending: bool,
    pub(super) peers: Vec<PeerRow>,
}

impl PanelStatus {
    pub(super) fn action(&self) -> Option<OwnerTarget> {
        match (self.pending, self.input) {
            (false, InputState::Mac) => Some(OwnerTarget::Windows),
            (false, InputState::Windows) => Some(OwnerTarget::Mac),
            _ => None,
        }
    }

    pub(super) fn request(&self, target: OwnerTarget, send: impl FnOnce(OwnerTarget)) {
        if self.action() == Some(target) {
            send(target);
        }
    }
}

pub(super) trait PanelWindows {
    type Handle: Copy;

    fn activate_panel(&mut self, panel: Self::Handle) -> bool;
    fn open(&mut self, status: &PanelStatus) -> Option<Self::Handle>;
    fn show_status(&mut self, panel: Self::Handle, status: &PanelStatus) -> bool;
}

pub(super) fn activate_or_open_panel<W: PanelWindows>(
    panel: &mut Option<W::Handle>,
    status: &PanelStatus,
    windows: &mut W,
) {
    if !panel.is_some_and(|handle| windows.activate_panel(handle)) {
        *panel = windows.open(status);
    }
}

pub(super) fn refresh_panel<W: PanelWindows>(
    panel: &mut Option<W::Handle>,
    status: &PanelStatus,
    windows: &mut W,
) {
    if panel.is_some_and(|handle| !windows.show_status(handle, status)) {
        *panel = None;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct Windows {
        // An empty entry represents a panel closed by the user.
        panels: Vec<Option<PanelStatus>>,
        activations: Vec<usize>,
    }

    impl PanelWindows for Windows {
        type Handle = usize;

        fn activate_panel(&mut self, panel: usize) -> bool {
            self.activations.push(panel);
            self.panels[panel].is_some()
        }

        fn open(&mut self, status: &PanelStatus) -> Option<usize> {
            self.panels.push(Some(status.clone()));
            Some(self.panels.len() - 1)
        }

        fn show_status(&mut self, panel: usize, status: &PanelStatus) -> bool {
            let Some(shown) = &mut self.panels[panel] else {
                return false;
            };
            *shown = status.clone();
            true
        }
    }

    #[test]
    fn directed_requests_follow_confirmed_session_updates() {
        use crossglide_touch::edge::Rect;
        use tokio::sync::watch;

        let (session, owner) = watch::channel(InputOwner::Mac);
        let snapshot = |connected, available, pending| PanelStatus {
            headline: String::new(),
            detail: String::new(),
            input: InputState::confirmed(connected, available, *owner.borrow()),
            pending,
            peers: Vec::new(),
        };
        let windows_owner = InputOwner::Windows {
            display: Rect {
                x: 0.,
                y: 0.,
                w: 1440.,
                h: 900.,
            },
            edge: None,
        };
        let mut windows = Windows::default();
        let mut panel = None;
        let mut requests = Vec::new();
        let connected = snapshot(true, true, false);
        activate_or_open_panel(&mut panel, &connected, &mut windows);
        connected.request(OwnerTarget::Windows, |t| requests.push(t));

        // The peer can reject or time out without publishing any owner change.
        let pending = snapshot(true, true, true);
        refresh_panel(&mut panel, &pending, &mut windows);
        assert_eq!(
            windows.panels[0].as_ref().unwrap().input.label(),
            "Input: Mac"
        );
        pending.request(OwnerTarget::Windows, |_| panic!("duplicate request"));
        let retry = snapshot(true, true, false);
        retry.request(OwnerTarget::Windows, |t| requests.push(t));

        session.send_replace(windows_owner);
        let confirmed = snapshot(true, true, false);
        refresh_panel(&mut panel, &confirmed, &mut windows);
        assert_eq!(
            windows.panels[0].as_ref().unwrap().input.label(),
            "Input: Windows"
        );
        confirmed.request(OwnerTarget::Mac, |t| requests.push(t));
        session.send_replace(InputOwner::Mac);

        // An edge or hotkey can change ownership between drawing and clicking.
        let returned = snapshot(true, true, false);
        returned.request(OwnerTarget::Mac, |_| panic!("stale return"));
        session.send_replace(windows_owner);
        let external = snapshot(true, true, false);
        external.request(OwnerTarget::Windows, |_| panic!("stale takeover"));
        assert_eq!(
            external.action().map(action_label),
            Some("Return input to Mac")
        );

        let disconnected = snapshot(false, false, false);
        refresh_panel(&mut panel, &disconnected, &mut windows);
        assert_eq!(
            windows.panels[0].as_ref().unwrap().input.label(),
            "Input: Mac (no PC connected)"
        );
        disconnected.request(OwnerTarget::Windows, |_| panic!("disconnected"));
        session.send_replace(InputOwner::Mac);
        let unavailable = snapshot(true, false, false);
        unavailable.request(OwnerTarget::Windows, |_| panic!("touch unavailable"));
        let reconnected = snapshot(true, true, false);
        refresh_panel(&mut panel, &reconnected, &mut windows);
        assert_eq!(windows.panels, [Some(connected)]);
        assert_eq!(
            reconnected.action().map(action_label),
            Some("Hand input to Windows")
        );
        assert_eq!(
            requests,
            [OwnerTarget::Windows, OwnerTarget::Windows, OwnerTarget::Mac]
        );
    }

    #[test]
    fn panel_reuses_live_window_and_reopens_with_latest_tray_status() {
        let waiting = PanelStatus {
            input: InputState::Disconnected,
            pending: false,
            peers: Vec::new(),
            headline: "Waiting".into(),
            detail: "Not connected yet".into(),
        };
        let connected = PanelStatus {
            input: InputState::Mac,
            pending: false,
            peers: vec![PeerRow {
                identity: crossglide_agent::identity::Fingerprint::from_bytes([1; 32]),
                label: "Office PC (windows) — Connected".into(),
                selectable: false,
            }],
            headline: "Connected to PC".into(),
            detail: "Audio is off".into(),
        };
        let mut windows = Windows::default();
        let mut panel = None;

        activate_or_open_panel(&mut panel, &waiting, &mut windows);
        activate_or_open_panel(&mut panel, &waiting, &mut windows);
        assert_eq!(windows.activations, [0]);
        assert_eq!(windows.panels, [Some(waiting.clone())]);

        refresh_panel(&mut panel, &connected, &mut windows);
        assert_eq!(windows.panels, [Some(connected.clone())]);

        windows.panels[0] = None;
        activate_or_open_panel(&mut panel, &connected, &mut windows);
        assert_eq!(panel, Some(1));
        assert_eq!(windows.panels[1].as_ref(), Some(&connected));

        windows.panels[1] = None;
        refresh_panel(&mut panel, &waiting, &mut windows);
        assert_eq!(panel, None);
        assert_eq!(windows.panels, [None, None]);
        activate_or_open_panel(&mut panel, &waiting, &mut windows);
        assert_eq!(windows.panels[2].as_ref(), Some(&waiting));
    }
}
