"""Check the VID/PID guard in isolation using CMake on PATH. No IDF or board."""
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    cmake = shutil.which("cmake")
    if not cmake:
        raise SystemExit("Put CMake on PATH before running this check.")
    template = (ROOT / "usb_ids.example.cmake").read_text(encoding="utf-8")

    def config(vid, pid):
        return f'set(PROBE_USB_VID "{vid}")\nset(PROBE_USB_PID "{pid}")\n'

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
    )
    for label, body, expected in cases:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            shutil.copyfile(ROOT / "CMakeLists.txt", directory / "CMakeLists.txt")
            if body is not None:
                (directory / "usb_ids.local.cmake").write_text(body, encoding="utf-8")
            # Supply both cache variables to expose any unintended fallback.
            result = subprocess.run([cmake, "-DPROBE_USB_VID=0x1234", "-DPROBE_USB_PID=0x5678",
                                     "-P", "CMakeLists.txt"], cwd=directory, timeout=30,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    encoding="utf-8", errors="replace")
            if result.returncode == 0 or expected not in " ".join(result.stdout.split()):
                raise SystemExit(f"Unexpected result for {label}\n{result.stdout}")
            if (directory / "probe-config/probe_usb_ids.h").exists():
                raise SystemExit(f"Generated an identity for invalid input: {label}")
            print(f"PASS: rejected {label}")


if __name__ == "__main__":
    main()
