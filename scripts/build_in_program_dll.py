#!/usr/bin/env python3
"""Build src/windows_mcp/desktop/_in_program.dll from _in_program.c, next to it.

    python scripts/build_in_program_dll.py

Needs the C++ tools of Visual Studio. The DLL is committed, because an installation has no compiler.
The same compiler gives the same file for the same source.
"""

import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SOURCE = (
    Path(__file__).resolve().parent.parent / "src" / "windows_mcp" / "desktop" / "_in_program.c"
)
#: Without the C runtime: a program that is tested gets as little as possible.
OPTIONS = "/nologo /W4 /WX /wd4100 /O1 /GS- /Zl /LD"
LINK_OPTIONS = "/NODEFAULTLIB /ENTRY:Entry /Brepro /NOIMPLIB /NOEXP user32.lib kernel32.lib"


def source_hash() -> str:
    """The hash that the DLL contains. Line ends do not count: git changes them."""
    return hashlib.sha256(SOURCE.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _visual_studio() -> str:
    finder = Path(os.environ["ProgramFiles(x86)"], "Microsoft Visual Studio/Installer/vswhere.exe")
    tools = "Microsoft.VisualStudio.Component.VC.Tools.x86.x64"
    found = subprocess.run(
        [finder, "-latest", "-products", "*", "-requires", tools, "-property", "installationPath"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if not found:
        sys.exit("Visual Studio with its C++ tools is not installed.")
    return found


def main() -> None:
    target = SOURCE.with_suffix(".dll")
    with tempfile.TemporaryDirectory() as folder:
        script = Path(folder, "build.cmd")
        script.write_text(
            f'@call "{_visual_studio()}\\VC\\Auxiliary\\Build\\vcvars64.bat" >nul 2>nul\n'
            f'@cl {OPTIONS} /DSOURCE_HASH=\\"{source_hash()}\\" "{SOURCE}" /Fe:"{target}" '
            f"/link {LINK_OPTIONS}\n",
            encoding="mbcs",
        )
        subprocess.run([os.environ["ComSpec"], "/c", str(script)], cwd=folder, check=True)
    print(f"{target}: {target.stat().st_size} bytes")


if __name__ == "__main__":
    main()
