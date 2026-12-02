"""在安装版进程的原生托盘菜单中选择 Start at login。"""

import sys

from pywinauto import Desktop
from pywinauto.timings import wait_until_passes
import win32con
import win32gui
import win32process


def toggle(pid):
    def tray_window():
        # tray-icon 0.25 为每个图标创建一个隐藏的顶层窗口。
        windows = []
        win32gui.EnumWindows(lambda hwnd, _: windows.append(hwnd), None)
        return next(hwnd for hwnd in windows
                    if win32gui.GetClassName(hwnd) == "tray_icon_app"
                    and win32process.GetWindowThreadProcessId(hwnd)[1] == pid)

    hwnd = wait_until_passes(15, 0.25, tray_window, StopIteration)
    # 与通知区域的右键释放事件一致，打开实际菜单。
    win32gui.PostMessage(hwnd, 6002, 0, win32con.WM_RBUTTONUP)
    menu = Desktop(backend="uia").window(process=pid, class_name="#32768")
    item = menu.child_window(title="Start at login", control_type="MenuItem")
    item.wait("visible enabled", timeout=15)
    item.click_input()


if __name__ == "__main__":
    toggle(int(sys.argv[1]))
