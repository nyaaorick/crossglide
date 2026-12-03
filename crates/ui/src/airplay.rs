//! The tray sends requests here. Bonjour futures stay on the receiver thread.
use crossglide_airplay::Receiver;
use std::net::SocketAddr;
use std::path::{Path, PathBuf};
use std::thread;
use tokio::runtime::Builder;
use tokio::sync::{mpsc, oneshot};

#[derive(Debug)]
pub(super) enum Event {
    Started(u16),
    Accepted(SocketAddr),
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
    Listening,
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
    pub(super) fn menu(&self) -> (&'static str, bool) {
        match self.phase {
            Phase::Off => ("Start AirPlay receiver", true),
            Phase::Starting => ("Starting AirPlay receiver…", false),
            Phase::Listening => ("Stop AirPlay receiver", true),
            Phase::Stopping => ("Stopping AirPlay receiver…", false),
        }
    }

    pub(super) fn toggle(&mut self, dir: PathBuf, post: impl Fn(Event) + Send + 'static) {
        let (request, pending) = match self.phase {
            Phase::Off => (Request::Start, Phase::Starting),
            Phase::Listening => (Request::Stop, Phase::Stopping),
            Phase::Starting | Phase::Stopping => return,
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
            Event::Started(port) => {
                self.phase = Phase::Listening;
                tracing::info!("AirPlay receiver listening on TCP {port}");
            }
            Event::Accepted(peer) => tracing::info!("AirPlay receiver accepted {peer}"),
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
                        let mut receiver = Receiver::default();
                        while let Some(request) = incoming.recv().await {
                            if matches!(request, Request::Stop) {
                                continue;
                            }
                            let result = run(&mut receiver, &dir, &mut incoming, &post).await;
                            let cleanup = receiver.stop();
                            post(match result.and(cleanup) {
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
    receiver: &mut Receiver,
    dir: &Path,
    incoming: &mut mpsc::UnboundedReceiver<Request>,
    post: &impl Fn(Event),
) -> anyhow::Result<()> {
    let port = tokio::select! {
        biased;
        _ = incoming.recv() => return Ok(()),
        result = receiver.start(dir) => result?,
    };
    post(Event::Started(port));
    loop {
        tokio::select! {
            biased;
            _ = incoming.recv() => return Ok(()),
            connection = receiver.accept() => {
                let (_stream, peer) = connection?;
                post(Event::Accepted(peer));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::panel::{InputState, PanelStatus};
    use crossglide_agent::touch::OwnerTarget;
    use std::fs;
    use std::net::{Ipv4Addr, TcpStream};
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

        fn fail_start(&mut self, dir: &Path) -> anyhow::Result<()> {
            fs::write(dir.join("device-id"), [])?;
            self.click(dir);
            assert_eq!(self.control.menu(), ("Starting AirPlay receiver…", false));
            let event = self.next();
            assert!(
                matches!(&event, Event::Failed(error) if error.contains("invalid device ID length"))
            );
            self.control.complete(event);
            assert_eq!(self.control.menu(), ("Start AirPlay receiver", true));
            fs::File::open(dir.join("receiver.lock"))?.try_lock()?;
            fs::remove_file(dir.join("device-id"))?;
            Ok(())
        }
    }

    #[test]
    fn failed_start_restores_menu_and_releases_lock() -> anyhow::Result<()> {
        let dir = tempdir()?;
        let mut tray = Tray::new();
        tray.fail_start(dir.path())?;
        tray.fail_start(dir.path())
    }

    fn rebind(port: u16) -> std::io::Result<()> {
        let socket = tokio::net::TcpSocket::new_v4()?;
        socket.set_reuseaddr(true)?;
        socket.bind((Ipv4Addr::UNSPECIFIED, port).into())?;
        socket.listen(1)?;
        Ok(())
    }

    #[tokio::test]
    #[ignore = "requires local multicast"]
    async fn tray_receiver_lifecycle() -> anyhow::Result<()> {
        let dir = tempdir()?;
        let state = dir.path().join("airplay");
        let mut tray = Tray::new();
        assert_eq!(tray.control.menu(), ("Start AirPlay receiver", true));
        assert!(!state.exists());
        fs::create_dir(&state)?;
        tray.fail_start(&state)?;
        tray.switch_input();
        tray.click(&state);
        let event = tray.next();
        let Event::Started(port) = event else {
            panic!("{event:?}")
        };
        tray.control.complete(event);
        assert_eq!(tray.control.menu(), ("Stop AirPlay receiver", true));
        tray.switch_input();
        let client = TcpStream::connect((Ipv4Addr::LOCALHOST, port))?;
        let peer = client.local_addr()?;
        drop(client);
        let event = tray.next();
        assert!(matches!(event, Event::Accepted(address) if address == peer));
        tray.control.complete(event);
        tray.click(&state);
        assert_eq!(tray.control.menu(), ("Stopping AirPlay receiver…", false));
        let event = tray.next();
        assert!(matches!(event, Event::Stopped));
        tray.control.complete(event);
        assert_eq!(tray.control.menu(), ("Start AirPlay receiver", true));
        rebind(port)?;
        // Quit with another accept outstanding.
        tray.click(&state);
        let event = tray.next();
        let Event::Started(port) = event else {
            panic!("{event:?}")
        };
        tray.control.complete(event);
        tokio::time::timeout(Duration::from_secs(20), tray.control.shutdown()).await?;
        rebind(port)?;
        Ok(())
    }
}
