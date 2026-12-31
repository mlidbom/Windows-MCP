"""Experiment, not for merging: load a small DLL into the programs on a hidden desktop.

The DLL drops the WM_MOUSELEAVE that Windows posts there at once, and moves the process of the
program to another window station, which has a clipboard apart from the user's. WINDOWS_MCP_HESK_DLL
is the path of the DLL. WINDOWS_MCP_HESK_ROOTS lists the process ids that it may be loaded into,
with their descendants. Without both, nothing is loaded.
"""

import ctypes
import logging
import os
from ctypes import wintypes
from dataclasses import dataclass, field
from time import monotonic, sleep

import psutil
import win32api
import win32con
import win32gui
import win32process
import win32security

logger = logging.getLogger(__name__)

__all__ = ["HeskDll", "ProcessOnHesk", "from_environment"]

_WH_GETMESSAGE = 3
_LOGON32_LOGON_NEW_CREDENTIALS = 9
_LOGON32_PROVIDER_WINNT50 = 3
_WINSTA_ALL_ACCESS = 0xF037F
_UOI_NAME = 2
_USE = "HeskExperiment.UseClipboardOf"
_STATION, _SEQUENCE = "HeskExperiment.Station", "HeskExperiment.Sequence"
#: Hooking these is refused, or of no use.
_SKIPPED_CLASSES = frozenset(
    {"ConsoleWindowClass", "PseudoConsoleWindow", "IME", "MSCTFIME UI", "Intermediate D3D Window"}
)

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32.CreateWindowStationW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
]
_user32.CreateWindowStationW.restype = wintypes.HANDLE
_user32.GetProcessWindowStation.restype = wintypes.HANDLE
_user32.GetUserObjectInformationW.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.c_void_p,
]
_user32.SetWindowsHookExW.argtypes = [
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.HMODULE,
    wintypes.DWORD,
]
_user32.SetWindowsHookExW.restype = wintypes.HANDLE
_user32.GetPropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
_user32.GetPropW.restype = ctypes.c_void_p
_user32.RemovePropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
_user32.RemovePropW.restype = ctypes.c_void_p
_kernel32.GetProcAddress.argtypes = [wintypes.HMODULE, ctypes.c_char_p]
_kernel32.GetProcAddress.restype = ctypes.c_void_p


def _name_of(station: int) -> str:
    name = ctypes.create_unicode_buffer(256)
    _user32.GetUserObjectInformationW(station, _UOI_NAME, name, 512, None)
    return name.value


def _hash(name: str) -> int:
    """FNV-1a, as the DLL computes it of the name of its window station."""
    value = 2166136261
    for character in name:
        value = (value ^ ord(character)) * 16777619 & 0xFFFFFFFF
    return value


def _new_station() -> int:
    """Create a window station in a logon session of its own, as runas /netonly makes one."""
    token = win32security.LogonUser(
        "nobody", "nowhere", "nothing", _LOGON32_LOGON_NEW_CREDENTIALS, _LOGON32_PROVIDER_WINNT50
    )
    win32security.ImpersonateLoggedOnUser(token)
    try:
        station = _user32.CreateWindowStationW(None, 0, _WINSTA_ALL_ACCESS, None)
        error = ctypes.get_last_error()
    finally:
        win32security.RevertToSelf()
    if not station:
        raise ctypes.WinError(error)
    return station


@dataclass
class ProcessOnHesk:
    """What is known of a process that the DLL was to be loaded into."""

    process_id: int
    name: str
    #: The window that reported the clipboard. It is proven to be another one only with that.
    window: int = 0
    has_own_clipboard: bool = False
    hooked_threads: set[int] = field(default_factory=set)
    problems: list[str] = field(default_factory=list)


class HeskDll:
    """Loads the DLL into programs, and gives them all one clipboard, apart from the user's."""

    def __init__(self, path: str, roots: set[int]) -> None:
        self._roots = roots
        self._library = ctypes.WinDLL(path)
        self._hook = _kernel32.GetProcAddress(self._library._handle, b"Hook")
        self._use = win32gui.RegisterWindowMessage(_USE)
        self._station = _new_station()
        self._expected = _hash(_name_of(self._station))
        if self._expected == _hash(_name_of(_user32.GetProcessWindowStation())):
            raise RuntimeError("The new window station is the user's")
        self._processes: dict[int, ProcessOnHesk] = {}
        self._refused: set[int] = set()

    def load(self) -> None:
        """Load the DLL into every permitted thread with a window on this desktop."""
        windows: list[int] = []

        def add(handle: int, _: object) -> bool:
            windows.append(handle)
            return True

        def add_with_children(handle: int, _: object) -> bool:
            if win32gui.IsWindowVisible(handle):
                windows.append(handle)
                try:
                    win32gui.EnumChildWindows(handle, add, None)
                except win32gui.error:
                    pass  # It has none, or was closed.
            return True

        win32gui.EnumWindows(add_with_children, None)
        for handle in windows:
            try:
                if win32gui.GetClassName(handle) not in _SKIPPED_CLASSES:
                    self._load_into(handle)
            except (win32gui.error, psutil.Error) as error:
                logger.info("window %s: %s", handle, error)

    def _load_into(self, handle: int) -> None:
        thread, process_id = win32process.GetWindowThreadProcessId(handle)
        if process_id in self._refused or not process_id:
            return
        known = self._processes.get(process_id)
        if known is None:
            process = psutil.Process(process_id)
            if not self._roots & {process_id, *(parent.pid for parent in process.parents())}:
                self._refused.add(process_id)
                logger.warning("Not loaded into %s: %s", process_id, process.name())
                return
            known = self._processes[process_id] = ProcessOnHesk(process_id, process.name())
        if thread not in known.hooked_threads:
            known.hooked_threads.add(thread)
            if not _user32.SetWindowsHookExW(
                _WH_GETMESSAGE, self._hook, self._library._handle, thread
            ):
                known.problems.append(
                    f"thread {thread}: {ctypes.WinError(ctypes.get_last_error())}"
                )
        if not known.has_own_clipboard and not known.window:
            self._give_clipboard(known, handle)

    def _give_clipboard(self, known: ProcessOnHesk, handle: int) -> None:
        known.window = handle
        try:
            process = win32api.OpenProcess(win32con.PROCESS_DUP_HANDLE, False, known.process_id)
            there = win32api.DuplicateHandle(
                win32api.GetCurrentProcess(),
                self._station,
                process,
                0,
                False,
                win32con.DUPLICATE_SAME_ACCESS,
            )
        except win32api.error as error:
            known.problems.append(f"window station: {error}")
            return
        known.has_own_clipboard = self._reported(handle, int(there)) == self._expected
        if not known.has_own_clipboard:
            known.problems.append("it did not report the other clipboard")

    def _reported(self, handle: int, station: int = 0) -> int | None:
        """Let the process report its window station, after changing to *station* if it is given."""
        _user32.RemovePropW(handle, _STATION)
        win32gui.PostMessage(handle, self._use, station, 0)
        deadline = monotonic() + 3
        while monotonic() < deadline:
            if value := _user32.GetPropW(handle, _STATION):
                return value
            sleep(0.01)
        return None

    def processes(self) -> list[ProcessOnHesk]:
        """Return what is known, after each process has reported its clipboard again."""
        for known in self._processes.values():
            if known.window and win32gui.IsWindow(known.window):
                known.has_own_clipboard = self._reported(known.window) == self._expected
        return list(self._processes.values())

    def has_own_clipboard(self, handle: int) -> bool:
        """Whether the process of a window has just reported the clipboard that is not the user's."""
        process_id = win32process.GetWindowThreadProcessId(handle)[1]
        known = self._processes.get(process_id)
        return known is not None and self._reported(handle) == self._expected


def from_environment() -> HeskDll | None:
    """Return the DLL that the environment names, or None."""
    path = os.environ.get("WINDOWS_MCP_HESK_DLL")
    roots = {int(it) for it in os.environ.get("WINDOWS_MCP_HESK_ROOTS", "").split(",") if it}
    return HeskDll(path, roots) if path and roots else None
