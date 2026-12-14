"""Replay USB/IP over fake sockets against the CDC and DAP firmware paths."""
import argparse
import os
from pathlib import Path
import struct
import subprocess
import tempfile

VCVARS = Path("C:/Program Files/Microsoft Visual Studio/18/Community/VC/Auxiliary/Build/vcvars64.bat")
# Synthetic host-test data, never used by the firmware build.
TEST_IDS = (0x1A2B, 0x3C4D)
PREFIX = r"""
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
#include "components/USBIP/usbip_cdc.h"
#include "components/USBIP/usb_handle.h"
#include "components/USBIP/MSOS20_descriptor.h"

_Static_assert(sizeof(usbip_stage1_usb_device) == 312, "device layout");
_Static_assert(sizeof(usbip_stage1_response_devlist) == 4, "device list layout");
_Static_assert(sizeof(usbip_stage2_header) == 48, "URB layout");
_Static_assert(sizeof(usb_standard_request) == 8, "setup layout");

int kSock;
static FILE *input, *output;
static int recv(int sock, uint8_t *bytes, size_t length, int flags)
{
    return (int)fread(bytes, 1, length > 13 ? 13 : length, input);
}
static int send(int sock, const void *bytes, size_t length, int flags)
{
    // CDC must tolerate short sends. Keep the baseline DAP sender intact.
    size_t part = length;
    if (length >= 48 && ((const uint8_t *)bytes)[3] == USBIP_STAGE2_RSP_SUBMIT &&
        !memcmp((const uint8_t *)bytes + 8, "\0\0\0\0", 4))
        part = 27;
    assert(fwrite(bytes, 1, part, output) == part);
    return (int)part;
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
static void xRingbufferSend(int queue, const void *bytes, size_t length, int timeout)
{
    assert(!dap_respond && length == DAP_HANDLE_SIZE);
    // The host harness only replaces the FreeRTOS queue and task scheduler.
    packet.length = (uint16_t)vendor_command((const uint8_t *)bytes + 4, packet.buf);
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


def build(firmware, directory, support="", entry=RUN):
    usb = firmware / "components/USBIP"
    main = firmware / "main"
    identity = (usb / "probe_usb_ids.h.in").read_text(encoding="ascii")
    for key, value in zip(("VID", "PID"), TEST_IDS):
        identity = identity.replace(f"@PROBE_USB_{key}@", f"0x{value:04X}")
    (directory / "probe_usb_ids.h").write_text(identity, encoding="ascii")
    shim = directory / "components/USBIP"
    shim.mkdir(parents=True)
    # The omitted flexible-array members are serialized separately. MSVC
    # cannot represent the nested GCC declarations in the upstream header.
    definitions = (usb / "usbip_defs.h").read_text(encoding="utf-8")
    for member in ("usbip_stage1_usb_interface uinf[];", "usbip_stage1_response_devlist_entry devices[];"):
        definitions = definitions.replace(member, "")
    (shim / "usbip_defs.h").write_text(definitions, encoding="utf-8")
    (directory / "gcc-attributes.h").write_text("#define __attribute__(x)\n", encoding="ascii")
    bit = (firmware / "components/DAP/include/DAP.h").read_text(encoding="utf-8")
    infos = "".join(next(line for line in bit.splitlines(keepends=True)
                         if line.startswith(f"#define {name} "))
                    for name in ("DAP_ID_VENDOR", "ID_DAP_Info"))
    vendor = function((firmware / "components/DAP/config/DAP_config.h").read_text(encoding="utf-8"),
                      "__STATIC_INLINE uint8_t DAP_GetVendorString")
    dap = (firmware / "components/DAP/source/DAP.c").read_text(encoding="utf-8")
    info = function(dap, "static uint8_t DAP_Info").split("    case DAP_ID_PRODUCT:")[0]
    process = dap[dap.index("  *response++ = *request;", dap.index("uint32_t DAP_ProcessCommand(")):]
    vendor_only = (infos + vendor + info + "  }\n  return length;\n}\n"
                   + "static uint32_t vendor_command(const uint8_t *request, uint8_t *response) {\n"
                   + "  uint32_t num;\n  assert(request[0] == ID_DAP_Info && request[1] == DAP_ID_VENDOR);\n"
                   + process.split("    case ID_DAP_HostStatus:")[0] + "  }\n  abort();\n}\n")
    dap_io = (main / "DAP_handle.c").read_text(encoding="utf-8")
    server = (main / "usbip_server.c").read_text(encoding="utf-8")
    cdc = (usb / "usbip_cdc.c").read_text(encoding="utf-8").replace('#include "lwip/def.h"', "")
    control = (usb / "usb_handle.c").read_text(encoding="utf-8")
    (directory / "probe.c").write_text(
        PREFIX + support + vendor_only + QUEUE
        + function(dap_io, "void handle_dap_data_request") + function(dap_io, "int fast_reply")
        + server[server.index("#ifndef likely"):] + "\n" + cdc
        + "\n" + control[control.index("const char *strings_list"):] + "\n" + entry,
        encoding="utf-8")
    (directory / "build.cmd").write_text(
        f'@echo off\ncall "{VCVARS}" >nul\nif errorlevel 1 exit /b 1\n'
        f'cl /nologo /utf-8 /std:c11 /FIgcc-attributes.h /D_CRT_SECURE_NO_WARNINGS /I"{directory}" /I"{firmware}" '
        f'probe.c "{usb / "usb_descriptor.c"}" "{usb / "MSOS20_descriptor.c"}" /Fe:probe.exe\n'
        'exit /b %ERRORLEVEL%\n', encoding="ascii")
    subprocess.run([os.environ["ComSpec"], "/d", "/c", "build.cmd"], cwd=directory, check=True)


DEVICE = 0x10001
VENDOR = b"\x00\x0bwindowsair\x00"
PAYLOAD = (bytes(range(256)) * 7)[:1688]
LINE = bytes.fromhex("00 c2 01 00 00 00 08")
ALTERNATE = bytes.fromhex("80 25 00 00 02 02 07")
IMPORT = bytes.fromhex("0111800300000000") + b"1-1".ljust(32, b"\x00")
LIST = bytes.fromhex("0111800500000000")


def submit(seq, endpoint, incoming, data=0, setup=bytes(8)):
    length = data if isinstance(data, int) else len(data)
    header = struct.pack("!10I8s", 1, seq, DEVICE, incoming, endpoint, 0, length, 0, 0xffffffff, 0, setup)
    return header + (b"" if isinstance(data, int) else data)


def control(seq, kind, command, value=0, index=0, length=0, payload=b""):
    return submit(seq, 0, kind >> 7, length if kind & 0x80 else payload,
                  struct.pack("<BBHHH", kind, command, value, index, length))


def unlink(seq, target):
    return struct.pack("!12I", 2, seq, DEVICE, 0, 0, target, 0, 0, 0, 0, 0, 0)


def completion(seq, status=0, data=b"", length=None, link=False):
    return struct.pack("!5I5i8s", 4 if link else 3, seq, 0, 0, 0, status,
                       len(data) if length is None else length, 0, 0 if link else -1, 0, bytes(8)) + data


def legacy(seq, ep, direction, data=b"", length=None):
    return struct.pack("!10I8s", 3, seq, DEVICE, direction, ep, 0,
                       len(data) if length is None else length, 0, 0, 0, bytes(8)) + data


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
        submit(28, 4, 0, bytes(4096)), submit(29, 4, 0, b"X"),
        submit(30, 4, 0, bytes(4097)), submit(31, 4, 1, 4096),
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
    config_header = descriptor(722, 2, 9, "8006000200000900")
    config = descriptor(779, 3, 105, "800600020000ff00")
    assert config[:9] == config_header and config[:6] == bytes.fromhex("090269000301")
    msos = descriptor(932, 4, 178, "c00100000700ff00")
    assert msos[10:26] == bytes.fromhex("080001000000a800080002000000a000")
    assert msos[30:38] == b"WINUSB\x00\x00"

    notify = bytes.fromhex("a1200000010002000300")
    expected = b"".join((
        completion(5), completion(6, data=LINE), completion(7, length=7),
        completion(8, data=ALTERNATE), completion(9, length=7),
        completion(10, data=LINE), completion(11, -32),
        legacy(15, 1, 1, length=2), completion(16, link=True), legacy(17, 1, 0, VENDOR),
        completion(18), completion(12, data=notify),
        completion(19, length=1688), completion(13, data=PAYLOAD[:512]), completion(14, data=PAYLOAD[512:]),
        completion(23, -104, link=True), completion(24, -104, link=True), completion(25, link=True),
        completion(26), completion(21, -104), completion(27),
        completion(28, length=4096), completion(29, -28), completion(30, -90),
        completion(31, data=bytes(4096)), completion(40, -28), completion(41),
        *(completion(seq, -108) for seq in range(32, 40)),
        completion(42), completion(43, length=5),
        attach, completion(45, data=b"\x00"), completion(46, link=True), completion(47),
        completion(49, length=3), completion(48, data=b"new"),
    ))
    actual = raw[1158:]
    if actual != expected:
        mismatch = next((i for i, row in enumerate(zip(actual, expected)) if row[0] != row[1]), 0)
        raise AssertionError(f"reply mismatch at {mismatch}, lengths {len(actual)}/{len(expected)}, "
                             f"actual={actual[mismatch:mismatch+20].hex()} "
                             f"expected={expected[mismatch:mismatch+20].hex()}")
    print("PASS: export/import and descriptor lengths, CDC line coding and notification.")
    print("PASS: DAP OUT actual_length=2 and vendor windowsair while CDC INs pending.")
    print("PASS: binary echo 1688 bytes, split reads, 48-byte OUT ACK, bounded storage and pending.")
    print("PASS: UNLINK by sequence, DTR close, deconfigure, EOF and re-import without stale data.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        work = Path(temp)
        build(args.firmware.resolve(), work)
        run(work)


if __name__ == "__main__":
    main()
