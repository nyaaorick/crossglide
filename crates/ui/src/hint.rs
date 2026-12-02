//! The Mac's click-through, frosted edge hint, owned by the tray's main thread.

use crossglide_agent::touch::Hint;
use crossglide_touch::edge::strip_rect;
use objc2::rc::Retained;
use objc2::{MainThreadMarker, MainThreadOnly};
use objc2_app_kit::{
    NSBackingStoreType, NSColor, NSFloatingWindowLevel, NSScreen, NSVisualEffectBlendingMode,
    NSVisualEffectMaterial, NSVisualEffectState, NSVisualEffectView, NSWindow,
    NSWindowCollectionBehavior, NSWindowStyleMask,
};
use objc2_foundation::{NSPoint, NSRect, NSSize};

const THICKNESS: f64 = 28.0;

#[derive(Default)]
pub struct HintWindow {
    window: Option<Retained<NSWindow>>,
}

impl HintWindow {
    pub fn set(&mut self, hint: Option<Hint>) {
        let Some(hint) = hint else {
            if let Some(window) = &self.window {
                window.orderOut(None);
            }
            return;
        };

        let mtm = MainThreadMarker::new().expect("hint events run on the main thread");
        let Some(primary) = NSScreen::screens(mtm).firstObject() else {
            return;
        };
        let strip = strip_rect(hint.display, hint.edge, THICKNESS);
        // Quartz starts at the primary display's top left. AppKit starts at its bottom left.
        let frame = NSRect::new(
            NSPoint::new(strip.x, primary.frame().size.height - strip.y - strip.h),
            NSSize::new(strip.w, strip.h),
        );
        let window = self.window.get_or_insert_with(|| make(mtm, frame));
        window.setFrame_display(frame, true);
        window.orderFrontRegardless();
    }
}

fn make(mtm: MainThreadMarker, frame: NSRect) -> Retained<NSWindow> {
    // The window is retained by HintWindow for both visible and hidden states.
    let window = unsafe {
        let window = NSWindow::initWithContentRect_styleMask_backing_defer(
            NSWindow::alloc(mtm),
            frame,
            NSWindowStyleMask::Borderless,
            NSBackingStoreType::Buffered,
            false,
        );
        window.setReleasedWhenClosed(false);
        window
    };
    window.setOpaque(false);
    window.setBackgroundColor(Some(&NSColor::clearColor()));
    window.setHasShadow(false);
    window.setIgnoresMouseEvents(true);
    window.setLevel(NSFloatingWindowLevel);
    window.setCollectionBehavior(
        NSWindowCollectionBehavior::CanJoinAllSpaces
            | NSWindowCollectionBehavior::FullScreenAuxiliary
            | NSWindowCollectionBehavior::IgnoresCycle,
    );

    let effect = NSVisualEffectView::initWithFrame(
        NSVisualEffectView::alloc(mtm),
        NSRect::new(NSPoint::ZERO, frame.size),
    );
    effect.setMaterial(NSVisualEffectMaterial::Sidebar);
    effect.setBlendingMode(NSVisualEffectBlendingMode::BehindWindow);
    effect.setState(NSVisualEffectState::Active);
    window.setContentView(Some(&effect));
    window
}
