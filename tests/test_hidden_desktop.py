"""Use a real window on a real hidden desktop, through a server started as a client starts it.

Nothing appears on the screen, and the mouse and keyboard of the user are not touched.
"""

import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import Future
from pathlib import Path
from typing import Any

import pytest
import win32con
import win32service
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from tests import hidden_desktop_window as window_program

# One name for every run: Windows keeps something of each desktop that is created, and an
# existing one is opened again.
DESKTOP = "windows-mcp-tests"
_RUN_ON_DESKTOP = (
    Path(__file__).parent.parent / "src" / "windows_mcp" / "desktop" / "_run_on_desktop.py"
)


class Server:
    """A stdio server and its client, on an event loop of their own."""

    def __init__(self, *options: str) -> None:
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, daemon=True).start()
        environment = {**os.environ, "ANONYMIZED_TELEMETRY": "false"}
        self._client = Client(
            StdioTransport(
                command=sys.executable,
                args=["-m", "windows_mcp", "serve", "--no-control", *options],
                env=environment,
            ),
            init_timeout=60,
        )
        self._run(self._client.__aenter__())

    def _run(self, work: Any) -> Any:
        future: Future = asyncio.run_coroutine_threadsafe(work, self._loop)
        return future.result(90)

    def call(self, tool: str, **arguments: object) -> tuple[bool, str]:
        """Return whether the call succeeded, and the text of the answer."""
        result = self._run(self._client.call_tool_mcp(tool, arguments))
        text = "\n".join(item.text for item in result.content if item.type == "text")
        self.images = [item for item in result.content if item.type == "image"]
        return not result.is_error, text.replace("\\n", "\n")

    def close(self) -> None:
        self._run(self._client.close())
        self._loop.call_soon_threadsafe(self._loop.stop)


class RunningWindow:
    """hidden_desktop_window.py on the hidden desktop."""

    def __init__(self, log: Path) -> None:
        self._log = log
        self._starter = subprocess.Popen(
            [
                sys._base_executable,
                "-I",
                "-S",
                str(_RUN_ON_DESKTOP),
                DESKTOP,
                sys.executable,
                window_program.__file__,
                str(log),
            ],
            stdin=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        _, self.handle, self.process_id = self.wait_for("ready")

    def events(self) -> list[list]:
        text = self._log.read_text("utf-8") if self._log.exists() else ""
        return [json.loads(line) for line in text.splitlines()]

    def wait_for(self, name: str, *values: object, after: int = 0, seconds: float = 10) -> list:
        """Return the first event of that kind after the first *after* events."""
        deadline = time.monotonic() + seconds
        while True:
            for event in self.events()[after:]:
                if event[0] == name and event[1 : 1 + len(values)] == list(values):
                    return event
            if time.monotonic() >= deadline:
                raise AssertionError(f"no {name} {values} in {self.events()[after:]}")
            time.sleep(0.02)

    def close(self) -> None:
        os.kill(self.process_id, signal.SIGTERM)  # The starter ends with it.
        self._starter.wait(10)


@pytest.fixture(scope="module")
def desktop() -> Iterator[str]:
    opened = win32service.CreateDesktop(DESKTOP, 0, win32con.GENERIC_ALL, None)
    yield DESKTOP
    opened.CloseDesktop()


@pytest.fixture(scope="module")
def server() -> Iterator[Server]:
    server = Server()
    yield server
    server.close()


@pytest.fixture(scope="module")
def window(desktop: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[RunningWindow]:
    window = RunningWindow(tmp_path_factory.mktemp("window") / "events.log")
    yield window
    window.close()


def test_snapshot_shows_the_window_and_its_controls(server: Server, window: RunningWindow) -> None:
    succeeded, text = server.call(
        "Snapshot", desktop=DESKTOP, window=window.process_id, use_vision=True
    )

    assert succeeded, text
    assert window_program.TITLE in text
    assert re.search(r'button "Press me"', text)
    assert len(server.images) == 1


def test_screenshot_shows_the_window_without_the_controls(
    server: Server, window: RunningWindow
) -> None:
    succeeded, text = server.call("Screenshot", desktop=DESKTOP, window=window_program.TITLE)

    assert succeeded, text
    assert len(server.images) == 1
    assert 'button "Press me"' not in text


def test_the_ordinary_desktop_does_not_show_the_window(
    server: Server, window: RunningWindow
) -> None:
    _, text = server.call("Snapshot", window=window.handle)

    assert "No window found" in text


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        pytest.param({"desktop": DESKTOP}, "desktop needs window", id="no-window"),
        pytest.param(
            {"desktop": "no-such-desktop", "window": 1}, "Could not open the desktop", id="missing"
        ),
        pytest.param({"desktop": "Default", "window": 1}, "the ordinary desktop", id="ordinary"),
        pytest.param(
            {"desktop": DESKTOP, "window": "no such window"}, "No window found", id="no-such-window"
        ),
    ],
)
def test_a_call_that_names_nothing_usable_says_why(
    server: Server, window: RunningWindow, arguments: dict, message: str
) -> None:
    _, text = server.call("Snapshot", **arguments)

    assert message in text


def test_a_missing_desktop_is_not_created(server: Server) -> None:
    server.call("Snapshot", desktop="no-such-desktop", window=1)

    assert "no-such-desktop" not in win32service.GetProcessWindowStation().EnumDesktops()


def test_a_disabled_tool_stays_disabled_on_a_hidden_desktop(window: RunningWindow) -> None:
    server = Server("--tools", "Snapshot")
    try:
        assert server.call("Snapshot", desktop=DESKTOP, window=window.handle)[0]
        succeeded, text = server.call("Screenshot", desktop=DESKTOP, window=window.handle)
    finally:
        server.close()

    assert not succeeded
    assert "Unknown tool" in text
