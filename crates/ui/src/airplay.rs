//! The tray exchanges requests and session events with its UxPlay worker.
use crossglide_airplay::{Mirroring, SessionState};
use std::path::{Path, PathBuf};
use std::thread;
use tokio::runtime::Builder;
use tokio::sync::{mpsc, oneshot};

#[derive(Debug)]
pub(super) enum Event {
    Session(SessionState),
    Stopped,
    Failed(String),
}

#[derive(Default)]
pub(super) struct Control {
    owner: Option<Owner>,
    phase: Phase,
}

#[derive(Default)]
enum Phase {
    #[default]
    Off,
    Starting,
    Running(SessionState),
    Stopping,
}

enum Request {
    Start,
    Stop,
}

struct Owner {
    requests: mpsc::UnboundedSender<Request>,
    done: oneshot::Receiver<()>,
}

impl Control {
    pub(super) fn menu(&self) -> (String, bool) {
        let (label, enabled) = match &self.phase {
            Phase::Off => ("Start AirPlay receiver", true),
            Phase::Starting => ("Cancel AirPlay startup", true),
            Phase::Running(SessionState::Ready | SessionState::Disconnected) => {
                ("Stop AirPlay receiver", true)
            }
            Phase::Running(SessionState::Pairing(code)) => {
                return (
                    format!("AirPlay code {} (click to stop)", code.as_str()),
                    true,
                );
            }
            Phase::Running(SessionState::Connected) => ("Stop AirPlay receiver (connected)", true),
            Phase::Running(SessionState::Authorized) => {
                ("Stop AirPlay receiver (authorized)", true)
            }
            Phase::Running(SessionState::Video) => ("Stop AirPlay receiver (video)", true),
            Phase::Stopping => ("Stopping AirPlay receiver…", false),
        };
        (label.into(), enabled)
    }

    pub(super) fn toggle(&mut self, dir: PathBuf, post: impl Fn(Event) + Send + 'static) {
        let (request, pending) = match self.phase {
            Phase::Off => (Request::Start, Phase::Starting),
            Phase::Starting | Phase::Running(_) => (Request::Stop, Phase::Stopping),
            Phase::Stopping => return,
        };
        if self
            .owner
            .as_ref()
            .is_none_or(|owner| owner.requests.is_closed())
        {
            match Owner::new(dir, post) {
                Ok(owner) => self.owner = Some(owner),
                Err(error) => {
                    self.complete(Event::Failed(error.to_string()));
                    return;
                }
            }
        }
        let owner = self.owner.as_ref().expect("receiver thread was created");
        if owner.requests.send(request).is_ok() {
            self.phase = pending;
        } else {
            self.complete(Event::Failed("receiver thread exited".into()));
        }
    }

    pub(super) fn complete(&mut self, event: Event) {
        match event {
            Event::Session(state) => {
                // The worker can queue a session change before it receives Stop.
                if !matches!(self.phase, Phase::Stopping) {
                    self.phase = Phase::Running(state);
                    tracing::info!("AirPlay session: {state:?}");
                }
            }
            Event::Stopped | Event::Failed(_) => {
                if let Event::Failed(error) = event {
                    tracing::error!("AirPlay receiver failed: {error}");
                } else {
                    tracing::info!("AirPlay receiver stopped");
                }
                self.phase = Phase::Off;
            }
        }
    }

    pub(super) fn shutdown(&mut self) -> impl Future<Output = ()> + use<> {
        let owner = self.owner.take();
        async move {
            if let Some(owner) = owner {
                drop(owner.requests);
                let _ = owner.done.await;
            }
        }
    }
}

impl Owner {
    fn new(dir: PathBuf, post: impl Fn(Event) + Send + 'static) -> std::io::Result<Self> {
        let (requests, mut incoming) = mpsc::unbounded_channel();
        let (finished, done) = oneshot::channel();
        thread::Builder::new()
            .name("airplay-receiver".into())
            .spawn(move || {
                match Builder::new_current_thread().enable_all().build() {
                    Ok(runtime) => runtime.block_on(async {
                        while let Some(request) = incoming.recv().await {
                            if matches!(request, Request::Stop) {
                                continue;
                            }
                            let result = run(&dir, &mut incoming, &post).await;
                            post(match result {
                                Ok(()) => Event::Stopped,
                                Err(error) => Event::Failed(format!("{error:#}")),
                            });
                        }
                    }),
                    Err(error) => {
                        if incoming.blocking_recv().is_some() {
                            drop(incoming);
                            post(Event::Failed(error.to_string()));
                        }
                    }
                }
                let _ = finished.send(());
            })?;
        Ok(Self { requests, done })
    }
}

async fn run(
    dir: &Path,
    incoming: &mut mpsc::UnboundedReceiver<Request>,
    post: &impl Fn(Event),
) -> anyhow::Result<()> {
    let mut receiver = Mirroring::start(dir)?;
    let result = loop {
        tokio::select! {
            biased;
            _ = incoming.recv() => break Ok(()),
            state = receiver.next_state() => match state {
                Ok(state) => post(Event::Session(state)),
                Err(error) => break Err(error),
            }
        }
    };
    result.and(receiver.stop().await)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::panel::{InputState, PanelStatus};
    use crossglide_agent::touch::OwnerTarget;
    use std::fs;
    use std::sync::mpsc;
    use std::time::Duration;
    use tempfile::tempdir;

    #[derive(Debug)]
    enum UiEvent {
        AirPlay(Event),
        SwitchInput(OwnerTarget),
    }

    struct Tray {
        control: Control,
        sender: mpsc::Sender<UiEvent>,
        events: mpsc::Receiver<UiEvent>,
    }

    impl Tray {
        fn new() -> Self {
            let (sender, events) = mpsc::channel();
            Self {
                control: Control::default(),
                sender,
                events,
            }
        }

        fn click(&mut self, dir: &Path) {
            let sender = self.sender.clone();
            self.control.toggle(dir.into(), move |event| {
                let _ = sender.send(UiEvent::AirPlay(event));
            });
        }

        fn next(&self) -> Event {
            match self
                .events
                .recv_timeout(Duration::from_secs(20))
                .expect("receiver completion")
            {
                UiEvent::AirPlay(event) => event,
                other => panic!("unexpected UI event: {other:?}"),
            }
        }

        // Dispatch an ordinary input control on the test event queue. The panel
        // uses this same request handler before it schedules work on the agent.
        fn switch_input(&self) {
            let panel = PanelStatus {
                headline: String::new(),
                detail: String::new(),
                input: InputState::Mac,
                pending: false,
                peers: Vec::new(),
            };
            self.sender
                .send(UiEvent::SwitchInput(OwnerTarget::Windows))
                .unwrap();
            let event = self.events.recv_timeout(Duration::from_secs(2)).unwrap();
            let UiEvent::SwitchInput(target) = event else {
                panic!("unexpected UI event: {event:?}")
            };
            let mut requested = None;
            panel.request(target, |target| requested = Some(target));
            assert_eq!(requested, Some(OwnerTarget::Windows));
        }
    }

    #[tokio::test]
    async fn failed_start_restores_menu_for_retry() -> anyhow::Result<()> {
        let dir = tempdir()?;
        let state = dir.path().join("airplay");
        fs::write(&state, [])?;
        let mut tray = Tray::new();
        for _ in 0..2 {
            tray.click(&state);
            let event = tray.next();
            assert!(matches!(event, Event::Failed(_)));
            tray.control.complete(event);
            assert_eq!(tray.control.menu(), ("Start AirPlay receiver".into(), true));
            tray.switch_input();
        }
        tray.control.shutdown().await;
        Ok(())
    }

    #[test]
    fn menu_tracks_backend_session_and_pending_stop() {
        let mut control = Control {
            phase: Phase::Starting,
            ..Control::default()
        };
        for (state, label) in [
            (SessionState::Ready, "Stop AirPlay receiver"),
            (SessionState::Connected, "Stop AirPlay receiver (connected)"),
            (SessionState::Disconnected, "Stop AirPlay receiver"),
            (SessionState::Connected, "Stop AirPlay receiver (connected)"),
            (SessionState::Video, "Stop AirPlay receiver (video)"),
        ] {
            control.complete(Event::Session(state));
            assert_eq!(control.menu(), (label.into(), true));
        }
        control.phase = Phase::Stopping;
        control.complete(Event::Session(SessionState::Disconnected));
        assert_eq!(control.menu(), ("Stopping AirPlay receiver…".into(), false));
        control.complete(Event::Stopped);
        assert_eq!(control.menu(), ("Start AirPlay receiver".into(), true));
    }

    #[tokio::test]
    #[ignore = "requires an installed UxPlay, working GStreamer sinks and local multicast"]
    async fn tray_receiver_lifecycle() -> anyhow::Result<()> {
        let dir = tempdir()?;
        let mut tray = Tray::new();
        for stop_from_menu in [true, false] {
            tray.click(dir.path());
            let event = tray.next();
            assert!(
                matches!(event, Event::Session(SessionState::Ready)),
                "{event:?}"
            );
            tray.control.complete(event);
            tray.switch_input();
            if stop_from_menu {
                tray.click(dir.path());
                let event = tray.next();
                assert!(matches!(event, Event::Stopped), "{event:?}");
                tray.control.complete(event);
            }
        }
        tokio::time::timeout(Duration::from_secs(20), tray.control.shutdown()).await?;
        Ok(())
    }
}
