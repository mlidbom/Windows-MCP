# The same steps in both drivers: the native menu of the file dialog's text field. No clipboard item is used.
D = "Fprojs Dashboard"
s.keys("escape", D); t = s.snap(window=D); s.click(*at(t, 'menu item "Tools"'), window=D); s.click(*at(s.snap(window=D), 'menu item "Open Markdown file…"'), window=D, wait=1.5)
G = [w for w in every(s) if w[1] == "#32770"][0][0]; t = s.snap(window=G); F = at(t, "File name")
def typed(): return field(s, G, *F)
def menu(): s.click(*F, G, button="right", wait=.8); return s.snap(window=G)
s.call("Type", G, loc=list(F), text="abc", clear=True); s.keys("end", G)
m = menu(); r = s.click(*at(m, 'menu item "Select All"'), G); print("clicked Select All:", r[:40], "| menu still open:", any(w[1] == "#32768" for w in every(s)))
s.call("Shortcut", G, shortcut="x"); print("  then x typed gives", typed(), "(x alone = everything was selected)")
if any(w[1] == "#32768" for w in every(s)): s.keys("escape", G)
s.call("Type", G, loc=list(F), text="abc", clear=True); s.keys("end", G); m = menu(); r = s.keys("a", G); print("Select All by its letter:", r[:40], "| menu still open:", any(w[1] == "#32768" for w in every(s)))
s.call("Shortcut", G, shortcut="x"); print("  then x typed gives", typed())
print("closing:", s.click(*at(s.snap(window=G), 'button "Cancel"'), G, wait=1)[:30], "closed:", not [w for w in every(s) if w[1] == "#32770"])
