"""The DLL that is loaded into programs on a hidden desktop. What it does: test_hidden_desktop.py."""

import importlib.util
from pathlib import Path

_ROOT = Path(__file__).parent.parent
_SCRIPT = _ROOT / "scripts" / "build_in_program_dll.py"


def test_the_dll_was_built_from_its_source() -> None:
    specification = importlib.util.spec_from_file_location("build_in_program_dll", _SCRIPT)
    script = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(script)

    built = script.SOURCE.with_suffix(".dll").read_bytes()

    assert script.source_hash().encode() in built, f"Build it again with: python {_SCRIPT.name}"
