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


def test_each_version_of_the_dll_is_loaded_from_a_path_of_its_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A program that still had an older version ended when another one was loaded from its path."""
    monkeypatch.setattr(in_program, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(in_program, "_DLL", tmp_path / "installed.dll")
    (tmp_path / "installed.dll").write_bytes(b"old")
    old = in_program._copy_for_this_version()
    (tmp_path / "installed.dll").write_bytes(b"new")

    new = in_program._copy_for_this_version()

    assert new != old
    assert (old.read_bytes(), new.read_bytes()) == (b"old", b"new")
    new.write_bytes(b"damaged")
    assert in_program._copy_for_this_version() == new
    assert new.read_bytes() == b"new"
    assert sorted(new.parent.iterdir()) == sorted([old, new])


def test_the_handle_of_a_program_is_not_closed_in_the_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its number means something else here. The server crashed when that was closed."""
    duplicated = MagicMock(**{"Detach.return_value": 0x2BC})
    monkeypatch.setattr(in_program.win32api, "OpenProcess", MagicMock())
    monkeypatch.setattr(in_program.win32api, "DuplicateHandle", lambda *arguments: duplicated)
    answers: list[tuple[int, int]] = []
    loader = in_program.InProgram.__new__(in_program.InProgram)
    loader._answer = lambda handle, station: answers.append((handle, station)) or 2

    loader._change_station(3, 5, station=1, station_hash=2)

    assert answers == [(5, 0x2BC)]
    duplicated.Detach.assert_called_once_with()
