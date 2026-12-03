//! GPUI owns the Mac application loop. Tray and touch callbacks only enqueue events.

use std::path::PathBuf;

use crossglide_agent::touch::{self, Hint, InputOwner, OwnerTarget};
use gpui::{
    App, Application, Bounds, FontWeight, Global, SharedString, TitlebarOptions, Window,
    WindowAppearance, WindowBounds, WindowHandle, WindowOptions, div, prelude::*, px, rgb, size,
};
use objc2::MainThreadMarker;
use objc2_app_kit::{
    NSAccessibility, NSAccessibilityStaticTextRole, NSApplication, NSApplicationActivationPolicy,
    NSView,
};
use objc2_foundation::NSString;
use raw_window_handle::{HasWindowHandle, RawWindowHandle};
use tokio::sync::{mpsc, watch};
use tokio::task::JoinHandle;
use tray_icon::menu::{Menu, MenuEvent, MenuItem};

use super::{Agent, REFRESH, Tray, View, airplay, hint::HintWindow, update, view};

use super::panel::{
    InputState, PanelStatus, PanelWindows, action_label, activate_or_open_panel, refresh_panel,
};

pub(super) struct InputMenu {
    owner: MenuItem,
    windows: MenuItem,
    mac: MenuItem,
}

impl InputMenu {
    pub(super) fn append(menu: &Menu) -> anyhow::Result<Self> {
        let owner = MenuItem::new(InputState::Disconnected.label(), false, None);
        let windows = MenuItem::new(action_label(OwnerTarget::Windows), false, None);
        let mac = MenuItem::new(action_label(OwnerTarget::Mac), false, None);
        menu.append(&owner)?;
        menu.append(&windows)?;
        menu.append(&mac)?;
        Ok(Self {
            owner,
            windows,
            mac,
        })
    }

    fn show(&self, status: &PanelStatus) {
        self.owner.set_text(status.input.label());
        self.windows
            .set_enabled(status.action() == Some(OwnerTarget::Windows));
        self.mac
            .set_enabled(status.action() == Some(OwnerTarget::Mac));
    }

    fn target(&self, event: &MenuEvent) -> Option<OwnerTarget> {
        if event.id == *self.windows.id() {
            Some(OwnerTarget::Windows)
        } else if event.id == *self.mac.id() {
            Some(OwnerTarget::Mac)
        } else {
            None
        }
    }
}

pub(super) struct ConnectionPanel(PanelStatus);

impl ConnectionPanel {
    fn new(status: PanelStatus, window: &Window) -> Self {
        // GPUI paints text into a Metal layer. Expose the status to VoiceOver.
        if let Ok(handle) = HasWindowHandle::window_handle(window)
            && let RawWindowHandle::AppKit(handle) = handle.as_raw()
        {
            // The window handle borrows GPUI’s live NSView on the AppKit main thread.
            let native = unsafe { handle.ns_view.cast::<NSView>().as_ref() };
            native.setAccessibilityElement(true);
            native.setAccessibilityRole(Some(unsafe { NSAccessibilityStaticTextRole }));
            let peers = if status.peers.is_empty() {
                "No LAN devices found".to_owned()
            } else {
                status
                    .peers
                    .iter()
                    .map(|peer| peer.label.as_str())
                    .collect::<Vec<_>>()
                    .join(". ")
            };
            native.setAccessibilityLabel(Some(&NSString::from_str(&format!(
                "{}. {}. {}. {}",
                status.headline,
                status.detail,
                status.input.label(),
                peers
            ))));
        }
        Self(status)
    }
}

impl Render for ConnectionPanel {
    fn render(&mut self, window: &mut Window, _: &mut Context<Self>) -> impl IntoElement {
        let (background, headline, detail) = match window.appearance() {
            WindowAppearance::Light | WindowAppearance::VibrantLight => {
                (0xf8f9fa, 0x202429, 0x49515a)
            }
            WindowAppearance::Dark | WindowAppearance::VibrantDark => {
                (0x222529, 0xf4f5f6, 0xc3cad1)
            }
        };
        div()
            .id("connection-status")
            .overflow_y_scroll()
            .size_full()
            .bg(rgb(background))
            .p_5()
            .child(
                div()
                    .text_lg()
                    .font_weight(FontWeight::SEMIBOLD)
                    .text_color(rgb(headline))
                    .child(self.0.headline.clone()),
            )
            .child(
                div()
                    .mt_2()
                    .text_sm()
                    .text_color(rgb(detail))
                    .child(self.0.detail.clone()),
            )
            .child(
                div()
                    .mt_2()
                    .text_color(rgb(headline))
                    .child(self.0.input.label()),
            )
            .when_some(self.0.action(), |panel, target| {
                panel.child(
                    div()
                        .id("change-input-owner")
                        .mt_2()
                        .px_3()
                        .py_1()
                        .bg(rgb(headline))
                        .text_color(rgb(background))
                        .rounded_md()
                        .cursor_pointer()
                        .child(action_label(target))
                        .on_click(move |_, _, cx| {
                            // Refresh the panel after GPUI returns this window to the app.
                            cx.defer(move |cx| {
                                cx.update_global::<MacTray, _>(|tray, cx| tray.request(target, cx))
                            });
                        }),
                )
            })
            .when(self.0.pending, |panel| {
                panel.child(
                    div()
                        .mt_2()
                        .text_color(rgb(detail))
                        .child("Switching input…"),
                )
            })
            .child(
                div()
                    .mt_3()
                    .flex()
                    .items_center()
                    .justify_between()
                    .child(
                        div()
                            .font_weight(FontWeight::SEMIBOLD)
                            .text_color(rgb(headline))
                            .child("LAN devices"),
                    )
                    .child(
                        div()
                            .id("refresh-lan-devices")
                            .px_3()
                            .py_1()
                            .rounded_md()
                            .bg(rgb(headline))
                            .text_color(rgb(background))
                            .cursor_pointer()
                            .child("Refresh")
                            .on_click(|_, _, cx| {
                                cx.global_mut::<MacTray>().agent.refresh_peers();
                            }),
                    ),
            )
            .when(self.0.peers.is_empty(), |panel| {
                panel.child(
                    div()
                        .mt_2()
                        .text_color(rgb(detail))
                        .child("No LAN devices found"),
                )
            })
            .children(self.0.peers.iter().map(|peer| {
                let identity = peer.identity;
                div()
                    .id(SharedString::from(identity.to_string()))
                    .mt_2()
                    .px_3()
                    .py_1()
                    .rounded_md()
                    .text_sm()
                    .text_color(rgb(detail))
                    .child(peer.label.clone())
                    .when(peer.selectable, |row| {
                        row.bg(rgb(headline))
                            .text_color(rgb(background))
                            .cursor_pointer()
                            .on_click(move |_, _, cx| {
                                cx.defer(move |cx| {
                                    cx.update_global::<MacTray, _>(|tray, cx| {
                                        tray.agent.select_peer(identity, &tray.dir);
                                        tray.refresh(cx);
                                    })
                                });
                            })
                    })
            }))
    }
}

impl PanelWindows for App {
    type Handle = WindowHandle<ConnectionPanel>;

    fn activate_panel(&mut self, panel: Self::Handle) -> bool {
        panel
            .update(self, |_, window, _| window.activate_window())
            .is_ok()
    }

    fn open(&mut self, status: &PanelStatus) -> Option<Self::Handle> {
        let bounds = Bounds::centered(None, size(px(460.), px(360.)), self);
        let options = WindowOptions {
            window_bounds: Some(WindowBounds::Windowed(bounds)),
            window_min_size: Some(size(px(300.), px(120.))),
            titlebar: Some(TitlebarOptions {
                title: Some("Crossglide Connection".into()),
                ..Default::default()
            }),
            is_minimizable: false,
            ..Default::default()
        };
        match self.open_window(options, |window, cx| {
            cx.new(|_| ConnectionPanel::new(status.clone(), window))
        }) {
            Ok(panel) => Some(panel),
            Err(error) => {
                tracing::warn!("can't open the connection panel: {error:#}");
                None
            }
        }
    }

    fn show_status(&mut self, panel: Self::Handle, status: &PanelStatus) -> bool {
        panel
            .update(self, |panel, window, cx| {
                *panel = ConnectionPanel::new(status.clone(), window);
                cx.notify();
            })
            .is_ok()
    }
}

struct MacTray {
    agent: Agent,
    tray: Tray,
    airplay: airplay::Control,
    updates: update::Coordinator,
    events: mpsc::UnboundedSender<Event>,
    dir: PathBuf,
    ready_file: Option<PathBuf>,
    owner: watch::Receiver<InputOwner>,
    request_task: Option<JoinHandle<()>>,
    shown: Option<PanelStatus>,
    hint: HintWindow,
    panel: Option<WindowHandle<ConnectionPanel>>,
}

impl Global for MacTray {}

impl MacTray {
    fn snapshot(&self) -> (View, PanelStatus) {
        let mut status = self.agent.status();
        status.peer = status.peer.filter(|p| p.conn.close_reason().is_none());
        let peer = status.peer.as_ref();
        let available = self
            .agent
            .settings
            .as_ref()
            .is_ok_and(|s| s.touch.is_some())
            && peer.is_some_and(|p| p.hello.features.iter().any(|f| f == touch::FEATURE));
        let input = InputState::confirmed(peer.is_some(), available, *self.owner.borrow());
        let connection = view(&self.agent, status);
        let panel = PanelStatus {
            headline: connection.headline.clone(),
            detail: connection.detail.clone(),
            input,
            peers: self.agent.peer_rows(),
            pending: self
                .request_task
                .as_ref()
                .is_some_and(|task| !task.is_finished()),
        };
        (connection, panel)
    }

    fn refresh(&mut self, cx: &mut App) {
        if self.updates.exit_requested() {
            tracing::info!("quitting to apply the staged update");
            cx.quit();
            return;
        }
        self.tray.show_updates(&self.updates);
        self.agent.check();
        let (connection, panel) = self.snapshot();
        self.tray.show(connection);
        if self.shown.as_ref() != Some(&panel) {
            self.tray.input.show(&panel);
            refresh_panel(&mut self.panel, &panel, cx);
            self.shown = Some(panel);
        }

        if let Some(path) = &self.ready_file {
            if self.agent.preview_start_failed() {
                tracing::error!("the preview agent failed to start");
                std::process::exit(1);
            }
            if self.agent.status().started {
                if let Err(error) = std::fs::File::create_new(path) {
                    tracing::error!("could not acknowledge preview startup: {error}");
                    self.agent.stop();
                    std::process::exit(1);
                }
                self.ready_file = None;
            }
        }
    }

    fn open_panel(&mut self, cx: &mut App) {
        cx.activate(true);
        // refresh() runs before the tray starts receiving menu events.
        let status = self.shown.as_ref().expect("tray has an initial status");
        activate_or_open_panel(&mut self.panel, status, cx);
    }

    fn request(&mut self, target: OwnerTarget, cx: &mut App) {
        // Recheck the confirmed owner in case an edge or hotkey beat the click.
        let (_, panel) = self.snapshot();
        panel.request(target, |target| {
            self.request_task = Some(self.agent.runtime.spawn(async move {
                if let Err(error) = touch::request_owner(target).await {
                    tracing::warn!("input switch failed: {error:#}");
                }
            }));
        });
        self.refresh(cx);
    }

    fn menu(&mut self, menu: MenuEvent, cx: &mut App) {
        if menu.id == *self.tray.panel.id() {
            self.open_panel(cx);
        } else if menu.id == *self.tray.airplay.id() {
            let events = self.events.clone();
            self.airplay
                .toggle(self.dir.join("airplay"), false, move |event| {
                    let _ = events.send(Event::AirPlay(event));
                });
            self.tray.show_airplay(&self.airplay);
        } else if let Some(target) = self.tray.input.target(&menu) {
            self.request(target, cx);
        } else if menu.id == *self.tray.quit.id() {
            cx.quit();
        } else {
            self.tray.update_action(&menu, &self.updates);
            self.tray.action(&menu, &mut self.agent, &self.dir);
            self.refresh(cx);
        }
    }
}

enum Event {
    Menu(MenuEvent),
    Hint(Option<Hint>),
    AirPlay(airplay::Event),
}

pub(super) fn run(mut agent: Agent, dir: PathBuf) {
    Application::new().run(move |cx| {
        let main = MainThreadMarker::new().expect("GPUI starts on the main thread");
        NSApplication::sharedApplication(main)
            .setActivationPolicy(NSApplicationActivationPolicy::Accessory);

        let tray = match Tray::new(agent.audio) {
            Ok(tray) => tray,
            Err(error) => {
                tracing::error!("can't create the tray icon: {error:#}");
                cx.quit();
                return;
            }
        };
        let (sender, mut events) = mpsc::unbounded_channel();
        let menu_sender = sender.clone();
        MenuEvent::set_event_handler(Some(move |menu| {
            let _ = menu_sender.send(Event::Menu(menu));
        }));
        let tray_events = sender.clone();
        touch::on_hint(move |hint| {
            let _ = sender.send(Event::Hint(hint));
        });

        agent.start();
        let airplay = airplay::Control::default();
        let updates = update::start(airplay.activity.clone(), &dir);
        let mut state = MacTray {
            agent,
            tray,
            events: tray_events,
            airplay,
            updates,
            dir,
            ready_file: std::env::var_os("CROSSGLIDE_PREVIEW_READY").map(PathBuf::from),
            owner: touch::subscribe_owner(),
            request_task: None,
            shown: None,
            hint: HintWindow::default(),
            panel: None,
        };
        state.refresh(cx);
        cx.set_global(state);
        cx.on_app_quit(|cx| {
            tracing::info!("quitting");
            let state = cx.global_mut::<MacTray>();
            state.agent.stop();
            state.airplay.shutdown()
        })
        .detach();

        cx.spawn(async move |cx| {
            while let Some(event) = events.recv().await {
                if cx
                    .update_global::<MacTray, _>(|state, cx| match event {
                        Event::Menu(menu) => state.menu(menu, cx),
                        Event::AirPlay(event) => {
                            state.airplay.complete(event);
                            state.tray.show_airplay(&state.airplay);
                        }
                        Event::Hint(hint) => state.hint.set(hint),
                    })
                    .is_err()
                {
                    break;
                }
            }
        })
        .detach();
        cx.spawn(async move |cx| {
            loop {
                cx.background_executor().timer(REFRESH).await;
                if cx.update_global::<MacTray, _>(MacTray::refresh).is_err() {
                    break;
                }
            }
        })
        .detach();
    });
}
