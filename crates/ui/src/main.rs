//! `crossglide`: the tray app. It runs the agent and shows how it's doing in the Windows
//! notification area (or the Mac's menu bar), with a few controls. The log goes to `agent.log`
//! in the config folder, as with `crossglide-agent`.

// No console window in release builds on Windows.
#![cfg_attr(all(windows, not(debug_assertions)), windows_subsystem = "windows")]

mod airplay;
mod autostart;
mod driver;
#[cfg(target_os = "macos")]
mod hint;
#[cfg(target_os = "macos")]
mod macos;
#[cfg(any(target_os = "macos", test))]
mod panel;
mod peers;
mod update;

use std::fs::{self, File, TryLockError};
use std::path::Path;
use std::process::Command;
use std::time::Duration;

use anyhow::Result;
use crossglide_agent::app::{self, LOG_FILE};
use crossglide_agent::audio::AudioStatus;
use crossglide_agent::config;
use crossglide_agent::identity::Identity;
use crossglide_agent::link::{self, Mode, Settings, Status};
use crossglide_audio::device::Source;
use tokio::runtime::Runtime;
use tokio::sync::watch;
use tokio::task::JoinHandle;
use tokio_util::sync::CancellationToken;
use tracing::{error, info, warn};
use tray_icon::menu::{CheckMenuItem, Menu, MenuEvent, MenuItem, PredefinedMenuItem};
use tray_icon::{Icon, TrayIcon, TrayIconBuilder};

/// How often the tray reads the agent's state.
const REFRESH: Duration = Duration::from_millis(500);
/// Held while the tray app runs, in the config folder, so only one runs per user.
const LOCK_FILE: &str = "crossglide.lock";
/// Longest status line shown in the menu.
const LINE: usize = 90;

fn main() {
    let mut args = std::env::args_os().skip(1);
    let command = args.next();
    #[cfg(windows)]
    if command.as_deref() == Some(std::ffi::OsStr::new("update")) {
        let code = update::windows::run(args).unwrap_or_else(|error| {
            eprintln!("installed update failed: {error:#}");
            1
        });
        std::process::exit(code);
    }
    if command.as_deref() == Some(std::ffi::OsStr::new("airplay")) {
        if let Err(error) = crossglide_airplay::run_command("crossglide airplay", args) {
            eprintln!("error: {error:#}");
            std::process::exit(1);
        }
        return;
    }
    // The elevated copy the tray starts to install the touchpad driver: no tray, no lock.
    if std::env::args().any(|arg| arg == driver::FLAG) {
        std::process::exit(driver::run_elevated());
    }
    let dir = match config::default_dir() {
        Ok(dir) => dir,
        Err(e) => return eprintln!("error: {e:#}"),
    };
    // A second copy would fight the first one for the connection.
    let _lock = match lock(&dir) {
        Ok(Some(lock)) => lock,
        Ok(None) => return eprintln!("crossglide is already running"),
        Err(e) => return eprintln!("error: can't lock {}: {e:#}", dir.display()),
    };
    if let Err(e) = app::start_logging(Some(&dir.join(LOG_FILE))) {
        eprintln!("error: {e:#}");
    }
    // Without a console, a panic would vanish; put it in the log.
    let default_hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |panic| {
        error!("crossglide crashed: {panic}");
        default_hook(panic);
    }));
    info!(executable = ?std::env::current_exe().ok(), "tray app started");
    // So login starts this build from now on, not an older one.
    if let Err(e) = autostart::refresh() {
        warn!("can't update Start at login: {e:#}");
    }
    #[cfg(target_os = "macos")]
    macos::run(Agent::new(&dir), dir);
    #[cfg(not(target_os = "macos"))]
    {
        let ready_file = if command.as_deref() == Some(std::ffi::OsStr::new("--preview-ready-file"))
        {
            args.next().map(std::path::PathBuf::from)
        } else {
            None
        };
        run(Agent::new(&dir), dir, ready_file);
    }
}

fn lock(dir: &Path) -> Result<Option<File>> {
    fs::create_dir_all(dir)?;
    let file = File::create(dir.join(LOCK_FILE))?;
    match file.try_lock() {
        Ok(()) => Ok(Some(file)),
        Err(TryLockError::WouldBlock) => Ok(None),
        Err(TryLockError::Error(e)) => Err(e.into()),
    }
}

/// The agent, running on a tokio runtime beside the tray's event loop.
struct Agent {
    runtime: Runtime,
    /// The settings from `agent.toml`, or why they couldn't be read.
    settings: Result<Settings, String>,
    audio: bool,
    running: Option<Running>,
    peer_notice: Option<(std::time::Instant, String)>,
    /// Why the agent stopped by itself, if it did.
    exited: Option<String>,
}

struct Running {
    stop: CancellationToken,
    task: JoinHandle<Result<()>>,
    status: watch::Receiver<Status>,
    refresh: Option<JoinHandle<()>>,
}

impl Agent {
    fn new(dir: &Path) -> Self {
        let runtime = tokio::runtime::Builder::new_multi_thread()
            .enable_all()
            .build()
            .expect("can start the async runtime");
        let settings = Identity::load_or_create(dir)
            .and_then(|identity| app::load_settings(dir, identity, Some(Source::Loopback)))
            .map_err(|e| {
                warn!("{e:#}");
                format!("{e:#}")
            });
        Self {
            runtime,
            settings,
            audio: true,
            running: None,
            peer_notice: None,
            exited: None,
        }
    }

    fn start(&mut self) {
        let Ok(settings) = &self.settings else { return };
        let mut settings = settings.clone();
        settings.audio = self.audio.then_some(Source::Loopback);
        let (sender, status) = watch::channel(Status::default());
        let stop = CancellationToken::new();
        let task = self
            .runtime
            .spawn(link::run(settings, sender, stop.clone()));
        self.running = Some(Running {
            stop,
            task,
            status,
            refresh: None,
        });
        self.exited = None;
    }

    fn preview_start_failed(&self) -> bool {
        self.exited.is_some() || !self.settings.as_ref().is_ok_and(|s| s.peer.is_some())
    }

    /// Stops the agent, giving it a moment to tell the other machine.
    fn stop(&mut self) {
        if let Some(running) = self.running.take() {
            running.stop.cancel();
            // The timer has to be made inside the runtime.
            let _ = self.runtime.block_on(async {
                tokio::time::timeout(Duration::from_secs(3), running.task).await
            });
        }
    }

    /// Notices the agent stopping by itself (its port taken, say).
    fn check(&mut self) {
        if !self.running.as_ref().is_some_and(|r| r.task.is_finished()) {
            return;
        }
        let running = self.running.take().expect("checked above");
        let why = match self.runtime.block_on(running.task) {
            Ok(Ok(())) => "the agent stopped".to_string(),
            Ok(Err(e)) => format!("{e:#}"),
            Err(e) => format!("the agent crashed: {e}"),
        };
        error!("{why}");
        self.exited = Some(why);
    }

    fn status(&self) -> Status {
        self.running
            .as_ref()
            .map(|r| r.status.borrow().clone())
            .unwrap_or_default()
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Color {
    Green,
    Amber,
    Red,
    Grey,
}

/// What the tray shows.
#[derive(Clone, Debug, PartialEq)]
struct View {
    color: Color,
    headline: String,
    detail: String,
}

fn view(agent: &Agent, status: Status) -> View {
    let mut view = connection_view(agent, status);
    if let Some((until, message)) = &agent.peer_notice
        && *until > std::time::Instant::now()
    {
        view.detail.clone_from(message);
    } else if agent
        .running
        .as_ref()
        .and_then(|r| r.refresh.as_ref())
        .is_some_and(|task| !task.is_finished())
    {
        view.detail = "Refreshing LAN devices…".into();
    }
    view
}

fn connection_view(agent: &Agent, status: Status) -> View {
    let settings = match &agent.settings {
        Ok(settings) => settings,
        Err(e) => {
            return View {
                color: Color::Amber,
                headline: "Setup needed: see the config folder".into(),
                detail: e.clone(),
            };
        }
    };
    if let Some(why) = &agent.exited {
        return View {
            color: Color::Red,
            headline: "Stopped; quit and start again".into(),
            detail: why.clone(),
        };
    }
    if settings.peer.is_none() {
        return View {
            color: Color::Amber,
            headline: "Setup needed: see the config folder".into(),
            detail: "Set peer_fingerprint in agent.toml and restart Crossglide".into(),
        };
    }
    let Some(peer) = &status.peer else {
        let headline = match &settings.mode {
            Mode::Listen(_) => "Waiting for the PC to connect".to_string(),
            Mode::Connect {
                server: Some(host), ..
            } => format!("Connecting to {host}"),
            Mode::Connect { server: None, .. } => "Looking for the Mac".to_string(),
        };
        return View {
            color: if status.problem.is_some() {
                Color::Amber
            } else {
                Color::Grey
            },
            headline,
            detail: status.problem.unwrap_or_else(|| "Not connected yet".into()),
        };
    };
    let (color, detail) = match &peer.audio {
        AudioStatus::Off if agent.audio => (Color::Green, "Audio isn't available".into()),
        AudioStatus::Off => (Color::Green, "Audio is off".into()),
        AudioStatus::Waiting => (Color::Green, "Audio is starting".into()),
        AudioStatus::Sending { device } => (Color::Green, format!("Sending audio from {device}")),
        AudioStatus::Playing {
            device,
            latency_ms: Some(ms),
        } => (
            Color::Green,
            format!("Playing on {device}, {ms:.0} ms behind"),
        ),
        AudioStatus::Playing { device, .. } => (Color::Green, format!("Playing on {device}")),
        AudioStatus::Failed(why) => (Color::Amber, format!("Audio: {why}")),
    };
    View {
        color,
        headline: format!("Connected to {}", peer.hello.host),
        detail,
    }
}

/// `text`, cut to `max` characters.
fn short(text: &str, max: usize) -> String {
    if text.chars().count() <= max {
        text.to_string()
    } else {
        let cut: String = text.chars().take(max - 1).collect();
        format!("{cut}…")
    }
}

/// A filled circle in `color`, for the tray.
fn icon(color: Color) -> Icon {
    const SIZE: u32 = 32;
    let (r, g, b) = match color {
        Color::Green => (0x2e, 0xb8, 0x5c),
        Color::Amber => (0xf0, 0xa2, 0x02),
        Color::Red => (0xd9, 0x30, 0x25),
        Color::Grey => (0x8a, 0x8a, 0x8a),
    };
    let centre = (SIZE as f32 - 1.0) / 2.0;
    let radius = SIZE as f32 / 2.0 - 3.0;
    let mut rgba = Vec::with_capacity((SIZE * SIZE * 4) as usize);
    for y in 0..SIZE {
        for x in 0..SIZE {
            let distance = ((x as f32 - centre).powi(2) + (y as f32 - centre).powi(2)).sqrt();
            // One pixel of soft edge.
            let alpha = (radius + 0.5 - distance).clamp(0.0, 1.0);
            rgba.extend_from_slice(&[r, g, b, (alpha * 255.0) as u8]);
        }
    }
    Icon::from_rgba(rgba, SIZE, SIZE).expect("valid icon")
}

#[cfg(not(target_os = "macos"))]
struct PeerMenu {
    submenu: tray_icon::menu::Submenu,
    rows: Option<Vec<peers::PeerRow>>,
}

#[cfg(not(target_os = "macos"))]
impl PeerMenu {
    const REFRESH_ID: &str = "refresh-lan-peers";

    fn append(menu: &Menu) -> Result<Self> {
        let submenu = tray_icon::menu::Submenu::new("LAN devices", true);
        submenu.append(&MenuItem::with_id(
            Self::REFRESH_ID,
            "Refresh LAN devices",
            true,
            None,
        ))?;
        submenu.append(&MenuItem::new("No available LAN devices", false, None))?;
        menu.append(&submenu)?;
        Ok(Self {
            submenu,
            rows: Some(Vec::new()),
        })
    }

    fn show(&mut self, rows: Vec<peers::PeerRow>) -> Result<()> {
        if self.rows.as_ref() == Some(&rows) {
            return Ok(());
        }
        // Retry a partial native menu update on the next tick.
        self.rows = None;
        // The refresh command always occupies the first position.
        while self.submenu.remove_at(1).is_some() {}
        if rows.is_empty() {
            self.submenu
                .append(&MenuItem::new("No available LAN devices", false, None))?;
        }
        for row in &rows {
            self.submenu.append(&MenuItem::with_id(
                format!("lan-peer-{}", row.identity),
                row.label.replace('&', "&&"),
                row.selectable,
                None,
            ))?;
        }
        self.rows = Some(rows);
        Ok(())
    }

    fn selection(
        id: &str,
        rows: &[peers::PeerRow],
    ) -> Option<crossglide_agent::identity::Fingerprint> {
        let identity = id.strip_prefix("lan-peer-")?.parse().ok()?;
        rows.iter()
            .find(|row| row.identity == identity && row.selectable)
            .map(|row| row.identity)
    }

    fn action(&self, event: &MenuEvent, agent: &mut Agent, dir: &Path) {
        if event.id == Self::REFRESH_ID {
            agent.refresh_peers();
        } else if let Some(identity) =
            Self::selection(event.id.as_ref(), self.rows.as_deref().unwrap_or_default())
        {
            agent.select_peer(identity, dir);
        }
    }
}

struct Tray {
    icon: TrayIcon,
    launch_label: &'static str,
    headline: MenuItem,
    detail: MenuItem,
    audio: CheckMenuItem,
    open_log: MenuItem,
    open_config: MenuItem,
    login: CheckMenuItem,
    version: MenuItem,
    automatic_updates: CheckMenuItem,
    check_now: MenuItem,
    update_view: Option<(bool, bool, &'static str)>,
    #[cfg(not(target_os = "macos"))]
    driver: MenuItem,
    #[cfg(not(target_os = "macos"))]
    peers: PeerMenu,
    #[cfg(target_os = "macos")]
    panel: MenuItem,
    airplay: MenuItem,
    #[cfg(not(target_os = "macos"))]
    fullscreen: CheckMenuItem,
    #[cfg(target_os = "macos")]
    input: macos::InputMenu,
    quit: MenuItem,
    shown: Option<View>,
}

/// The driver item's text: the Mac's is greyed out, the way "Start at login" is where it isn't
/// supported.
const DRIVER_ITEM: &str = if driver::supported() {
    "Install touchpad driver…"
} else {
    "Install touchpad driver (Windows only)"
};

impl Tray {
    fn new(audio: bool) -> Result<Self> {
        let headline = MenuItem::new("Starting…", false, None);
        let detail = MenuItem::new("", false, None);
        let audio = CheckMenuItem::new("Audio", true, audio, None);
        let open_log = MenuItem::new("Open log", true, None);
        let open_config = MenuItem::new("Open config folder", true, None);
        let login = CheckMenuItem::new(
            "Start at login",
            autostart::supported(),
            autostart::enabled(),
            None,
        );
        let driver = MenuItem::new(DRIVER_ITEM, driver::supported(), None);
        let quit = MenuItem::new("Quit Crossglide", true, None);
        let menu = Menu::new();
        #[cfg(windows)]
        menu.append(&MenuItem::new(autostart::launch_label(), false, None))?;
        menu.append(&headline)?;
        menu.append(&detail)?;
        menu.append(&PredefinedMenuItem::separator())?;
        #[cfg(target_os = "macos")]
        let panel = MenuItem::new("Open connection panel", true, None);
        #[cfg(target_os = "macos")]
        menu.append(&panel)?;
        let airplay = {
            let (label, enabled) = airplay::Control::default().menu();
            let item = MenuItem::new(label, enabled, None);
            menu.append(&item)?;
            item
        };
        #[cfg(target_os = "macos")]
        let input = macos::InputMenu::append(&menu)?;
        #[cfg(not(target_os = "macos"))]
        let fullscreen = CheckMenuItem::new("Fullscreen mirroring", true, false, None);
        #[cfg(not(target_os = "macos"))]
        menu.append(&fullscreen)?;
        #[cfg(not(target_os = "macos"))]
        let peers = PeerMenu::append(&menu)?;
        menu.append(&audio)?;
        menu.append(&open_log)?;
        menu.append(&open_config)?;
        menu.append(&login)?;
        menu.append(&driver)?;
        menu.append(&PredefinedMenuItem::separator())?;
        let version = MenuItem::new(
            concat!("Crossglide ", env!("CARGO_PKG_VERSION")),
            false,
            None,
        );
        let automatic_updates = CheckMenuItem::new("Automatic updates", false, false, None);
        let check_now = MenuItem::new("Check Now", false, None);
        menu.append(&version)?;
        menu.append(&automatic_updates)?;
        menu.append(&check_now)?;
        menu.append(&PredefinedMenuItem::separator())?;
        menu.append(&quit)?;
        #[cfg(target_os = "macos")]
        let launch_label = autostart::launch_label();
        #[cfg(not(target_os = "macos"))]
        let launch_label = "Crossglide";
        let icon = TrayIconBuilder::new()
            .with_menu(Box::new(menu))
            .with_tooltip(launch_label)
            .with_icon(icon(Color::Grey))
            .build()?;
        Ok(Self {
            icon,
            launch_label,
            headline,
            detail,
            audio,
            open_log,
            open_config,
            login,
            version,
            automatic_updates,
            check_now,
            update_view: None,
            #[cfg(not(target_os = "macos"))]
            driver,
            #[cfg(not(target_os = "macos"))]
            peers,
            #[cfg(target_os = "macos")]
            panel,
            airplay,
            #[cfg(not(target_os = "macos"))]
            fullscreen,
            #[cfg(target_os = "macos")]
            input,
            quit,
            shown: None,
        })
    }

    fn show_updates(&mut self, updates: &update::Coordinator) {
        let state = (updates.available(), updates.automatic(), updates.status());
        if self.update_view == Some(state) {
            return;
        }
        self.update_view = Some(state);
        self.automatic_updates.set_enabled(state.0);
        self.automatic_updates.set_checked(state.1);
        self.check_now.set_enabled(state.0);
        self.version.set_text(format!(
            "Crossglide {} · {}",
            env!("CARGO_PKG_VERSION"),
            state.2
        ));
    }

    fn update_action(&self, menu: &MenuEvent, updates: &update::Coordinator) {
        if menu.id == *self.check_now.id() {
            updates.check_now();
        } else if menu.id == *self.automatic_updates.id()
            && let Err(error) = updates.set_automatic(self.automatic_updates.is_checked())
        {
            error!("cannot save automatic update preference: {error:#}");
            self.automatic_updates.set_checked(updates.automatic());
        }
    }

    fn show_airplay(&self, receiver: &airplay::Control) {
        let (label, enabled) = receiver.menu();
        self.airplay.set_text(label);
        self.airplay.set_enabled(enabled);
        #[cfg(not(target_os = "macos"))]
        self.fullscreen.set_enabled(receiver.can_select_mode());
    }

    fn action(&self, menu: &MenuEvent, agent: &mut Agent, dir: &Path) {
        if menu.id == *self.audio.id() {
            agent.audio = self.audio.is_checked();
            info!(
                "audio turned {} in the tray",
                if agent.audio { "on" } else { "off" }
            );
            agent.stop();
            agent.start();
        } else if menu.id == *self.open_log.id() {
            open(&dir.join(LOG_FILE));
        } else if menu.id == *self.open_config.id() {
            open(dir);
        } else if menu.id == *self.login.id() {
            let on = self.login.is_checked();
            match autostart::set(on) {
                Ok(()) => info!("start at login turned {}", if on { "on" } else { "off" }),
                Err(e) => {
                    error!("{e:#}");
                    self.login.set_checked(!on);
                }
            }
        }
    }

    fn show(&mut self, view: View) {
        if self.shown.as_ref() == Some(&view) {
            return;
        }
        if self.shown.as_ref().is_none_or(|s| s.color != view.color) {
            let _ = self.icon.set_icon(Some(icon(view.color)));
        }
        self.headline.set_text(short(&view.headline, LINE));
        self.detail.set_text(short(&view.detail, LINE));
        // Windows cuts tooltips at 127 characters.
        let tooltip = short(
            &format!("{}: {}. {}", self.launch_label, view.headline, view.detail),
            120,
        );
        let _ = self.icon.set_tooltip(Some(tooltip));
        self.shown = Some(view);
    }
}

/// What wakes the event loop from other threads.
#[cfg(not(target_os = "macos"))]
enum UiEvent {
    Menu(MenuEvent),
    AirPlay(airplay::Event),
    /// The touchpad driver install finished, with this text for its menu item.
    Driver(String),
}

#[cfg(not(target_os = "macos"))]
fn run(mut agent: Agent, dir: std::path::PathBuf, mut ready_file: Option<std::path::PathBuf>) -> ! {
    use std::time::Instant;
    use tao::event::{Event, StartCause};
    use tao::event_loop::{ControlFlow, EventLoopBuilder};

    let mut receiver = airplay::Control::default();
    let mut updates: Option<update::Coordinator> = None;
    let mut ready_since = None;
    let event_loop = EventLoopBuilder::<UiEvent>::with_user_event().build();
    let proxy = event_loop.create_proxy();
    let menu_proxy = proxy.clone();
    MenuEvent::set_event_handler(Some(move |event| {
        let _ = menu_proxy.send_event(UiEvent::Menu(event));
    }));
    let mut tray: Option<Tray> = None;
    event_loop.run(move |event, _, control_flow| {
        *control_flow = ControlFlow::WaitUntil(Instant::now() + REFRESH);
        match event {
            // The tray icon can only be made once the event loop runs.
            Event::NewEvents(StartCause::Init) => match Tray::new(agent.audio) {
                Ok(made) => {
                    tray = Some(made);
                    agent.start();
                    #[cfg(all(windows, feature = "msi-update-fixture"))]
                    if ready_file.is_some()
                        && option_env!("CROSSGLIDE_UPDATE_FIXTURE_AGENT_FAILURE") == Some("1")
                    {
                        // Reproduce a tray that survives a failed input agent.
                        agent.stop();
                    }
                }
                Err(e) => {
                    error!("can't create the tray icon: {e:#}");
                    *control_flow = ControlFlow::Exit;
                    return;
                }
            },
            Event::LoopDestroyed => {
                agent.runtime.block_on(receiver.shutdown());
                return;
            }
            Event::UserEvent(UiEvent::AirPlay(event)) => {
                receiver.complete(event);
                if let Some(tray) = &tray {
                    tray.show_airplay(&receiver);
                }
            }
            Event::UserEvent(UiEvent::Driver(text)) => {
                if let Some(tray) = &tray {
                    tray.driver.set_text(text);
                    tray.driver.set_enabled(true);
                }
            }
            Event::UserEvent(UiEvent::Menu(menu)) => {
                let Some(tray) = &tray else { return };
                if menu.id == *tray.driver.id() {
                    // Off until it's over, so a second click can't start a second install.
                    tray.driver.set_enabled(false);
                    info!("installing the touchpad driver");
                    let proxy = proxy.clone();
                    driver::start(move |result| {
                        let text = match result {
                            Ok(()) => "Touchpad driver installed (install again)".to_string(),
                            Err(e) => {
                                error!("touchpad driver: {e:#}");
                                format!("Install touchpad driver… (failed: {e})")
                            }
                        };
                        let _ = proxy.send_event(UiEvent::Driver(short(&text, LINE)));
                    });
                } else if menu.id == *tray.airplay.id() {
                    let Some(state_dir) = crossglide_airplay::default_state_dir() else {
                        error!("cannot locate the AirPlay receiver data directory");
                        return;
                    };
                    let proxy = proxy.clone();
                    receiver.toggle(state_dir, tray.fullscreen.is_checked(), move |event| {
                        let _ = proxy.send_event(UiEvent::AirPlay(event));
                    });
                    tray.show_airplay(&receiver);
                } else if menu.id == *tray.quit.id() {
                    info!("quitting");
                    agent.stop();
                    *control_flow = ControlFlow::Exit;
                    return;
                } else {
                    if menu.id == *tray.audio.id() {
                        ready_since = None;
                    }
                    if let Some(updates) = &updates {
                        tray.update_action(&menu, updates);
                    }
                    tray.peers.action(&menu, &mut agent, &dir);
                    tray.action(&menu, &mut agent, &dir);
                }
            }
            _ => {}
        }
        agent.check();
        if let Some(path) = &ready_file {
            if agent.preview_start_failed() {
                *control_flow = ControlFlow::ExitWithCode(1);
                return;
            }
            if agent.status().started {
                if ready_since.get_or_insert_with(Instant::now).elapsed() >= Duration::from_secs(5)
                {
                    if let Err(e) = File::create_new(path) {
                        error!("cannot report preview startup: {e}");
                        *control_flow = ControlFlow::ExitWithCode(1);
                        return;
                    }
                    ready_file = None;
                }
            } else {
                ready_since = None;
            }
        }
        if let Some(tray) = &mut tray {
            tray.show(view(&agent, agent.status()));
            if let Err(error) = tray.peers.show(agent.peer_rows()) {
                warn!("cannot update the LAN devices menu: {error:#}");
            }
            if ready_file.is_none() {
                let updates =
                    updates.get_or_insert_with(|| update::start(receiver.activity.clone(), &dir));
                tray.show_updates(updates);
                if updates.exit_requested() {
                    info!("quitting to apply the staged update");
                    agent.stop();
                    *control_flow = ControlFlow::Exit;
                }
            }
        }
    })
}

/// Opens a file or folder the way the desktop would.
fn open(path: &Path) {
    let program = if cfg!(windows) {
        "explorer.exe"
    } else if cfg!(target_os = "macos") {
        "open"
    } else {
        "xdg-open"
    };
    if let Err(e) = Command::new(program).arg(path).spawn() {
        warn!("can't open {}: {e}", path.display());
    }
}

#[cfg(all(test, not(target_os = "macos")))]
mod peer_menu_tests {
    use super::{PeerMenu, peers::PeerRow};
    use crossglide_agent::identity::Fingerprint;

    #[test]
    fn queued_tray_click_follows_identity_after_refresh_and_ignores_removed_or_disabled_rows() {
        let identity = Fingerprint::from_bytes([1; 32]);
        let id = format!("lan-peer-{identity}");
        let mut rows = vec![PeerRow {
            identity,
            label: "Mac".into(),
            selectable: true,
        }];
        rows.insert(
            0,
            PeerRow {
                identity: Fingerprint::from_bytes([2; 32]),
                ..rows[0].clone()
            },
        );
        assert_eq!(PeerMenu::selection(&id, &rows), Some(identity));
        assert_eq!(PeerMenu::selection(PeerMenu::REFRESH_ID, &rows), None);
        rows[1].selectable = false;
        assert_eq!(PeerMenu::selection(&id, &rows), None);
        rows.pop();
        assert_eq!(PeerMenu::selection(&id, &rows), None);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn settings_error_can_show_status_before_the_preview_agent_starts() {
        let dir = tempfile::tempdir().unwrap();
        fs::write(dir.path().join(config::FILE), "invalid toml").unwrap();
        let mut agent = Agent::new(dir.path());
        agent.start();
        agent.check();

        let status = agent.status();
        assert!(!status.started);
        assert_eq!(view(&agent, status).color, Color::Amber);
        assert!(agent.preview_start_failed());
    }
}
