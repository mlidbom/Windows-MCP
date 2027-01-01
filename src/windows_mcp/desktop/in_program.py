"""Load _in_program.dll into the programs on a hidden desktop.

Three things there can only be changed from inside a program:

- Windows tells a program at once that the pointer has left its window, because the real one is on
  the desktop that is shown. So nothing appears that needs the pointer to stay, such as a tooltip.
- Windows does not say where the pointer is, or that a mouse button is down. Java and WPF ask for
  that at every click: Java then clicks somewhere else, and WPF mostly ignores the click.
- The program uses the clipboard of the user.

The DLL drops the message about the pointer, answers for Windows with the last place of the pointer
that was posted, and moves the process to another window station, which has a clipboard of its own
(see window_station.py). Its windows stay where they are.

This runs in the server of a hidden desktop only, and reaches only programs with a window there. A
program that the DLL cannot be loaded into still works, but without all that.
"""

import ctypes
import hashlib
import logging
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from pathlib import Path
from time import monotonic, sleep

import pywintypes
import win32api
import win32con
import win32gui
import win32process
import win32service

from windows_mcp.desktop import posted_input, window_station
from windows_mcp.infrastructure.config import CONFIG_DIR

logger = logging.getLogger(__name__)

__all__ = ["STATION_ENV", "InProgram"]

#: The name of the window station for the programs, set by the server that starts this one.
STATION_ENV = "WINDOWS_MCP_CLIPBOARD_STATION"

_DLL = Path(__file__).with_name("_in_program.dll")
_WH_GETMESSAGE = 3
_IMAGE_FILE_MACHINE_AMD64 = 0x8664
_DESKTOP_OF_THE_USER = "default"
_USE_STATION = "WindowsMCP.UseWindowStation"
_STATION = "WindowsMCP.WindowStation"
#: How long a program gets to say which window station it uses.
_ANSWER_SECONDS = 1.0
#: A program that does not answer is not asked again at every call.
_MOST_TRIES = 3
#: Programs use these, but the windows belong to Windows.
_IGNORED_CLASSES = frozenset(
    {"ConsoleWindowClass", "PseudoConsoleWindow", "IME", "MSCTFIME UI", "Intermediate D3D Window"}
)
#: The starts of the window classes of programs that stay in their window station. In another one,
#: Windows Forms refuses to show any dialog, and nothing that Java or WPF draws appears any more.
_NEED_OWN_STATION = ("WindowsForms10.", "SunAwt", "HwndWrapper[")

# Libraries of its own, so that the argument types do not change those of other modules.
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32.SetWindowsHookExW.argtypes = [
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.HMODULE,
    wintypes.DWORD,
]
_user32.SetWindowsHookExW.restype = wintypes.HANDLE
_user32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
_user32.GetPropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
_user32.GetPropW.restype = ctypes.c_void_p
_user32.RemovePropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
_user32.RemovePropW.restype = ctypes.c_void_p
_kernel32.GetProcAddress.argtypes = [wintypes.HMODULE, ctypes.c_char_p]
_kernel32.GetProcAddress.restype = ctypes.c_void_p
_kernel32.IsWow64Process2.argtypes = [
    wintypes.HANDLE,
    ctypes.POINTER(wintypes.USHORT),
    ctypes.POINTER(wintypes.USHORT),
]


def _hash(name: str) -> int:
    """The hash that the DLL makes of the name of a window station (FNV-1a)."""
    value = 2166136261
    for character in name:
        value = (value ^ ord(character)) * 16777619 & 0xFFFFFFFF
    return value


def _copy_for_this_version() -> Path:
    """Copy the DLL to a path that no other version of it has, and return that path.

    A program keeps the DLL until it ends, which can be after an update of this server. Windows
    takes another DLL at the same path for the one that the program has, and would call it at an
    address of the new one.
    """
    content = _DLL.read_bytes()
    copy = CONFIG_DIR / "in-program" / f"{hashlib.sha256(content).hexdigest()[:16]}.dll"
    if not copy.is_file() or copy.read_bytes() != content:
        copy.parent.mkdir(parents=True, exist_ok=True)
        written = copy.with_suffix(f".{os.getpid()}")
        written.write_bytes(content)
        try:
            written.replace(copy)
        except PermissionError:  # Another server was faster, and has loaded it already.
            written.unlink()
    return copy


def _runs_the_dll(process_id: int) -> bool:
    """Whether a process is a 64-bit one for x64, as the DLL is.

    Windows runs the hook for others in this process instead, and they wait for it.
    """
    query = win32con.PROCESS_QUERY_LIMITED_INFORMATION
    process = win32api.OpenProcess(query, False, process_id)
    emulated, native = wintypes.USHORT(), wintypes.USHORT()
    if not _kernel32.IsWow64Process2(int(process), ctypes.byref(emulated), ctypes.byref(native)):
        return False
    return not emulated.value and native.value == _IMAGE_FILE_MACHINE_AMD64


def _name_of_desktop() -> str:
    desktop = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
    return win32service.GetUserObjectInformation(desktop, win32con.UOI_NAME)


class InProgram:
    """Keeps the DLL loaded in every program that has a window on this desktop."""

    def __init__(self) -> None:
        # Windows removes a hook when the thread that set it ends, and those of the tools do.
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="in-program")
        self._library: ctypes.WinDLL | None = None
        self._station = 0
        self._station_hash = 0
        self._users_station = _hash(window_station.name_of_own())
        self._hooks: dict[int, int] = {}  # By thread.
        self._staying: set[int] = set()  # The programs that need the window station of the user.
        #: To change the window station, by process and by whether it is among these.
        self._tries: dict[tuple[int, bool], int] = {}
        self._refused: set[int] = set()
        self._use_station = win32gui.RegisterWindowMessage(_USE_STATION)
        if _name_of_desktop().casefold() == _DESKTOP_OF_THE_USER:
            return  # Someone named it as a hidden one. The programs of the user stay as they are.
        try:
            self._library = ctypes.WinDLL(str(_copy_for_this_version()))
            self._hook = _kernel32.GetProcAddress(self._library._handle, b"Hook")
        except OSError:
            logger.warning("Programs work without tooltips and with the user's clipboard: %s", _DLL)
            logger.debug("The DLL could not be loaded", exc_info=True)
        if name := os.environ.get(STATION_ENV):
            try:
                self._station = window_station.open_existing(name)
                self._station_hash = _hash(name)
            except OSError:
                logger.warning("The window station %s could not be opened", name, exc_info=True)

    def load(self) -> None:
        """Load the DLL into the programs that do not have it yet. Never raises."""
        if self._library is None:
            return
        try:
            self._thread.submit(self._load).result()
        except Exception:
            logger.warning("The DLL was not loaded into all programs", exc_info=True)

    def has_own_clipboard(self, handle: int) -> bool:
        """Whether the program of a window has just said that it does not use that of the user."""
        if posted_input.thread_of(handle) not in self._hooks:
            return False
        return self._answer(handle) not in (None, self._users_station)

    def _load(self) -> None:
        windows = _windows_by_process()
        threads = {thread for found in windows.values() for thread in found}
        for thread in self._hooks.keys() - threads:
            _user32.UnhookWindowsHookEx(self._hooks.pop(thread))
        self._staying &= windows.keys()
        self._tries = {it: tries for it, tries in self._tries.items() if it[0] in windows}
        self._refused &= windows.keys()
        for process_id, found in windows.items():
            if process_id in self._refused:
                continue
            try:
                self._load_into(process_id, found)
            except pywintypes.error as error:  # It has ended, or has higher rights.
                logger.info("The DLL was not loaded into process %s: %s", process_id, error)
                self._refused.add(process_id)
        self._change_stations(windows)

    def _load_into(self, process_id: int, windows: dict[int, list[int]]) -> None:
        if not self._hooks.keys() & windows.keys() and not _runs_the_dll(process_id):
            self._refused.add(process_id)
            return
        for thread in windows.keys() - self._hooks.keys():
            hook = _user32.SetWindowsHookExW(
                _WH_GETMESSAGE, self._hook, self._library._handle, thread
            )
            if hook:
                self._hooks[thread] = hook
            else:
                error = ctypes.WinError(ctypes.get_last_error())
                logger.info("The DLL was not loaded into thread %s: %s", thread, error)

    def _change_stations(self, windows: dict[int, dict[int, list[int]]]) -> None:
        """Give the programs that still use the clipboard of the user another one, all the same.

        Those that need the window station of the user go back to it if they were moved. That
        happens if they showed something else first, such as a message box of Windows.
        """
        users, shared = window_station.own(), []
        for process_id, found in windows.items():
            handles = [it for thread in found.keys() & self._hooks.keys() for it in found[thread]]
            if any(_class_of(it).startswith(_NEED_OWN_STATION) for it in handles):
                self._staying.add(process_id)
            stays = process_id in self._staying
            tries = self._tries.get((process_id, stays), 0)
            if not handles or tries >= _MOST_TRIES:
                continue
            answer = self._answer(handles[0])
            self._tries[process_id, stays] = tries + 1 if answer is None else _MOST_TRIES
            if stays:
                if answer not in (None, self._users_station):
                    self._change_station(process_id, handles[0], users, self._users_station)
            elif answer == self._users_station:
                shared.append((process_id, handles[0]))
            elif answer is not None:
                self._use_that_of_another_server(answer)
        for process_id, handle in shared if self._station else ():
            self._change_station(process_id, handle, self._station, self._station_hash)

    def _use_that_of_another_server(self, station_hash: int) -> None:
        """Use the window station that a program got from another server on this desktop.

        That can be an earlier one of the same client. To change it would lose what was copied.
        """
        if station_hash == self._station_hash:
            return
        for name in win32service.EnumWindowStations():
            if _hash(name) == station_hash:
                self._station, self._station_hash = window_station.open_existing(name), station_hash

    def _change_station(
        self, process_id: int, handle: int, station: int, station_hash: int
    ) -> None:
        try:
            process = win32api.OpenProcess(win32con.PROCESS_DUP_HANDLE, False, process_id)
            # The handle is one of the program. The object that comes with it would close the handle
            # with the same number in this process, so it must not keep it.
            duplicate = win32api.DuplicateHandle(
                win32api.GetCurrentProcess(),
                station,
                process,
                0,
                False,
                win32con.DUPLICATE_SAME_ACCESS,
            ).Detach()
        except pywintypes.error as error:  # It has ended, or has higher rights.
            logger.info("Process %s keeps its clipboard: %s", process_id, error)
            return
        if self._answer(handle, duplicate) != station_hash:
            logger.info("Process %s did not change to another clipboard", process_id)

    def _answer(self, handle: int, station: int = 0) -> int | None:
        """Ask the DLL for the window station of a program, after changing it if one is given."""
        _user32.RemovePropW(handle, _STATION)
        win32gui.PostMessage(handle, self._use_station, station, 0)
        deadline = monotonic() + _ANSWER_SECONDS
        while monotonic() < deadline:
            if answer := _user32.GetPropW(handle, _STATION):
                return answer
            sleep(0.005)
        return None


def _windows_by_process() -> dict[int, dict[int, list[int]]]:
    """Return the visible windows on this desktop, and all in them, by process and thread."""
    found: dict[int, dict[int, list[int]]] = {}

    def add(handle: int, _: object) -> bool:
        thread, process_id = win32process.GetWindowThreadProcessId(handle)
        if process_id not in (0, os.getpid()) and _class_of(handle) not in _IGNORED_CLASSES:
            found.setdefault(process_id, {}).setdefault(thread, []).append(handle)
        return True

    def add_with_children(handle: int, _: object) -> bool:
        if win32gui.IsWindowVisible(handle):
            add(handle, None)
            _enumerate(lambda callback: win32gui.EnumChildWindows(handle, callback, None), add)
        return True

    _enumerate(lambda callback: win32gui.EnumWindows(callback, None), add_with_children)
    return found


def _enumerate(enumerate_with: Callable, callback: Callable) -> None:
    try:
        enumerate_with(callback)
    except win32gui.error:
        pass  # There are none, or one was closed meanwhile.


def _class_of(handle: int) -> str:
    try:
        return win32gui.GetClassName(handle)
    except win32gui.error:  # It was closed meanwhile.
        return ""
