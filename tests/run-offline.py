"""Run the firmware host fixtures in separate processes. No board or capture needed."""
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

# Require positive results as well as a successful process exit. A test that
# silently skips a fixture must not turn the whole suite green.
CASES = {
    "physical-uart": ("USB/IP LIST and IMPORT", "distinct 1688-byte", "CDC IN pending",
                      "8N1 line coding", "residual RX", "DTR resume", "online baud rates",
                      "UART error events", "UART session totals", "Linux EP4 burst",
                      "immediate DTR close", "16 KiB RX pause", "CDC TX pacing",
                      "maximum CDC write after ACK"),
    "native-serial": ("silent UART", "UNLINK", "empty EP1 OUT", "oversized EP1 OUT",
                      "EP1 read capacity", "export/import", "DAP OUT actual_length"),
    "swj-pins": ("S3 SWJ readback", "nRESET released"),
    "dap-sizes": ("DAP command sizes",),
    "atomic": ("standalone request length", "TransferAbort bypasses", "atomic FIFO"),
    "spi-bits": ("S3 SPI SWJ",),
    "dap-worker": ("DAP startup allocation", "DAP session isolation", "DAP release",
                   "BSD TCP task startup and rollback", "netconn TCP task startup and rollback"),
    "ep1-window": ("EP1 admission window",),
    "dap-cdc-progress": ("continuous CDC reads",),
    "ep1-pending": ("pending EP1 FIFO",),
    "ep1-short-write": ("TCP partial sends",),
    "tcp-listener": ("TCP listener recovery",),
    "softap-session": ("SoftAP session recovery",),
    "usbip-control": ("EP0 unsupported", "SWO and unsupported", "invalid bus IDs",
                      "EP1 requires active configuration", "device descriptor, configuration"),
    "bulk-out-length": ("exact 48-byte OUT",),
    "dual-sessions": ("dual startup rollback", "exact bus IDs", "DAP late acknowledgement",
                      "both import orders", "association rollover", "CDC socket error probe",
                      "legacy DAP owner"),
    "dual-descriptors": ("two synthetic probes, stage 1 identity",),
    "dual-urbs": ("CDC control IF0", "Same seqnum", "Failed CDC send", "CDC reconnect",
                  "DAP Queue/Execute", "Failed DAP send", "DAP reconnect",
                  "CDC socket loss while second 64 KiB OUT blocked, 0 B in FIFO",
                  "CDC socket loss while second 64 KiB OUT blocked, 128 B in FIFO",
                  "CDC DTR drain", "CDC OUT cancellation", "DAP atomic",
                  "DAP invalid configuration", "DAP identity", "CDC connection refuses",
                  "DAP connection refuses"),
}


def main():
    failures = []
    for name, expected in CASES.items():
        print(f"\nRunning {name}", flush=True)
        command = [sys.executable, "-I", "-B", "-X", "utf8", HERE / f"check-{name}.py"]
        if name in ("physical-uart", "native-serial", "bulk-out-length"):
            command.append(ROOT)
        try:
            result = subprocess.run(command, cwd=ROOT, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    timeout=120, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            print(f"Timed out: {name}")
            failures.append(name)
            continue
        print(result.stdout, end="")
        missing = [label for label in expected if f"PASS: {label}" not in result.stdout]
        if result.returncode or missing:
            print(f"Failed: {name}, exit={result.returncode}, missing={missing}")
            failures.append(name)
    print(f"\nOffline firmware checks passed: {len(CASES) - len(failures)}/{len(CASES)}")
    if failures:
        raise SystemExit("Failed checks: " + ", ".join(failures))


if __name__ == "__main__":
    main()
