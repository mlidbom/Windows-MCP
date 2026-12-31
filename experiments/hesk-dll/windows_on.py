"""List the windows on a hesk with their processes, read-only. Usage: windows_on.py <desktop>"""
import sys, threading, win32service, win32con, win32gui, win32process, psutil
d = win32service.OpenDesktop(sys.argv[1], 0, False, win32con.GENERIC_READ | win32con.DESKTOP_ENUMERATE)
def show():
    d.SetThreadDesktop(); seen = {}
    def line(h, depth):
        t, p = win32process.GetWindowThreadProcessId(h); seen[p] = 1
        print("  "*depth, h, win32gui.GetClassName(h), repr(win32gui.GetWindowText(h)[:60]), "pid", p, "thread", t, "" if win32gui.IsWindowVisible(h) else "hidden", win32gui.GetWindowRect(h))
    def top(h, _):
        if win32gui.IsWindowVisible(h) or "-a" in sys.argv:
            line(h, 0)
            try: win32gui.EnumChildWindows(h, lambda c, _: line(c, 1) or True, None)
            except win32gui.error: pass
        return True
    win32gui.EnumWindows(top, None)
    for p in seen:
        q = psutil.Process(p); print(p, q.name(), "parents", [(x.pid, x.name()) for x in q.parents()][:4]); print("    ", " ".join(q.cmdline())[:500])
t = threading.Thread(target=show); t.start(); t.join()
