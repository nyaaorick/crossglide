"""Toggle Start at login through the installed application's tray icon."""

import sys

from pywinauto import Desktop


def toggle(pid):
    desktop = Desktop(backend="uia")
    taskbar = Desktop(backend="win32").window(class_name="Shell_TrayWnd")
    tray_handle = taskbar.child_window(class_name="TrayNotifyWnd").handle
    tray = desktop.window(handle=tray_handle)
    # The tooltip starts as "Crossglide" and gains a status after startup.
    icon_selector = dict(title_re=r"^Crossglide(?:$|:)", control_type="Button")
    icon = tray.child_window(**icon_selector)
    if not icon.exists(timeout=2):
        overflow = desktop.window(class_name="NotifyIconOverflowWindow")
        if not overflow.exists(timeout=0) or not overflow.is_visible():
            # Windows Server 2022 exposes the notification area's overflow arrow as a Button.
            tray.child_window(class_name="Button", control_type="Button").click_input()
        icon = overflow.child_window(**icon_selector)

    icon.wait("visible enabled", timeout=15)
    icon.click_input(button="right")
    menu = desktop.window(process=pid, class_name="#32768")
    menu.wait("visible", timeout=15)
    item = menu.child_window(title="Start at login", control_type="MenuItem")
    item.wait("visible enabled", timeout=15)
    item.click_input()


if __name__ == "__main__":
    toggle(int(sys.argv[1]))
