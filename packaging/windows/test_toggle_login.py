"""Exercise the installed-menu selection logic on hosts without Win32."""

import ctypes
from ctypes import wintypes
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, patch


class SelectLoginTests(unittest.TestCase):
    def setUp(self):
        modules = {name: Mock() for name in (
            "win32con", "win32gui", "win32gui_struct", "win32process",
            "pywinauto", "pywinauto.win32functions", "pywinauto.win32structures",
        )}
        with patch.dict(sys.modules, modules):
            helper = runpy.run_path(str(Path(__file__).with_name("tray_menu.py")))
        self.select_item = helper["select_item"]
        self.popup, self.tray, self.thread, self.pid, self.hmenu = 10, 20, 30, 40, 50
        modules["win32process"].GetWindowThreadProcessId.return_value = (self.thread, self.pid)
        gui = modules["win32gui"]
        gui.IsWindowVisible.return_value = True
        self.hit = gui.WindowFromPoint
        self.hit.return_value = self.popup
        self.click = modules["pywinauto"].mouse.click
        self.lookup = modules["pywinauto.win32functions"].GetMenuItemRect
        self.bounds = (100, 200, 140, 220)
        self.status = 1
        self.lookup.side_effect = self.get_rect
        clock = Mock()
        clock.monotonic.side_effect = [0, 0, 16]
        items = [("Status", False, 1), ("Start at login", True, 2)]
        overrides = patch.dict(self.select_item.__globals__, {
            "time": clock,
            "windows_of_class": Mock(return_value=[self.popup]),
            "menu_owner": Mock(return_value=self.tray),
            "popup_items": Mock(return_value=(self.hmenu, items)),
        })
        overrides.start()
        self.addCleanup(overrides.stop)

    def get_rect(self, hwnd, menu, index, output):
        self.assertEqual((hwnd, menu, index), (0, self.hmenu, 1))
        rect = ctypes.cast(output, ctypes.POINTER(wintypes.RECT)).contents
        rect.left, rect.top, rect.right, rect.bottom = self.bounds
        return self.status

    def select(self):
        self.select_item(self.tray, self.thread, self.pid, "Start at login")

    def assert_no_click(self, diagnostic):
        with self.assertRaisesRegex(RuntimeError, diagnostic):
            self.select()
        self.lookup.assert_called_once()
        self.click.assert_not_called()

    def test_clicks_center_once(self):
        self.select()
        self.lookup.assert_called_once()
        self.hit.assert_called_once_with((120, 210))
        self.click.assert_called_once_with(coords=(120, 210))

    def test_failed_lookup_ignores_output(self):
        self.status = 0
        self.assert_no_click("GetMenuItemRect failed")
        self.hit.assert_not_called()

    def test_empty_bounds(self):
        self.bounds = (100, 200, 140, 200)
        self.assert_no_click("Empty rectangle")
        self.hit.assert_not_called()

    def test_obscured_target(self):
        self.hit.return_value = self.tray
        self.assert_no_click("hit window 20, expected popup 10")
        self.hit.assert_called_once_with((120, 210))


if __name__ == "__main__":
    unittest.main()
