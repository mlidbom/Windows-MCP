"""A window with real controls, for test_hidden_desktop.py.

Usage: hidden_desktop_window.py <log file> [<window>]

It writes what happens to it to the log file, one JSON list per line. With <window>, it is a page
that fills that window of another process, as a web view does. While the pointer is over the page, it
shows a tooltip, which covers the button of the main window.
"""

import ctypes
import json
import os
import sys
import time
from ctypes import wintypes

import win32api
import win32con
import win32gui

BUTTON, FIELD, LIST, NOTES, CHOICE, PAGE = 101, 102, 103, 104, 105, 106
MENU_ITEM, DIALOG_BUTTON = 201, 301
TITLE = "Hidden desktop test window"
TEXT, WORKING, LOCKED = "200 rows", "Searching...", "locked"
#: Set to that of Windows Forms, for example, to be taken for such a program.
CLASS_PREFIX_ENV = "HIDDEN_DESKTOP_TEST_CLASS_PREFIX"
CLASS_PREFIX = os.environ.get(CLASS_PREFIX_ENV, "")
LIST_ROWS = 200
PALETTE, SECOND, OWN_MENU = "Palette", "Second window", "Menu of its own"
PAGE_WINDOW = "Window of the page"
#: In the notes, this text moves the focus to the field, as if it opened a box to choose from.
MOVES_FOCUS = "```"


def record(*event: object) -> None:
    with open(sys.argv[1], "a", encoding="utf-8") as log:
        log.write(json.dumps(event) + "\n")


class TestWindow:
    __test__ = False

    def __init__(self) -> None:
        self.menu = self.dialog = self.palette = self.second = self.own_menu = self.grabber = 0
        self.tabs = 0
        self.slow = False  # F7 changes it.
        self.main = self._create(
            "Main", TITLE, win32con.WS_OVERLAPPEDWINDOW, 0, (150, 150, 520, 460)
        )
        self._child("BUTTON", "Press me", BUTTON, (20, 20, 160, 36))
        single_line = win32con.WS_BORDER | win32con.ES_AUTOHSCROLL
        self.field = self._child("EDIT", "", FIELD, (20, 70, 400, 28), single_line)
        multiline = win32con.WS_BORDER | win32con.ES_MULTILINE | win32con.ES_WANTRETURN
        self.notes = self._child("EDIT", "", NOTES, (20, 110, 400, 60), multiline)
        self.list = self._child(
            "LISTBOX", "Rows", LIST, (20, 190, 200, 200), win32con.WS_VSCROLL | win32con.LBS_NOTIFY
        )
        self._child("COMBOBOX", "", CHOICE, (240, 190, 160, 200), win32con.CBS_DROPDOWNLIST)
        self.text = self._child("STATIC", TEXT, 0, (240, 330, 180, 20))
        # Avalonia puts a web view inside such a window.
        self._child("STATIC", "", PAGE, (430, 20, 60, 60), extended=win32con.WS_EX_TRANSPARENT)
        for row in range(LIST_ROWS):
            win32gui.SendMessage(self.list, win32con.LB_ADDSTRING, 0, f"Row {row}")
        win32gui.ShowWindow(self.main, win32con.SW_SHOW)

    def _create(
        self,
        name: str,
        title: str,
        style: int,
        extended: int,
        place: tuple,
        owned: bool = True,
        owner: int = 0,
    ) -> int:
        window_class = win32gui.WNDCLASS()
        window_class.lpszClassName = f"{CLASS_PREFIX}HiddenDesktopTest{name}"
        window_class.style = win32con.CS_DBLCLKS
        window_class.hbrBackground = win32con.COLOR_WINDOW + 1
        window_class.lpfnWndProc = self._handle
        try:
            win32gui.RegisterClass(window_class)
        except win32gui.error:
            pass  # This window was open before.
        owner = owner or (getattr(self, "main", 0) if owned else 0)
        return win32gui.CreateWindowEx(
            extended, window_class.lpszClassName, title, style, *place, owner, 0, 0, None
        )

    def _child(
        self,
        kind: str,
        text: str,
        number: int,
        place: tuple,
        style: int = 0,
        parent: int = 0,
        extended: int = 0,
    ) -> int:
        style |= win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_TABSTOP
        return win32gui.CreateWindowEx(
            extended, kind, text, style, *place, parent or self.main, number, 0, None
        )

    def _open_menu(self, x: int, y: int) -> None:
        """A menu as Avalonia makes it: an owned tool window without a caption, not topmost.

        It gets the clicks on its item itself, and closes when the main window is not active.
        """
        if not self.menu:
            style, extended = win32con.WS_POPUP, win32con.WS_EX_TOOLWINDOW
            self.menu = self._create("Menu", "", style, extended, (x, y, 200, 50))
            place, transparent = (5, 5, 190, 40), win32con.WS_EX_TRANSPARENT
            self._child(
                "BUTTON", "Menu item", MENU_ITEM, place, parent=self.menu, extended=transparent
            )
        win32gui.ShowWindow(self.menu, win32con.SW_SHOWNOACTIVATE)
        record("menu opened", self.menu)

    def _close_menu(self, reason: str) -> None:
        if self.menu and win32gui.IsWindowVisible(self.menu):
            win32gui.ShowWindow(self.menu, win32con.SW_HIDE)
            record(reason)

    def _open_dialog(self, owner: int = 0) -> None:
        style = win32con.WS_POPUP | win32con.WS_CAPTION | win32con.WS_SYSMENU
        place = (250, 250, 260, 140)
        self.dialog = self._create("Dialog", "Really?", style, 0, place, owner=owner)
        self._child("BUTTON", "Yes", DIALOG_BUTTON, (20, 20, 100, 36), parent=self.dialog)
        self._child("EDIT", "first", 0, (20, 64, 90, 24), parent=self.dialog)
        disabled = self._child("EDIT", LOCKED, 0, (130, 64, 90, 24), parent=self.dialog)
        win32gui.EnableWindow(disabled, False)
        self.locked = disabled
        win32gui.EnableWindow(self.main, False)
        win32gui.ShowWindow(self.dialog, win32con.SW_SHOW)
        record("dialog opened", self.dialog)

    def _open_palette(self) -> None:
        """A window that is always in front of the main one, over its button."""
        style = win32con.WS_POPUP | win32con.WS_CAPTION | win32con.WS_SYSMENU
        self.palette = self._create("Palette", PALETTE, style, 0, (150, 150, 260, 120))
        win32gui.ShowWindow(self.palette, win32con.SW_SHOW)
        record("palette opened", self.palette)

    def _open_second(self) -> None:
        """A window of its own, over the button of the main one."""
        style, place = win32con.WS_OVERLAPPEDWINDOW, (150, 150, 260, 200)
        self.second = self._create("Second", SECOND, style, 0, place, owned=False)
        win32gui.ShowWindow(self.second, win32con.SW_SHOW)
        record("second opened", self.second)

    def _open_menu_of_its_own(self) -> None:
        """A menu that is the active window while it is open, and closes when another one is."""
        extended, place = win32con.WS_EX_TOPMOST, (300, 300, 1, 1)
        self.own_menu = self._create(
            "OwnMenu", OWN_MENU, win32con.WS_POPUP, extended, place, owned=False
        )
        win32gui.ShowWindow(self.own_menu, win32con.SW_SHOW)
        record("own menu opened", self.own_menu)

    def _handle(self, window: int, message: int, wparam: int, lparam: int) -> int:
        if message == win32con.WM_COMMAND:
            number, notification = win32api.LOWORD(wparam), win32api.HIWORD(wparam)
            if number in (FIELD, NOTES) and notification == win32con.EN_CHANGE:
                text = win32gui.GetWindowText(lparam)
                record("text", number, text)
                if number == NOTES and text == MOVES_FOCUS:
                    win32gui.SetFocus(self.field)
            elif number == LIST and notification == win32con.LBN_DBLCLK:
                record("row opened", win32gui.SendMessage(self.list, win32con.LB_GETCURSEL, 0, 0))
            elif number == BUTTON and notification == win32con.BN_CLICKED:
                record("pressed")
            elif number == DIALOG_BUTTON and notification == win32con.BN_CLICKED:
                win32gui.EnableWindow(self.main, True)
                win32gui.DestroyWindow(self.dialog)
                record("dialog closed")
            return 0
        if window == self.menu and (
            message == win32con.WM_LBUTTONUP
            or (message == win32con.WM_KEYDOWN and wparam == win32con.VK_RETURN)
        ):
            self._close_menu("menu item chosen")
            return 0
        if window == self.dialog and message == win32con.WM_KEYDOWN and wparam == win32con.VK_F6:
            win32gui.EnableWindow(self.locked, True)
            return 0
        if window == self.second and message == win32con.WM_KEYDOWN and wparam == win32con.VK_F4:
            win32gui.ShowWindow(window, win32con.SW_HIDE)
            return 0
        if window == self.own_menu:
            if message == win32con.WM_KEYDOWN and wparam == win32con.VK_RETURN:
                record("own menu item chosen")
                win32gui.DestroyWindow(window)
                return 0
            if message == win32con.WM_ACTIVATE and win32api.LOWORD(wparam) == win32con.WA_INACTIVE:
                record("own menu closed")
                win32gui.PostMessage(window, win32con.WM_CLOSE, 0, 0)
        if message == win32con.WM_ACTIVATE and window == self.main:
            if win32api.LOWORD(wparam) == win32con.WA_INACTIVE:
                self._close_menu("menu closed")
        if message == win32con.WM_TIMER and wparam == 2:
            # Like the list of tabs in Visual Studio, which is there as long as Ctrl is held down.
            ctypes.windll.user32.KillTimer(window, 2)
            style, place = win32con.WS_POPUP, (300, 300, 200, 100)
            self.tabs = self._create("Tabs", "", style, 0, place)
            win32gui.ShowWindow(self.tabs, win32con.SW_SHOW)
            win32gui.SetFocus(self.tabs)
            return 0
        if message == win32con.WM_KEYUP and window == self.tabs and wparam == win32con.VK_CONTROL:
            win32gui.DestroyWindow(window)
            record("tab chosen")
            return 0
        if message == win32con.WM_TIMER:
            ctypes.windll.user32.KillTimer(window, 1)
            win32gui.SetWindowText(self.text, TEXT)
            return 0
        if message == win32con.WM_CONTEXTMENU and window == self.main:
            self._open_menu(*win32gui.GetCursorPos() if lparam == -1 else self._point(lparam))
            return 0
        if message in (win32con.WM_KEYDOWN, win32con.WM_SYSKEYDOWN) and window == self.main:
            record("key", wparam, self._held_keys())
            if wparam == win32con.VK_F2:
                self._open_dialog()
            elif wparam == win32con.VK_F12:
                hidden = self._create("Hidden", "", win32con.WS_POPUP, 0, (0, 0, 100, 100))
                self._open_dialog(owner=hidden)
            elif wparam == win32con.VK_F3:
                self._open_palette()
            elif wparam == win32con.VK_F4:
                self._open_second()
            elif wparam == win32con.VK_F11:
                win32gui.SetWindowText(self.text, WORKING)
                ctypes.windll.user32.SetTimer(self.main, 1, 700, None)
            elif wparam == win32con.VK_F9:
                self._open_menu_of_its_own()
            elif wparam == win32con.VK_F1:
                record("pointer", *self._pointer())
            elif wparam == win32con.VK_F14:
                # As a program does that shows a message box of Windows before its first window.
                name = win32gui.WNDCLASS()
                name.lpszClassName = "HwndWrapper[HiddenDesktopTest]"
                name.lpfnWndProc = self._handle
                win32gui.RegisterClass(name)
                wpf = self._child(name.lpszClassName, "", 0, (430, 90, 20, 20))
                record("window of WPF opened", wpf)
            elif wparam == win32con.VK_F13:
                menu = win32gui.CreatePopupMenu()
                win32gui.AppendMenu(menu, win32con.MF_STRING, 1, "Item of Windows")
                record("menu of Windows opened")
                win32gui.TrackPopupMenu(menu, 0, 500, 400, 0, self.main, None)
                win32gui.DestroyMenu(menu)
            elif wparam == win32con.VK_F10:
                self.grabber = self._create("Grabber", "", win32con.WS_POPUP, 0, (0, 0, 9, 9))
                win32gui.SetCapture(self.main)
            elif wparam == win32con.VK_TAB and "ctrl" in self._held_keys():
                ctypes.windll.user32.SetTimer(self.main, 2, 150, None)
            elif wparam == win32con.VK_F7:
                self.slow = not self.slow
            elif wparam == win32con.VK_F8:
                # Ctrl counts as held down in this program, without a message that says so.
                state = (ctypes.c_ubyte * 256)()
                state[win32con.VK_CONTROL] = state[win32con.VK_LCONTROL] = 0x80
                ctypes.windll.user32.SetKeyboardState(state)
            elif self.slow:
                time.sleep(0.2)
            return 0
        if message == win32con.WM_NCHITTEST and window == self.main and CLASS_PREFIX == "SunAwt":
            return win32con.HTCAPTION  # As if its title bar with buttons filled the window.
        if message in (win32con.WM_CHAR, win32con.WM_KEYUP) and window == self.main:
            record("character" if message == win32con.WM_CHAR else "key released", wparam)
            return 0
        if message == win32con.WM_LBUTTONDOWN and win32gui.GetCapture() == self.main:
            win32gui.SetCapture(self.grabber)  # As when a click closes a menu and presses a button.
            return 0
        if message == win32con.WM_LBUTTONUP and window == self.grabber:
            win32gui.ReleaseCapture()
            record("released")
            return 0
        if message == win32con.WM_LBUTTONDOWN and window == self.main:
            record("pointer", *self._pointer())
            win32gui.SetFocus(self.main)
            active = self.main == win32gui.GetActiveWindow()
            record("background clicked", active, self._held_keys())
            return 0
        if message == win32con.WM_CLOSE:
            record("closing", win32gui.GetWindowText(window))
            if window in (self.palette, self.second, self.own_menu):
                win32gui.DestroyWindow(window)
            return 0  # It stays open for the other tests.
        return win32gui.DefWindowProc(window, message, wparam, lparam)

    @staticmethod
    def _held_keys() -> list[str]:
        keys = (("ctrl", win32con.VK_CONTROL), ("shift", win32con.VK_SHIFT))
        return [name for name, key in keys if win32api.GetKeyState(key) < 0]

    @staticmethod
    def _pointer() -> tuple:
        """Where the pointer is as Windows says it, twice, and whether the left button is down."""
        try:
            place = win32gui.GetCursorPos()
        except win32gui.error:
            place = None
        at_message = ctypes.windll.user32.GetMessagePos()
        at_message = win32api.LOWORD(at_message), win32api.HIWORD(at_message)
        return place, at_message, win32api.GetKeyState(win32con.VK_LBUTTON) < 0

    @staticmethod
    def _point(lparam: int) -> tuple[int, int]:
        return win32api.LOWORD(lparam), win32api.HIWORD(lparam)


class _TrackMouseEvent(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("window", wintypes.HWND),
        ("hover_time", wintypes.DWORD),
    ]


def show_page(container: int) -> int:
    """Fill a window of another process with one of this process."""
    tooltip = 0

    def handle(window: int, message: int, wparam: int, lparam: int) -> int:
        if message == win32con.WM_LBUTTONUP and win32api.GetKeyState(win32con.VK_CONTROL) < 0:
            record("page clicked with ctrl")
            # As a plugin in an IDE does whose editor is a process of its own.
            own = win32gui.CreateWindowEx(
                0,
                window_class.lpszClassName,
                PAGE_WINDOW,
                win32con.WS_POPUP | win32con.WS_CAPTION | win32con.WS_SYSMENU,
                *(600, 200, 200, 120),
                main,
                0,
                0,
                None,
            )
            win32gui.ShowWindow(own, win32con.SW_SHOWNOACTIVATE)
            record("window opened", own)
            return 0
        if message in (win32con.WM_LBUTTONUP, win32con.WM_MOUSEWHEEL):
            record("page clicked" if message == win32con.WM_LBUTTONUP else "page scrolled")
            return 0
        if message == win32con.WM_LBUTTONDOWN and window == tooltip:
            record("tooltip clicked")
        if message == win32con.WM_LBUTTONDOWN and window != tooltip:
            win32gui.SetFocus(window)
            return 0
        if message == win32con.WM_KEYDOWN:
            record("key", wparam)
            return 0
        if message == win32con.WM_MOUSEMOVE and window != tooltip:
            if not win32gui.IsWindowVisible(tooltip):
                win32gui.ShowWindow(tooltip, win32con.SW_SHOWNOACTIVATE)
                record("pointer over page")
            # Windows says when the pointer leaves only to a window that has asked for it.
            wanted = _TrackMouseEvent(ctypes.sizeof(_TrackMouseEvent), win32con.TME_LEAVE, window)
            ctypes.windll.user32.TrackMouseEvent(ctypes.byref(wanted))
            return 0
        if message == win32con.WM_MOUSELEAVE:
            win32gui.ShowWindow(tooltip, win32con.SW_HIDE)
            record("pointer left page")
            return 0
        return win32gui.DefWindowProc(window, message, wparam, lparam)

    window_class = win32gui.WNDCLASS()
    window_class.lpszClassName = "HiddenDesktopTestPage"
    window_class.lpfnWndProc = handle
    win32gui.RegisterClass(window_class)
    _, _, width, height = win32gui.GetClientRect(container)
    main = win32gui.GetAncestor(container, win32con.GA_ROOT)
    left, top, _, _ = win32gui.GetWindowRect(main)
    tooltip = win32gui.CreateWindowEx(
        win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE | win32con.WS_EX_TOPMOST,
        window_class.lpszClassName,
        "",
        win32con.WS_POPUP,
        *(left, top + 30, 200, 80),
        main,
        0,
        0,
        None,
    )
    style = win32con.WS_CHILD | win32con.WS_VISIBLE
    return win32gui.CreateWindowEx(
        0, window_class.lpszClassName, "", style, 0, 0, width, height, container, 0, 0, None
    )


if __name__ == "__main__":
    shown = show_page(int(sys.argv[2])) if len(sys.argv) > 2 else TestWindow().main
    record("ready", shown, os.getpid())
    win32gui.PumpMessages()
