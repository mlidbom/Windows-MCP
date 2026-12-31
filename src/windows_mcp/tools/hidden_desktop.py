"""Send the tool calls that name a hidden desktop to a server that runs on that desktop.

Windows shows one desktop of a window station at a time. Programs can run on others, which nobody
sees, for example to test them without disturbing the user. A process reaches only the windows of
its own desktop, so each hidden desktop gets a server of its own, started at the first call that
names it. There desktop/hidden_desktop.py acts on a window without the user's mouse, keyboard,
focus or clipboard, so these calls need no control of the desktop (see control_policy.py).
"""

import asyncio
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pywintypes
import win32api
import win32con
import win32service
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware, MiddlewareContext
from fastmcp.tools import ToolResult

from windows_mcp.desktop import window_station
from windows_mcp.desktop.in_program import STATION_ENV
from windows_mcp.infrastructure.audit import AUDIT_LOG_ENV

logger = logging.getLogger(__name__)

__all__ = ["HIDDEN_DESKTOP_ENV", "HIDDEN_DESKTOP_TOOLS", "HiddenDesktopMiddleware"]

#: Set to 1 for a server that serves a hidden desktop, by the server that starts it.
HIDDEN_DESKTOP_ENV = "WINDOWS_MCP_ON_HIDDEN_DESKTOP"
#: The tools that take a desktop.
HIDDEN_DESKTOP_TOOLS = (
    "Snapshot",
    "Screenshot",
    "Click",
    "Type",
    "Scroll",
    "Shortcut",
    "WaitFor",
)
#: A server that got no call for this long is ended. The next call starts another.
_IDLE_SECONDS = 600.0
_START_TIMEOUT = 60.0
#: Longer than WaitFor can take.
_CALL_TIMEOUT = 140.0


def _check_desktop(name: str) -> None:
    """Raise a ToolError unless *name* is a desktop other than the one this server is on.

    A missing desktop is never created: that is up to whoever starts the programs there.
    """
    current = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
    if name.casefold() == _name_of(current).casefold():
        raise ToolError(f"{name!r} is the ordinary desktop. Leave desktop out to use it.")
    try:
        win32service.OpenDesktop(name, 0, False, win32con.DESKTOP_READOBJECTS).CloseDesktop()
    except pywintypes.error as error:
        names = ", ".join(win32service.GetProcessWindowStation().EnumDesktops())
        raise ToolError(
            f"Could not open the desktop {name!r}: {error.strerror} Desktops: {names}"
        ) from error


def _name_of(desktop: Any) -> str:
    return win32service.GetUserObjectInformation(desktop, win32con.UOI_NAME)


def _server_on(desktop: str, station: str) -> Client:
    """Return a client of a new server on *desktop*. The server starts when it is first used.

    Programs there use the clipboard of the window station *station*, or that of the user if it is
    empty.
    """
    starter = Path(__file__).parent.parent / "desktop" / "_run_on_desktop.py"
    server = [sys.executable, "-m", "windows_mcp", "serve", "--transport", "stdio"]
    # Explicit, so that neither the user's configuration nor the environment changes them.
    options = ["--no-control", "--language", "en", "--tools", ",".join(HIDDEN_DESKTOP_TOOLS)]
    environment = {
        **os.environ,
        HIDDEN_DESKTOP_ENV: "1",
        STATION_ENV: station,
        "ANONYMIZED_TELEMETRY": "false",
        # This server has the call in its own log already.
        AUDIT_LOG_ENV: "",
        # Nobody sees the flash, and it would cover the window.
        "WINDOWS_MCP_DISABLE_FLASH": "1",
        "WINDOWS_MCP_EXCLUDE_HOST_PROCESS": "0",
    }
    return Client(
        StdioTransport(
            command=sys._base_executable,
            args=["-I", "-S", str(starter), desktop, *server, *options],
            env=environment,
        ),
        init_timeout=_START_TIMEOUT,
    )


def _new_station() -> str:
    """Create a window station that lasts as long as this server, and return its name."""
    try:
        return window_station.name_of(window_station.create())
    except OSError, pywintypes.error:
        logger.warning("Hidden desktops share the clipboard of the user", exc_info=True)
        return ""


class HiddenDesktopMiddleware(Middleware):
    """Forward calls with desktop= and return the answer of the server on that desktop."""

    def __init__(self) -> None:
        self._servers: dict[str, Client] = {}
        self._idle_timers: dict[str, asyncio.TimerHandle] = {}
        self._calls: dict[str, int] = {}
        #: The name of the window station with the clipboard of each desktop. This server keeps them,
        #: so that a copied text is still there when the server on a desktop has ended.
        self._stations: dict[str, str] = {}

    async def on_call_tool(self, context: MiddlewareContext, call_next: Callable) -> Any:
        tool = context.message.name
        arguments = dict(context.message.arguments or {})
        desktop = str(arguments.pop("desktop", None) or "").strip()
        if not desktop or tool not in HIDDEN_DESKTOP_TOOLS:
            return await call_next(context)
        # A tool that is disabled here must not be reachable through the other server.
        if await context.fastmcp_context.fastmcp.get_tool(tool) is None:
            return await call_next(context)
        if arguments.get("window") in (None, ""):
            raise ToolError(
                "desktop needs window as well: the process ID, handle, process name or title of "
                "the window to use. Other programs can be on the same desktop."
            )
        desktop = desktop.rpartition("\\")[2]  # Also accept WinSta0\\name.
        _check_desktop(desktop)
        return await self._call(desktop, tool, arguments)

    async def _call(self, desktop: str, tool: str, arguments: dict[str, Any]) -> ToolResult:
        key = desktop.casefold()
        if timer := self._idle_timers.pop(key, None):
            timer.cancel()
        client = self._servers.get(key)
        if client is None:
            if key not in self._stations:
                self._stations[key] = _new_station()
            client = self._servers[key] = _server_on(desktop, self._stations[key])
        self._calls[key] = self._calls.get(key, 0) + 1
        try:
            # The transport keeps the server running between calls, and starts it again if it died.
            async with client:
                result = await client.call_tool_mcp(tool, arguments, timeout=_CALL_TIMEOUT)
        except Exception as error:
            logger.warning("The server on the desktop %s failed", desktop, exc_info=True)
            await self._end(key)
            raise ToolError(
                f"The server on the desktop {desktop!r} failed: {error}. Labels of an earlier "
                "Snapshot there are gone."
            ) from error
        finally:
            self._calls[key] -= 1
            if not self._calls[key] and key in self._servers:
                self._idle_timers[key] = asyncio.get_running_loop().call_later(
                    _IDLE_SECONDS, self._end_idle, key
                )
        return ToolResult(
            content=result.content,
            structured_content=result.structured_content,
            meta=result.meta,
            is_error=bool(result.is_error),
        )

    def _end_idle(self, key: str) -> None:
        self._ending = asyncio.ensure_future(self._end(key))

    async def _end(self, key: str) -> None:
        if timer := self._idle_timers.pop(key, None):
            timer.cancel()
        if client := self._servers.pop(key, None):
            await client.close()

    async def close(self) -> None:
        """End every server that this one started."""
        for key in list(self._servers):
            await self._end(key)
