"""Which window station do the processes of a hesk's windows use? Hooks with the DLL to ask, and changes nothing. inspect_station.py <desktop> <pid>..."""
import sys, ctypes, threading, time, win32gui, win32process, win32service, win32con, windows_mcp.desktop.hesk_dll as h
from pathlib import Path
d = win32service.OpenDesktop(sys.argv[1], 0, False, win32con.GENERIC_ALL); pids = {int(p) for p in sys.argv[2:]}
WINSTA0 = h._hash("WinSta0")
def work():
    d.SetThreadDesktop(); lib = ctypes.WinDLL(str(Path(__file__).parent/"swallow4.dll")); hook = h._kernel32.GetProcAddress(lib._handle, b"Hook"); use = win32gui.RegisterWindowMessage(h._USE); done = set()
    def child(w, _):
        t, p = win32process.GetWindowThreadProcessId(w); c = win32gui.GetClassName(w)
        if p in pids and p not in done and c not in h._SKIPPED_CLASSES:
            done.add(p); k = h._user32.SetWindowsHookExW(3, hook, lib._handle, t); h._user32.RemovePropW(w, h._STATION); win32gui.PostMessage(w, use, 0, 0)
            for _ in range(60):
                time.sleep(.05); v = h._user32.GetPropW(w, h._STATION)
                if v: break
            print(p, c, "the user's (WinSta0)" if v == WINSTA0 else f"another: {v and hex(v)}", "sequence", (h._user32.GetPropW(w, h._SEQUENCE) or 0) - 1); h._user32.UnhookWindowsHookEx(ctypes.c_void_p(k))
        return True
    def top(w, _):
        child(w, _)
        try: win32gui.EnumChildWindows(w, child, None)
        except win32gui.error: pass
        return True
    win32gui.EnumWindows(top, None)
t = threading.Thread(target=work); t.start(); t.join()
