# Experiment: a small DLL for programs on a hidden desktop

Not for merging. It tried whether tooltips and a clipboard apart from the user's work in JAStudio, Cloyt and their web views.

- `swallow4.c`: the DLL. Build it with `build4.cmd`. Don't commit the compiled file.
- `src/windows_mcp/desktop/hesk_dll.py`: loads it, when `WINDOWS_MCP_HESK_DLL` and `WINDOWS_MCP_HESK_ROOTS` are set.
- `drive.py`, `repl.py`, `helpers.py`: use a program through this branch's Windows-MCP.
- `inspect_station.py`: which clipboard a process uses. `api_table.py`: which functions of Windows change with it.
- `start.cs`: starts a program on a hesk of its own.
