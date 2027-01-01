"""Window stations, which are what Windows has one clipboard for each of.

All desktops of a user belong to the same one, so programs on a hidden desktop share the clipboard
of the user. A process can change to another window station and keep its windows where they are.
"""

import ctypes
from ctypes import wintypes

import win32security

__all__ = ["create", "name_of", "name_of_own", "open_existing", "own"]

_LOGON32_LOGON_NEW_CREDENTIALS = 9
_LOGON32_PROVIDER_WINNT50 = 3
_WINSTA_ALL_ACCESS = 0xF037F
_UOI_NAME = 2

# A library of its own, so that the argument types do not change those of other modules.
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.CreateWindowStationW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
]
_user32.CreateWindowStationW.restype = wintypes.HANDLE
_user32.OpenWindowStationW.argtypes = [wintypes.LPCWSTR, wintypes.BOOL, wintypes.DWORD]
_user32.OpenWindowStationW.restype = wintypes.HANDLE
_user32.GetProcessWindowStation.restype = wintypes.HANDLE
_user32.GetUserObjectInformationW.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.c_void_p,
]


def name_of(station: int) -> str:
    name = ctypes.create_unicode_buffer(256)
    if not _user32.GetUserObjectInformationW(station, _UOI_NAME, name, ctypes.sizeof(name), None):
        raise ctypes.WinError(ctypes.get_last_error())
    return name.value


def own() -> int:
    """Return the handle of the window station of this process. It must not be closed."""
    return _user32.GetProcessWindowStation()


def name_of_own() -> str:
    """Return the name of the window station of this process, WinSta0 for a user who signed in."""
    return name_of(own())


def create() -> int:
    """Create a window station and return its handle. It lasts until every handle to it is closed.

    Without the rights of an administrator there is one for each logon session, so this makes a
    session first, as ``runas /netonly`` does. Windows does not check its user name and password:
    they would be for other computers, and nothing uses them.
    """
    session = win32security.LogonUser(
        "nobody", "nowhere", "nothing", _LOGON32_LOGON_NEW_CREDENTIALS, _LOGON32_PROVIDER_WINNT50
    )
    win32security.ImpersonateLoggedOnUser(session)
    try:
        station = _user32.CreateWindowStationW(None, 0, _WINSTA_ALL_ACCESS, None)
        error = ctypes.get_last_error()
    finally:
        win32security.RevertToSelf()
    if not station:
        raise ctypes.WinError(error)
    return station


def open_existing(name: str) -> int:
    """Return a handle to the window station *name*."""
    station = _user32.OpenWindowStationW(name, False, _WINSTA_ALL_ACCESS)
    if not station:
        raise ctypes.WinError(ctypes.get_last_error())
    return station
