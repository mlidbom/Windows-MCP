"""Load _in_program.dll into the programs on a hidden desktop.

Windows tells a program there at once that the pointer has left its window, because the real one is
on the desktop that is shown. So nothing appears that needs the pointer to stay, such as a tooltip.
The DLL drops that message, which is possible only from inside the program.

This runs in the server of a hidden desktop only, and reaches only programs with a window there. A
program that the DLL cannot be loaded into still works as it did without it.
"""

import ctypes
import logging
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from pathlib import Path

import pywintypes
import win32api
import win32con
import win32gui
import win32process
import win32service

logger = logging.getLogger(__name__)

__all__ = ["InProgram"]

_DLL = Path(__file__).with_name("_in_program.dll")
_WH_GETMESSAGE = 3
_IMAGE_FILE_MACHINE_AMD64 = 0x8664
_DESKTOP_OF_THE_USER = "default"
#: Programs use these, but the windows belong to Windows.
_IGNORED_CLASSES = frozenset(
    {"ConsoleWindowClass", "PseudoConsoleWindow", "IME", "MSCTFIME UI", "Intermediate D3D Window"}
)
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
_kernel32.GetProcAddress.argtypes = [wintypes.HMODULE, ctypes.c_char_p]
_kernel32.GetProcAddress.restype = ctypes.c_void_p
_kernel32.IsWow64Process2.argtypes = [
    wintypes.HANDLE,
    ctypes.POINTER(wintypes.USHORT),
    ctypes.POINTER(wintypes.USHORT),
]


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
        self._hooks: dict[int, int] = {}  # By thread.
        self._refused: set[int] = set()
        if _name_of_desktop().casefold() == _DESKTOP_OF_THE_USER:
            return  # Someone named it as a hidden one. The programs of the user stay as they are.
        try:
            self._library = ctypes.WinDLL(str(_DLL))
            self._hook = _kernel32.GetProcAddress(self._library._handle, b"Hook")
        except OSError:
            logger.warning("Nothing can stay under the pointer in programs: %s", _DLL)
            logger.debug("The DLL could not be loaded", exc_info=True)

    def load(self) -> None:
        """Load the DLL into the programs that do not have it yet. Never raises."""
        if self._library is None:
            return
        try:
            self._thread.submit(self._load).result()
        except Exception:
            logger.warning("The DLL was not loaded into all programs", exc_info=True)

    def _load(self) -> None:
        windows = _windows_by_process()
        threads = {thread for found in windows.values() for thread in found}
        for thread in self._hooks.keys() - threads:
            _user32.UnhookWindowsHookEx(self._hooks.pop(thread))
        self._refused &= windows.keys()
        for process_id, found in windows.items():
            if process_id in self._refused:
                continue
            try:
                self._load_into(process_id, found)
            except pywintypes.error as error:  # It has ended, or has higher rights.
                logger.info("The DLL was not loaded into process %s: %s", process_id, error)
                self._refused.add(process_id)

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
