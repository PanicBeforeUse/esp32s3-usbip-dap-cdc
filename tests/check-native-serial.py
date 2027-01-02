"""Replay USB/IP against CDC and DAP with a stalled UART."""
import argparse
from pathlib import Path
from runpy import run_path
import struct
import subprocess
import tempfile

if not __debug__:
    raise SystemExit("This replay requires assertions. Run Python without -O or -OO.")

compile_fixture = run_path(str(Path(__file__).with_name("msvc.py")))["compile_fixture"]
# Synthetic host-test data, never used by the firmware build.
TEST_IDS = (0x1A2B, 0x3C4D)
DUAL_IDS = (0x1A2B, 0x5E6F, 0x7A8B)
PREFIX = r"""
#ifdef NDEBUG
#error This fixture requires active C assertions.
#endif
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define __STATIC_INLINE static
#define __builtin_expect(x, y) (x)
#define htonl _byteswap_ulong
#define ntohl _byteswap_ulong
#define htons _byteswap_ushort
#define ntohs _byteswap_ushort
#define PP_HTONL htonl
#define os_printf(...) ((void)0)
#define USE_KCP 0
#define USE_TCP_NETCONN 0
#pragma pack(push, 1)
#include "main/usbip_server.h"
#pragma pack(pop)
#include "main/DAP_handle.h"
#include "main/tcp_server.h"
#include "components/USBIP/usbip_cdc.h"
#include "components/USBIP/usb_handle.h"
#include "components/USBIP/MSOS20_descriptor.h"

_Static_assert(sizeof(usbip_stage1_usb_device) == 312, "device layout");
_Static_assert(sizeof(usbip_stage1_response_devlist) == 4, "device list layout");
_Static_assert(sizeof(usbip_stage2_header) == 48, "URB layout");
_Static_assert(sizeof(usb_standard_request) == 8, "setup layout");

volatile uint8_t DAP_TransferAbort;
static uint32_t uart_time_us;
int kSock;
static FILE *input, *output;
static int recv(int sock, uint8_t *bytes, size_t length, int flags)
{
    return (int)fread(bytes, 1, length > 13 ? 13 : length, input);
}
static int send(int sock, const void *bytes, size_t length, int flags)
{
    // Fragment CDC completions. The transport fixture also fragments DAP.
    size_t part = length;
    if (length >= 48 && ((const uint8_t *)bytes)[3] == USBIP_STAGE2_RSP_SUBMIT &&
        !memcmp((const uint8_t *)bytes + 8, "\0\0\0\0", 4))
        part = 27;
    assert(fwrite(bytes, 1, part, output) == part);
    return (int)part;
}
"""
# Model a busy transmitter and a silent receiver. check-physical-uart.py supplies
# a separate driver fixture to test real UART adapter code and byte movement.
STALLED_UART = r"""
#include "components/USBIP/usbip_uart.h"
typedef int fd_set;
struct timeval { int tv_sec, tv_usec; };
#define FD_ZERO(set) (*(set) = -1)
#define FD_SET(socket, set) (*(set) = (socket))
static int select(int n, fd_set *set, void *write, void *err, struct timeval *timeout)
{
    assert(n == kSock + 1 && *set == kSock && timeout->tv_usec == 2000);
    if (!usbip_cdc_port_open() && !uart_time_us) {
        // Never writable: let the pending close expire before the next open.
        uart_time_us = 6000000;
        return 0;
    }
    return 1;
}
bool usbip_uart_available(void) { return true; }
uint32_t usbip_uart_baudrate(void) { return 115200; }
bool usbip_uart_set_baudrate(uint32_t baud) { abort(); }
bool usbip_uart_tx_idle(void) { return true; }
void usbip_uart_flush_rx(void) {}
void usbip_uart_sample(void) {}
bool usbip_uart_take_overrun(void) { return false; }
int usbip_uart_read(uint8_t *data, size_t capacity) { return 0; }
int usbip_uart_write(const uint8_t *data, size_t length) { return 0; }
void usbip_uart_report(uint32_t session, const char *reason, uint64_t accepted,
                       uint64_t tx_fifo, size_t dropped, uint64_t rejected, uint64_t rx_to_usb)
{
    assert(!tx_fifo && !rx_to_usb && dropped == accepted);
    assert((session == 1 && accepted == 1688 && !rejected) ||
           (session == 2 && !accepted && !rejected) ||
           (session == 3 && accepted == 4096 && rejected == 1));
}
"""
QUEUE = r"""
typedef struct { uint32_t length; uint8_t buf[DAP_PACKET_SIZE]; } DapPacket_t;
#define DAP_HANDLE_SIZE sizeof(DapPacket_t)
#define portMAX_DELAY 0
#define pdTRUE 1
static DapPacket_t packet;
static int dap_dataIN_handle, dap_dataOUT_handle, kDAPTaskHandle, data_response_mux;
static int dap_respond;
static int xRingbufferSend(int queue, const void *bytes, size_t length, int timeout)
{
    assert(!dap_respond && length == DAP_HANDLE_SIZE);
    for (size_t i = 4 + 2; i < length; ++i)
        assert(((const uint8_t *)bytes)[i] == 0);
    // The host harness only replaces the FreeRTOS queue and task scheduler.
    packet.length = (uint16_t)vendor_command((const uint8_t *)bytes + 4, packet.buf);
    return pdTRUE;
}
static void xTaskNotifyGive(int task) { ++dap_respond; }
static void *xRingbufferReceiveUpTo(int queue, size_t *length, int timeout, size_t capacity)
{
    assert(dap_respond == 1 && capacity == DAP_HANDLE_SIZE);
    *length = DAP_HANDLE_SIZE;
    return &packet;
}
static int xSemaphoreTake(int lock, int timeout) { return pdTRUE; }
static void xSemaphoreGive(int lock) { }
static void vRingbufferReturnItem(int queue, void *item) { assert(item == &packet); }
"""
RUN = r"""
int main(void)
{
    uint32_t aligned[(48 + USBIP_CDC_BUFFER_SIZE) / 4] = {0};
    output = fopen("reply.bin", "wb");
    assert(output);
    // Reuse firmware globals and socket task for two consecutive imports.
    for (int i = 1; i <= 2; ++i) {
        input = fopen(i == 1 ? "first.bin" : "second.bin", "rb");
        assert(input);
        assert(fread(aligned, 1, 4, input) == 4);
        enum usbip_server_state_t state = i == 1 ? WAIT_DEVLIST : WAIT_IMPORT;
        assert(usbip_worker((uint8_t *)aligned, sizeof(aligned), &state) == 0);
        assert(state == WAIT_URB && !dap_respond);
        assert(!fclose(input));
    }
    assert(!fclose(output));
    return 0;
}
"""


def function(source, declaration):
    start = source.index(declaration + "(")
    return source[start:source.index("\n}", start) + 2] + "\n"


def write_usb_ids(firmware, directory, *, dual=False):
    template = firmware / "components/USBIP/probe_usb_ids.h.in"
    identity = template.read_text(encoding="ascii")
    keys = ("VID", "DAP_PID", "CDC_PID") if dual else ("VID", "PID")
    for key, value in zip(keys, DUAL_IDS if dual else TEST_IDS):
        identity = identity.replace(f"@PROBE_USB_{key}@", f"0x{value:04X}")
    (directory / "probe_usb_ids.h").write_text(identity, encoding="ascii")


def build(firmware, directory, support="", entry=RUN):
    usb = firmware / "components/USBIP"
    main = firmware / "main"
    write_usb_ids(firmware, directory)
    shim = directory / "components/USBIP"
    shim.mkdir(parents=True)
    (directory / "main").mkdir(exist_ok=True)
    (directory / "main/timer.h").write_text(
        "static uint32_t get_timer_count(void) { return uart_time_us; }\n", encoding="ascii")
    # The omitted flexible-array members are serialized separately. MSVC
    # cannot represent the nested GCC declarations in the upstream header.
    definitions = (usb / "usbip_defs.h").read_text(encoding="utf-8")
    for member in ("usbip_stage1_usb_interface uinf[];", "usbip_stage1_response_devlist_entry devices[];"):
        definitions = definitions.replace(member, "")
    (shim / "usbip_defs.h").write_text(definitions, encoding="utf-8")
    (directory / "gcc-attributes.h").write_text("#define __attribute__(x)\n", encoding="ascii")
    bit = (firmware / "components/DAP/include/DAP.h").read_text(encoding="utf-8")
    infos = bit[bit.index("// DAP Firmware Version"):bit.index("#include <stddef.h>")]
    vendor = function((firmware / "components/DAP/config/DAP_config.h").read_text(encoding="utf-8"),
                      "__STATIC_INLINE uint8_t DAP_GetVendorString")
    dap = (firmware / "components/DAP/source/DAP.c").read_text(encoding="utf-8")
    info = function(dap, "static uint8_t DAP_Info")
    info = info.split("    case DAP_ID_PRODUCT:")[0] + info[info.index("    case DAP_ID_PACKET_SIZE:"):]
    if (main / "dap_command_size.h").is_file():
        info += function(dap, "uint8_t DAP_InfoLength") + '#include "main/dap_command_size.h"\n'
    process = dap[dap.index("  *response++ = *request;", dap.index("uint32_t DAP_ProcessCommand(")):]
    vendor_only = (infos + vendor + info
                   + "static uint32_t vendor_command(const uint8_t *request, uint8_t *response) {\n"
                   + "  uint32_t num;\n  assert(request[0] == ID_DAP_Info && request[1] == DAP_ID_VENDOR);\n"
                   + process.split("    case ID_DAP_HostStatus:")[0] + "  }\n  abort();\n}\n")
    dap_io = (main / "DAP_handle.c").read_text(encoding="utf-8")
    server = (main / "usbip_server.c").read_text(encoding="utf-8")
    cdc = (usb / "usbip_cdc.c").read_text(encoding="utf-8").replace('#include "lwip/def.h"', "")
    control = (usb / "usb_handle.c").read_text(encoding="utf-8")
    (directory / "probe.c").write_text(
        PREFIX + support + vendor_only + QUEUE
        + "\n#ifndef vTaskDelay\n#define vTaskDelay(ticks) abort()\n#endif\n"
        + function(dap_io, ("bool" if "bool handle_dap_data_request(" in dap_io else "void")
                   + " handle_dap_data_request") + function(dap_io, "int fast_reply")
        + server[server.index("#ifndef likely"):] + "\n" + cdc
        + "\n" + control[control.index("const char *strings_list"):] + "\n" + entry,
        encoding="utf-8")
    compile_fixture(directory, firmware,
                    '/FIgcc-attributes.h /D_CRT_SECURE_NO_WARNINGS /I. /I"%PROBE_ROOT%" probe.c '
                    '"%PROBE_ROOT%/components/USBIP/usb_descriptor.c" '
                    '"%PROBE_ROOT%/components/USBIP/MSOS20_descriptor.c" /Fe:probe.exe')


DEVICE = 0x10001
VENDOR = b"\x00\x0bwindowsair\x00"
PAYLOAD = (bytes(range(256)) * 7)[:1688]
LINE = bytes.fromhex("00 c2 01 00 00 00 08")
ALTERNATE = bytes.fromhex("80 25 00 00 02 02 07")
IMPORT = bytes.fromhex("0111800300000000") + b"1-1".ljust(32, b"\x00")
LIST = bytes.fromhex("0111800500000000")


def submit(seq, endpoint, incoming, data=0, setup=bytes(8), *, device=DEVICE):
    length = data if isinstance(data, int) else len(data)
    header = struct.pack("!10I8s", 1, seq, device, incoming, endpoint, 0, length, 0, 0xffffffff, 0, setup)
    return header + (b"" if isinstance(data, int) else data)


def control(seq, kind, command, value=0, index=0, length=0, payload=b"", *, device=DEVICE):
    return submit(seq, 0, kind >> 7, length if kind & 0x80 else payload,
                  struct.pack("<BBHHH", kind, command, value, index, length), device=device)


def unlink(seq, target, *, device=DEVICE):
    return struct.pack("!12I", 2, seq, device, 0, 0, target, 0, 0, 0, 0, 0, 0)


def completion(seq, status=0, data=b"", length=None, link=False):
    return struct.pack("!5I5i8s", 4 if link else 3, seq, 0, 0, 0, status,
                       len(data) if length is None else length, 0, 0 if link else -1, 0, bytes(8)) + data


def legacy(seq, ep, direction, data=b"", length=None):
    return struct.pack("!10I8s", 3, seq, DEVICE, direction, ep, 0,
                       len(data) if length is None else length, 0, 0, 0, bytes(8)) + data


def dap_error(seq, direction, status):
    return struct.pack("!5Ii6I", 3, seq, DEVICE, direction, 1, status, *([0] * 6))


def check_ep1(directory):
    # Prime the shared USB/IP receive buffer with a CDC write beginning 00 01.
    # The stalled UART reports every byte discarded when the session closes.
    requests = [
        control(1, 0, 9, value=1), control(2, 0x21, 0x22, value=3, index=1),
        submit(3, 4, 0, PAYLOAD),
        submit(4, 1, 0, b""), submit(5, 1, 1, 512),
        submit(6, 1, 0, b"\x00\x01"), submit(7, 1, 1, 512),
        submit(8, 1, 0, PAYLOAD[:513]), submit(9, 1, 1, 512),
        submit(10, 1, 0, b"\x00\x01"), submit(11, 1, 1, 512),
        submit(12, 1, 0, b"\x00\x01"), submit(13, 1, 1, 2),
        submit(14, 1, 1, 512),
        submit(15, 1, 0, b"\x00\x01"), submit(16, 1, 1, 0),
        submit(17, 1, 1, len(VENDOR)),
    ]
    expected = [
        completion(1), completion(2), completion(3, length=len(PAYLOAD)),
        legacy(4, 1, 1), legacy(5, 1, 0),
        legacy(6, 1, 1, length=2), legacy(7, 1, 0, VENDOR),
        dap_error(8, 1, -90), legacy(9, 1, 0),
        legacy(10, 1, 1, length=2), legacy(11, 1, 0, VENDOR),
        legacy(12, 1, 1, length=2), dap_error(13, 0, -75),
        legacy(14, 1, 0),
        legacy(15, 1, 1, length=2), legacy(16, 1, 0),
        legacy(17, 1, 0, VENDOR),
    ]
    (directory / "first.bin").write_bytes(LIST + IMPORT + b"".join(requests))
    (directory / "second.bin").write_bytes(IMPORT)
    subprocess.run([str(directory / "probe.exe")], cwd=directory, check=True, timeout=8)
    raw = (directory / "reply.bin").read_bytes()
    assert raw[-320:] == raw[336:656]
    received = raw[656:-320]
    for packet in expected:
        assert received.startswith(packet), (packet.hex(), received[:len(packet)].hex())
        received = received[len(packet):]
    assert not received
    print("PASS: empty EP1 OUT cannot execute a previous CDC payload.")
    print("PASS: oversized EP1 OUT refused, next request isolated.")
    print("PASS: EP1 read capacity, empty read and exact fit.")


def run(directory):
    first = LIST + IMPORT + b"".join((
        control(1, 0x80, 6, 0x0100, length=18),
        control(2, 0x80, 6, 0x0200, length=9),
        control(3, 0x80, 6, 0x0200, length=255),
        control(4, 0xc0, 1, index=7, length=255),
        control(5, 0x00, 9, value=1),
        control(6, 0xa1, 0x21, index=1, length=7),
        control(7, 0x21, 0x20, index=1, length=7, payload=ALTERNATE),
        control(8, 0xa1, 0x21, index=1, length=7),
        control(9, 0x21, 0x20, index=1, length=7, payload=LINE),
        control(10, 0xa1, 0x21, index=1, length=7),
        control(11, 0x21, 0x20, index=2, length=7, payload=ALTERNATE),
        submit(12, 3, 1, 16), submit(13, 4, 1, 512), submit(14, 4, 1, 1536),
        submit(15, 1, 0, b"\x00\x01"), unlink(16, 15), submit(17, 1, 1, 512),
        control(18, 0x21, 0x22, value=3, index=1), submit(19, 4, 0, PAYLOAD),
        submit(20, 4, 1, 512), submit(21, 4, 1, 512), submit(22, 3, 1, 16),
        unlink(23, 20), unlink(24, 22), unlink(25, 99),
        control(26, 0x21, 0x22, index=1),
        control(27, 0x21, 0x22, value=3, index=1),
        (
            control(51, 0x21, 0x22, value=2, index=1) +
            control(52, 0x21, 0x22, value=3, index=1) + unlink(53, 21)),
        submit(28, 4, 0, bytes(4096)), submit(29, 4, 0, b"X"),
        unlink(54, 29),
        submit(30, 4, 0, bytes(65537)), submit(31, 4, 1, 4096),
        *(submit(seq, 4, 1, 32) for seq in range(32, 40)),
        submit(40, 4, 1, 32), control(41, 0x00, 9),
        control(42, 0x00, 9, value=1), submit(43, 4, 0, b"stale"), submit(44, 3, 1, 16),
    ))
    second = IMPORT + b"".join((
        control(45, 0x80, 8, length=1), unlink(46, 44),
        control(47, 0x00, 9, value=1), submit(48, 4, 1, 512),
        submit(49, 4, 0, b"new"), submit(50, 4, 1, 512),
    ))
    (directory / "first.bin").write_bytes(first)
    (directory / "second.bin").write_bytes(second)
    subprocess.run([str(directory / "probe.exe")], cwd=directory, check=True)
    raw = (directory / "reply.bin").read_bytes()
    assert raw[:12] == bytes.fromhex("011100050000000000000001")
    export = raw[12:324]
    assert export[-6:] == bytes.fromhex("ef0201010103")
    assert raw[324:336] == bytes.fromhex("ff000000020201000a000000")
    attach = bytes.fromhex("0111000300000000") + export
    assert raw[336:656] == attach

    def descriptor(offset, seq, length, setup):
        data = raw[offset + 48:offset + 48 + length]
        expected = legacy(seq, 0, 0, data, length)[:40] + bytes.fromhex(setup)
        assert raw[offset:offset + 48] == expected
        return data

    device = descriptor(656, 1, 18, "8006000100001200")
    assert device[:7] == bytes.fromhex("12011002ef0201")
    assert struct.unpack_from("!HH", export, 300) == TEST_IDS
    assert struct.unpack_from("<HH", device, 8) == TEST_IDS
    config_header = descriptor(722, 2, 9, "8006000200000900")
    config = descriptor(779, 3, 105, "800600020000ff00")
    assert config[:9] == config_header and config[:6] == bytes.fromhex("090269000301")
    msos = descriptor(932, 4, 178, "c00100000700ff00")
    assert msos[10:26] == bytes.fromhex("080001000000a800080002000000a000")
    assert msos[30:38] == b"WINUSB\x00\x00"

    notify = bytes.fromhex("a1200000010002000300")
    expected = b"".join((
        completion(5), completion(6, data=LINE),
        completion(7, -32),
        completion(8, data=LINE), completion(9, length=7),
        completion(10, data=LINE), completion(11, -32),
        legacy(15, 1, 1, length=2), completion(16, link=True), legacy(17, 1, 0, VENDOR),
        completion(18), completion(12, data=notify),
        completion(19, length=1688),
    ))
    expected += b"".join((
        completion(23, -104, link=True), completion(24, -104, link=True), completion(25, link=True),
        completion(26, -110),
    ))
    expected += completion(27) + completion(51) + completion(52) + completion(53, -104, link=True)
    expected += b"".join((
        completion(28, length=4096),
        completion(54, -104, link=True),
        completion(30, -90),
    ))
    # Reads 13 and 14 survive both DTR cycles. All twelve reads now fit.
    pending = (13, 14, *range(31, 41))
    expected += b"".join((
        completion(41),
        *(completion(seq, -108) for seq in pending),
        completion(42), completion(43, -108),
        attach, completion(45, data=b"\x00"), completion(46, link=True), completion(47),
    ))
    expected += completion(49, -108)
    actual = raw[1158:]
    if actual != expected:
        mismatch = next((i for i, row in enumerate(zip(actual, expected)) if row[0] != row[1]), 0)
        raise AssertionError(f"reply mismatch at {mismatch}, lengths {len(actual)}/{len(expected)}, "
                             f"actual={actual[mismatch:mismatch+20].hex()} "
                             f"expected={expected[mismatch:mismatch+20].hex()}")
    print("PASS: export/import and descriptor lengths, CDC line coding and notification.")
    print("PASS: DAP OUT actual_length=2 and vendor windowsair while CDC INs pending.")
    print("PASS: silent UART, 8N1 checks, TX backpressure, pending reads and closed-port rejection.")
    print("PASS: UNLINK by sequence, DTR close, deconfigure, EOF and re-import without stale data.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path)
    args = parser.parse_args()
    firmware = args.firmware.resolve()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        work = Path(temp)
        build(firmware, work, STALLED_UART)
        run(work)
        check_ep1(work)


if __name__ == "__main__":
    main()
