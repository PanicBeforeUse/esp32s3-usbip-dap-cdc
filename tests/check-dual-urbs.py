"""Replay both AIDB USB/IP stage-2 workers with deterministic interleaving, offline."""
import argparse
from functools import partial
from pathlib import Path
import runpy
import subprocess
import tempfile

TOOLS = Path(__file__).resolve().parent
host = runpy.run_path(str(TOOLS / "check-native-serial.py"))
replay = runpy.run_path(str(TOOLS / "ep1_fixture.py"))
completion, submit, control, unlink, function = (
    host[k] for k in ("completion", "submit", "control", "unlink", "function"))
# Independent builders keep both device IDs even for coincident sequence numbers.
serial, ctl, cancel = (partial(fn, device=0x10002) for fn in (submit, control, unlink))


def worker(firmware):
    """Reuse the queue replay and production DAP worker body. Only emulate Info."""
    source = (firmware / "main/DAP_handle.c").read_text(encoding="utf8")
    dap = (firmware / "components/DAP/source/DAP.c").read_text(encoding="utf8")
    packet = source.index("typedef struct", source.index("#if (USE_WINUSB == 1)"))
    body = source.index("            packetSize = 0;", source.index("void DAP_Thread("))
    queue = replay["MOCK_QUEUE"].split("static int DAP_ProcessCommand(")[0]
    queue = queue.replace("#define portMAX_DELAY 0", "#define portMAX_DELAY 0x7fffffff")
    # An untriggered QueueCommands packet has no result to return yet.
    queue = queue.replace("    assert(fifo[queue].head < fifo[queue].tail);", """
    if (fifo[queue].head == fifo[queue].tail) {
        assert(queue == dap_dataOUT_handle);
        *length = 0;
        return NULL;
    }""")
    info = function(dap, "static uint8_t DAP_Info")
    config = (firmware / "components/DAP/config/DAP_config.h").read_text(encoding="utf8")
    identity = "".join(function(config, "__STATIC_INLINE uint8_t DAP_Get" + part + "String")
                       for part in ("Vendor", "Product", "SerNum"))
    info = (info[:info.index("    case DAP_ID_DAP_FW_VER:")] +
            info[info.index("    case DAP_ID_PACKET_SIZE:"):])
    return ('#include "components/DAP/include/DAP.h"\n' + identity + info +
            function(dap, "uint8_t DAP_InfoLength") +
            source[packet:source.index("#else", packet)] + queue + """
static uint32_t DAP_ProcessCommand(const uint8_t *request, uint8_t *response)
{
    assert(*request == ID_DAP_Info);
    ++executions;
    response[0] = *request;
    response[1] = DAP_Info(request[1], response + 2);
    return (2U << 16) | (2U + response[1]);
}
""" + function(dap, "uint32_t DAP_ExecuteCommand") + """
static void worker_step(void)
{
    assert(notifications);
    --notifications;
    size_t packetSize;
    int resLength;
    DapPacket_t *item;
    do {
""" + source[body:source.index("\n        }\n    }\n}", body)] + """
    } while (0);
}
""" + function(source, "bool handle_dap_data_request") + function(source, "int fast_reply"))


def build(root, work):
    # Keep the production server, CDC and EP0 in separate translation units.
    def stub(path, content=""):
        target = work / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf8")

    for path in ("lwip/def.h", "lwip/sys.h", "lwip/netdb.h", "lwip/err.h",
                 "lwip/sockets.h", "freertos/FreeRTOS.h", "freertos/task.h",
                 "sdkconfig.h", "main/wifi_configuration.h"):
        stub(path)
    defs = "components/USBIP/usbip_defs.h"
    wire = (root / defs).read_text(encoding="utf8")
    # Nested flexible arrays are unsupported by MSVC. No stage-1 packets here.
    stub(defs, wire.replace("usbip_stage1_usb_interface uinf[];", "")
         .replace("usbip_stage1_response_devlist_entry devices[];", ""))
    bits = "components/DAP/include/DAP.h"
    text = (root / bits).read_text(encoding="utf8")
    stub(bits, "#pragma once\n" + text[text.index("// DAP Firmware Version"):text.index("#include <stddef.h>")]
         + "\nextern volatile uint8_t DAP_TransferAbort;\nuint8_t DAP_InfoLength(uint8_t);\n")
    stub("main/timer.h", "uint32_t get_timer_count(void);\n")
    stub("worker.inc", worker(root))
    stub("test-env.h", "#define __attribute__(x)\n" +
         host["PREFIX"].split("volatile uint8_t DAP_TransferAbort;")[0] + """
typedef int fd_set;
struct timeval { int tv_sec, tv_usec; };
#define FD_ZERO(set) (*(set) = -1)
#define FD_SET(socket, set) (*(set) = (socket))
#define pdMS_TO_TICKS(ms) (ms)
void vTaskDelay(unsigned count);
int select(int, fd_set *, void *, void *, struct timeval *);
""")
    host["write_usb_ids"](root, work, dual=True)
    host["compile_fixture"](work, root,
        '/D_CRT_SECURE_NO_WARNINGS /FItest-env.h /DCONFIG_AIDB_DUAL_USB=1 /I. /I"%PROBE_ROOT%" '
        '"%PROBE_ROOT%/tests/dual-urbs.c" "%PROBE_ROOT%/main/usbip_server.c" '
        '"%PROBE_ROOT%/components/USBIP/usbip_cdc.c" "%PROBE_ROOT%/components/USBIP/usb_dual.c" '
        '"%PROBE_ROOT%/components/USBIP/usb_descriptor.c" '
        '"%PROBE_ROOT%/components/USBIP/MSOS20_descriptor.c" /Fe:dual.exe')


def check(work):
    def run(label, *, dap=b"", dap_out=b"", cdc=b"", cdc_out=b"", uart=b"",
            outer_serial=False, stall=False, at=-1, fail=-1, commands=0, abort=False, restart=-1,
            reset_after=-1, hold_until_close=False, report=None):
        (work / "dap.in").write_bytes(dap)
        (work / "cdc.in").write_bytes(cdc)
        args = (outer_serial, stall, at, fail, commands, abort, restart, reset_after, hold_until_close)
        result = subprocess.run([str(work / "dual.exe"), *(str(int(a)) for a in args)],
                                check=True, cwd=work, timeout=8, text=True, stdout=subprocess.PIPE)
        # One teardown report: reason, accepted (net), FIFO, discarded, cancelled.
        if report is not None and result.stdout.split() != list(map(str, report)):
            raise AssertionError(f"{label} report {result.stdout!r} != {report}")
        for name, expected in (("dap", dap_out), ("cdc", cdc_out), ("uart", uart)):
            got = (work / f"{name}.out").read_bytes()
            if got != expected:
                i = next((pos for pos, pair in enumerate(zip(got, expected)) if pair[0] != pair[1]),
                         min(len(got), len(expected)))
                raise AssertionError(f"{label} {name} @{i}: {got[i:i+30].hex()} != "
                                     f"{expected[i:i+30].hex()}, length {len(got)}/{len(expected)}")
        print("PASS:", label)

    configure = control(1, 0, 9, 1)
    opened = ctl(1, 0, 9, 1) + ctl(2, 0x21, 0x22, 3)
    ok = completion(1) + completion(2)
    count, size = b"\0\xfe", b"\0\xff"
    count_reply, size_reply = b"\0\1\x0a", b"\0\2\0\2"
    notice = bytes.fromhex("a1200000000002000300")
    baud = bytes.fromhex("80250000000008")
    run("CDC control IF0, 9600 8N1, 65537-byte OUT alignment, notification and DTR resume",
        outer_serial=True,
        cdc=opened + serial(3, 3, 1, 16) + ctl(4, 0x21, 0x20, length=7, payload=baud) +
        ctl(5, 0xa1, 0x21, length=7) + ctl(6, 0x21, 0x22, index=1) +
        serial(7, 4, 0, bytes(65537)) + serial(8, 4, 0, b"abc") + serial(9, 4, 1, 512) +
        ctl(10, 0x21, 0x22) + ctl(11, 0x21, 0x22, 3) + serial(12, 1, 0, count),
        cdc_out=ok + completion(3, data=notice) + completion(4, length=7) +
        completion(5, data=baud) + completion(6, -32) + completion(7, -90) +
        completion(8, length=3) + completion(10) + completion(11) +
        completion(9, data=b"k") + completion(12, -32), uart=b"abc")

    # Stop after the first queued read is deferred. Another worker now has the
    # same sequence number, an entirely separate configuration and its own IN.
    prefix = configure + submit(3, 1, 0, b"\x7e\1" + count) + submit(50, 1, 1, 512)
    pending = prefix + unlink(51, 50) + submit(52, 1, 0, b"\x07") + submit(53, 1, 0, size)
    pending += submit(54, 1, 1, 512) + submit(55, 4, 0, b"x") + submit(56, 2, 1, 16)
    answer = (completion(1) + completion(3, length=4) + completion(51, -104, link=True) +
              completion(52, length=1) + completion(53, length=2) +
              completion(54, data=size_reply) + completion(55, -32) + completion(56))
    run("Same seqnum 50, UNLINK and deconfiguration scoped to CDC, delayed DAP reply consumed",
        dap=pending, dap_out=answer, at=len(prefix), commands=2, abort=True,
        cdc=opened + cancel(49, 50) + serial(50, 4, 1, 512) + cancel(51, 50) + ctl(52, 0, 9),
        cdc_out=ok + completion(49, link=True) + completion(51, -104, link=True) + completion(52))
    run("Failed CDC send leaves pending DAP command and abort intact",
        dap=pending, dap_out=answer, at=len(prefix), fail=1, commands=2, abort=True, cdc=opened)
    interrupted = opened + serial(50, 4, 1, 512) + serial(51, 4, 0, b"partial")[:-1]
    run("CDC reconnect during pending DAP IN, no old read, partial OUT or configuration",
        dap=pending, dap_out=answer, at=len(prefix), commands=2, abort=True, restart=len(interrupted),
        cdc=interrupted + ctl(52, 0x80, 8, length=1) + cancel(53, 50) + opened + serial(54, 4, 0, b"new"),
        cdc_out=ok + completion(52, data=b"\0") + completion(53, link=True) + ok +
        completion(54, length=3), uart=b"new")

    # Script the DAP worker while a second full OUT cannot enter the TX ring.
    data = bytes(range(256)) * 256 + bytes(range(255, -1, -1)) * 256
    pressure = (opened + serial(50, 4, 1, 512) + serial(60, 4, 0, data[:65536]) +
                serial(61, 4, 0, data[65536:]) + cancel(62, 50) + ctl(63, 0x21, 0x22))
    drained = (ok + completion(60, length=65536) + completion(61, length=65536) +
               completion(62, -104, link=True) + completion(63))
    run("DAP Queue/Execute and same-number UNLINK while CDC blocked, exact 128 KiB after drain",
        outer_serial=True, stall=True, cdc=pressure, cdc_out=drained, uart=data,
        dap=pending, dap_out=answer, commands=2, abort=True)
    run("Failed DAP send leaves blocked CDC session and original IN intact",
        outer_serial=True, stall=True, cdc=pressure, cdc_out=drained, uart=data,
        dap=configure + submit(2, 1, 0, count), fail=0)
    run("DAP reconnect while CDC blocked, fresh DAP configuration without flushing CDC",
        outer_serial=True, stall=True, cdc=pressure, cdc_out=drained, uart=data,
        dap=configure + control(42, 0x80, 8, length=1) + pending,
        dap_out=completion(1) + completion(42, data=b"\0") + answer,
        restart=len(configure), commands=2, abort=True)
    first = opened + serial(60, 4, 0, data[:65536])
    for fed in (0, 128):
        run(f"CDC socket loss while second 64 KiB OUT blocked, {fed} B in FIFO, DAP unaffected",
            outer_serial=True, stall=True, reset_after=fed,
            cdc=first + serial(61, 4, 0, 65536), cdc_out=ok, uart=data[:fed],
            report=("socket", 65536, fed, 65536 - fed, 0),
            dap=pending, dap_out=answer, commands=2, abort=True)
    run("CDC DTR drain completes pending OUT before close",
        outer_serial=True, hold_until_close=True, cdc=first + ctl(61, 0x21, 0x22),
        cdc_out=ok + completion(60, length=65536) + completion(61), uart=data[:65536],
        report=("dtr", 65536, 65536, 0, 0))
    run("CDC OUT cancellation excludes rejected suffix from net accepted bytes",
        outer_serial=True, hold_until_close=True,
        cdc=opened + serial(60, 4, 0, data[:4096]) + serial(61, 4, 0, b"x") + cancel(62, 61),
        cdc_out=ok + completion(60, length=4096) + completion(62, -104, link=True),
        report=("socket", 4096, 0, 4096, 1))
    run("DAP atomic execution with two Info requests",
        dap=configure + submit(2, 1, 0, b"\x7f\2" + count + size) + submit(3, 1, 1, 512),
        dap_out=completion(1) + completion(2, length=6) +
        completion(3, data=b"\x7f\2" + count_reply + size_reply), commands=2)
    run("DAP invalid configuration and endpoint completions clear request fields",
        dap=submit(0x12345678, 1, 0, count) + configure + submit(65540, 2, 0, b"x"),
        dap_out=completion(0x12345678, -32) + completion(1) + completion(65540, -32))
    queries, replies = configure, completion(1)
    for key, text in enumerate((b"AIDB", b"AIDB CMSIS-DAP", b"021122334455"), 1):
        queries += submit(2*key, 1, 0, bytes((0, key))) + submit(2*key+1, 1, 1, 512)
        replies += completion(2*key, length=2) + completion(2*key+1, data=bytes((0, len(text)+1)) + text + b"\0")
    run("DAP identity consistent with USB strings", dap=queries, dap_out=replies, commands=3)
    run("CDC connection refuses a DAP device ID", outer_serial=True, cdc=configure + opened)
    run("DAP connection refuses a CDC device ID", dap=opened + configure)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", nargs="?", type=Path, default=TOOLS.parent)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        scratch = Path(directory)
        build(args.firmware.resolve(), scratch)
        check(scratch)
