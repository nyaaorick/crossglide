//! The Mac's click-through, four-edge handoff glow, owned by the tray's main thread.

use crossglide_agent::touch::Hint;
use crossglide_touch::edge::{Edge, Rect, glow_strips};
use objc2::rc::Retained;
use objc2::{AnyThread, MainThreadMarker, MainThreadOnly, define_class, msg_send};
use objc2_app_kit::{
    NSBackingStoreType, NSColor, NSGradient, NSScreen, NSStatusWindowLevel, NSView, NSWindow,
    NSWindowCollectionBehavior, NSWindowStyleMask,
};
use objc2_foundation::{NSPoint, NSRect, NSSize};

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
        let frame = appkit_frame(hint.display, primary.frame().size.height);
        let window = self.window.get_or_insert_with(|| make(mtm, frame));
        window.setFrame_display(frame, true);
        window.orderFrontRegardless();
    }
}

fn appkit_frame(rect: Rect, primary_height: f64) -> NSRect {
    // Quartz starts at the primary display's top left. AppKit starts at its bottom left.
    NSRect::new(
        NSPoint::new(rect.x, primary_height - rect.y - rect.h),
        NSSize::new(rect.w, rect.h),
    )
}

define_class!(
    // SAFETY: This view only overrides NSView's main-thread drawing method.
    #[unsafe(super = NSView)]
    #[name = "CrossglideHandoffGlowView"]
    struct GlowView;

    impl GlowView {
        #[unsafe(method(drawRect:))]
        fn draw_rect(&self, _dirty: NSRect) {
            let size = self.bounds().size;
            let bounds = Rect { x: 0.0, y: 0.0, w: size.width, h: size.height };
            let red = NSColor::redColor();
            let gradient = NSGradient::initWithStartingColor_endingColor(
                NSGradient::alloc(),
                &red.colorWithAlphaComponent(0.65),
                &red.colorWithAlphaComponent(0.0),
            ).expect("both gradient colors use the same color space");
            for (edge, strip) in glow_strips(bounds) {
                // AppKit measures angles counterclockwise from the positive x-axis.
                let angle = match edge {
                    Edge::Left => 0.0,
                    Edge::Bottom => 90.0,
                    Edge::Right => 180.0,
                    Edge::Top => 270.0,
                };
                gradient.drawInRect_angle(appkit_frame(strip, size.height), angle);
            }
        }
    }
);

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
    window.setCanHide(false);
    // At floating-window level AppKit constrains the frame below the menu bar.
    window.setLevel(NSStatusWindowLevel);
    window.setCollectionBehavior(
        NSWindowCollectionBehavior::CanJoinAllSpaces
            | NSWindowCollectionBehavior::FullScreenAuxiliary
            | NSWindowCollectionBehavior::IgnoresCycle,
    );

    let bounds = NSRect::new(NSPoint::ZERO, frame.size);
    // SAFETY: GlowView inherits NSView's initWithFrame: initializer.
    let glow: Retained<GlowView> =
        unsafe { msg_send![GlowView::alloc(mtm), initWithFrame: bounds] };
    window.setContentView(Some(&glow));
    window
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn full_display_frame_uses_the_primary_appkit_origin() {
        for (x, y, appkit_y) in [(-1280., -320., 196.), (300., 900., -1024.)] {
            let display = Rect {
                x,
                y,
                w: 1280.,
                h: 1024.,
            };
            assert_eq!(
                appkit_frame(display, 900.),
                NSRect::new(NSPoint::new(x, appkit_y), NSSize::new(1280., 1024.))
            );
        }
    }
}
