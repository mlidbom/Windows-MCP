"""Which functions of Windows change when a process on a hesk changes its window station? Calls only what cannot affect the user's desktop."""
import ctypes, sys, threading, subprocess, os
from ctypes import wintypes as wt
from pathlib import Path
import win32gui, win32con, win32api, win32service, win32process
import windows_mcp.desktop.hesk_dll as h
u = ctypes.WinDLL("user32", use_last_error=True); g = ctypes.WinDLL("gdi32"); shcore = ctypes.WinDLL("shcore")
u.OpenInputDesktop.restype = u.GetDC.restype = u.GetForegroundWindow.restype = u.MonitorFromPoint.restype = u.GetThreadDesktop.restype = wt.HANDLE
class CI(ctypes.Structure): _fields_ = [("s", wt.DWORD), ("f", wt.DWORD), ("h", wt.HANDLE), ("p", wt.POINT)]
class LI(ctypes.Structure): _fields_ = [("s", wt.UINT), ("t", wt.DWORD)]
def ok(call):
    ctypes.set_last_error(0); r = call(); return f"{'ok' if r else 'FAILS'}{'' if r else ' ' + str(ctypes.get_last_error())}"
def attempt(call):
    try: return str(call())
    except Exception as e: return "FAILS " + str(getattr(e, "winerror", "") or e)[:80]
def window():
    w = win32gui.CreateWindowEx(0, "Static", "probe", win32con.WS_POPUP | win32con.WS_VISIBLE, 0, 0, 50, 50, 0, 0, 0, None); v = bool(win32gui.IsWindowVisible(w)); win32gui.DestroyWindow(w); return f"ok, visible {v}"
def in_new_thread(work):
    out = []; t = threading.Thread(target=lambda: out.append(attempt(work))); t.start(); t.join(5); return out[0] if out else "HANGS"
desk = lambda: win32service.GetUserObjectInformation(win32service.GetThreadDesktop(win32api.GetCurrentThreadId()), 2)
def cursor():
    p = wt.POINT(); r = ok(lambda: u.GetCursorPos(ctypes.byref(p))); return f"{r} " + ("(0,0)" if (p.x, p.y) == (0, 0) else "a position")
def cursor_info(): c = CI(s=ctypes.sizeof(CI)); return ok(lambda: u.GetCursorInfo(ctypes.byref(c)))
def last_input(): l = LI(s=8); return ok(lambda: u.GetLastInputInfo(ctypes.byref(l)))
def child(): return subprocess.run([sys.executable, "-c", "import win32service as s,win32api as a,ctypes;print(s.GetUserObjectInformation(s.GetProcessWindowStation(),2), s.GetUserObjectInformation(s.GetThreadDesktop(a.GetCurrentThreadId()),2), ctypes.windll.user32.GetClipboardSequenceNumber())"], capture_output=True, text=True, creationflags=0x08000000).stdout.strip()
def drag():
    import pythoncom
    pythoncom.OleInitialize(); w = win32gui.CreateWindowEx(0, "Static", "", win32con.WS_POPUP, 0, 0, 9, 9, 0, 0, 0, None)
    class T: _public_methods_ = ["DragEnter", "DragOver", "DragLeave", "Drop"]; _com_interfaces_ = [pythoncom.IID_IDropTarget]
    import win32com.server.util; pythoncom.RegisterDragDrop(w, win32com.server.util.wrap(T(), pythoncom.IID_IDropTarget)); pythoncom.RevokeDragDrop(w); win32gui.DestroyWindow(w); return "ok"
def atom():
    a = win32api.GlobalAddAtom("HeskExperiment.Probe"); n = win32api.GlobalGetAtomName(a); win32api.GlobalDeleteAtom(a); return "ok " + n[-5:]
probes = {"station of the process": lambda: win32service.GetUserObjectInformation(win32service.GetProcessWindowStation(), 2), "desktop of this thread": desk, "desktop of a new thread": lambda: in_new_thread(desk), "new window": window, "new window in a new thread": lambda: in_new_thread(window), "GetCursorPos": cursor, "GetCursorInfo": cursor_info, "GetLastInputInfo": last_input,
  "GetAsyncKeyState": lambda: (ctypes.set_last_error(0), u.GetAsyncKeyState(0xE8), "error " + str(ctypes.get_last_error()))[2], "GetKeyboardState": lambda: ok(lambda: u.GetKeyboardState((ctypes.c_ubyte*256)())), "OpenInputDesktop": lambda: ok(lambda: u.OpenInputDesktop(0, False, 0x0001)),
  "GetForegroundWindow": lambda: "none" if not u.GetForegroundWindow() else "a window", "monitors": lambda: len(win32api.EnumDisplayMonitors()), "screen width": lambda: win32api.GetSystemMetrics(0), "GetDC(0)": lambda: ok(lambda: u.GetDC(None)), "GetPixel": lambda: g.GetPixel(wt.HANDLE(u.GetDC(None)), 5, 5), "SystemParametersInfo": lambda: ok(lambda: u.SystemParametersInfoW(0x0068, 0, ctypes.byref(wt.UINT()), 0)),
  "LoadCursor and SetCursor": lambda: (win32gui.SetCursor(win32gui.LoadCursor(0, 32512)), "ok")[1], "keyboard layout": lambda: hex(win32api.GetKeyboardLayout(0) & 0xFFFFFFFF), "RegisterDragDrop": drag, "global atoms": atom, "clipboard sequence": u.GetClipboardSequenceNumber, "child process": child}
before = {n: attempt(p) for n, p in probes.items()}
own = u.GetProcessWindowStation(); assert u.SetProcessWindowStation(wt.HANDLE(h._new_station()))
after = {n: attempt(p) for n, p in probes.items()}
with open(sys.argv[1], "w", encoding="utf-8") as f:
    for n in probes: print(f"{'   ' if before[n] == after[n] else '-> '}{n:28} {before[n]:45} {'' if before[n] == after[n] else after[n]}", file=f)
