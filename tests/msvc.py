"""Build isolated C fixtures with the Visual Studio x64 tools."""
import os
from pathlib import Path
import subprocess

DEFAULT_VCVARS = "C:/Program Files/Microsoft Visual Studio/18/Community/VC/Auxiliary/Build/vcvars64.bat"


def compile_fixture(work, source, *commands):
    # Keep the batch file ASCII. Windows passes the paths in the Unicode
    # process environment, even when the repository or TEMP is not ASCII.
    vcvars = Path(os.environ.get("VCVARS64", DEFAULT_VCVARS)).resolve()
    if not vcvars.is_file():
        raise SystemExit("Set VCVARS64 to the full path of vcvars64.bat.")
    env = dict(os.environ, PROBE_VCVARS=str(vcvars), PROBE_ROOT=str(source.resolve()))
    lines = ["@echo off", 'call "%PROBE_VCVARS%" >nul', "if errorlevel 1 exit /b 1"]
    for args in commands:
        lines.extend([f"cl /nologo /std:c11 /utf-8 {args}", "if errorlevel 1 exit /b 1"])
    (work / "build.cmd").write_text("\n".join(lines) + "\n", encoding="ascii")
    subprocess.run([os.environ["ComSpec"], "/d", "/v:off", "/c", "build.cmd"],
                   env=env, cwd=work, check=True, timeout=90)
