"""Drive the dual listener handoff and actual worker entry with scripted platform I/O."""
import runpy
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = runpy.run_path(str(Path(__file__).with_name("check-native-serial.py")))


def main():
    if not __debug__:
        raise SystemExit("Assertions must be enabled")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        work = Path(temp)

        def stub(path, text=""):
            dst = work / path
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(text, encoding="utf8")

        for header in ("main/wifi_configuration.h", "esp_mac.h", "esp_timer.h", "lwip/sockets.h",
                       "freertos/FreeRTOS.h", "freertos/queue.h", "freertos/task.h", "lwip/def.h"):
            stub(header)
        defs = "components/USBIP/usbip_defs.h"
        wire = (ROOT / defs).read_text(encoding="utf8")
        # MSVC has no nested flexible array members. The fixed fields are checked below.
        stub(defs, wire.replace("usbip_stage1_usb_interface uinf[];", "")
             .replace("usbip_stage1_response_devlist_entry devices[];", ""))
        stub("host.h", "#define __attribute__(x)\n" +
             HOST["PREFIX"].split("volatile uint8_t DAP_TransferAbort;")[0])
        # Use the production code that consumes a late DAP idle notification.
        dap = (ROOT / "main/DAP_handle.c").read_text(encoding="utf8")
        stub("idle.inc", dap[dap.index("static bool finish_session("):
                             dap.index("void dap_end_session(")])
        HOST["write_usb_ids"](ROOT, work, dual=True)
        HOST["compile_fixture"](work, ROOT,
            '/FIhost.h /DAIDB_SINGLE_STA_AP=1 /DCONFIG_USE_WEBSOCKET_DAP=1 '
            '/DCONFIG_AIDB_DUAL_USB=1 /I. /I"%PROBE_ROOT%" '
            '"%PROBE_ROOT%/tests/dual-sessions.c" "%PROBE_ROOT%/components/USBIP/usb_dual.c" '
            '"%PROBE_ROOT%/components/USBIP/usb_descriptor.c" '
            '"%PROBE_ROOT%/components/USBIP/MSOS20_descriptor.c" /Fe:sessions.exe')
        subprocess.run([str(work / "sessions.exe")], check=True, cwd=work, timeout=10)


if __name__ == "__main__":
    main()
