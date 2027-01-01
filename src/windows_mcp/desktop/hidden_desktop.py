"""The desktop service of a server that runs on a desktop which is not shown.

tools/hidden_desktop.py starts such a server and sends it the calls that name its desktop. Each call
names a window too, and acts on that window only.
"""

import logging
import re
from dataclasses import replace
from time import monotonic, sleep
from typing import Any, Literal

import pywintypes
import win32con
import win32gui
from PIL import Image

import windows_mcp.uia as uia
from windows_mcp.desktop import posted_input, window_capture
from windows_mcp.desktop import window_list as win32_windows
from windows_mcp.desktop.in_program import InProgram
from windows_mcp.desktop.service import _EXTENDED_VKS, _MODIFIER_VKS, Desktop, _shortcut_to_vks
from windows_mcp.desktop.views import Browser, DesktopState, Status
from windows_mcp.desktop.window_list import _MENU_CLASSES, WindowInfo
from windows_mcp.tree.views import TreeElementNode

logger = logging.getLogger(__name__)

__all__ = ["HiddenDesktop"]

#: A place that no window covers.
_NOWHERE = (-1_000_000, -1_000_000)
#: How long a program gets to close a tooltip after the pointer has left.
_TOOLTIP_SECONDS = 0.1
#: Windows lays these over a corner of a hidden desktop. They belong to the process of a program
#: there, but are no windows of it, and cover none for a person.
_OVERLAYS_OF_WINDOWS = frozenset({"UAC_InputIndicatorOverlayWnd", "UAC Input Indicator"})
#: What a click on a button of the title bar does. The rest of a title bar needs the real mouse.
_TITLE_BAR_COMMANDS = {
    win32con.HTCLOSE: win32con.SC_CLOSE,
    win32con.HTMINBUTTON: win32con.SC_MINIMIZE,
    win32con.HTMAXBUTTON: win32con.SC_MAXIMIZE,
}
_CTRL, _SHIFT, _ALT = win32con.VK_CONTROL, win32con.VK_SHIFT, win32con.VK_MENU
#: One key in the notation of uia.SendKeys: {Home}, {{} for a brace, or a character.
_SENT_KEY = re.compile(r"\{([^{}]+|[{}])\}|(.)", re.DOTALL)


def _uses_clipboard(key: int, held: list[int]) -> bool:
    """Whether a shortcut copies, cuts or pastes in most programs."""
    if _ALT in held:
        return False  # Ctrl+Alt types characters on many keyboards.
    if _CTRL in held:
        # With Shift, C and V are variants of copy and paste, but X is something else.
        if key == ord("X"):
            return _SHIFT not in held
        return key in (ord("C"), ord("V"), win32con.VK_INSERT)
    return _SHIFT in held and key in (win32con.VK_INSERT, win32con.VK_DELETE)


def _keys_to_hold(names: str) -> list[int]:
    """The keys that a click holds down, such as "ctrl+shift"."""
    keys = [_MODIFIER_VKS.get(name.strip().lower()) for name in names.split("+")]
    if not {_CTRL, _SHIFT, _ALT}.issuperset(keys):
        raise ValueError(f"hold takes ctrl, shift and alt, joined with +, and not {names!r}.")
    return keys


def _is_for_windows(key: int, held: list[int]) -> bool:
    """Whether Windows handles a shortcut before any program gets it."""
    if win32con.VK_LWIN in (key, *held) or key == win32con.VK_SNAPSHOT:
        return True
    if _ALT in held:
        return key in (win32con.VK_TAB, win32con.VK_ESCAPE)
    return _CTRL in held and key == win32con.VK_ESCAPE


def _title_of(handle: int) -> str:
    title = win32gui.GetWindowText(handle)
    return f"'{title}'" if title else "one without a title"


def _names_program(name: int | str, window: WindowInfo) -> bool:
    """Whether a name by which a window was found means its program."""
    text = str(name).strip()
    if text.isdecimal():
        return window.handle != int(text) == window.process_id
    return bool(win32_windows.windows_of_process(text, [window]))


class HiddenDesktop(Desktop):
    """Reads and uses one window at a time on a desktop that nobody sees."""

    uses_one_window = True
    # Every text is sent at once: characters that are posted do not get lost.
    _LONG_TEXT_PASTE_THRESHOLD = 1

    def __init__(self) -> None:
        super().__init__()
        self._target: WindowInfo | None = None
        #: What find_windows() made of the name. The input can go to another window of the program.
        self._main: WindowInfo | None = None
        self._thread = 0
        #: The control that the label of this call stands for, if it was disabled.
        self._disabled: TreeElementNode | None = None
        self._in_program = InProgram()
        self.tree.lists_texts = True
        self._menus: list[WindowInfo] = []
        try:
            # Before it changes a control, UI Automation gives it the focus. That fails on a desktop
            # that is not shown, but only after two seconds.
            uia.core._AutomationClient.instance().IUIAutomation.AutoSetFocus = False
        except Exception:  # A version of Windows without IUIAutomation2.
            logger.debug("UI Automation keeps setting the focus", exc_info=True)

    def _list_windows(self) -> list[WindowInfo]:
        # Nobody can move a window aside here, so what others cover is listed too. A click there
        # brings the window to the front first, or is refused (see _uncover()).
        return [
            replace(window, visible_percent=100)
            for window in super()._list_windows()
            if window.class_name not in _OVERLAYS_OF_WINDOWS
        ]

    def _click_reaches(self, x: int, y: int, handles: set[int]) -> bool:
        return True

    def get_cursor_location(self) -> tuple[int, int]:
        # The pointer is on the desktop that is shown, and Windows answers (0, 0) here.
        return _NOWHERE

    def get_screenshot(self, capture_rect: uia.Rect | None = None) -> Image.Image:
        raise ValueError("The window did not draw itself, and a hidden desktop shows no pixels")

    def select_window(self, window: int | str, for_keys: bool = False) -> None:
        """Choose the window that the next input goes to.

        If *window* names a program and not one of its windows, that is not always its main window.
        A dialog that blocks this one is used instead. Keys go to the active window, as those of a
        person do. Making the main window active could close that one, such as a menu in a window
        of its own.

        Raises:
            ValueError: If there is no such window or it takes no input now. The message says why.
        """
        self._in_program.load()
        self._disabled = None
        windows = self._list_windows()
        matches = win32_windows.find_windows(window, windows)
        if not matches:
            names = ", ".join(f"{w.title} ({w.process_name})" for w in windows if w.title)
            raise ValueError(f"No window found for {window!r}. Open windows: {names or 'none'}")
        target = self._main = matches[0]
        # First of all: everything else can wait for the program.
        if window_capture.is_hung(target.handle, monotonic() + 2):
            raise ValueError(
                f"The window '{target.title or target.process_name}' is not answering right now. "
                "Try again in a moment."
            )
        self._thread = posted_input.thread_of(target.handle)
        self._keep_one_active()
        if _names_program(window, target):
            if for_keys:
                target = self._active_window_of(target, windows)
            else:
                target = self._dialog_of(target, windows) or target
        name = f"'{target.title or target.process_name}'"
        if target.status == Status.MINIMIZED:
            raise ValueError(f"The window {name} is minimized. Nothing was sent to it.")
        # Windows would drop real input, but not messages that are posted.
        if disabled := self._why_disabled(target):
            raise ValueError(f"{disabled} Nothing was sent to it.")
        self._target = target
        self._menus = window_capture.open_menus_of(target, windows)

    @staticmethod
    def _why_disabled(window: WindowInfo) -> str:
        """Say that a window takes no input, and which dialog is the reason, or "" if it does."""
        if win32gui.IsWindowEnabled(window.handle):
            return ""
        dialog = win32gui.GetWindow(window.handle, win32con.GW_ENABLEDPOPUP)
        by = ""
        if dialog and dialog != window.handle:
            title = win32gui.GetWindowText(dialog)
            by = f" by the dialog '{title}'. Use window={dialog} for the dialog"
        return f"The window '{window.title or window.process_name}' is disabled{by}."

    def _dialog_of(self, window: WindowInfo, windows: list[WindowInfo]) -> WindowInfo | None:
        """The dialog that a person has to use before a window, or None."""
        if win32gui.IsWindowEnabled(window.handle):
            return None
        # The active one can be another window that is not blocked. It is the dialog only if that has
        # no owner, like some message boxes.
        for handle in (
            win32gui.GetWindow(window.handle, win32con.GW_ENABLEDPOPUP),
            self._active_window_of(window, windows).handle,
        ):
            for it in windows:
                if it.handle == handle != window.handle and not self._is_menu(it):
                    return it if win32gui.IsWindowEnabled(handle) else None
        return None

    def windows_to_watch(self, window: int | str) -> list[int]:
        """The windows in which WaitFor looks: the one that is named, and a dialog that blocks it.

        Raises:
            ValueError: If there is no such window.
        """
        windows = self._list_windows()
        matches = win32_windows.find_windows(window, windows)
        if not matches:
            raise ValueError(f"No window found for {window!r}")
        main, found = matches[0].handle, []
        if _names_program(window, matches[0]) and (dialog := self._dialog_of(matches[0], windows)):
            # A dialog that another one has opened belongs to that one. An owner can be hidden.
            shown, handle = {it.handle for it in windows}, dialog.handle
            while handle and handle != main:
                if handle in shown:
                    found.insert(0, handle)
                handle = win32gui.GetWindow(handle, win32con.GW_OWNER)
        return [main, *found]

    @staticmethod
    def _opened_by_others(window: WindowInfo, windows: list[WindowInfo]) -> list[WindowInfo]:
        """The windows that belong to one of the program of a window, but to another process.

        A plugin in an IDE can have such a window, for example. Nothing else tells of it, because
        it does not count as one of the program.
        """
        found = []
        for other in windows:
            if other.process_id == window.process_id or other.is_menu:
                continue
            owner = other.owner
            try:
                while owner and posted_input.process_of(owner) != window.process_id:
                    owner = win32gui.GetWindow(owner, win32con.GW_OWNER)
            except win32gui.error:
                continue  # It was closed meanwhile.
            if owner:
                found.append(other)
        return found

    def _note_on_other_window(self) -> str:
        """Say which window gets the input, if it is not the main one of the program."""
        target = self._selected()
        if target.handle == self._main.handle:
            return ""
        return f"It went to the active window, {_title_of(target.handle)} (window={target.handle})."

    @staticmethod
    def _active_window_of(window: WindowInfo, windows: list[WindowInfo]) -> WindowInfo:
        """The active window of the program of a window, or that window if none is active."""
        active = posted_input.active_window(posted_input.thread_of(window.handle))
        if active in (0, window.handle) or not win32gui.IsWindowVisible(active):
            return window
        for other in windows:
            if other.handle == active:
                return other
        # Too small for the list of windows.
        title, class_name = win32gui.GetWindowText(active), win32gui.GetClassName(active)
        return replace(window, handle=active, title=title, class_name=class_name)

    def active_window_title(self, window: int | str) -> str:
        """The title of the active window of a program, or "" if it has none."""
        windows = self._list_windows()
        matches = win32_windows.find_windows(window, windows)
        return self._active_window_of(matches[0], windows).title if matches else ""

    def _selected(self) -> WindowInfo:
        if self._target is None:
            raise ValueError("Input on a hidden desktop needs window.")
        return self._target

    def get_coordinates_from_label(self, label: int) -> tuple[int, int]:
        captured = self.desktop_state.captured_window
        if captured is None or captured.handle != self._selected().handle:
            raise ValueError("the last Snapshot was of another window")
        nodes = self.desktop_state.tree_state.interactive_nodes
        if 0 <= label < len(nodes) and nodes[label].metadata.get("is_disabled"):
            self._disabled = nodes[label]
        return super().get_coordinates_from_label(label)

    def _refuse_if_disabled(self) -> None:
        """Refuse input to the label of a disabled control: keys would go to another one.

        It can be enabled by now, for example after a dialog was filled in.
        """
        label = self._disabled
        if label is None:
            return
        state = self.get_state(use_vision=False, window=self._selected().handle)
        for node in state.tree_state.interactive_nodes:
            if (node.name, node.control_type, node.bounding_box) == (
                label.name,
                label.control_type,
                label.bounding_box,
            ) and not node.metadata.get("is_disabled"):
                return
        raise ValueError(
            f"'{label.name}' is disabled. Nothing was sent to it. If it has moved, take a new "
            "Snapshot. Click with clicks=0 only moves the pointer there, for example to see a "
            "tooltip."
        )

    def _window_at(self, x: int, y: int) -> int:
        """The selected window or one of its open menus, whichever is in front at (x, y)."""
        target = self._selected()
        for window in (*self._menus, target):
            box = window.bounding_box
            if box.left <= x < box.right and box.top <= y < box.bottom:
                return window.handle
        box = target.bounding_box
        raise ValueError(
            f"({x},{y}) is outside the window '{target.title or target.process_name}' "
            f"x={box.left}..{box.right - 1}, y={box.top}..{box.bottom - 1} and its open menus"
        )

    def _covering(self, x: int, y: int) -> int:
        """The window in front of the selected one and its menus at (x, y), or 0."""
        front = win32_windows.window_at(x, y)
        if front in (0, self._selected().handle, *(menu.handle for menu in self._menus)):
            return 0
        return 0 if win32gui.GetClassName(front) in _OVERLAYS_OF_WINDOWS else front

    def _uncover(self, x: int, y: int) -> None:
        """Bring the selected window to the front if another one covers it at (x, y).

        Raises:
            ValueError: If one still does, such as one that it owns. A person could not use that
                place either.
        """
        if not self._covering(x, y):
            return
        self._activate()
        # Being active is not enough: each thread has an active window of its own.
        posted_input.bring_to_front(self._selected().handle)
        if front := self._covering(x, y):
            target = self._selected()
            raise ValueError(
                f"({x},{y}) in the window '{target.title or target.process_name}' is covered by "
                f"{_title_of(front)}. Nothing was sent to it. Use window={front} for the one in "
                "front."
            )

    def _validate_screen_point(self, x: int, y: int) -> None:
        self._window_at(x, y)

    def _refuse_if_blocked(self, x: int, y: int, action: str = "typed") -> None:
        pass  # select_window() did.

    @staticmethod
    def _is_menu(window: WindowInfo) -> bool:
        # A borderless main window that is topmost counts as a menu too. It has no owner, but
        # neither do the menus of Windows itself.
        return window.is_menu and bool(window.owner or window.class_name in _MENU_CLASSES)

    def _activate(self) -> None:
        """Make the selected window active, but not a menu: a program closes its menus then."""
        window = self._selected()
        if not self._is_menu(window):
            posted_input.activate(window.handle)

    def _keep_one_active(self) -> None:
        """Activate the next window of the program if its active one is gone or hidden.

        Windows does that itself on the desktop that is shown. On another one, it does so only for
        a window that is minimized, and a program only for a window that another one owns. If it
        fails, such as when the program ends, the call goes on without it.
        """
        active = posted_input.active_window(self._thread)
        if active and win32gui.IsWindowVisible(active):
            return
        try:
            for window in self._list_windows():
                if (
                    posted_input.thread_of(window.handle) == self._thread
                    and window.status != Status.MINIMIZED
                    and not self._is_menu(window)
                    and win32gui.IsWindowEnabled(window.handle)
                ):
                    # A program that is busy would hold this up. The next call makes up for it.
                    if not window_capture.is_hung(window.handle, monotonic() + 0.5):
                        posted_input.activate(window.handle)
                        posted_input.settle(window.handle)
                    return
        except OSError, pywintypes.error:
            logger.info("No other window was activated", exc_info=True)

    def _get_window_state(self, target: int | str, **options: Any) -> DesktopState:
        self._in_program.load()
        windows = self._list_windows()
        note = ""
        if matches := win32_windows.find_windows(target, windows):
            self._thread = posted_input.thread_of(matches[0].handle)
            self._keep_one_active()
            if options.get("use_dom") and not Browser.has_process(matches[0].process_name):
                # That reads only the pages of browsers. A page in a web view is read without it.
                options["use_dom"] = False
            if _names_program(target, matches[0]):
                if dialog := self._dialog_of(matches[0], windows):
                    note = (
                        f"This is the dialog {_title_of(dialog.handle)}. Until it is closed, nothing "
                        f"else in the program can be used, such as '{matches[0].title}' "
                        f"(window={matches[0].handle})."
                    )
                    target = dialog.handle
        state = super()._get_window_state(target, **options)
        if note:
            state.capture_notes.append(note)
        if others := self._opened_by_others(state.captured_window, windows):
            names = ", ".join(f"{_title_of(it.handle)} (window={it.handle})" for it in others)
            state.capture_notes.append(f"Another process has opened for this program: {names}.")
        if disabled := self._why_disabled(state.captured_window):
            state.capture_notes.append(disabled)
            # Only the window itself says so, and not what is in it.
            for node in state.tree_state.interactive_nodes:
                node.metadata["is_disabled"] = True
        return state

    def _close_tooltip(self, x: int, y: int) -> None:
        """Move the pointer away, as it does on its way to the next place.

        Otherwise a tooltip stays open, and gets the input for what it covers. It can belong to
        another program too.
        """
        if (self._menus or self._covering(x, y)) and posted_input.leave():
            sleep(_TOOLTIP_SECONDS)
            self._menus = window_capture.open_menus_of(self._selected(), self._list_windows())

    def click(
        self,
        loc: tuple[int, int] | list[int],
        button: str = "left",
        clicks: int = 1,
        hold: str = "",
    ) -> str:
        x, y = loc
        held = _keys_to_hold(hold) if hold else []
        if clicks:
            self._refuse_if_disabled()
        note = self._note_on_other_window()  # The click can close it, so read its title now.
        self._close_tooltip(x, y)
        window = self._window_at(x, y)
        if window == self._selected().handle:
            self._activate()
        self._uncover(x, y)
        part = posted_input.title_bar_part_at(window, x, y)
        if part is not None and not self._is_title_bar_of_java(window, part, x, y):
            self._click_title_bar(window, part, button, clicks)
        else:
            posted_input.click(window, x, y, button, clicks, held)
        self._keep_one_active()
        return note

    def type(self, *arguments: Any, **options: Any) -> str:
        self._refuse_if_disabled()
        note = self._note_on_other_window()
        return f"{super().type(*arguments, **options)} {note}".strip()

    @staticmethod
    def _is_title_bar_of_java(window: int, part: int, x: int, y: int) -> bool:
        """Whether a Java program draws its title bar itself, and may have buttons in it.

        Rider has its main menu there. It says of the buttons too that they are title bar.
        """
        if part != win32con.HTCAPTION or not win32gui.GetClassName(window).startswith("SunAwt"):
            return False
        left, top = win32gui.ScreenToClient(window, (x, y))
        _, _, width, height = win32gui.GetClientRect(window)
        return 0 <= left < width and 0 <= top < height

    def _click_title_bar(self, window: int, part: int, button: str, clicks: int) -> None:
        command = _TITLE_BAR_COMMANDS.get(part)
        if command is None or button != "left" or clicks != 1:
            raise ValueError(
                "That is the title bar or border of the window. On a hidden desktop only a single "
                "left click on its close, minimize and maximize buttons works."
            )
        if command == win32con.SC_MAXIMIZE and uia.IsZoomed(window):
            command = win32con.SC_RESTORE
        win32gui.PostMessage(window, win32con.WM_SYSCOMMAND, command, 0)
        posted_input.settle(window)

    def scroll(
        self,
        loc: tuple[int, int] | None = None,
        type: Literal["horizontal", "vertical"] = "vertical",
        direction: Literal["up", "down", "left", "right"] = "down",
        wheel_times: int = 1,
    ) -> str:
        if direction not in (("up", "down") if type == "vertical" else ("left", "right")):
            raise ValueError(f"Invalid direction for {type} scrolling: {direction}")
        if wheel_times < 1:
            raise ValueError("wheel_times must be 1 or more")
        if not loc:
            raise ValueError("On a hidden desktop Scroll needs loc or label: it has no pointer.")
        x, y = loc
        self._close_tooltip(x, y)
        window = self._window_at(x, y)
        self._uncover(x, y)
        posted_input.scroll(window, x, y, direction, wheel_times)
        return self._note_on_other_window()

    def shortcut(self, shortcut: str) -> str:
        *held, key = _shortcut_to_vks(shortcut)
        if _uses_clipboard(key, held) and not self._has_own_clipboard():
            raise ValueError(
                f"{shortcut} would use the clipboard, which this program shares with the user. "
                "Nothing was pressed. Type enters text without the clipboard."
            )
        if _is_for_windows(key, held):
            raise ValueError(
                f"{shortcut} is handled by Windows itself, only on the desktop that is shown. "
                "Nothing was pressed."
            )
        note = self._note_on_other_window()
        self._press(key, held)
        return note

    def _has_own_clipboard(self) -> bool:
        """Whether the window that gets the keys uses another clipboard than the user.

        That can be one of another process, such as a web view or the editor of a plugin in an IDE.
        """
        window = posted_input.focused_window(self._selected().handle)
        return self._in_program.has_own_clipboard(window)

    def _press(self, key: int, held: list[int]) -> None:
        window = self._selected().handle
        self._activate()
        focused = posted_input.focused_window(window)
        posted_input.press(focused, key, held, extended=key in _EXTENDED_VKS)
        posted_input.settle(window)
        self._keep_one_active()

    def _click_at(self, x: int, y: int) -> None:
        self.click((x, y))

    def _send_keys(self, keys: str, interval: float = 0, waitTime: float = 0) -> None:
        held: list[int] = []
        for name, character in _SENT_KEY.findall(keys):
            modifier = _MODIFIER_VKS.get(name.lower())
            if modifier is not None:
                held.append(modifier)
                continue
            if name in ("{", "}"):
                character = name
            if character:
                window = self._selected().handle
                posted_input.write(posted_input.focused_window(window), character)
            else:
                self._press(uia.SpecialKeyNames[name.upper()], held)
            held = []
        sleep(waitTime)

    def _paste_text(
        self, text: str, control: uia.Control | None = None, clear: bool = False
    ) -> tuple[str, bool] | None:
        """Send all characters at once. The clipboard belongs to the user of the shown desktop."""
        field = self._focused_control() if control is None else control
        before = self._read_value(field)
        posted_input.write(posted_input.focused_window(self._selected().handle), text)
        self._wait_for_paste(field, before, text)
        answer = self._read_back(control, text, clear, has_control_chars=False)
        if answer[1] or control is not None:
            return answer
        # The text can have opened a box that took the focus. Compared with the field from before
        # it, the answer says so. A focus that only settles late still gets the check above.
        return self._read_back(field, text, clear, has_control_chars=False)

    def _focused_control(self) -> uia.Control | None:
        # GetFocusedControl() answers for the desktop that is shown.
        window = self._selected().handle
        focused = posted_input.focused_window(window)
        try:
            control = uia.ControlFromHandle(focused)
            if focused != window:
                return control
            return control.FindFirst(
                uia.TreeScope.TreeScope_Descendants,
                uia.CreatePropertyCondition(uia.PropertyId.HasKeyboardFocusProperty, True),
            )
        except Exception:
            return None

    def _focused_element_at(self, x: int, y: int) -> uia.Control | None:
        focused = self._focused_control()
        try:
            return focused if focused and focused.BoundingRectangle.contains(x, y) else None
        except Exception:
            return None
