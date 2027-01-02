"""Exercise the real dual-device descriptors, EP0 and CDC state machine offline."""
import os
from pathlib import Path
import runpy
import struct
import subprocess
import tempfile

host = runpy.run_path(str(Path(__file__).with_name("check-native-serial.py")))

ROOT = Path(__file__).resolve().parents[1]
USB = ROOT / "components/USBIP"
# Synthetic fixture identities only. Do not use these as firmware defaults.
VID, *PIDS = host["DUAL_IDS"]
DAP, CDC = 0, 1
STALL, BUSY = -32, -16
PENDING, FAIL_SEND = 1, 2

HARNESS = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "lwip/def.h"
#include "components/USBIP/usb_dual.h"
#include "components/USBIP/usbip_cdc.h"
#include "components/USBIP/usbip_uart.h"
#include "main/usbip_sessions.h"
#ifdef NDEBUG
#error Run with C assertions enabled
#endif
_Static_assert(sizeof(usbip_stage1_usb_device) == 312, "stage 1 device");
_Static_assert(sizeof(usbip_stage2_header) == 48, "stage 2 header");

static unsigned replies;
static bool fail_send;
static uint32_t baud = 115200;
uint32_t get_timer_count(void) { return 0; }
bool usbip_uart_available(void) { return true; }
uint32_t usbip_uart_baudrate(void) { return baud; }
bool usbip_uart_set_baudrate(uint32_t b) { baud = b; return true; }
bool usbip_uart_tx_idle(void) { return true; }
void usbip_uart_flush_rx(void) {}
void usbip_uart_sample(void) {}
bool usbip_uart_take_overrun(void) { return false; }
int usbip_uart_read(uint8_t *p, size_t n) { abort(); }
int usbip_uart_write(const uint8_t *p, size_t n) { abort(); }
void usbip_uart_report(uint32_t id, const char *why, uint64_t a,
                       uint64_t b, size_t c, uint64_t d, uint64_t e) {}
bool usbip_session_send(bool role, const void *p, size_t n) { abort(); }

static void dump(const void *data, size_t length)
{
    const uint8_t *bytes = data;
    for (size_t i = 0; i < length; ++i)
        printf("%02x", bytes[i]);
    putchar('\n');
}

bool usb_dual_reply(bool serial, uint32_t seq, int32_t status, const void *data, uint32_t n)
{
    ++replies;
    printf("%u %u %d %u ", (unsigned)serial, (unsigned)ntohl(seq), (int)status, (unsigned)n);
    dump(data, data ? n : 0);
    return !fail_send;
}

int main(void)
{
    uint8_t mac[6] = {0};
    assert(!usb_dual_init(NULL) && !usb_dual_init(mac));
    memset(mac, 0xff, sizeof(mac));
    assert(!usb_dual_init(mac));
    FILE *in = fopen("input.bin", "rb");
    assert(in && fread(mac, 1, 6, in) == 6 && usb_dual_init(mac));
    for (unsigned i = 0; i < 2; ++i) {
        usbip_stage1_usb_device dev;
        usbip_stage1_usb_interface interfaces[2];
        memset(&dev, 0xff, sizeof(dev));
        usb_dual_device(i, &dev);
        unsigned count = usb_dual_interfaces(i, interfaces);
        assert(count == i + 1);
        dump(&dev, sizeof(dev));
        dump(interfaces, sizeof(*interfaces) * count);
    }

    bool configured = false;
    usbip_cdc_reset();
    int role;
    while ((role = fgetc(in)) != EOF) {
        int flags = fgetc(in);
        usbip_stage2_header h;
        assert(flags >= 0 && fread(&h, 1, sizeof(h), in) == sizeof(h));
        uint8_t payload[16];
        uint32_t n = h.base.direction ? 0 : ntohl(h.u.cmd_submit.data_length);
        assert(n <= sizeof(payload) && fread(payload, 1, n, in) == n);
        replies = 0;
        fail_send = flags & 2;
        bool ok = role && ntohl(h.base.ep) == 3 ? usbip_cdc_submit(&h, false) :
                  usb_dual_control(role, &h, n ? payload : NULL,
                                   role ? NULL : &configured, flags & 1);
        assert(ok != fail_send && replies == 1);
    }
    assert(!ferror(in) && !fclose(in));
    return 0;
}
"""


def build(work):
    (work / "main").mkdir()
    (work / "main/timer.h").write_text("#include <stdint.h>\nuint32_t get_timer_count(void);\n")
    (work / "lwip").mkdir()
    (work / "fixture.c").write_text(HARNESS)
    files = [USB / f"{name}.c" for name in ("usb_descriptor", "MSOS20_descriptor", "usb_dual", "usbip_cdc")]
    host["write_usb_ids"](ROOT, work, dual=True)
    if os.name != "nt":
        (work / "lwip/def.h").write_text("#include <arpa/inet.h>\n")
        subprocess.run([os.environ.get("CC", "cc"), "-std=c11", "-I.", f"-I{ROOT}",
                        "-DCONFIG_AIDB_DUAL_USB=1",
                        "fixture.c", *files, "-o", "fixture.exe"], check=True, cwd=work)
        return

    (work / "lwip/def.h").write_text("#include <stdlib.h>\n#define htonl _byteswap_ulong\n"
                                     "#define ntohl _byteswap_ulong\n#define htons _byteswap_ushort\n")
    # MSVC does not support GCC attributes or nested flexible-array members.
    # Preserve the packed wire layouts and serialize each interface separately.
    shim = work / "components/USBIP"
    shim.mkdir(parents=True)
    defs = (USB / "usbip_defs.h").read_text(encoding="utf-8")
    for decl in ("usbip_stage1_usb_interface uinf[];", "usbip_stage1_response_devlist_entry devices[];"):
        defs = defs.replace(decl, "")
    (shim / "usbip_defs.h").write_text("#pragma pack(push, 1)\n" + defs + "\n#pragma pack(pop)\n",
                                       encoding="utf-8")
    (work / "compat.h").write_text("#define __attribute__(x)\n")
    sources = " ".join(f'"%PROBE_ROOT%/components/USBIP/{p.name}"' for p in files)
    host["compile_fixture"](work, ROOT,
        '/FIcompat.h /D_CRT_SECURE_NO_WARNINGS /DCONFIG_AIDB_DUAL_USB=1 /I. /I"%PROBE_ROOT%" '
        f'fixture.c {sources} /Fe:fixture.exe')


def usb_string(text):
    body = text.encode("utf-16le")
    return bytes((len(body) + 2, 3)) + body


def check(work, mac):
    wire = bytearray(mac)
    expected = []
    seq = [0x10203040] * 2  # Concurrent connections can reuse every sequence number.

    def request(role, kind, cmd, value=0, index=0, length=0, *, data=b"", expect=b"",
                status=0, capacity=None, flags=0, direction=None, devid=None, ep=0):
        incoming = kind >> 7 if direction is None else direction
        size = (length if capacity is None else capacity) if incoming else len(data)
        device = 0x10001 + role if devid is None else devid
        setup = struct.pack("<BBHHH", kind, cmd, value, index, length)
        seq[role] += 1
        wire.extend(struct.pack("!BB10I8s", role, flags, 1, seq[role], device, incoming, ep,
                                0, size, 0, 0xffffffff, 0, setup) + data)
        expected.append((role, seq[role], status, len(expect) if incoming or status else size, expect))

    stage1 = []
    for role, product in enumerate(("AIDB CMSIS-DAP", "AIDB UART")):
        bus = f"1-{role + 1}".encode()
        path = b"/sys/devices/pci0000:00/0000:00:01.2/usb1/" + bus
        device_class = bytes.fromhex("020200" if role else "000000")
        stage1.append(struct.pack("!256s32sIIIHHH3sBBB", path, bus, 1, role + 1, 3, VID,
                                  PIDS[role], 0x0102, device_class, 1, 1, 1 + role))
        stage1.append(bytes.fromhex("02020100 0a000000" if role else "ff000000"))
        device = struct.pack("<BBH3sBHHH4B", 18, 1, 0x0200 if role else 0x0210,
                             device_class, 64, VID, PIDS[role], 0x0102, 1, 2, 3, 1)
        # Full-speed qualifiers, composite IAD and cross-role endpoints are absent.
        cfg = bytes.fromhex(
            "0902430002010080fa 090400000102020100 0524001001 0524010001 "
            "04240202 0524060001 07058303100008 09040100020a000000 "
            "07050402000200 07058402000200" if role else
            "0902270001010080fa 0904000003ff000002 07050102000200 "
            "07058102000200 07058202000200")
        assert len(cfg) == cfg[2]
        request(role, 0x80, 6, 0x100, length=64, expect=device)
        request(role, 0x80, 6, 0x100, length=18, capacity=2, expect=device[:2])
        request(role, 0x80, 6, 0x200, length=9, capacity=255, expect=cfg[:9])
        request(role, 0x80, 6, 0x200, length=255, expect=cfg)
        request(role, 0x80, 6, 0x300, length=4, expect=bytes.fromhex("04030904"))
        for n, s in enumerate(("AIDB", product, mac.hex().upper()), 1):
            request(role, 0x80, 6, 0x300 + n, 0x409, 255, expect=usb_string(s))
        for value, index in ((0x101, 0), (0x200, 1), (0x301, 0x411), (0x304, 0x409),
                             (0x3ee, 0), (0x600, 0), (0x700, 0)):
            request(role, 0x80, 6, value, index, 255, status=STALL)
        request(role, 0x80, 6, 0x100, length=18, devid=0x10002 - role, status=STALL)
        request(role, 0x80, 6, 0x100, length=18, direction=0, status=STALL)
        request(role, 0x80, 6, 0x100, length=18, capacity=0xffffffff, status=STALL)
        request(role, 0, 5, 42)
        request(role, 0x81, 10, length=1, status=STALL)
        request(role, 0x80, 8, length=1, capacity=8, expect=b"\0")

    # BOS and a device-level MS OS 2.0 descriptor set for the WinUSB driver.
    bos = bytes.fromhex("050f210001 1c100500 df60ddd88945c74c9cd2659d9e648a9f 00000306 a2000100")
    os20 = (bytes.fromhex("0a00000000000306a200 14000300") + b"WINUSB".ljust(16, b"\0") +
            bytes.fromhex("8400040007002a00") + "DeviceInterfaceGUIDs\0".encode("utf-16le") +
            b"\x50\0" + "{CDB3B5AD-293B-4663-AA36-1AAE46463776}\0\0".encode("utf-16le"))
    assert len(os20) == 162
    request(DAP, 0x80, 6, 0xf00, length=5, expect=bos[:5])
    request(DAP, 0x80, 6, 0xf00, length=255, expect=bos)
    request(DAP, 0xc0, 1, index=7, length=255, expect=os20)
    request(DAP, 0xc0, 1, index=7, length=10, capacity=4, expect=os20[:4])
    request(DAP, 0xc0, 1, 1, 7, 162, status=STALL)
    request(DAP, 0xc0, 1, index=8, length=8, status=STALL)
    request(CDC, 0x80, 6, 0xf00, length=255, status=STALL)
    request(CDC, 0xc0, 1, index=7, length=162, status=STALL)

    request(DAP, 0, 9, 1, flags=FAIL_SEND)
    request(DAP, 0x80, 8, length=1, expect=b"\0")
    request(DAP, 0, 9, 1)
    request(CDC, 0x80, 8, length=1, expect=b"\0")
    request(CDC, 0, 9, 1, flags=PENDING)  # CDC ignores pending DAP transactions.
    request(DAP, 0, 9, 0, flags=PENDING, status=BUSY)
    for role in (DAP, CDC):
        request(role, 0, 9, 2, status=STALL)
        request(role, 0, 9, 0, direction=1, status=STALL)
        request(role, 0, 9, 0, data=b"x", status=STALL)
        request(role, 0x80, 8, length=1, expect=b"\1")
        request(role, 0x80, 0, length=2, capacity=64, expect=b"\0\0")
        request(role, 0x80, 0, length=2, capacity=1, status=STALL)
        request(role, 0x81, 10, index=role, length=1, expect=b"\0")
        request(role, 1, 11, index=role)
        request(role, 1, 11, value=1, index=role, status=STALL)
        request(role, 1, 11, index=role + 1, status=STALL)
        request(role, 0x81, 0, index=role + 1, length=2, status=STALL)
        valid = (0x83, 0x04, 0x84) if role else (0x01, 0x81, 0x82)
        for ep in (1, 2, 3, 4, 0x81, 0x82, 0x83, 0x84, 0x181):
            request(role, 2, 1, index=ep, status=0 if ep in valid else STALL)
            request(role, 0x82, 0, index=ep, length=2, status=0 if ep in valid else STALL,
                    expect=b"\0\0" if ep in valid else b"")

    coding = struct.pack("<IBBB", 9600, 0, 0, 8)
    request(DAP, 0x21, 0x20, length=7, data=coding, status=STALL)
    request(CDC, 0x21, 0x20, index=1, length=7, data=coding, status=STALL)
    request(CDC, 0x21, 0x20, length=7, data=coding[:6], status=STALL)
    request(CDC, 0xa1, 0x21, length=7, expect=struct.pack("<IBBB", 115200, 0, 0, 8))
    request(CDC, 0x21, 0x20, length=7, data=coding)
    request(CDC, 0x21, 0x22, value=3)
    request(CDC, 0x80, 0, ep=3, length=16, expect=bytes.fromhex("a1200000000002000300"))
    request(DAP, 0, 9)
    request(CDC, 0xa1, 0x21, length=7, capacity=64, expect=coding)
    request(DAP, 0, 9, 1)
    request(CDC, 0, 9)
    request(CDC, 0xa1, 0x21, length=7, status=STALL)
    request(DAP, 0x80, 8, length=1, expect=b"\1")

    (work / "input.bin").write_bytes(wire)
    lines = subprocess.check_output([str(work / "fixture.exe")], cwd=work, timeout=10, text=True).splitlines()
    entries = [bytes.fromhex(s) for s in lines[:4]]
    assert entries == stage1
    assert len(lines) == 4 + len(expected)
    for line, want in zip(lines[4:], expected):
        *fields, data = line.split(" ")
        got = (*map(int, fields), bytes.fromhex(data))
        assert got == want, (got, want)
    return len(expected)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        build(work)
        count = sum(check(work, bytes.fromhex(mac)) for mac in ("02000a0bcdef", "02abcd012340"))
        print(f"PASS: two synthetic probes, stage 1 identity, {count} EP0/notification completions.")
