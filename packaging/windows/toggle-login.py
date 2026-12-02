"""Select Start at login from the installed tray's native popup menu."""

import ctypes
import sys
import time

import win32api
import win32con
import win32gui
import win32gui_struct
import win32process
from pywinauto import Desktop, mouse
from pywinauto.win32functions import GetGUIThreadInfo, GetMenuBarInfo
from pywinauto.win32structures import GUITHREADINFO, MENUBARINFO


def notification_icon():
    desktop = Desktop(backend="uia")
    taskbar = Desktop(backend="win32").window(class_name="Shell_TrayWnd")
    tray_handle = taskbar.child_window(class_name="TrayNotifyWnd").handle
    tray = desktop.window(handle=tray_handle)
    selector = dict(title_re=r"^Crossglide(?:$|:)", control_type="Button")
    icon = tray.child_window(**selector)
    if not icon.exists(timeout=2) or not icon.is_visible():
        overflow = desktop.window(class_name="NotifyIconOverflowWindow")
        if not overflow.exists(timeout=0) or not overflow.is_visible():
            tray.child_window(class_name="Button", control_type="Button").click_input()
        icon = overflow.child_window(**selector)
    icon.wait("visible enabled", timeout=15)
    return icon.wrapper_object()


def windows_of_class(name):
    windows = []
    win32gui.EnumWindows(lambda hwnd, _: windows.append(hwnd), None)
    for hwnd in windows:
        try:
            window_class = win32gui.GetClassName(hwnd)
        except win32gui.error:
            continue  # A transient popup can disappear after enumeration.
        if window_class == name:
            yield hwnd


def menu_owner(thread):
    info = GUITHREADINFO()
    info.cbSize = ctypes.sizeof(info)
    if not GetGUIThreadInfo(thread, ctypes.byref(info)):
        raise ctypes.WinError()
    return info.hwndMenuOwner


def popup_items(hwnd):
    info = MENUBARINFO()
    info.cbSize = ctypes.sizeof(info)
    if not GetMenuBarInfo(hwnd, win32con.OBJID_CLIENT, 0, ctypes.byref(info)):
        raise ctypes.WinError()
    items = []
    for index in range(win32gui.GetMenuItemCount(info.hMenu)):
        buffer, keepalive = win32gui_struct.EmptyMENUITEMINFO()
        win32gui.GetMenuItemInfo(info.hMenu, index, True, buffer)
        item = win32gui_struct.UnpackMENUITEMINFO(buffer)
        enabled = not (item.fState & (win32con.MF_DISABLED | win32con.MF_GRAYED))
        items.append((item.text, enabled, item.wID))
    return info.hMenu, items


def select_login(tray, thread, pid):
    deadline = time.monotonic() + 15
    observations = set()
    while time.monotonic() < deadline:
        for popup in windows_of_class("#32768"):
            detail = f"popup={popup}"
            try:
                tid, process = win32process.GetWindowThreadProcessId(popup)
                owner = menu_owner(tid)
                visible = win32gui.IsWindowVisible(popup)
                detail = f"popup={popup} pid={process} thread={tid} menu_owner={owner} visible={visible}"
                hmenu, items = popup_items(popup)
            except (OSError, win32gui.error) as error:
                observations.add(f"{detail} inspection failed: {error}")
                continue
            snapshot = f"{detail} items={items!r}"
            if snapshot not in observations:
                print(snapshot, flush=True)
                observations.add(snapshot)
            if (process, tid, owner) != (pid, thread, tray) or not visible or not items:
                continue
            matches = [index for index, item in enumerate(items) if item[0] == "Start at login"]
            if len(matches) != 1:
                raise RuntimeError(f"Expected one Start at login item in the installed menu: {snapshot}")
            index = matches[0]
            _, enabled, command = items[index]
            if not enabled:
                raise RuntimeError(f"Start at login is disabled: {snapshot}")
            # Use the rectangle of the item we just read from the active HMENU.
            # Windows delivers its WM_COMMAND to the tray's muda subclass.
            left, top, right, bottom = win32gui.GetMenuItemRect(0, hmenu, index)
            point = ((left + right) // 2, (top + bottom) // 2)
            hit = win32gui.WindowFromPoint(point)
            if hit != popup:
                observations.add(f"Item at {point} hit window {hit}, expected popup {popup}")
                continue
            mouse.click(coords=point)
            print(f"Clicked Start at login command {command} on popup {popup}", flush=True)
            return
        time.sleep(0.05)
    raise RuntimeError(
        f"No readable visible popup owned by tray={tray} pid={pid} thread={thread}; "
        f"current menu owner={menu_owner(thread)}, observed popups={sorted(observations)}"
    )


def toggle(pid):
    print(f"Locating notification icon for installed PID {pid}", flush=True)
    icon = notification_icon()
    rect = icon.rectangle()
    print(f"Matched notification icon {icon.window_text()!r} at {rect}", flush=True)
    trays = [hwnd for hwnd in windows_of_class("tray_icon_app")
             if win32process.GetWindowThreadProcessId(hwnd)[1] == pid]
    if len(trays) != 1:
        raise RuntimeError(f"Expected one tray_icon_app window for PID {pid}, found {trays}")
    tray = trays[0]
    thread, _ = win32process.GetWindowThreadProcessId(tray)
    print(f"Opening installed tray menu hwnd={tray} thread={thread}", flush=True)
    # tray-icon 0.25.1 queries the shell icon rectangle, then opens the
    # HMENU at the cursor on receipt of its notification callback (6002).
    win32api.SetCursorPos(((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2))
    win32gui.PostMessage(tray, 6002, 0, win32con.WM_RBUTTONUP)
    select_login(tray, thread, pid)


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    toggle(int(sys.argv[1]))
