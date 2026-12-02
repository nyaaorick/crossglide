//! GPUI owns the Mac application loop. Tray and touch callbacks only enqueue events.

use std::path::PathBuf;

use crossglide_agent::touch::{self, Hint};
use gpui::{
    App, Application, Bounds, FontWeight, Global, TitlebarOptions, Window, WindowAppearance,
    WindowBounds, WindowHandle, WindowOptions, div, prelude::*, px, rgb, size,
};
use objc2::MainThreadMarker;
use objc2_app_kit::{
    NSAccessibility, NSAccessibilityStaticTextRole, NSApplication, NSApplicationActivationPolicy,
    NSView,
};
use objc2_foundation::NSString;
use raw_window_handle::{HasWindowHandle, RawWindowHandle};
use tokio::sync::mpsc;
use tray_icon::menu::MenuEvent;

use super::{Agent, REFRESH, Tray, View, hint::HintWindow, update, view};

struct ConnectionPanel(View);

impl ConnectionPanel {
    fn new(status: View, window: &Window) -> Self {
        // GPUI paints text into a Metal layer. Expose the same two lines to VoiceOver.
        if let Ok(handle) = HasWindowHandle::window_handle(window)
            && let RawWindowHandle::AppKit(handle) = handle.as_raw()
        {
            // The window handle borrows GPUI’s live NSView on the AppKit main thread.
            let native = unsafe { handle.ns_view.cast::<NSView>().as_ref() };
            native.setAccessibilityElement(true);
            native.setAccessibilityRole(Some(unsafe { NSAccessibilityStaticTextRole }));
            native.setAccessibilityLabel(Some(&NSString::from_str(&format!(
                "{}. {}",
                status.headline, status.detail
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
    }
}

trait PanelWindows {
    type Handle: Copy;

    fn activate_panel(&mut self, panel: Self::Handle) -> bool;
    fn open(&mut self, status: &View) -> Option<Self::Handle>;
    fn show_status(&mut self, panel: Self::Handle, status: &View) -> bool;
}

impl PanelWindows for App {
    type Handle = WindowHandle<ConnectionPanel>;

    fn activate_panel(&mut self, panel: Self::Handle) -> bool {
        panel
            .update(self, |_, window, _| window.activate_window())
            .is_ok()
    }

    fn open(&mut self, status: &View) -> Option<Self::Handle> {
        let bounds = Bounds::centered(None, size(px(420.), px(170.)), self);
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

    fn show_status(&mut self, panel: Self::Handle, status: &View) -> bool {
        panel
            .update(self, |panel, window, cx| {
                *panel = ConnectionPanel::new(status.clone(), window);
                cx.notify();
            })
            .is_ok()
    }
}

fn activate_or_open_panel<W: PanelWindows>(
    panel: &mut Option<W::Handle>,
    status: &View,
    windows: &mut W,
) {
    if !panel.is_some_and(|handle| windows.activate_panel(handle)) {
        *panel = windows.open(status);
    }
}

fn refresh_panel<W: PanelWindows>(panel: &mut Option<W::Handle>, status: &View, windows: &mut W) {
    if panel.is_some_and(|handle| !windows.show_status(handle, status)) {
        *panel = None;
    }
}

struct MacTray {
    agent: Agent,
    tray: Tray,
    dir: PathBuf,
    ready_file: Option<PathBuf>,
    hint: HintWindow,
    panel: Option<WindowHandle<ConnectionPanel>>,
}

impl Global for MacTray {}

impl MacTray {
    fn refresh(&mut self, cx: &mut App) {
        self.agent.check();
        let status = view(&self.agent);
        if self.tray.shown.as_ref() != Some(&status) {
            refresh_panel(&mut self.panel, &status, cx);
            self.tray.show(status);
        }

        if let Some(path) = &self.ready_file {
            if self.agent.settings.is_err() || self.agent.exited.is_some() {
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
        let status = self
            .tray
            .shown
            .as_ref()
            .expect("tray has an initial status");
        activate_or_open_panel(&mut self.panel, status, cx);
    }

    fn menu(&mut self, menu: MenuEvent, cx: &mut App) {
        if menu.id == *self.tray.panel.id() {
            self.open_panel(cx);
        } else if menu.id == *self.tray.quit.id() {
            cx.quit();
        } else {
            self.tray.action(&menu, &mut self.agent, &self.dir);
            self.refresh(cx);
        }
    }
}

enum Event {
    Menu(MenuEvent),
    Hint(Option<Hint>),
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
        touch::on_hint(move |hint| {
            let _ = sender.send(Event::Hint(hint));
        });

        agent.start();
        let mut state = MacTray {
            agent,
            tray,
            dir,
            ready_file: std::env::var_os("CROSSGLIDE_PREVIEW_READY").map(PathBuf::from),
            hint: HintWindow::default(),
            panel: None,
        };
        state.refresh(cx);
        cx.set_global(state);
        cx.on_app_quit(|cx| {
            tracing::info!("quitting");
            cx.global_mut::<MacTray>().agent.stop();
            std::future::ready(())
        })
        .detach();

        cx.spawn(async move |cx| {
            while let Some(event) = events.recv().await {
                if cx
                    .update_global::<MacTray, _>(|state, cx| match event {
                        Event::Menu(menu) => state.menu(menu, cx),
                        Event::Hint(hint) => state.hint.set(hint),
                    })
                    .is_err()
                {
                    break;
                }
            }
        })
        .detach();
        let update_exit = update::start();
        cx.spawn(async move |cx| {
            loop {
                cx.background_executor().timer(REFRESH).await;
                if update_exit.try_recv().is_ok() {
                    tracing::info!("quitting to apply the staged personal preview");
                    let _ = cx.update(|cx| cx.quit());
                    break;
                }
                if cx.update_global::<MacTray, _>(MacTray::refresh).is_err() {
                    break;
                }
            }
        })
        .detach();
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Color;

    #[derive(Default)]
    struct Windows {
        // An empty entry represents a panel closed by the user.
        panels: Vec<Option<View>>,
        activations: Vec<usize>,
    }

    impl PanelWindows for Windows {
        type Handle = usize;

        fn activate_panel(&mut self, panel: usize) -> bool {
            self.activations.push(panel);
            self.panels[panel].is_some()
        }

        fn open(&mut self, status: &View) -> Option<usize> {
            self.panels.push(Some(status.clone()));
            Some(self.panels.len() - 1)
        }

        fn show_status(&mut self, panel: usize, status: &View) -> bool {
            let Some(shown) = &mut self.panels[panel] else {
                return false;
            };
            *shown = status.clone();
            true
        }
    }

    #[test]
    fn panel_reuses_live_window_and_reopens_with_latest_tray_status() {
        let waiting = View {
            color: Color::Grey,
            headline: "Waiting".into(),
            detail: "Not connected yet".into(),
        };
        let connected = View {
            color: Color::Green,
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
