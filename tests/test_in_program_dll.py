"""The DLL that is loaded into programs on a hidden desktop. What it does: test_hidden_desktop.py."""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from windows_mcp.desktop import in_program

_ROOT = Path(__file__).parent.parent
_SCRIPT = _ROOT / "scripts" / "build_in_program_dll.py"


def test_the_dll_was_built_from_its_source() -> None:
    specification = importlib.util.spec_from_file_location("build_in_program_dll", _SCRIPT)
    script = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(script)

    built = script.SOURCE.with_suffix(".dll").read_bytes()

    assert script.source_hash().encode() in built, f"Build it again with: python {_SCRIPT.name}"


def test_the_handle_of_a_program_is_not_closed_in_the_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its number means something else here. The server crashed when that was closed."""
    duplicated = MagicMock(**{"Detach.return_value": 0x2BC})
    monkeypatch.setattr(in_program.win32api, "OpenProcess", MagicMock())
    monkeypatch.setattr(in_program.win32api, "DuplicateHandle", lambda *arguments: duplicated)
    monkeypatch.setattr(in_program.win32gui, "GetClassName", lambda handle: "Window")
    answers: list[tuple[int, int]] = []
    loader = in_program.InProgram.__new__(in_program.InProgram)
    loader._station, loader._station_hash = 1, 2
    loader._hooks, loader._tries = {7: 1}, {}
    loader._answer = lambda handle, station: answers.append((handle, station)) or 2

    loader._change_station(3, {7: [5]})

    assert answers == [(5, 0x2BC)]
    duplicated.Detach.assert_called_once_with()
