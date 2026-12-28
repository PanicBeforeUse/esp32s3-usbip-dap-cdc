"""Replay overlapping DAP reads, cancellations and USB reconfiguration offline."""
from pathlib import Path
from runpy import run_path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
host = run_path(str(ROOT / "tests/check-native-serial.py"))
replay = run_path(str(ROOT / "tests/ep1_fixture.py"))
control, submit, unlink = host["control"], host["submit"], host["unlink"]
completion, legacy = host["completion"], host["legacy"]

# All reads and cancels are submitted before any response is available.
# Then allow one DAP completion per idle poll, including a cancelled one.
POLL = r"""
static unsigned ready;
static long barrier;
static int select(int n, fd_set *set, void *write, void *err, struct timeval *timeout)
{
    assert(*set == kSock && timeout->tv_usec == 2000);
    if (ftell(input) == barrier && ready < 6) {
        ++ready;
        return 0;
    }
    return 1;
}
#define pdMS_TO_TICKS(ms) (ms)
"""

COMMANDS = r"""
static int DAP_ProcessCommand(const uint8_t *command, uint8_t *response)
{
    // Three distinct read-only DAP_Info answers plus one fresh query.
    static const uint8_t ids[] = {0xfe, 0xff, 0xf1, 1};
    static const uint8_t answers[][6] = {{0,1,10}, {0,2,0,2}, {0,4,0x40,0x42,0x0f,0}};
    assert(executions < sizeof(ids) && !command[0] && command[1] == ids[executions]);
    unsigned i = executions++;
    if (i == 3) return vendor_command(command, response) & 0xffff;
    unsigned length = 2 + answers[i][1];
    memcpy(response, answers[i], length);
    return (int)length;
}
"""


def build(work):
    uart = host["STALLED_UART"]
    support = (uart[:uart.index("static int select(")] + POLL
               + uart[uart.index("bool usbip_uart_available"):uart.index("    assert(!tx_fifo")]
               + '    assert(!accepted && !rx_to_usb && !strcmp(reason, "configuration"));\n}\n')
    queue = replay["MOCK_QUEUE"].split("static int DAP_ProcessCommand(")[0]
    queue = queue.replace("#define portMAX_DELAY 0", "#define portMAX_DELAY 0x7fffffff")
    queue = queue.replace("        worker_step();", """    {
        if (wait != portMAX_DELAY && executions >= ready) { *length = 0; return NULL; }
        worker_step();
    }""", 1)
    queue = queue.replace("static void vRingbufferReturnItem(int queue, void *item) { }", """
static unsigned returned;
static void vRingbufferReturnItem(int queue, void *item)
{
    if (queue == dap_dataOUT_handle) {
        assert(item == &fifo[queue].entries[returned % slots]);
        ++returned;
    }
}""")
    entry = replay["RUN"].replace("tag_replies = atoi(argv[1]) != 0;", "barrier = atol(argv[1]);")
    entry = entry.replace("cdc.configuration = 1;", "usbip_cdc_reset();")
    entry = entry.replace("while (notifications)", "assert(returned == 4); while (notifications)")
    replay["build"](ROOT, work, socket_support=support, mock_queue=queue + COMMANDS, entry=entry)


def check(work, cancelled):
    cmd = control(1, 0, 9, 1) + control(2, 0x21, 0x22, 3, 1)
    expected = completion(1) + completion(2)
    for i, info in enumerate((0xfe, 0xff, 0xf1)):
        cmd += submit(10 + i, 1, 0, bytes([0, info])) + submit(20 + i, 1, 1, 512)
        expected += legacy(10 + i, 1, 1, length=2)
    # Fill the remaining slots with surplus and zero-length reads. They
    # must neither overtake the three reads nor steal the next reply.
    for seq in range(23, 30):
        cmd += submit(seq, 1, 1, 0 if seq == 24 else 512)
    cmd += submit(41, 1, 1, 512)
    expected += host["dap_error"](41, 0, -28)
    if cancelled is not None:
        cmd += unlink(30, cancelled) + unlink(31, cancelled)
        expected += completion(30, -104, link=True) + completion(31, link=True)
    if cancelled in (23, 24, 29):
        # No DAP reply to discard. The slot must be reusable immediately.
        cmd += submit(42, 1, 1, 512) + submit(43, 1, 1, 512)
        expected += host["dap_error"](43, 0, -28)
    cmd += control(32, 0, 9) + control(33, 0x80, 8, length=1)
    expected += completion(32, -16) + completion(33, data=b"\x01")
    barrier = len(cmd)
    for seq, data in enumerate((b"\0\1\x0a", b"\0\2\0\2", b"\0\4\x40\x42\x0f\0"), 20):
        if seq != cancelled:
            expected += legacy(seq, 1, 0, data)

    # Neither a late cancellation nor another read can recover the old reply.
    for seq in range(23, 30):
        if seq != cancelled:
            expected += legacy(seq, 1, 0)
    if cancelled in (23, 24, 29):
        expected += legacy(42, 1, 0)
    cmd += unlink(34, cancelled or 20) + unlink(35, 22) + submit(36, 1, 1, 512)
    expected += completion(34, link=True) + completion(35, link=True) + legacy(36, 1, 0)
    cmd += submit(37, 1, 0, b"\0\1") + submit(38, 1, 1, 512)
    expected += legacy(37, 1, 1, length=2) + legacy(38, 1, 0, host["VENDOR"])
    cmd += control(39, 0, 9) + control(40, 0x80, 8, length=1)
    expected += completion(39) + completion(40, data=b"\0")

    (work / "requests.bin").write_bytes(cmd)
    stats = subprocess.check_output([str(work / "probe.exe"), str(barrier), "1"],
                                    cwd=work, text=True, timeout=5)
    actual = (work / "replies.bin").read_bytes()
    if actual != expected:
        pos = next((i for i, pair in enumerate(zip(actual, expected)) if pair[0] != pair[1]),
                   min(len(actual), len(expected)))
        raise AssertionError(f"cancel={cancelled} mismatch @{pos}: "
                             f"{actual[pos:pos+24].hex()} != {expected[pos:pos+24].hex()}")
    assert stats.strip() == "4 4 0", stats
    print(f"cancel={cancelled}: {len(actual)} response bytes matched and all four answers consumed")


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        work = Path(directory)
        build(work)
        for seq in (21, 20, 22, 23, 24, 29, None):
            check(work, seq)
    print("PASS: pending EP1 FIFO, cancellation, late UNLINK and reconfiguration.")


if __name__ == "__main__":
    main()
