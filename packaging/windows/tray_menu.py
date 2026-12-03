"""Select an item from the installed tray's native popup menu."""

import ctypes
from ctypes import wintypes
import sys
import time

import win32con
import win32gui
import win32gui_struct
import win32process
from pywinauto import Desktop, mouse
from pywinauto.win32functions import GetGUIThreadInfo, GetMenuBarInfo, GetMenuItemRect
from pywinauto.win32structures import GUITHREADINFO, MENUBARINFO


# tray-icon 0.25.1 allocates the builder ID (1), then the Win32 icon ID (2).
# Crossglide creates one TrayIconBuilder and uses the default null GUID.
ICON_ID = 2


class NotifyIconIdentifier(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("guidItem", ctypes.c_ubyte * 16),
    ]


def shell_icon(tray):
    identifier = NotifyIconIdentifier(ctypes.sizeof(NotifyIconIdentifier), tray, ICON_ID)
    get_rect = ctypes.windll.shell32.Shell_NotifyIconGetRect
    get_rect.argtypes = [ctypes.POINTER(NotifyIconIdentifier), ctypes.POINTER(wintypes.RECT)]
    get_rect.restype = ctypes.c_long
    desktop = Desktop(backend="uia")
    deadline = time.monotonic() + 15
    opened_overflow = False
    observations = set()
    while time.monotonic() < deadline:
        rect = wintypes.RECT()
        result = get_rect(ctypes.byref(identifier), ctypes.byref(rect))
        detail = f"icon hwnd={tray} id={ICON_ID} HRESULT=0x{result & 0xffffffff:08x}"
        if result == 0 and rect.right > rect.left and rect.bottom > rect.top:
            point = ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
            element = desktop.from_point(*point)
            label = element.window_text()
            detail += f" rect={(rect.left, rect.top, rect.right, rect.bottom)} hit={label!r}"
            if label == "Crossglide" or label.startswith("Crossglide:"):
                print(detail, flush=True)
                return point
        if detail not in observations:
            print(detail, flush=True)
            observations.add(detail)
        if not opened_overflow:
            overflow = desktop.window(class_name="NotifyIconOverflowWindow")
            if not overflow.exists(timeout=0) or not overflow.is_visible():
                taskbar = Desktop(backend="win32").window(class_name="Shell_TrayWnd")
                tray_area = desktop.window(handle=taskbar.child_window(class_name="TrayNotifyWnd").handle)
                chevron = tray_area.child_window(class_name="Button", control_type="Button")
                if chevron.exists(timeout=0) and chevron.is_visible():
                    chevron.click_input()
                    opened_overflow = True
        time.sleep(0.1)
    raise RuntimeError(f"Installed notification icon unavailable: {sorted(observations)}")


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


def select_item(tray, thread, pid, label):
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
            # A local AirPlay pairing code can appear in this menu.
            snapshot = f"{detail} menu_items={len(items)}"
            if snapshot not in observations:
                print(snapshot, flush=True)
                observations.add(snapshot)
            if (process, tid, owner) != (pid, thread, tray) or not visible or not items:
                continue
            matches = [index for index, item in enumerate(items) if item[0] == label]
            if len(matches) != 1:
                raise RuntimeError(f"Expected one {label!r} item in the installed menu: {snapshot}")
            index = matches[0]
            _, enabled, command = items[index]
            if not enabled:
                raise RuntimeError(f"{label!r} is disabled: {snapshot}")
            # Use the rectangle of the item we just read from the active HMENU.
            # Windows delivers its WM_COMMAND to the tray's muda subclass.
            rect = wintypes.RECT()
            if not GetMenuItemRect(0, hmenu, index, ctypes.byref(rect)):
                observations.add(f"GetMenuItemRect failed for item {index} on popup {popup}")
                continue
            if rect.right <= rect.left or rect.bottom <= rect.top:
                observations.add(f"Empty rectangle for item {index} on popup {popup}")
                continue
            point = ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
            hit = win32gui.WindowFromPoint(point)
            if hit != popup:
                observations.add(f"Item at {point} hit window {hit}, expected popup {popup}")
                continue
            mouse.click(coords=point)
            print(f"Clicked {label!r} command {command} on popup {popup}", flush=True)
            return
        time.sleep(0.05)
    raise RuntimeError(
        f"No readable visible popup owned by tray={tray} pid={pid} thread={thread}; "
        f"current menu owner={menu_owner(thread)}, observed popups={sorted(observations)}"
    )


def click_item(pid, label):
    print(f"Locating notification icon for installed PID {pid}", flush=True)
    deadline = time.monotonic() + 15
    while True:
        trays = [hwnd for hwnd in windows_of_class("tray_icon_app")
                 if win32process.GetWindowThreadProcessId(hwnd)[1] == pid]
        if len(trays) == 1:
            break
        if len(trays) > 1 or time.monotonic() >= deadline:
            raise RuntimeError(f"Expected one tray_icon_app window for PID {pid}, found {trays}")
        time.sleep(0.1)
    tray = trays[0]
    thread, _ = win32process.GetWindowThreadProcessId(tray)
    print(f"Opening installed tray menu hwnd={tray} thread={thread}", flush=True)
    point = shell_icon(tray)
    mouse.click(button="right", coords=point)
    select_item(tray, thread, pid, label)


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    click_item(int(sys.argv[1]), sys.argv[2])
