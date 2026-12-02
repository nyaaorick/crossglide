"""在安装版进程的原生托盘菜单中选择 Start at login。"""

import sys

from pywinauto import Desktop
from pywinauto.timings import TimeoutError, wait_until_passes
import win32con
import win32gui
import win32process


def toggle(pid):
    classes = []

    def tray_window():
        # tray-icon 0.25 为每个图标创建一个隐藏的顶层窗口。
        windows = []
        win32gui.EnumWindows(lambda hwnd, _: windows.append(hwnd), None)
        windows = [hwnd for hwnd in windows if win32process.GetWindowThreadProcessId(hwnd)[1] == pid]
        classes[:] = [win32gui.GetClassName(hwnd) for hwnd in windows]
        return next(hwnd for hwnd in windows
                    if win32gui.GetClassName(hwnd) == "tray_icon_app")

    try:
        hwnd = wait_until_passes(15, 0.25, tray_window, StopIteration)
    except TimeoutError as exc:
        raise RuntimeError(f"进程 {pid} 未创建 tray_icon_app，窗口类：{classes}") from exc
    # 与通知区域的右键释放事件一致，打开实际菜单。
    win32gui.PostMessage(hwnd, 6002, 0, win32con.WM_RBUTTONUP)
    menu = Desktop(backend="uia").window(process=pid, class_name="#32768")
    try:
        menu.wait("visible", timeout=15)
    except TimeoutError as exc:
        raise RuntimeError(f"进程 {pid} 的托盘窗口 {hwnd} 未弹出 #32768 菜单") from exc
    item = menu.child_window(title="Start at login", control_type="MenuItem")
    try:
        item.wait("visible enabled", timeout=15)
    except TimeoutError as exc:
        items = [entry.window_text() for entry in menu.descendants(control_type="MenuItem")]
        raise RuntimeError(f"进程 {pid} 未出现可用的 Start at login，菜单项：{items}") from exc
    item.click_input()


if __name__ == "__main__":
    toggle(int(sys.argv[1]))
