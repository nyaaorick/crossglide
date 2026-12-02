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

use super::{Agent, REFRESH, Tray, View, hint::HintWindow, view};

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

struct MacTray {
    agent: Agent,
    tray: Tray,
    dir: PathBuf,
    hint: HintWindow,
    panel: Option<WindowHandle<ConnectionPanel>>,
}

impl Global for MacTray {}

impl MacTray {
    fn refresh(&mut self, cx: &mut App) {
        self.agent.check();
        let status = view(&self.agent);
        if self.tray.shown.as_ref() == Some(&status) {
            return;
        }
        if let Some(panel) = self.panel
            && panel
                .update(cx, |panel, window, cx| {
                    *panel = ConnectionPanel::new(status.clone(), window);
                    cx.notify();
                })
                .is_err()
        {
            self.panel = None;
        }
        self.tray.show(status);
    }

    fn open_panel(&mut self, cx: &mut App) {
        cx.activate(true);
        if let Some(panel) = self.panel
            && panel
                .update(cx, |_, window, _| window.activate_window())
                .is_ok()
        {
            return;
        }

        let bounds = Bounds::centered(None, size(px(420.), px(170.)), cx);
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
        // refresh() runs before the tray starts receiving menu events.
        let status = self.tray.shown.clone().expect("tray has an initial status");
        match cx.open_window(options, |window, cx| {
            cx.new(|_| ConnectionPanel::new(status, window))
        }) {
            Ok(panel) => self.panel = Some(panel),
            Err(error) => tracing::warn!("can't open the connection panel: {error:#}"),
        }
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
        cx.spawn(async |cx| {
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
