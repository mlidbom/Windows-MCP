"""Run a command on another desktop of this window station, with this process's standard handles.

Python cannot name the desktop of a process it starts, so this small process does it. It ends with
the exit code of the command. Usage: python -I -S _run_on_desktop.py <desktop> <command>...
"""

import ctypes
import subprocess
import sys
from ctypes import wintypes

_STARTF_USESTDHANDLES = 0x00000100
_CREATE_NO_WINDOW = 0x08000000
_HANDLE_FLAG_INHERIT = 0x00000001
_INFINITE = 0xFFFFFFFF
_STANDARD_HANDLES = (-10, -11, -12)  # Input, output, error.


class _StartupInfo(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("reserved", wintypes.LPWSTR),
        ("desktop", wintypes.LPWSTR),
        ("title", wintypes.LPWSTR),
        ("x", wintypes.DWORD),
        ("y", wintypes.DWORD),
        ("width", wintypes.DWORD),
        ("height", wintypes.DWORD),
        ("columns", wintypes.DWORD),
        ("rows", wintypes.DWORD),
        ("fill", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("show_window", wintypes.WORD),
        ("reserved2_size", wintypes.WORD),
        ("reserved2", ctypes.c_void_p),
        ("standard_handles", wintypes.HANDLE * 3),
    ]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [
        ("process", wintypes.HANDLE),
        ("thread", wintypes.HANDLE),
        ("process_id", wintypes.DWORD),
        ("thread_id", wintypes.DWORD),
    ]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
_kernel32.GetStdHandle.restype = wintypes.HANDLE
_kernel32.SetHandleInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
_kernel32.CreateProcessW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.LPWSTR,
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.BOOL,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.LPCWSTR,
    ctypes.POINTER(_StartupInfo),
    ctypes.POINTER(_ProcessInformation),
]
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]


def run(desktop: str, command: list[str]) -> int:
    """Run *command* on *desktop* and return its exit code."""
    startup = _StartupInfo(desktop=desktop, flags=_STARTF_USESTDHANDLES)
    startup.size = ctypes.sizeof(startup)
    for index, number in enumerate(_STANDARD_HANDLES):
        handle = _kernel32.GetStdHandle(number)
        _kernel32.SetHandleInformation(handle, _HANDLE_FLAG_INHERIT, _HANDLE_FLAG_INHERIT)
        startup.standard_handles[index] = handle
    started = _ProcessInformation()
    if not _kernel32.CreateProcessW(
        None,
        ctypes.create_unicode_buffer(subprocess.list2cmdline(command)),
        None,
        None,
        True,
        _CREATE_NO_WINDOW,
        None,
        None,
        ctypes.byref(startup),
        ctypes.byref(started),
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    _kernel32.WaitForSingleObject(started.process, _INFINITE)
    code = wintypes.DWORD()
    _kernel32.GetExitCodeProcess(started.process, ctypes.byref(code))
    return code.value


if __name__ == "__main__":
    sys.exit(run(sys.argv[1], sys.argv[2:]))
