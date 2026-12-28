"""Replay synthetic EP1 Bulk OUT with the host-side C fixture."""
import argparse
from runpy import run_path
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

if sys.flags.optimize:
    raise SystemExit("Run without -O or -OO: replay assertions are required.")

compile_fixture = run_path(str(Path(__file__).with_name("msvc.py")))["compile_fixture"]

API = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include "main/tcp_server.h"

#ifdef NDEBUG
#error This fixture requires active C assertions.
#endif

// Match GCC's packed wire structures when compiling the replay with MSVC.
#define __attribute__(x)
#pragma pack(push, 1)
#include "components/USBIP/usb_defs.h"
#include "stage2.h"
#pragma pack(pop)

#define ntohl _byteswap_ulong
#define htonl _byteswap_ulong
#define PP_HTONL _byteswap_ulong
#define likely(x) (x)
#define os_printf printf
// This fixture isolates DAP. The physical UART fixture covers the CDC branch.
#define USB_NATIVE_CDC 0
#ifndef USE_WINUSB
#define USE_WINUSB 1
#endif
#define DAP_HANDLE_SIZE (512 + (USE_WINUSB ? 4 : 0))
#define DAP_PACKET_SIZE 512U
#define DAP_PACKET_COUNT 10U
#define pdTRUE 1
#define portMAX_DELAY 0
_Static_assert(sizeof(usbip_stage2_header) == 48, "Stage 2 header size");

static int kSock, dap_dataIN_handle, kDAPTaskHandle;
static bool control_send_failed;
static unsigned sends, enqueues, notifications;
static FILE *input, *output;
static unsigned char vendor_reply[] = {0, 11, 'w','i','n','d','o','w','s','a','i','r',0};

static int recv(int socket, uint8_t *buf, size_t len, int flags)
{
    // Force both the header and any multi-byte payload to span reads.
    size_t limit = len == 2 ? 1 : (len > 13 ? 13 : len);
    return (int)fread(buf, 1, limit, input);
}
static int usbip_network_send(int socket, const void *data, size_t len, int flags)
{
    assert(fwrite(data, 1, len, output) == len);
    ++sends;
    return (int)len;
}
static int xRingbufferSend(int queue, const void *bytes, size_t len, int timeout)
{
    assert(sends > enqueues && notifications == enqueues && len == DAP_HANDLE_SIZE);
    const uint8_t *payload = (const uint8_t *)bytes + (USE_WINUSB ? 4 : 0);
    assert(payload[0] == 0 && payload[1] == 1);
    ++enqueues;
    return pdTRUE;
}
static void xTaskNotifyGive(int task) { assert(notifications < enqueues); ++notifications; }
static void unpack(void *buf, int len) { assert(!"unexpected unpack"); }
static void handleUSBControlRequest(usbip_stage2_header *header) { assert(!"unexpected EP0"); }
static void send_stage2_submit(usbip_stage2_header *header, int32_t status, int32_t len)
{ assert(!"unexpected slow submit"); }
static void handle_unlink(usbip_stage2_header *header) { assert(!"unexpected UNLINK"); }
"""

MOCK_IN = r"""
static int fast_reply(uint8_t *buf, uint32_t len, int pending)
{
    assert(pending == 1 && enqueues == 1 && notifications == 1);
    send_stage2_submit_data_fast((usbip_stage2_header *)buf, vendor_reply, sizeof(vendor_reply));
    return 1;
}
"""

RUN = r"""
int main(void)
{
    input = fopen("submit.bin", "rb");
    output = fopen("reply.bin", "wb");
    assert(input && output);
    uint32_t aligned[256] = {0};
    assert(usbip_urb_process((uint8_t *)aligned, sizeof(aligned)) == 0);
    assert(!fclose(input) && !fclose(output));
    printf("%u %u %u\n", sends, enqueues, notifications);
    return 0;
}
"""


def extract(path, declaration):
    data = path.read_text(encoding="utf-8")
    start = data.index(declaration + "(")
    end = data.index("\n}", start) + 2
    return data[start:end] + "\n"


def build(source, directory):
    server = source / "main/usbip_server.c"
    # The replay only uses stage 2. MSVC cannot compile the nested stage-1
    # flexible array declarations in the upstream header.
    defs = (source / "components/USBIP/usbip_defs.h").read_text(encoding="utf-8")
    enums = defs[defs.index("enum usbip_stager2_command"):defs.index("typedef struct")]
    structs = defs[defs.index("/**\n * struct usbip_header_basic"):defs.rindex("#endif")]
    (directory / "stage2.h").write_text(enums + structs, encoding="utf-8")
    c = (
        API + extract(server, "bool send_stage2_submit_data_fast")
        + extract(source / "main/DAP_handle.c", "bool handle_dap_data_request")
        + MOCK_IN + extract(server, "static int recv_urb")
        + extract(server, "static int usbip_urb_process") + RUN
    )
    (directory / "probe.c").write_text(c, encoding="utf-8")
    compile_fixture(directory, source,
                    '/D_CRT_SECURE_NO_WARNINGS /I"%PROBE_ROOT%" probe.c /Fe:winusb.exe',
                    '/D_CRT_SECURE_NO_WARNINGS /DUSE_WINUSB=0 /I"%PROBE_ROOT%" probe.c /Fe:hid.exe')


def invoke(directory, transaction, mode="winusb"):
    (directory / "submit.bin").write_bytes(transaction)
    output = subprocess.check_output([str(directory / f"{mode}.exe")], cwd=directory, text=True)
    return (directory / "reply.bin").read_bytes(), output.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path)
    args = parser.parse_args()
    submit = struct.pack("!10I8s", 1, 30, 0x10001, 0, 1, 0, 2, 0, 0xffffffff, 0, bytes(8)) + b"\x00\x01"
    old = struct.pack("!10I8s", 3, 30, 0x10001, 1, 1, 0, 0, 0, 0, 0, bytes(8))
    assert len(submit) == 50 and submit[48:] == b"\x00\x01" and len(old) == 48
    assert struct.unpack_from("!ii", old, 20) == (0, 0)
    wanted = old[:24] + struct.pack("!I", 2) + old[28:]

    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        build(args.firmware.resolve(), work)
        actual, events = invoke(work, submit)
        print(f"seq=30 expected={wanted.hex()}\nseq=30 actual  ={actual.hex()}", flush=True)
        assert len(actual) == 48 and actual == wanted, "OUT must change only actual_length to 2"
        assert events == "1 1 1"
        assert invoke(work, submit[:47]) == (b"", "0 0 0")
        assert invoke(work, submit[:-1]) == (b"", "0 0 0")
        assert invoke(work, submit, "hid") == (old, "1 1 1")
        payload_512 = submit[48:].ljust(512, b"\x00")
        send_512 = submit[:24] + struct.pack("!I", 512) + submit[28:48] + payload_512
        assert invoke(work, send_512) == (old[:24] + struct.pack("!I", 512) + old[28:], "1 1 1")

        in_request = struct.pack("!10I8s", 1, 31, 0x10001, 1, 1, 0, 512, 0, 0xffffffff, 0, bytes(8))
        in_payload = b"\x00\x0bwindowsair\x00"
        in_expected = struct.pack("!10I8s", 3, 31, 0x10001, 0, 1, 0, len(in_payload),
                                  0, 0, 0, bytes(8)) + in_payload
        assert invoke(work, submit + in_request) == (wanted + in_expected, "2 1 1")
    print("PASS: exact 48-byte OUT diff, partial input without completion, 512-byte OUT, HID, unchanged IN framing.")


if __name__ == "__main__":
    main()
