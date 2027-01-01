"""Use a real window on a real hidden desktop, through a server started as a client starts it.

Nothing appears on the screen, and the mouse and keyboard of the user are not touched.
"""

import asyncio
import ctypes
import ctypes.wintypes
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from pathlib import Path
from typing import Any, TypeVar
from unittest.mock import MagicMock

import psutil
import pytest
import win32con
import win32gui
import win32process
import win32service
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from tests import hidden_desktop_window as window_program
from windows_mcp.desktop import posted_input

# One name for every run: Windows keeps something of each desktop that is created, and an
# existing one is opened again.
DESKTOP = "windows-mcp-tests"
_RUN_ON_DESKTOP = (
    Path(__file__).parent.parent / "src" / "windows_mcp" / "desktop" / "_run_on_desktop.py"
)


T = TypeVar("T")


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
        if text.startswith("["):  # Snapshot without a picture answers with a JSON list.
            text = "\n".join(json.loads(text))
        return not result.is_error, text

    def close(self) -> None:
        self._run(self._client.close())
        self._loop.call_soon_threadsafe(self._loop.stop)


class RunningWindow:
    """hidden_desktop_window.py on the hidden desktop."""

    def __init__(self, log: Path, *arguments: str) -> None:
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
                *arguments,
            ],
            stdin=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        _, self.handle, self.process_id = self.wait_for("ready")

    def events(self) -> list[list]:
        text = self._log.read_text("utf-8") if self._log.exists() else ""
        return [json.loads(line) for line in text.splitlines()]

    def wait_for(self, name: str, *values: object, after: int = 0, seconds: float = 5) -> list:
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
    assert re.search(rf'#\d+\] \(\d+,\d+\) text "{window_program.TEXT}"', text)
    assert len(server.images) == 1


def test_snapshot_lists_fields_without_a_name(server: Server, window: RunningWindow) -> None:
    _, text = server.call("Snapshot", desktop=DESKTOP, window=window.handle)

    assert re.search(r'edit "\(unnamed\)"', text)  # The one with a single line.
    assert re.search(r'document "\(unnamed\)"', text)
    assert re.search(r'combo box "\(unnamed\)"', text)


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


def place_of(window: RunningWindow, number: int, parent: int = 0) -> list[int]:
    """The center of a control on the hidden desktop, on the screen."""
    left, top, right, bottom = on_desktop(
        lambda: win32gui.GetWindowRect(win32gui.GetDlgItem(parent or window.handle, number))
    )
    return [(left + right) // 2, (top + bottom) // 2]


def background_of(window: RunningWindow) -> list[int]:
    """A place in the window without a control."""
    x, y = place_of(window, window_program.LIST)
    return [x + 150, y]


def as_seen_by(window: RunningWindow, place: list[int]) -> list[int]:
    """A place on the screen in the pixels that the program counts in."""
    point = ctypes.wintypes.POINT(*place)
    convert = ctypes.windll.user32.PhysicalToLogicalPointForPerMonitorDPI
    on_desktop(lambda: convert(ctypes.c_void_p(window.handle), ctypes.byref(point)))
    return [point.x, point.y]


def on_desktop(work: Callable[[], T]) -> T:
    """Do something on a thread of the hidden desktop, where its windows can be reached."""
    answers: list[T] = []

    def run() -> None:
        desktop = win32service.OpenDesktop(DESKTOP, 0, False, win32con.GENERIC_ALL)
        desktop.SetThreadDesktop()
        # In pixels of the screen, as the tools take them, however this process counts.
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        answers.append(work())

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    return answers[0]


def active_window_of(window: RunningWindow) -> int:
    """The window of the program that gets the keys of a person."""
    return on_desktop(lambda: posted_input.active_window(posted_input.thread_of(window.handle)))


def text_of(window: RunningWindow, number: int) -> str:
    """The text of the field after everything that was typed into it."""
    texts = [event[2] for event in window.events() if event[:2] == ["text", number]]
    return texts[-1] if texts else ""


class TestInput:
    """Each action, with what the window made of it."""

    @pytest.fixture
    def use(self, server: Server, window: RunningWindow) -> Callable[..., str]:
        def call(tool: str, **arguments: object) -> str:
            succeeded, text = server.call(
                tool, desktop=DESKTOP, **{"window": window.process_id, **arguments}
            )
            assert succeeded, text
            return text

        return call

    def test_click(self, use: Callable, window: RunningWindow) -> None:
        before = len(window.events())

        use("Click", loc=place_of(window, window_program.BUTTON))

        window.wait_for("pressed", after=before)

    def test_click_on_a_label_of_snapshot(self, use: Callable, window: RunningWindow) -> None:
        before = len(window.events())
        label = re.search(r'#(\d+)\][^\n]*button "Press me"', use("Snapshot")).group(1)

        use("Click", label=int(label))

        window.wait_for("pressed", after=before)

    def test_click_makes_the_window_active(self, use: Callable, window: RunningWindow) -> None:
        before = len(window.events())

        use("Click", loc=background_of(window))

        window.wait_for("background clicked", True, after=before)

    def test_a_program_that_asks_windows_for_the_mouse_gets_that_of_the_click(
        self, tmp_path: Path, desktop: str
    ) -> None:
        """Java and WPF do. The program goes on when the server has ended."""
        window = RunningWindow(tmp_path / "asks.log")
        try:
            server = Server()
            try:
                place = background_of(window)
                assert server.call("Click", desktop=DESKTOP, window=window.handle, loc=place)[0]
                seen = as_seen_by(window, place)
                window.wait_for("pointer", seen, seen, True)
            finally:
                server.close()
            before = len(window.events())
            on_desktop(
                lambda: win32gui.PostMessage(window.handle, win32con.WM_KEYDOWN, win32con.VK_F1, 0)
            )
            window.wait_for("pointer", seen, seen, False, after=before)
        finally:
            window.close()

    def test_a_click_goes_to_the_window_that_has_captured_the_mouse(
        self, use: Callable, window: RunningWindow
    ) -> None:
        use("Click", loc=background_of(window))
        use("Shortcut", shortcut="f10")
        before = len(window.events())

        use("Click", loc=place_of(window, window_program.BUTTON))

        window.wait_for("released", after=before)
        assert ["pressed"] not in window.events()[before:]

    @pytest.mark.parametrize(
        ("hold", "held"), [("ctrl", ["ctrl"]), ("Ctrl+Shift", ["ctrl", "shift"]), (None, [])]
    )
    def test_click_with_keys_held_down(
        self, use: Callable, window: RunningWindow, hold: str | None, held: list[str]
    ) -> None:
        before = len(window.events())

        use("Click", loc=background_of(window), hold=hold)
        window.wait_for("background clicked", True, held, after=before)

        use("Shortcut", shortcut="f6")
        window.wait_for("key", win32con.VK_F6, [], after=before)

    def test_click_holds_only_modifier_keys(self, server: Server, window: RunningWindow) -> None:
        call = {"loc": background_of(window), "hold": "ctrl+a"}

        succeeded, text = server.call("Click", desktop=DESKTOP, window=window.handle, **call)

        assert not succeeded
        assert "hold takes ctrl, shift and alt" in text

    def test_a_click_beside_a_menu_of_windows_goes_to_what_is_there(
        self, use: Callable, window: RunningWindow
    ) -> None:
        use("Click", loc=background_of(window))
        use("Shortcut", shortcut="f13")
        before = len(window.events())
        window.wait_for("menu of Windows opened")

        use("Click", loc=place_of(window, window_program.BUTTON))

        try:
            window.wait_for("pressed", after=before)
        finally:
            use("Shortcut", shortcut="escape")
        assert "background clicked" not in [event[0] for event in window.events()[before:]]

    def test_double_click(self, use: Callable, window: RunningWindow) -> None:
        before = len(window.events())

        use("Click", loc=place_of(window, window_program.LIST), clicks=2)

        window.wait_for("row opened", after=before)

    def test_right_click_opens_a_menu_whose_item_can_be_clicked(
        self, use: Callable, window: RunningWindow
    ) -> None:
        before = len(window.events())

        use("Click", loc=place_of(window, window_program.BUTTON), button="right")
        menu = window.wait_for("menu opened", after=before)[1]
        shown = use("Snapshot")
        assert 'button "Menu item"' in shown
        assert 'button "Press me"' not in shown  # A click there would go to the menu.
        use("Click", loc=place_of(window, window_program.MENU_ITEM, menu))

        window.wait_for("menu item chosen", after=before)

    @pytest.mark.parametrize(
        ("tool", "arguments"),
        [
            pytest.param("Click", {}, id="click"),
            pytest.param("Shortcut", {"shortcut": "enter"}, id="key"),
        ],
    )
    def test_a_menu_stays_open_when_it_is_the_window_to_use(
        self, use: Callable, window: RunningWindow, tool: str, arguments: dict
    ) -> None:
        use("Click", loc=background_of(window))
        before = len(window.events())
        use("Click", loc=place_of(window, window_program.BUTTON), button="right")
        menu = window.wait_for("menu opened", after=before)[1]
        if tool == "Click":
            arguments = {"loc": place_of(window, window_program.MENU_ITEM, menu)}

        use(tool, window=menu, **arguments)

        window.wait_for("menu item chosen", after=before)

    @pytest.fixture
    def page(self, window: RunningWindow, tmp_path: Path) -> Iterator[RunningWindow]:
        """A window of another process inside this one, as a web view is."""
        container = on_desktop(lambda: win32gui.GetDlgItem(window.handle, window_program.PAGE))
        page = RunningWindow(tmp_path / "page.log", str(container))
        yield page
        page.close()

    def test_a_page_of_another_process_sees_the_key_that_is_held_down(
        self, use: Callable, window: RunningWindow, page: RunningWindow
    ) -> None:
        use("Click", loc=place_of(window, window_program.PAGE), hold="ctrl")

        page.wait_for("page clicked with ctrl")

    def test_snapshot_names_a_window_that_another_process_opened_for_the_program(
        self, use: Callable, window: RunningWindow, page: RunningWindow
    ) -> None:
        assert "Another process" not in use("Snapshot")
        use("Click", loc=place_of(window, window_program.PAGE), hold="ctrl")
        opened = page.wait_for("window opened")[1]

        for tool in ("Snapshot", "Screenshot"):
            shown = use(tool)
            assert f"'{window_program.PAGE_WINDOW}' (window={opened})" in shown

        assert "Another process" not in use("Snapshot", window=opened)

    def test_click_and_scroll_reach_a_page_of_another_process(
        self, use: Callable, window: RunningWindow, page: RunningWindow
    ) -> None:
        use("Click", loc=place_of(window, window_program.PAGE))
        page.wait_for("page clicked")

        use("Scroll", loc=place_of(window, window_program.PAGE))
        page.wait_for("page scrolled")

    def test_the_pointer_stays_until_it_goes_elsewhere(
        self, use: Callable, window: RunningWindow, page: RunningWindow
    ) -> None:
        use("Click", loc=place_of(window, window_program.PAGE), clicks=0)
        page.wait_for("pointer over page")
        time.sleep(0.3)
        assert page.events()[-1] == ["pointer over page"]

        use("Click", loc=background_of(window))

        page.wait_for("pointer left page")

    def test_a_tooltip_does_not_get_the_click_on_what_it_covers(
        self, use: Callable, window: RunningWindow, page: RunningWindow
    ) -> None:
        use("Click", loc=place_of(window, window_program.PAGE), clicks=0)
        page.wait_for("pointer over page")
        button = place_of(window, window_program.BUTTON)
        assert on_desktop(lambda: win32gui.WindowFromPoint(tuple(button))) not in (
            window.handle,
            on_desktop(lambda: win32gui.GetDlgItem(window.handle, window_program.BUTTON)),
        )
        before = len(window.events())

        use("Click", loc=button)

        window.wait_for("pressed", after=before)
        assert ["tooltip clicked"] not in page.events()

    def test_a_tooltip_is_not_scrolled_instead_of_what_it_covers(
        self, use: Callable, window: RunningWindow, page: RunningWindow
    ) -> None:
        use("Click", loc=place_of(window, window_program.PAGE), clicks=0)
        page.wait_for("pointer over page")

        use("Scroll", loc=place_of(window, window_program.BUTTON))

        page.wait_for("pointer left page")
        assert ["page scrolled"] not in page.events()

    def test_a_tooltip_of_another_program_does_not_get_the_click(
        self, use: Callable, window: RunningWindow, page: RunningWindow, tmp_path: Path
    ) -> None:
        other = RunningWindow(tmp_path / "other.log")  # At the same place.
        try:
            use("Click", loc=place_of(window, window_program.PAGE), clicks=0)
            page.wait_for("pointer over page")

            use("Click", window=other.handle, loc=place_of(other, window_program.BUTTON))

            other.wait_for("pressed")
            page.wait_for("pointer left page")
        finally:
            other.close()

    def test_click_on_the_close_button(self, use: Callable, window: RunningWindow) -> None:
        before = len(window.events())
        _, top, right, _ = on_desktop(lambda: win32gui.GetWindowRect(window.handle))

        use("Click", loc=[right - 30, top + 12])

        window.wait_for("closing", window_program.TITLE, after=before)

    def test_click_in_a_title_bar_that_a_java_program_draws(
        self, server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(window_program.CLASS_PREFIX_ENV, "SunAwt")
        window = RunningWindow(tmp_path / "java.log")
        try:
            place = background_of(window)
            call = {"desktop": DESKTOP, "window": window.handle}
            assert server.call("Click", **call, loc=place)[0]
            window.wait_for("background clicked")

            _, top, _, _ = on_desktop(lambda: win32gui.GetWindowRect(window.handle))
            succeeded, text = server.call("Click", **call, loc=[place[0], top + 12])

            assert not succeeded
            assert "That is the title bar" in text
        finally:
            window.close()

    @pytest.mark.parametrize("direction", ["down", "up"])
    def test_scroll(self, use: Callable, window: RunningWindow, direction: str) -> None:
        def first_row() -> int:
            control = on_desktop(lambda: win32gui.GetDlgItem(window.handle, window_program.LIST))
            return on_desktop(lambda: win32gui.SendMessage(control, win32con.LB_GETTOPINDEX, 0, 0))

        place = place_of(window, window_program.LIST)
        use("Scroll", loc=place, direction="down", wheel_times=3)
        before = first_row()

        use("Scroll", loc=place, direction=direction, wheel_times=2)

        after = first_row()
        assert after > before if direction == "down" else after < before

    @pytest.mark.parametrize(
        "text",
        [
            pytest.param("short", id="short"),
            pytest.param("The quick brown fox jumps over the lazy dog. " * 10, id="450-characters"),
            pytest.param("r\u00e4ksm\u00f6rg\u00e5s \u65e5\u672c\u8a9e \U0001f600", id="unicode"),
            pytest.param("{braces} and +^%~", id="special-characters"),
        ],
    )
    def test_type_replaces_the_text(self, use: Callable, window: RunningWindow, text: str) -> None:
        answer = use("Type", loc=place_of(window, window_program.FIELD), text=text, clear=True)

        assert text_of(window, window_program.FIELD) == text
        assert "Field reads back" in answer

    def test_type_adds_to_the_text(self, use: Callable, window: RunningWindow) -> None:
        field = place_of(window, window_program.FIELD)
        use("Type", loc=field, text="middle", clear=True)

        use("Type", loc=field, text="start ", caret_position="start")
        use("Type", loc=field, text=" end", caret_position="end")

        assert text_of(window, window_program.FIELD) == "start middle end"

    def test_type_several_lines(self, use: Callable, window: RunningWindow) -> None:
        use("Type", loc=place_of(window, window_program.NOTES), text="one\ntwo\nthree", clear=True)

        assert text_of(window, window_program.NOTES) == "one\r\ntwo\r\nthree"

    def test_type_says_that_the_text_moved_the_focus(
        self, use: Callable, window: RunningWindow
    ) -> None:
        use("Type", loc=place_of(window, window_program.FIELD), text="other", clear=True)
        notes = place_of(window, window_program.NOTES)
        use("Type", loc=notes, text="", clear=True)

        answer = use("Type", loc=notes, text=window_program.MOVES_FOCUS)

        assert text_of(window, window_program.NOTES) == window_program.MOVES_FOCUS
        assert "focus moved" in answer

    @pytest.mark.parametrize(
        ("shortcut", "key", "held"),
        [
            pytest.param("f5", win32con.VK_F5, [], id="key"),
            pytest.param("ctrl+b", ord("B"), ["ctrl"], id="ctrl"),
            pytest.param("ctrl+shift+f5", win32con.VK_F5, ["ctrl", "shift"], id="ctrl-shift"),
            pytest.param("ctrl+shift+x", ord("X"), ["ctrl", "shift"], id="not-the-clipboard"),
        ],
    )
    def test_shortcut(
        self, use: Callable, window: RunningWindow, shortcut: str, key: int, held: list[str]
    ) -> None:
        use("Click", loc=background_of(window))
        before = len(window.events())

        use("Shortcut", shortcut=shortcut)

        window.wait_for("key", key, held, after=before)

    def test_the_character_of_a_key_comes_before_its_release(
        self, use: Callable, window: RunningWindow
    ) -> None:
        """Otherwise a key that chooses a menu item was also typed into the text."""
        use("Click", loc=background_of(window))
        before = len(window.events())

        use("Shortcut", shortcut="b")

        window.wait_for("key released", ord("B"), after=before)
        assert window.events()[before:] == [
            ["key", ord("B"), []],
            ["character", ord("b")],
            ["key released", ord("B")],
        ]

    def test_the_list_that_ctrl_tab_opens_is_told_that_ctrl_is_released(
        self, use: Callable, window: RunningWindow
    ) -> None:
        use("Click", loc=background_of(window))
        before = len(window.events())

        use("Shortcut", shortcut="ctrl+tab")

        window.wait_for("tab chosen", after=before)
        assert active_window_of(window) == window.handle

    def test_a_slow_program_sees_the_key_that_is_held_down(
        self, use: Callable, window: RunningWindow
    ) -> None:
        use("Click", loc=background_of(window))
        use("Shortcut", shortcut="f7")
        before = len(window.events())

        use("Shortcut", shortcut="ctrl+shift+b")

        use("Shortcut", shortcut="f7")
        window.wait_for("key", ord("B"), ["ctrl", "shift"], after=before)

    @pytest.mark.parametrize(
        ("shortcut", "reason"),
        [(keys, "Windows itself") for keys in ("win+r", "win", "alt+tab", "ctrl+esc")],
    )
    def test_shortcuts_that_reach_the_user_are_refused(
        self, use: Callable, server: Server, window: RunningWindow, shortcut: str, reason: str
    ) -> None:
        use("Click", loc=background_of(window))
        before = len(window.events())

        succeeded, text = server.call(
            "Shortcut", desktop=DESKTOP, window=window.process_id, shortcut=shortcut
        )

        assert not succeeded
        assert reason in text
        assert window.events()[before:] == []

    @pytest.mark.parametrize(
        "prefix",
        [
            pytest.param("WindowsForms10.", id="windows-forms"),
            pytest.param("SunAwt", id="java"),
            pytest.param("HwndWrapper[", id="wpf"),
        ],
    )
    def test_a_program_that_shares_the_clipboard_gets_no_keys_for_it(
        self, server: Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prefix: str
    ) -> None:
        monkeypatch.setenv(window_program.CLASS_PREFIX_ENV, prefix)
        window = RunningWindow(tmp_path / "shares.log")
        try:
            for keys in (
                *("ctrl+c", "ctrl+x", "ctrl+v", "ctrl+shift+v"),
                *("ctrl+insert", "shift+insert", "shift+delete"),
            ):
                succeeded, text = server.call(
                    "Shortcut", desktop=DESKTOP, window=window.process_id, shortcut=keys
                )
                assert not succeeded
                assert "shares with the user" in text
            assert [event for event in window.events() if event[0] == "key"] == []
        finally:
            window.close()

    def test_a_program_that_turns_out_to_need_the_clipboard_of_the_user_gets_it_back(
        self, server: Server, tmp_path: Path
    ) -> None:
        """Nothing that Java or WPF draws would appear otherwise."""
        window = RunningWindow(tmp_path / "late.log")
        call = {"desktop": DESKTOP, "window": window.handle}
        try:
            assert server.call("Shortcut", **call, shortcut="ctrl+c")[0]
            assert server.call("Shortcut", **call, shortcut="f14")[0]
            window.wait_for("window of WPF opened")

            succeeded, text = server.call("Shortcut", **call, shortcut="ctrl+c")

            assert not succeeded
            assert "shares with the user" in text
        finally:
            window.close()

    def test_a_page_in_a_program_that_shares_the_clipboard_gets_the_keys_for_it(
        self, use: Callable, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """It has a clipboard apart from the user, like the editor of a plugin in an IDE."""
        with monkeypatch.context() as environment:
            environment.setenv(window_program.CLASS_PREFIX_ENV, "SunAwt")
            window = RunningWindow(tmp_path / "ide.log")
        container = on_desktop(lambda: win32gui.GetDlgItem(window.handle, window_program.PAGE))
        page = RunningWindow(tmp_path / "page.log", str(container))
        try:
            use("Click", window=window.handle, loc=place_of(window, window_program.PAGE))

            use("Shortcut", window=window.handle, shortcut="ctrl+c")

            page.wait_for("key", ord("C"))
        finally:
            page.close()
            window.close()

    def test_copy_and_paste_use_another_clipboard_than_the_user(
        self, use: Callable, window: RunningWindow
    ) -> None:
        self._copy(use, window, "copied text")

        use("Type", loc=place_of(window, window_program.NOTES), text="", clear=True)
        use("Shortcut", shortcut="ctrl+v")

        assert text_of(window, window_program.NOTES) == "copied text"
        # The user may be copying something meanwhile, so its content says nothing.
        owner = ctypes.windll.user32.GetClipboardOwner()
        assert not owner or win32process.GetWindowThreadProcessId(owner)[1] != window.process_id

    def test_a_copied_text_outlasts_the_server_on_the_desktop(
        self, use: Callable, server: Server, window: RunningWindow
    ) -> None:
        self._copy(use, window, "copied before")
        on_the_desktop = [
            process
            for process in psutil.Process().children(recursive=True)
            if "--no-control" in process.cmdline()
            and "Snapshot,Screenshot" in str(process.cmdline())
        ]
        assert on_the_desktop

        for process in on_the_desktop:
            process.kill()
        server.call("Snapshot", desktop=DESKTOP, window=window.handle)  # Finds out that it is gone.
        use("Type", loc=place_of(window, window_program.NOTES), text="", clear=True)
        use("Shortcut", shortcut="ctrl+v")

        assert text_of(window, window_program.NOTES) == "copied before"

    def test_two_servers_share_the_clipboard_of_a_desktop(
        self, use: Callable, window: RunningWindow
    ) -> None:
        self._copy(use, window, "copied by one")
        second = Server()
        try:
            notes = {"desktop": DESKTOP, "window": window.handle}
            place = place_of(window, window_program.NOTES)
            assert second.call("Type", **notes, loc=place, text="", clear=True)[0]

            succeeded, text = second.call("Shortcut", **notes, shortcut="ctrl+v")

            assert succeeded, text
            assert text_of(window, window_program.NOTES) == "copied by one"
        finally:
            second.close()
        use("Shortcut", shortcut="ctrl+v")
        assert text_of(window, window_program.NOTES) == "copied by one" * 2

    @staticmethod
    def _copy(use: Callable, window: RunningWindow, text: str) -> None:
        use("Type", loc=place_of(window, window_program.FIELD), text=text, clear=True)
        use("Shortcut", shortcut="ctrl+a")
        use("Shortcut", shortcut="ctrl+c")

    def test_no_key_stays_down(self, use: Callable, window: RunningWindow) -> None:
        use("Click", loc=background_of(window))
        use("Shortcut", shortcut="ctrl+shift+f5")
        before = len(window.events())

        use("Shortcut", shortcut="f6")

        window.wait_for("key", win32con.VK_F6, [], after=before)

    def test_a_key_that_was_not_pressed_here_does_not_count(
        self, use: Callable, window: RunningWindow
    ) -> None:
        use("Click", loc=background_of(window))
        use("Shortcut", shortcut="f8")
        before = len(window.events())

        use("Click", loc=background_of(window))
        window.wait_for("background clicked", True, [], after=before)

        use("Shortcut", shortcut="f8")
        use("Shortcut", shortcut="f6")
        window.wait_for("key", win32con.VK_F6, [], after=before)

    @pytest.fixture
    def dialog(self, use: Callable, window: RunningWindow) -> Iterator[int]:
        """An open dialog, which blocks the main window."""
        use("Click", loc=background_of(window))
        before = len(window.events())
        use("Shortcut", shortcut="f2")
        dialog = window.wait_for("dialog opened", after=before)[1]
        yield dialog
        if on_desktop(lambda: win32gui.IsWindow(dialog)):
            use("Click", window=dialog, loc=place_of(window, window_program.DIALOG_BUTTON, dialog))
        window.wait_for("dialog closed", after=before)

    def test_a_window_behind_a_dialog_gets_no_input(
        self, server: Server, window: RunningWindow, dialog: int
    ) -> None:
        before = len(window.events())

        succeeded, text = server.call(
            "Click",
            desktop=DESKTOP,
            window=window.handle,
            loc=place_of(window, window_program.BUTTON),
        )

        assert not succeeded
        assert "disabled by the dialog 'Really?'" in text
        assert f"Use window={dialog} for the dialog" in text
        shown = server.call("Snapshot", desktop=DESKTOP, window=window.handle)[1]
        assert f"Use window={dialog} for the dialog" in shown
        assert window.events()[before:] == []

    def test_an_open_dialog_is_used_for_its_program(
        self, use: Callable, window: RunningWindow, dialog: int
    ) -> None:
        before = len(window.events())

        shown = use("Snapshot")
        answer = use("Click", label=int(re.search(r'#(\d+)\][^\n]*button "Yes"', shown)[1]))

        assert "This is the dialog 'Really?'" in shown
        assert f"(window={window.handle})" in shown
        assert f"It went to the active window, 'Really?' (window={dialog})." in answer
        window.wait_for("dialog closed", after=before)
        assert 'button "Press me"' in use("Snapshot")

    def test_another_active_window_is_not_taken_for_the_dialog(
        self, use: Callable, window: RunningWindow, open_window: Callable
    ) -> None:
        second = open_window("f4", "second opened")
        before = len(window.events())
        use("Shortcut", window=window.handle, shortcut="f2")
        dialog = window.wait_for("dialog opened", after=before)[1]
        try:
            use("Shortcut", window=second, shortcut="f6")
            assert active_window_of(window) == second

            shown = use("Snapshot")
        finally:
            yes = place_of(window, window_program.DIALOG_BUTTON, dialog)
            use("Click", window=dialog, loc=yes)

        assert "This is the dialog 'Really?'" in shown

    @pytest.mark.parametrize("tool", ["Click", "Type"])
    def test_the_label_of_a_disabled_control_gets_no_input(
        self, use: Callable, server: Server, window: RunningWindow, dialog: int, tool: str
    ) -> None:
        shown = use("Snapshot")
        label = int(re.search(r"#(\d+)\][^\n]*edit[^\n]*\[disabled\]", shown)[1])
        arguments = {"text": "abc"} if tool == "Type" else {}

        succeeded, text = server.call(
            tool, desktop=DESKTOP, window=window.process_id, label=label, **arguments
        )

        assert not succeeded
        assert "is disabled. Nothing was sent to it" in text
        assert "pointer is at" in use("Click", label=label, clicks=0)
        assert "'firstabc'" not in use("Snapshot")

    def test_a_label_works_once_its_control_is_enabled(
        self, use: Callable, window: RunningWindow, dialog: int
    ) -> None:
        shown = use("Snapshot")
        label = int(re.search(r"#(\d+)\][^\n]*edit[^\n]*\[disabled\]", shown)[1])
        on_desktop(lambda: win32gui.PostMessage(dialog, win32con.WM_KEYDOWN, win32con.VK_F6, 0))
        use("WaitFor", condition="element_enabled", text=window_program.LOCKED)

        answer = use("Type", label=label, text="abc", clear=True)

        assert "Field reads back 'abc'" in answer

    def test_wait_for_looks_at_a_dialog_with_a_hidden_owner(
        self, use: Callable, window: RunningWindow
    ) -> None:
        use("Click", loc=background_of(window))
        before = len(window.events())
        use("Shortcut", shortcut="f12")
        dialog = window.wait_for("dialog opened", after=before)[1]
        try:
            use("WaitFor", condition="element_exists", text="Yes")
            use("WaitFor", condition="text_gone", text="No such text")
        finally:
            yes = place_of(window, window_program.DIALOG_BUTTON, dialog)
            use("Click", window=dialog, loc=yes)

    @pytest.mark.parametrize("name", ["process_id", "handle"])
    def test_nothing_is_enabled_in_a_window_behind_a_dialog(
        self, server: Server, window: RunningWindow, dialog: int, name: str
    ) -> None:
        succeeded, text = server.call(
            "WaitFor",
            desktop=DESKTOP,
            window=getattr(window, name),
            condition="element_enabled",
            text="Press me",
            timeout=0.3,
        )

        assert not succeeded
        assert "element 'Press me' was disabled" in text

    def test_the_text_of_a_disabled_field_is_not_enabled(
        self, server: Server, window: RunningWindow, dialog: int
    ) -> None:
        succeeded, text = server.call(
            "WaitFor",
            desktop=DESKTOP,
            window=window.process_id,
            condition="element_enabled",
            text=window_program.LOCKED,
            timeout=0.3,
        )

        assert not succeeded
        assert "was disabled" in text

    def test_wait_for_looks_at_a_dialog_and_the_window_behind_it(
        self, use: Callable, server: Server, window: RunningWindow, dialog: int
    ) -> None:
        use("WaitFor", condition="element_exists", text="Yes")
        use("WaitFor", condition="text_exists", text=window_program.TEXT)

        succeeded, text = server.call(
            "WaitFor",
            desktop=DESKTOP,
            window=window.process_id,
            condition="text_gone",
            text="Press me",
            timeout=0.3,
        )

        assert not succeeded
        assert "was still there" in text

    @pytest.fixture
    def open_window(
        self, use: Callable, window: RunningWindow
    ) -> Iterator[Callable[[str, str], int]]:
        """Open another window of the program with a key, and close it after the test."""
        opened: list[int] = []

        def open_with(key: str, event: str) -> int:
            use("Click", loc=background_of(window))
            before = len(window.events())
            use("Shortcut", shortcut=key)
            opened.append(window.wait_for(event, after=before)[1])
            return opened[-1]

        yield open_with
        for handle in opened:
            on_desktop(
                lambda: (
                    win32gui.IsWindow(handle)
                    and win32gui.SendMessage(handle, win32con.WM_CLOSE, 0, 0)
                )
            )

    @pytest.mark.parametrize(
        ("tool", "arguments"),
        [("Click", {}), ("Type", {"text": "x"}), ("Scroll", {})],
        ids=["click", "type", "scroll"],
    )
    def test_a_place_that_another_window_always_covers_gets_no_input(
        self,
        server: Server,
        window: RunningWindow,
        open_window: Callable,
        tool: str,
        arguments: dict,
    ) -> None:
        palette = open_window("f3", "palette opened")
        before = len(window.events())

        succeeded, text = server.call(
            tool,
            desktop=DESKTOP,
            window=window.handle,
            loc=place_of(window, window_program.BUTTON),
            **arguments,
        )

        assert not succeeded
        assert (
            'button "Press me"'
            not in server.call("Snapshot", desktop=DESKTOP, window=window.handle)[1]
        )
        assert f"is covered by '{window_program.PALETTE}'" in text
        waited = server.call(
            "WaitFor",
            desktop=DESKTOP,
            window=window.handle,
            condition="text_gone",
            text="Press me",
            timeout=0.3,
        )[1]
        assert "was still there, but covered or scrolled out of sight" in waited
        assert f"window={palette}" in text
        assert window.events()[before:] == []

    def test_click_brings_a_covered_window_to_the_front(
        self, use: Callable, window: RunningWindow, open_window: Callable
    ) -> None:
        open_window("f4", "second opened")
        before = len(window.events())

        use("Click", window=window.handle, loc=place_of(window, window_program.BUTTON))

        window.wait_for("pressed", after=before)

    def test_scroll_brings_a_covered_window_to_the_front(
        self, use: Callable, window: RunningWindow, open_window: Callable
    ) -> None:
        second = open_window("f4", "second opened")
        place = place_of(window, window_program.BUTTON)
        assert on_desktop(lambda: win32gui.WindowFromPoint(tuple(place))) == second

        use("Scroll", window=window.handle, loc=place)

        assert on_desktop(lambda: win32gui.WindowFromPoint(tuple(place))) != second

    @pytest.mark.parametrize(("tool", "event"), [("Click", "pressed"), ("Scroll", None)])
    def test_a_window_of_another_program_is_no_obstacle(
        self, use: Callable, window: RunningWindow, tmp_path: Path, tool: str, event: str | None
    ) -> None:
        other = RunningWindow(tmp_path / "other.log")  # At the same place.
        try:
            for one in (other, window, other, window):
                before = len(one.events())

                use(tool, window=one.handle, loc=place_of(one, window_program.BUTTON))

                if event:
                    one.wait_for(event, after=before)
        finally:
            other.close()

    @pytest.mark.parametrize("how", ["closed", "hidden", "closed-by-itself"])
    def test_the_next_window_becomes_active(
        self, use: Callable, window: RunningWindow, open_window: Callable, how: str
    ) -> None:
        second = open_window("f4", "second opened")
        assert active_window_of(window) == second

        if how == "closed":
            _, top, right, _ = on_desktop(lambda: win32gui.GetWindowRect(second))
            use("Click", window=second, loc=[right - 30, top + 12])
        elif how == "hidden":
            use("Shortcut", window=second, shortcut="f4")
        else:
            on_desktop(lambda: win32gui.SendMessage(second, win32con.WM_CLOSE, 0, 0))
            use("Snapshot")

        assert active_window_of(window) == window.handle

    def test_keys_for_the_program_go_to_its_active_window(
        self, use: Callable, window: RunningWindow, open_window: Callable
    ) -> None:
        menu = open_window("f9", "own menu opened")
        before = len(window.events())

        answer = use("Shortcut", shortcut="enter")

        window.wait_for("own menu item chosen", after=before)
        assert f"'{window_program.OWN_MENU}' (window={menu})" in answer

    def test_keys_for_a_certain_window_make_it_active(
        self, use: Callable, window: RunningWindow, open_window: Callable
    ) -> None:
        open_window("f9", "own menu opened")
        before = len(window.events())

        answer = use("Shortcut", window=window.handle, shortcut="f6")

        window.wait_for("key", win32con.VK_F6, [], after=before)
        assert answer == "Pressed f6."

    def test_keys_for_the_program_go_to_a_dialog(self, use: Callable, dialog: int) -> None:
        answer = use("Shortcut", shortcut="f6")

        assert f"'Really?' (window={dialog})" in answer

    def test_wait_for_a_text_that_goes_and_one_that_comes(
        self, use: Callable, window: RunningWindow
    ) -> None:
        use("Click", loc=background_of(window))
        use("Shortcut", shortcut="f11")
        use("WaitFor", condition="text_exists", text=window_program.WORKING)

        gone = use("WaitFor", condition="text_gone", text=window_program.WORKING)
        never = use("WaitFor", condition="text_gone", text="No such text")
        there = use("WaitFor", condition="text_exists", text=window_program.TEXT)

        assert "'Searching...' was gone" in gone
        assert "after 1 attempt" not in gone
        assert "was not there at the first look already" in never
        assert "1 attempt" in there

    @pytest.mark.parametrize("state", ["read-as-a-page", "minimized"])
    def test_a_text_that_was_not_looked_for_is_not_gone(
        self, server: Server, window: RunningWindow, state: str
    ) -> None:
        def show(command: int) -> None:
            on_desktop(lambda: win32gui.ShowWindow(window.handle, command))

        if state == "minimized":
            show(win32con.SW_MINIMIZE)
        try:
            succeeded, text = server.call(
                "WaitFor",
                desktop=DESKTOP,
                window=window.process_id,
                condition="text_gone",
                text=window_program.TEXT,
                use_dom=state == "read-as-a-page",
                timeout=0.3,
            )
        finally:
            show(win32con.SW_RESTORE)

        assert not succeeded
        assert "still there" in text if state == "read-as-a-page" else "minimized window" in text

    def test_a_minimized_program_gets_no_keys(self, server: Server, window: RunningWindow) -> None:
        on_desktop(lambda: win32gui.ShowWindow(window.handle, win32con.SW_MINIMIZE))
        before = len(window.events())
        try:
            succeeded, text = server.call(
                "Shortcut", desktop=DESKTOP, window=window.process_id, shortcut="f6"
            )
        finally:
            on_desktop(lambda: win32gui.ShowWindow(window.handle, win32con.SW_RESTORE))

        assert not succeeded
        assert "is minimized" in text
        assert window.events()[before:] == []

    def test_wait_for_the_active_window(
        self, use: Callable, server: Server, window: RunningWindow, open_window: Callable
    ) -> None:
        open_window("f4", "second opened")

        use("WaitFor", condition="active_window", text=window_program.SECOND)
        succeeded, text = server.call(
            "WaitFor",
            desktop=DESKTOP,
            window=window.process_id,
            condition="active_window",
            text=window_program.TITLE,
            timeout=0.3,
        )

        assert not succeeded
        assert f"active window was '{window_program.SECOND}'" in text

    def test_wait_for_says_why_it_saw_nothing(self, server: Server, window: RunningWindow) -> None:
        succeeded, text = server.call(
            "WaitFor",
            desktop=DESKTOP,
            window="no such window",
            condition="text_gone",
            text="anything",
            timeout=0.3,
        )

        assert not succeeded
        assert "No window found for 'no such window'" in text

    def test_a_place_outside_the_window_is_refused(
        self, server: Server, window: RunningWindow
    ) -> None:
        succeeded, text = server.call(
            "Click", desktop=DESKTOP, window=window.process_id, loc=[5, 5]
        )

        assert not succeeded
        assert "outside the window" in text


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("Click", {"loc": [1, 1]}),
        ("Type", {"loc": [1, 1], "text": "x"}),
        ("Scroll", {"loc": [1, 1]}),
        ("Shortcut", {"shortcut": "f5"}),
        ("WaitFor", {"condition": "text_exists", "text": "x"}),
    ],
)
def test_input_to_a_window_needs_a_hidden_desktop(
    server: Server, tool: str, arguments: dict
) -> None:
    succeeded, text = server.call(tool, window="any window", **arguments)

    assert not succeeded
    assert "window works only together with desktop" in text


def test_a_hidden_desktop_needs_no_control_of_the_shown_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from windows_mcp import __main__ as wm
    from windows_mcp import tools as tool_registry
    from windows_mcp.desktop import control
    from windows_mcp.tools.control_notifications import ControlToolGate
    from windows_mcp.tools.hidden_desktop import HiddenDesktopMiddleware

    # Leave no server behind for the other tests.
    monkeypatch.setattr(wm, "_mcp", None)
    monkeypatch.setattr(wm, "_control_notifier", None)
    monkeypatch.setattr(tool_registry, "register_all", lambda *args, **kwargs: None)
    monkeypatch.setattr(control, "get_controller", MagicMock)

    kinds = [type(middleware) for middleware in wm._build_mcp().middleware]

    assert kinds.index(HiddenDesktopMiddleware) < kinds.index(ControlToolGate)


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


@pytest.mark.parametrize(
    ("window", "activated"),
    [
        pytest.param({}, True, id="main-window"),
        pytest.param({"is_menu": True, "owner": 1}, False, id="menu"),
        pytest.param({"is_menu": True, "class_name": "#32768"}, False, id="menu-of-windows-itself"),
        pytest.param({"is_menu": True}, True, id="borderless-topmost-main-window"),
        pytest.param({"owner": 1}, True, id="dialog"),
    ],
)
def test_only_a_menu_is_not_made_active(
    monkeypatch: pytest.MonkeyPatch, window: dict, activated: bool
) -> None:
    from windows_mcp.desktop import hidden_desktop
    from windows_mcp.desktop.views import Status
    from windows_mcp.desktop.window_list import WindowInfo
    from windows_mcp.tree.views import BoundingBox

    made_active: list[int] = []
    monkeypatch.setattr(hidden_desktop.posted_input, "activate", made_active.append)
    desktop = hidden_desktop.HiddenDesktop.__new__(hidden_desktop.HiddenDesktop)
    box = BoundingBox(left=0, top=0, right=9, bottom=9, width=9, height=9)
    values = {"title": "", "class_name": "", "process_id": 3, "process_name": "app.exe", **window}
    desktop._target = WindowInfo(handle=2, status=Status.NORMAL, bounding_box=box, **values)

    desktop._activate()

    assert made_active == ([2] if activated else [])


class TestWithoutAnActiveWindow:
    """What HiddenDesktop does when no window of a program is active."""

    @pytest.fixture
    def made_active(self, monkeypatch: pytest.MonkeyPatch) -> list[int]:
        from windows_mcp.desktop import hidden_desktop

        made_active: list[int] = []
        posted = hidden_desktop.posted_input
        monkeypatch.setattr(posted, "active_window", lambda thread: 0)
        monkeypatch.setattr(posted, "thread_of", lambda handle: 7)
        monkeypatch.setattr(posted, "activate", made_active.append)
        monkeypatch.setattr(posted, "settle", lambda handle: None)
        monkeypatch.setattr(hidden_desktop.win32gui, "IsWindowEnabled", lambda handle: handle != 3)
        monkeypatch.setattr(hidden_desktop.window_capture, "is_hung", lambda handle, until: False)
        return made_active

    @staticmethod
    def desktop_with(*windows: dict) -> Any:
        from windows_mcp.desktop import hidden_desktop
        from windows_mcp.desktop.views import Status
        from windows_mcp.desktop.window_list import WindowInfo
        from windows_mcp.tree.views import BoundingBox

        shared = {
            "title": "Window",
            "class_name": "",
            "process_id": 3,
            "process_name": "app.exe",
            "status": Status.NORMAL,
            "bounding_box": BoundingBox(left=0, top=0, right=9, bottom=9, width=9, height=9),
        }
        listed = [WindowInfo(**{**shared, **window}) for window in windows]
        desktop = hidden_desktop.HiddenDesktop.__new__(hidden_desktop.HiddenDesktop)
        desktop._thread = 7
        desktop._in_program = MagicMock()
        desktop._target = desktop._main = listed[-1]
        desktop._list_windows = lambda: listed
        return desktop

    def test_the_next_one_that_is_no_menu_becomes_active(self, made_active: list[int]) -> None:
        from windows_mcp.desktop.views import Status

        menu, minimized = (
            {"handle": 1, "is_menu": True, "owner": 5},
            {"handle": 2, "status": Status.MINIMIZED},
        )
        disabled = {"handle": 3}

        self.desktop_with(
            menu, minimized, disabled, {"handle": 4}, {"handle": 5}
        )._keep_one_active()

        assert made_active == [4]

    def test_a_program_that_is_busy_is_not_waited_for(
        self, made_active: list[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from windows_mcp.desktop import hidden_desktop

        monkeypatch.setattr(hidden_desktop.window_capture, "is_hung", lambda handle, until: True)
        desktop = self.desktop_with({"handle": 4})

        desktop._keep_one_active()
        with pytest.raises(ValueError, match="'Window' is not answering"):
            desktop.select_window(4)

        assert made_active == []

    def test_a_program_that_ends_does_not_fail_the_call(
        self, made_active: list[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from windows_mcp.desktop import hidden_desktop

        def fail(handle: int) -> None:
            raise OSError("The thread has ended")

        monkeypatch.setattr(hidden_desktop.posted_input, "activate", fail)

        self.desktop_with({"handle": 4})._keep_one_active()

    def test_each_key_is_followed_by_the_check(
        self, made_active: list[int], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from windows_mcp.desktop import hidden_desktop

        monkeypatch.setattr(hidden_desktop.posted_input, "focused_window", lambda handle: handle)
        monkeypatch.setattr(hidden_desktop.posted_input, "press", lambda *keys, **options: None)
        desktop = self.desktop_with({"handle": 4})
        desktop._activate = lambda: None

        desktop._send_keys("{Enter}")  # As Type presses it.

        assert made_active == [4]
