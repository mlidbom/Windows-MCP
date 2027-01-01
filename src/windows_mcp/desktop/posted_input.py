"""Click, scroll and press keys by posting the messages that Windows sends for real input.

SendInput and SetCursorPos work only on the desktop that is shown. A posted message reaches a window
on any desktop, and leaves the mouse, keyboard and focus of the user alone. What Windows does with
real input before a program gets it, such as global hotkeys, does not happen.
"""

import ctypes
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from ctypes import wintypes
from time import monotonic, sleep

import pywintypes
import win32api
import win32con
import win32gui
import win32process

__all__ = [
    "activate",
    "active_window",
    "bring_to_front",
    "click",
    "focused_window",
    "leave",
    "press",
    "process_of",
    "scroll",
    "settle",
    "thread_of",
    "title_bar_part_at",
    "write",
]

#: A program that does not handle a message for this long is not waited for any longer.
_ANSWER_TIMEOUT_MS = 3000
#: How long a program gets to take posted messages from its queue.
_SETTLE_SECONDS = 0.05
#: How long to wait for room in the queue of a program, which holds 10,000 messages.
_QUEUE_SECONDS = 10.0
#: How long keys are held down before a click. Visual Studio only makes a link of a name under the
#: pointer while Ctrl is down, and takes a moment for that.
_KEYS_SECONDS = 0.3
#: How long a program gets to show a list of its tabs while Ctrl is down.
_TAB_LIST_SECONDS = 0.5
_ERROR_NOT_ENOUGH_QUOTA = 1816
_IN_MENU = win32con.GUI_INMENUMODE | win32con.GUI_SYSTEMMENUMODE | win32con.GUI_POPUPMENUMODE
_WM_MOUSEHWHEEL = 0x020E
_WHEEL_DELTA = 120
_SMTO_ABORTIFHUNG = 0x0002
#: Windows assigns no key to this code.
_NO_KEY = 0xE8
#: A program can ask for either Ctrl key or for the left one.
_LEFT_KEYS = {
    win32con.VK_SHIFT: win32con.VK_LSHIFT,
    win32con.VK_CONTROL: win32con.VK_LCONTROL,
    win32con.VK_MENU: win32con.VK_LMENU,
}
#: The modifier keys and mouse buttons, which change what a click or key means.
_HOLDABLE_KEYS = (
    *_LEFT_KEYS,
    *_LEFT_KEYS.values(),
    win32con.VK_RSHIFT,
    win32con.VK_RCONTROL,
    win32con.VK_RMENU,
    win32con.VK_LWIN,
    win32con.VK_RWIN,
    win32con.VK_LBUTTON,
    win32con.VK_RBUTTON,
    win32con.VK_MBUTTON,
)
#: The flags for keys in a mouse message. There is none for Alt.
_KEY_FLAGS = {
    win32con.VK_SHIFT: win32con.MK_SHIFT,
    win32con.VK_CONTROL: win32con.MK_CONTROL,
}
#: Button: message when it goes down, when it goes up, for the second click, and its flag.
_BUTTONS = {
    "left": (
        win32con.WM_LBUTTONDOWN,
        win32con.WM_LBUTTONUP,
        win32con.WM_LBUTTONDBLCLK,
        win32con.MK_LBUTTON,
    ),
    "right": (
        win32con.WM_RBUTTONDOWN,
        win32con.WM_RBUTTONUP,
        win32con.WM_RBUTTONDBLCLK,
        win32con.MK_RBUTTON,
    ),
    "middle": (
        win32con.WM_MBUTTONDOWN,
        win32con.WM_MBUTTONUP,
        win32con.WM_MBUTTONDBLCLK,
        win32con.MK_MBUTTON,
    ),
}


class _GuiThreadInfo(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("active", wintypes.HWND),
        ("focus", wintypes.HWND),
        ("capture", wintypes.HWND),
        ("menu_owner", wintypes.HWND),
        ("move_size", wintypes.HWND),
        ("caret", wintypes.HWND),
        ("caret_box", wintypes.RECT),
    ]


# A library of its own, so that the argument types do not change those of other modules.
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(_GuiThreadInfo)]
_user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
_user32.SetActiveWindow.argtypes = [wintypes.HWND]
_user32.SetActiveWindow.restype = wintypes.HWND
_user32.PhysicalToLogicalPointForPerMonitorDPI.argtypes = [
    wintypes.HWND,
    ctypes.POINTER(wintypes.POINT),
]
_user32.GetWindowDpiAwarenessContext.argtypes = [wintypes.HWND]
_user32.GetWindowDpiAwarenessContext.restype = ctypes.c_void_p
_user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
_user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
_user32.GetKeyboardState.argtypes = [ctypes.c_void_p]
_user32.SetKeyboardState.argtypes = [ctypes.c_void_p]
_user32.SendMessageTimeoutW.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_size_t),
]
_user32.SendMessageTimeoutW.restype = wintypes.LPARAM


def _post(handle: int, message: int, wparam: int, lparam: int) -> None:
    """Post a message, and wait for room when the queue of the program is full."""
    deadline = monotonic() + _QUEUE_SECONDS
    while True:
        try:
            win32gui.PostMessage(handle, message, wparam, lparam)
            return
        except pywintypes.error as error:
            if error.winerror != _ERROR_NOT_ENOUGH_QUOTA or monotonic() >= deadline:
                raise
            sleep(_SETTLE_SECONDS)


def _ask(handle: int, message: int, lparam: int = 0) -> int | None:
    """Send a message and return the answer, or None when the program gives none in time."""
    answer = ctypes.c_size_t()
    if not _user32.SendMessageTimeoutW(
        handle, message, 0, lparam, _SMTO_ABORTIFHUNG, _ANSWER_TIMEOUT_MS, ctypes.byref(answer)
    ):
        return None
    return ctypes.c_ssize_t(answer.value).value


def _pack(x: int, y: int) -> int:
    return (y & 0xFFFF) << 16 | (x & 0xFFFF)


def settle(handle: int, messages: int = 1) -> None:
    """Wait until a program has handled the last messages that were posted to it.

    A program answers a sent message whenever it looks into its queue, and takes one posted
    message at each look. One answer more than there are messages shows that it took them all.
    """
    sleep(_SETTLE_SECONDS)
    for _ in range(messages + 1):
        if _ask(handle, win32con.WM_NULL) is None:
            return
        sleep(0.001)  # So that the next one is not answered in the same look.


@contextmanager
def _as_seen_by(handle: int, x: int, y: int) -> Iterator[tuple[int, int]]:
    """Give a place on the screen as the program of a window sees it, for calls that take it.

    Windows enlarges programs that do not support the scaling of their display. Such a program
    counts in its own, smaller pixels. Meanwhile this thread does too: otherwise, Windows would
    convert the place in a posted message once more.
    """
    point = wintypes.POINT(x, y)
    _user32.PhysicalToLogicalPointForPerMonitorDPI(handle, ctypes.byref(point))
    before = _user32.SetThreadDpiAwarenessContext(_user32.GetWindowDpiAwarenessContext(handle))
    try:
        yield point.x, point.y
    finally:
        _user32.SetThreadDpiAwarenessContext(before)


def title_bar_part_at(handle: int, x: int, y: int) -> int | None:
    """Return the WM_NCHITTEST code of the title bar or border at a screen position, else None."""
    with _as_seen_by(handle, x, y) as place:
        part = _ask(handle, win32con.WM_NCHITTEST, _pack(*place))
    return None if part in (None, win32con.HTCLIENT) or part <= 0 else part


def process_of(handle: int) -> int:
    """Return the process that a window belongs to."""
    return win32process.GetWindowThreadProcessId(handle)[1]


def _control_at(handle: int, place: tuple[int, int]) -> int:
    """Return the innermost child window at a place on the screen, or *handle* itself."""
    # A web view belongs to the process of its browser. That of an Avalonia program is inside a
    # transparent window, which is skipped below as if it let the click through to the program.
    front = win32gui.WindowFromPoint(place)
    if (
        front
        and win32gui.GetAncestor(front, win32con.GA_ROOT) == handle
        and process_of(front) != process_of(handle)
    ):
        return front
    skip = win32con.CWP_SKIPINVISIBLE | win32con.CWP_SKIPDISABLED | win32con.CWP_SKIPTRANSPARENT
    while True:
        child = win32gui.ChildWindowFromPointEx(
            handle, win32gui.ScreenToClient(handle, place), skip
        )
        if not child or child == handle:
            return handle
        handle = child


#: The window that the pointer was last moved to.
_pointed_at = 0


def _point_at(control: int) -> bool:
    """Tell the window that had the pointer that it has left, if *control* is another one.

    Windows sends this with 0, and the DLL in the program drops that (see in_program.py), so the
    pointer stays until it goes elsewhere. Returns whether a window was told.
    """
    global _pointed_at
    before, _pointed_at = _pointed_at, control
    if before in (0, control) or not win32gui.IsWindow(before):
        return False
    _post(before, win32con.WM_MOUSELEAVE, 1, 0)
    return True


def leave() -> bool:
    """Move the pointer away from all windows. Returns whether one had it."""
    before = _pointed_at
    if not _point_at(0):
        return False
    settle(before)
    return True


def _inside(control: int, place: tuple[int, int]) -> int:
    return _pack(*win32gui.ScreenToClient(control, place))


def click(handle: int, x: int, y: int, button: str, clicks: int, keys: Sequence[int] = ()) -> None:
    """Click what a top-level window has at a screen position. No clicks only moves there.

    The modifier *keys* are held down meanwhile.
    """
    down, up, second, held = _BUTTONS[button]
    flags = sum(_KEY_FLAGS.get(key, 0) for key in keys)
    thread = thread_of(handle)
    with _as_seen_by(handle, x, y) as place:
        # A window that has captured the mouse gets what is for the others of its thread too, such
        # as the main window of a WPF program while one of its menus is open.
        captured = _captured_by(thread)
        control = captured or _control_at(handle, place)
        inside = _inside(control, place)
        if not win32gui.GetClassLong(control, win32con.GCL_STYLE) & win32con.CS_DBLCLKS:
            # Windows sends the message for a second click only to those that want it.
            second = down
        # Without a pause: a window that asks to be told when the pointer leaves is told so at once,
        # because the real pointer is elsewhere, and may then drop the click. That is so in a program
        # that the DLL could not be loaded into (see in_program.py).
        _point_at(control)
        if thread_of(control) != thread:
            handle = control  # It is that program which has to see the keys.
        settle(handle)  # The state of the keys has to change after what was posted before.
        with _only_held(handle, keys, messages=1 + 2 * clicks):
            _post(control, win32con.WM_MOUSEMOVE, flags, inside)
            if keys:
                sleep(_KEYS_SECONDS)
            for index in range(clicks):
                _post(control, second if index % 2 else down, held | flags, inside)
                if captured:
                    # That can have closed it, and what is under it can have captured the mouse now.
                    settle(handle)
                    control = _captured_by(thread) or control
                    if not win32gui.IsWindow(control):
                        break
                    inside = _inside(control, place)
                _post(control, up, flags, inside)


def scroll(handle: int, x: int, y: int, direction: str, times: int) -> None:
    """Turn the mouse wheel over what a top-level window has at a screen position."""
    message = win32con.WM_MOUSEWHEEL if direction in ("up", "down") else _WM_MOUSEHWHEEL
    delta = _WHEEL_DELTA if direction in ("up", "right") else -_WHEEL_DELTA
    with _as_seen_by(handle, x, y) as place:
        control = _control_at(handle, place)
        _point_at(control)
        settle(handle)
        with _only_held(handle, (), messages=1 + times):
            # WPF scrolls only what the pointer has been moved to.
            _post(control, win32con.WM_MOUSEMOVE, 0, _inside(control, place))
            for _ in range(times):
                _post(control, message, _pack(0, delta), _pack(*place))


def thread_of(handle: int) -> int:
    """Return the thread that a window belongs to."""
    return win32process.GetWindowThreadProcessId(handle)[0]


def _info_of(thread: int) -> _GuiThreadInfo:
    info = _GuiThreadInfo(size=ctypes.sizeof(_GuiThreadInfo))
    _user32.GetGUIThreadInfo(thread, ctypes.byref(info))  # It stays empty when this fails.
    return info


def _captured_by(thread: int) -> int:
    """Return the window of a thread that has captured the mouse, or 0.

    The owner of an open menu of Windows itself has done so too, but the menu gets the clicks.
    """
    info = _info_of(thread)
    return 0 if info.flags & _IN_MENU else info.capture or 0


@contextmanager
def _shared_input(handle: int) -> Iterator[None]:
    """Share the active window and the state of the keys with the program of a window."""
    threads = win32api.GetCurrentThreadId(), thread_of(handle)
    if not _user32.AttachThreadInput(*threads, True):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        _user32.AttachThreadInput(*threads, False)


def active_window(thread: int) -> int:
    """Return the active window of a thread, or 0. It can be hidden: see HiddenDesktop."""
    return _info_of(thread).active or 0


def activate(handle: int) -> None:
    """Make a top-level window the active one of its program, as a real click does."""
    if active_window(thread_of(handle)) != handle:
        with _shared_input(handle):
            _user32.SetActiveWindow(handle)


def _is_topmost(handle: int) -> bool:
    return bool(win32gui.GetWindowLong(handle, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOPMOST)


def bring_to_front(handle: int) -> None:
    """Put a top-level window and those that it owns in front of those of other programs.

    Only a program in the foreground may ask Windows for that, and there is none on a hidden
    desktop. To make the window topmost for a moment does the same.
    """
    flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE
    if _is_topmost(handle):
        win32gui.SetWindowPos(handle, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)
        return
    topmost: list[int] = []

    def find(window: int, _: object) -> bool:
        if win32gui.GetWindow(window, win32con.GW_OWNER) == handle and _is_topmost(window):
            topmost.append(window)
        return True

    win32gui.EnumWindows(find, None)
    for order in (win32con.HWND_TOPMOST, win32con.HWND_NOTOPMOST):
        win32gui.SetWindowPos(handle, order, 0, 0, 0, 0, flags)
    # Windows changes those that it owns too, such as its menus.
    for window in reversed(topmost):
        flags |= win32con.SWP_NOOWNERZORDER
        win32gui.SetWindowPos(window, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)


def focused_window(handle: int) -> int:
    """Return the child of a top-level window that gets the keys, or the window itself."""
    focused = _info_of(thread_of(handle)).focus
    if focused and win32gui.GetAncestor(focused, win32con.GA_ROOT) == handle:
        return focused
    return handle


@contextmanager
def _only_held(handle: int, keys: Sequence[int], messages: int) -> Iterator[None]:
    """Let a program see exactly these keys as held down, for the messages posted meanwhile.

    A program reads that from its own state of the keyboard, which posted messages do not change.
    That state can also hold a key that nobody pressed for this program, and a click would then
    count as Ctrl+click. The keys stay as they are set until it has handled the *messages*.
    """
    with _shared_input(handle):
        state = (ctypes.c_ubyte * 256)()
        _user32.GetKeyboardState(state)
        for key in _HOLDABLE_KEYS:
            state[key] = 0
        released = (ctypes.c_ubyte * 256)(*state)
        for key in keys:
            state[key] = state[_LEFT_KEYS.get(key, key)] = 0x80
        _user32.SetKeyboardState(state)
        try:
            yield
            settle(handle, messages)
        finally:
            _user32.SetKeyboardState(released)


def _post_key(handle: int, key: int, *, down: bool, extended: bool, alt: bool) -> None:
    if down:
        message = win32con.WM_SYSKEYDOWN if alt else win32con.WM_KEYDOWN
    else:
        message = win32con.WM_SYSKEYUP if alt else win32con.WM_KEYUP
    lparam = 1 | win32api.MapVirtualKey(key, 0) << 16 | extended << 24 | alt << 29
    _post(handle, message, key, lparam if down else lparam | 0xC0000000)


def _list_of_tabs(thread: int, handle: int) -> int:
    """Return the window that a program opens while Ctrl+Tab is down, or *handle* if it opens none.

    Visual Studio shows a list of its tabs then, and switches to one when the list is told that Ctrl
    is released.
    """
    main = win32gui.GetAncestor(handle, win32con.GA_ROOT)
    deadline = monotonic() + _TAB_LIST_SECONDS
    while monotonic() < deadline:
        focused = _info_of(thread).focus
        # The main window can have the focus for a moment before the list does.
        if focused and win32gui.GetAncestor(focused, win32con.GA_ROOT) != main:
            settle(focused)
            return focused
        sleep(0.01)
    return handle


def press(handle: int, key: int, held: Sequence[int] = (), *, extended: bool = False) -> None:
    """Press and release a key, by its virtual key code, while others are held down."""
    keys = (*held, key)
    alt = win32con.VK_MENU in keys and win32con.VK_CONTROL not in keys
    thread = thread_of(handle)
    settle(handle)  # The state of the keys has to change after what was posted before.
    with _only_held(handle, held, messages=1):
        for it in keys:
            _post_key(handle, it, down=True, extended=extended and it == key, alt=alt)
        # The program makes the character from the press. If the release came before it, a key that
        # chooses a menu item would close the menu, and its character would go to the text.
        settle(handle, len(keys) + 1)
        if key == win32con.VK_TAB and win32con.VK_CONTROL in held:
            handle = _list_of_tabs(thread, handle)
        if not win32gui.IsWindow(handle):
            return  # The key has closed it.
        _post_key(handle, key, down=False, extended=extended, alt=alt)
        if held:
            settle(handle)  # It can be the list of tabs, which the end of this block does not ask.
    # A program that is told of the release of Ctrl can ask whether it is still down.
    for it in reversed(held):
        if win32gui.IsWindow(handle):
            _post_key(handle, it, down=False, extended=False, alt=alt)


def write(handle: int, text: str) -> None:
    """Type characters, without the clipboard. A line break or tab has to be pressed as a key."""
    # After a key that it handled, Avalonia drops all characters until the next key. Real typing
    # brings one with every character.
    _post_key(handle, _NO_KEY, down=True, extended=False, alt=False)
    _post_key(handle, _NO_KEY, down=False, extended=False, alt=False)
    units = text.encode("utf-16-le")
    for index in range(0, len(units), 2):
        _post(handle, win32con.WM_CHAR, int.from_bytes(units[index : index + 2], "little"), 1)
