"""The desktop service of a server that runs on a desktop which is not shown.

tools/hidden_desktop.py starts such a server and sends it the calls that name its desktop. Each call
names a window too, and acts on that window only.
"""

from dataclasses import replace

from PIL import Image

import windows_mcp.uia as uia
from windows_mcp.desktop.service import Desktop
from windows_mcp.desktop.window_list import WindowInfo

__all__ = ["HiddenDesktop"]

#: A place that no window covers.
_NOWHERE = (-1_000_000, -1_000_000)


class HiddenDesktop(Desktop):
    """Reads one window of a desktop that nobody sees."""

    def _list_windows(self) -> list[WindowInfo]:
        # Nothing covers a window for input that is sent to the window itself.
        return [replace(window, visible_percent=100) for window in super()._list_windows()]

    def _click_reaches(self, x: int, y: int, handles: set[int]) -> bool:
        return True

    def get_cursor_location(self) -> tuple[int, int]:
        # The pointer is on the desktop that is shown, and Windows answers (0, 0) here.
        return _NOWHERE

    def get_screenshot(self, capture_rect: uia.Rect | None = None) -> Image.Image:
        raise ValueError("The window did not draw itself, and a hidden desktop shows no pixels")
