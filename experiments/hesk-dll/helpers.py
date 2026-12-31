import re
def menus(text):
    "Rows of open menus and tooltips, without the Input Indicator windows of 63x63"
    return [l.strip() for l in text.splitlines() if l.startswith("(menu)") and " 63       63" not in l]
def items(text): return [l.strip(" │├└─") for l in text.splitlines() if re.search(r"\[#\d+\]", l)]
def at(text, part):
    "Center of the first control whose line contains the part"
    for l in items(text):
        if part in l: x, y = re.search(r"\((-?\d+),(-?\d+)\)", l).groups(); return int(x), int(y)
    raise LookupError(part)
def tip(s, name, picture, window=None):
    t = s.snap(window=window); r = s.hover(*at(t, name), window=window); t2 = s.snap(picture, window=window)
    new = [i for i in items(t2) if re.sub(r"#\d+|\(.*?\)", "", i) not in {re.sub(r"#\d+|\(.*?\)", "", j) for j in items(t)}]
    print(f"hover {name}: {r.splitlines()[0]!r} | tooltips/menus: {menus(t2)} | new controls: {new}")

import threading, win32gui, win32process, win32service, win32con
from concurrent.futures import Future
def on_hesk(work, desktop):
    f = Future(); d = win32service.OpenDesktop(desktop, 0, False, win32con.GENERIC_READ | win32con.DESKTOP_ENUMERATE)
    def run():
        d.SetThreadDesktop()
        try: f.set_result(work())
        except BaseException as e: f.set_exception(e)
    threading.Thread(target=run).start(); return f.result(20)
def popups(s):
    "Visible popups without a title: menus and tooltips, as (handle, class, process, rectangle)"
    def work():
        found = []
        def each(h, _):
            c = win32gui.GetClassName(h)
            if win32gui.IsWindowVisible(h) and not win32gui.GetWindowText(h) and "Input" not in c and win32gui.GetWindow(h, 4): found.append((h, c[:12], win32process.GetWindowThreadProcessId(h)[1], win32gui.GetWindowRect(h)))
            elif win32gui.IsWindowVisible(h) and not win32gui.GetWindowText(h) and c.startswith(("Avalonia", "#32768", "tooltips", "Chrome")): found.append((h, c[:12], win32process.GetWindowThreadProcessId(h)[1], win32gui.GetWindowRect(h)))
            return True
        win32gui.EnumWindows(each, None); return found
    return on_hesk(work, s.desktop)
def hovers(s, places, window, picture=None):
    for name, (x, y) in places:
        r = s.hover(x, y, window); shown = popups(s)
        print(f"{name}: {'ok' if r.startswith('Hover') else r[:150]} -> {len(shown)} popup(s) {[p[3] for p in shown]}")
        if picture: s.snap(picture + "-" + "".join(c for c in name if c.isalnum())[:16] + ".png", window)

import ctypes
_u = ctypes.WinDLL("user32"); _u.GetPropW.restype = ctypes.c_void_p; _u.GetPropW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
_u.RemovePropW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]; _u.RemovePropW.restype = ctypes.c_void_p
def report(s, window, settle=.4):
    "What the process of a window (handle) says now of its clipboard: (hash of the station, sequence). Reads no content."
    def work():
        _u.RemovePropW(window, "HeskExperiment.Station")
        win32gui.PostMessage(window, win32gui.RegisterWindowMessage("HeskExperiment.UseClipboardOf"), 0, 0)
        for _ in range(60):
            time.sleep(.05); v = _u.GetPropW(window, "HeskExperiment.Station")
            if v: return hex(v), _u.GetPropW(window, "HeskExperiment.Sequence") - 1
        return None
    time.sleep(settle); return on_hesk(work, s.desktop)
def value(s, part, window):
    for i in items(s.snap(window=window)):
        if part in i: m = re.search(r'\[value:"(.*)"\]', i); return m.group(1) if m else "(empty)"
def field(s, window, x, y):
    "The text of the edit at about (x, y)"
    for i in items(s.snap(window=window)):
        m = re.search(r"\((-?\d+),(-?\d+)\) edit", i)
        if m and abs(int(m[1]) - x) < 60 and abs(int(m[2]) - y) < 60: v = re.search(r'\[value:"(.*)"\]', i); return v[1] if v else ("(empty) " + i)
def every(s):
    "All visible top-level windows"
    out = []
    def work():
        def e(h, _):
            if win32gui.IsWindowVisible(h): out.append((h, win32gui.GetClassName(h)[:22], win32process.GetWindowThreadProcessId(h)[1], win32gui.GetWindowRect(h)))
            return True
        win32gui.EnumWindows(e, None); return out
    return on_hesk(work, s.desktop)
def hover_new(s, name, x, y, window, picture=None, wait=1.5):
    "Point at a place and print the windows that are new"
    before = {w[0] for w in every(s)}; r = s.hover(x, y, window, wait=wait); new = [w for w in every(s) if w[0] not in before]
    print(f"{name}: {'ok' if r.startswith('Hover') else r[:120]} -> new windows: {new}")
    if picture: s.snap(picture, window)
def owner():
    "The process that owns the user's clipboard. Reads no content."
    _u.GetClipboardOwner.restype = ctypes.c_void_p; h = _u.GetClipboardOwner(); p = ctypes.c_ulong()
    _u.GetWindowThreadProcessId(ctypes.c_void_p(h), ctypes.byref(p)); return p.value
def safe(s, mine):
    "Whether the user's clipboard is as it was, or was changed by a process that isn't one of mine"
    n = users_clipboard(); state = "unchanged" if n == s.before else f"changed by process {owner()}, mine: {owner() in mine}"
    print(f"user's clipboard: {state}"); s.before = n; return True
