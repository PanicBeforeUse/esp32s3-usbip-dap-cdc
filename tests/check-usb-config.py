"""Check the VID/PID guard in isolation using CMake on PATH. No IDF or board."""
from pathlib import Path
import os
import runpy
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def check_reconfigure(cmake, steps):
    """Keep a real CMake cache and the same output path through each mode switch."""
    generator = []
    if os.name == "nt" and not shutil.which("nmake"):
        if shutil.which("ninja"):
            generator = ["-G", "Ninja"]
        else:
            # The host fixtures already require MSVC. A normal PowerShell
            # session need not have run vcvars64.bat before starting CMake.
            default = runpy.run_path(str(ROOT / "tests/msvc.py"))["DEFAULT_VCVARS"]
            vcvars = Path(os.environ.get("VCVARS64", default)).resolve()
            version = vcvars.with_name("Microsoft.VCToolsVersion.default.txt").read_text("utf-8-sig").strip()
            tool = vcvars.parents[2] / "Tools/MSVC" / version / "bin/Hostx64/x64/nmake.exe"
            generator = ["-G", "NMake Makefiles", f"-DCMAKE_MAKE_PROGRAM={tool.as_posix()}"]
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp)
        shutil.copyfile(ROOT / "CMakeLists.txt", source / "CMakeLists.txt")
        header = Path("components/USBIP/probe_usb_ids.h.in")
        (source / header).parent.mkdir(parents=True)
        shutil.copyfile(ROOT / header, source / header)
        stub = source / "tools/cmake/project.cmake"
        stub.parent.mkdir(parents=True)
        # Only replace ESP-IDF's project hook. Exercise the real @ONLY generation.
        stub.write_text("macro(project name)\n"
                        "  _project(${name} NONE)\n"
                        "  set(CONFIG_AIDB_DUAL_USB ${TEST_DUAL})\n"
                        "endmacro()\n", encoding="ascii")
        for mode, body, expected in steps:
            (source / "usb_ids.local.cmake").write_text(body, encoding="ascii")
            subprocess.run([cmake, "-S", ".", "-B", "build", *generator, f"-DTEST_DUAL={mode}"],
                           env=dict(os.environ, IDF_PATH=source.as_posix()), cwd=source,
                           check=True, timeout=60, stdout=subprocess.DEVNULL)
            want = (source / header).read_text(encoding="ascii")
            for name, value in zip(("VID", "PID", "DAP_PID", "CDC_PID"), expected):
                want = want.replace(f"@PROBE_USB_{name}@", value)
            if (source / "build/probe-config/probe_usb_ids.h").read_text(encoding="ascii") != want:
                raise SystemExit("USB identity did not follow the new configuration")
    print("PASS: reused build directory for composite, dual, changed CDC PID and composite")


def main():
    cmake = shutil.which("cmake")
    if not cmake:
        raise SystemExit("Put CMake on PATH before running this check.")
    template = (ROOT / "usb_ids.example.cmake").read_text(encoding="utf-8")

    def config(vid, pid):
        return f'set(PROBE_USB_VID "{vid}")\nset(PROBE_USB_PID "{pid}")\n'

    def dual(dap, cdc):
        body = 'set(PROBE_USB_VID "0x1234")\n'
        for role, value in (("DAP", dap), ("CDC", cdc)):
            if value is not None:
                body += f'set(PROBE_USB_{role}_PID "{value}")\n'
        return body

    cases = (
        ("missing file", None, "Copy usb_ids.example.cmake"),
        ("empty template", template, "Set PROBE_USB_VID"),
        ("blank VID", config("", "0x0001"), "Set PROBE_USB_VID"),
        ("blank PID", config("0x1234", ""), "Set PROBE_USB_PID"),
        ("missing PID with cached value", 'set(PROBE_USB_VID "0x1234")', "Set PROBE_USB_PID"),
        ("invalid digit", config("0x1234", "0x123G"), "Set PROBE_USB_PID"),
        ("long ID", config("0x12345", "0x1234"), "Set PROBE_USB_VID"),
        ("short ID", config("0x1234", "0x123"), "Set PROBE_USB_PID"),
        ("missing prefix", config("1234", "0x1234"), "Set PROBE_USB_VID"),
        ("zero VID", config("0x0000", "0x1234"), "PROBE_USB_VID cannot be zero"),
        ("missing DAP PID with cached value", dual(None, "0x1234"), "Set PROBE_USB_DAP_PID"),
        ("missing CDC PID with cached value", dual("0x5678", None), "Set PROBE_USB_CDC_PID"),
        ("blank DAP PID", dual("", "0x1234"), "Set PROBE_USB_DAP_PID"),
        ("blank CDC PID", dual("0x5678", ""), "Set PROBE_USB_CDC_PID"),
        ("zero DAP PID", dual("0X0000", "0x1234"), "PROBE_USB_DAP_PID cannot be zero"),
        ("zero CDC PID", dual("0x5678", "0x0000"), "PROBE_USB_CDC_PID cannot be zero"),
        ("invalid DAP digit", dual("0x123G", "0x1234"), "Set PROBE_USB_DAP_PID"),
        ("short CDC PID", dual("0x5678", "0x123"), "Set PROBE_USB_CDC_PID"),
        ("duplicate role IDs", dual("0x123A", "0X123a"), "DAP and CDC need distinct"),
        ("mixed modes", dual("0x5678", "0x1234") + 'set(PROBE_USB_PID "0x0001")',
         "Do not mix PROBE_USB_PID"),
        ("dual IDs in composite mode", dual("0x5678", "0x1234"), "Composite USB requires", "OFF"),
        ("composite ID in dual mode", config("0x1234", "0x5678"), "Dual USB requires", "ON"),
    )
    for label, body, expected, *mode in cases:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            shutil.copyfile(ROOT / "CMakeLists.txt", directory / "CMakeLists.txt")
            if body is not None:
                (directory / "usb_ids.local.cmake").write_text(body, encoding="utf-8")
            script = "CMakeLists.txt"
            if mode:
                # Stand in for project() loading sdkconfig. Do not invoke the toolchain.
                stub = directory / "tools/cmake/project.cmake"
                stub.parent.mkdir(parents=True)
                stub.write_text("macro(project)\n"
                                f"  set(CONFIG_AIDB_DUAL_USB {mode[0]})\n"
                                "endmacro()\n", encoding="ascii")
                script = "mode.cmake"
                (directory / script).write_text(
                    'set(ENV{IDF_PATH} "${CMAKE_CURRENT_LIST_DIR}")\n'
                    "function(include_directories)\nendfunction()\n"
                    "function(add_compile_options)\nendfunction()\n"
                    "include(CMakeLists.txt)\n", encoding="ascii")
            # Supply all cache variables to expose any unintended fallback.
            result = subprocess.run([cmake, "-DPROBE_USB_VID=0x1234", "-DPROBE_USB_PID=0x5678",
                                     "-DPROBE_USB_DAP_PID=0x5678", "-DPROBE_USB_CDC_PID=0x1234",
                                     "-P", script], cwd=directory, timeout=30,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    encoding="utf-8", errors="replace")
            if result.returncode == 0 or expected not in " ".join(result.stdout.split()):
                raise SystemExit(f"Unexpected result for {label}\n{result.stdout}")
            if (directory / "probe-config/probe_usb_ids.h").exists():
                raise SystemExit(f"Generated an identity for invalid input: {label}")
            print(f"PASS: rejected {label}")

    check_reconfigure(cmake, [
        ("OFF", config("0x1234", "0x0001"), ("0x1234", "0x0001", "", "")),
        ("ON", dual("0x0002", "0x0003"), ("0x1234", "", "0x0002", "0x0003")),
        ("ON", dual("0x0002", "0x0004"), ("0x1234", "", "0x0002", "0x0004")),
        ("OFF", config("0x1234", "0x0005"), ("0x1234", "0x0005", "", "")),
    ])


if __name__ == "__main__":
    main()
