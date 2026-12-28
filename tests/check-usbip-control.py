"""Replay composite USB/IP control requests against the local C firmware fixture."""
from pathlib import Path
import runpy
import struct
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
host = runpy.run_path(str(ROOT / "tests/check-native-serial.py"))
control, submit, IMPORT = (host[k] for k in ("control", "submit", "IMPORT"))
STALL = -32

ENTRY = r"""
int main(int argc, char **argv)
{
    uint32_t aligned[(48 + USBIP_CDC_BUFFER_SIZE) / 4] = {0};
    input = fopen("requests.bin", "rb");
    output = fopen("reply.bin", "wb");
    assert(input && output && fread(aligned, 1, 4, input) == 4);
    enum usbip_server_state_t state = WAIT_IMPORT;
    int result = usbip_worker((uint8_t *)aligned, sizeof(aligned), &state);
    if (argc == 2)
        printf("rejected=%d\n", result != 0 && state == WAIT_IMPORT && ftell(input) == 40);
    else
        assert(result == 0 && state == WAIT_URB && !dap_respond);
    assert(!fclose(input) && !fclose(output));
    return 0;
}
"""


def replay(work, requests):
    (work / "requests.bin").write_bytes(IMPORT + requests)
    subprocess.run([str(work / "probe.exe")], check=True, cwd=work, timeout=10)
    raw = (work / "reply.bin").read_bytes()
    assert raw[:8] == bytes.fromhex("0111000300000000") and raw[264:296] == IMPORT[8:]
    return raw[320:]


def check_control(work):
    # One connection, with ordinary descriptor reads immediately after errors.
    # wLength and the actual host buffer can independently limit an IN reply.
    requests = b"".join((
        control(101, 0x80, 6, 0x0600, length=2),  # no other-speed descriptors
        control(102, 0x80, 6, 0x0a00, length=4),  # no debug descriptor
        control(103, 0x80, 6, 0x0200, length=9),
        control(104, 0x80, 6, 0x0304, length=255),
        control(105, 0x80, 6, 0x0700, length=255),
        control(106, 0xc0, 1, index=8, length=8),
        control(107, 0xc0, 1, index=9, length=8),
        control(108, 0x80, 0xff, length=8),
        control(109, 0x40, 0xff),
        control(110, 0x80, 6, 0x0100, length=2),
        submit(111, 0, 1, 2, struct.pack("<BBHHH", 0x80, 6, 0x100, 0, 18)),
        control(112, 0xc0, 1, index=7, length=4),
        control(113, 0x00, 7),  # SET_DESCRIPTOR unsupported
        control(114, 0x01, 0xff),
        control(115, 0x02, 0xff),
        control(116, 0x81, 12, length=2),
        control(117, 0x82, 0xff, length=2),
        control(118, 0x80, 6, 0x0f00, length=2),
        submit(119, 0, 0, b"xx", struct.pack("<BBHHH", 0x80, 6, 0x100, 0, 2)),
        submit(120, 0, 0, b"x", struct.pack("<BBHHH", 0x80, 8, 0, 0, 1)),
        control(121, 0x80, 8, length=1),
    ))
    expected = {103: bytes.fromhex("0902690003010080fa"), 110: b"\x12\x01",
                111: b"\x12\x01", 112: b"\x0a\x00\x00\x00", 118: b"\x05\x0f"}
    expected[121] = b"\x00"
    raw = replay(work, requests)
    actual = []
    while raw:
        command, seq, _, _, ep, status, size = struct.unpack_from("!5I2i", raw)
        assert command == 3 and ep == 0 and 0 <= size <= len(raw) - 48
        actual.append((seq, status, raw[48:48 + size]))
        raw = raw[48 + size:]
    assert actual == [(seq, 0 if seq in expected else STALL, expected.get(seq, b""))
                      for seq in range(101, 122)], actual
    print("PASS: EP0 unsupported requests completed once, descriptor lengths bounded.")


def check_reserved(work):
    # 0x82 is the advertised but inactive SWO input on this WinUSB device.
    raw = replay(work, control(1, 0x00, 9, value=1)
                 + submit(0x1234, 2, 1, 512)
                 + submit(0x01020304, 2, 0, b"x")
                 + submit(0x11223344, 5, 1, 8))
    assert len(raw) == 4 * 48 and raw[:48] == host["completion"](1)
    actual = [struct.unpack_from("!5I2i", raw, i * 48) for i in range(1, 4)]
    device = host["DEVICE"]
    assert actual == [(3, 0x1234, device, 0, 2, 0, 0),
                      (3, 0x01020304, device, 1, 2, STALL, 0),
                      (3, 0x11223344, device, 0, 5, STALL, 0)], actual
    print("PASS: SWO and unsupported endpoint completions use network byte order.")


def check_import(work):
    errors = []
    for busid in (b"2-2", b"1-10", b"1-1\x00x", b"x" * 32):
        # Leave a complete request behind the import. Rejection must end at byte 40.
        wire = IMPORT[:8] + busid.ljust(32, b"\x00") + control(1, 0x80, 8, length=1)
        (work / "requests.bin").write_bytes(wire)
        out = subprocess.check_output([str(work / "probe.exe"), "reject"], cwd=work, timeout=10)
        raw = (work / "reply.bin").read_bytes()
        if b"rejected=1" not in out or raw != bytes.fromhex("0111000300000004"):
            errors.append((busid, raw[:8].hex(), len(raw)))
    assert not errors, errors
    print("PASS: invalid bus IDs rejected before entering USB request processing.")


def check_configuration(work):
    legacy, done = host["legacy"], host["completion"]

    def vendor_out(seq):
        return submit(seq, 1, 0, b"\x00\x01")

    def vendor_in(seq):
        return submit(seq, 1, 1, 512)

    def stalled(seq, direction):
        packet = legacy(seq, 1, direction)
        return packet[:20] + struct.pack("!i", STALL) + packet[24:]

    requests = b"".join((
        vendor_out(1), vendor_in(2),
        control(3, 0x00, 9, value=1), vendor_out(4),
        control(5, 0x00, 9), control(6, 0x80, 8, length=1), vendor_in(7),
        control(8, 0x00, 9), vendor_out(9), vendor_in(10),
        control(11, 0x80, 8, length=1), control(12, 0x00, 9, value=1),
        vendor_out(13), vendor_in(14),
        submit(15, 0, 1, 0, struct.pack("<BBHHH", 0, 9, 0, 0, 0)),
        control(16, 0x80, 8, length=1),
        control(17, 0x81, 10, index=3, length=1),
        control(18, 0x01, 11, index=3),
        control(19, 0x81, 0, index=3, length=2),
        control(20, 0x81, 10, index=2, length=1),
        control(21, 0x01, 11, index=2),
    ))
    expected = b"".join((
        stalled(1, 1), stalled(2, 0),
        done(3), legacy(4, 1, 1, length=2),
        done(5, -16), done(6, data=b"\x01"), legacy(7, 1, 0, host["VENDOR"]),
        done(8), stalled(9, 1), stalled(10, 0),
        done(11, data=b"\x00"), done(12),
        legacy(13, 1, 1, length=2), legacy(14, 1, 0, host["VENDOR"]),
        done(15, STALL), done(16, data=b"\x01"),
        done(17, STALL), done(18, STALL), done(19, STALL),
        done(20, data=b"\x00"), done(21),
    ))
    raw = replay(work, requests)
    assert raw == expected, (raw[:28].hex(), len(raw), len(expected))
    print("PASS: EP1 requires active configuration, pending replies survive busy rejection.")


def check_device_query(work):
    requests = (control(1, 0x80, 6, 0x100, length=18) + control(2, 0, 9, value=1)
                + submit(3, 1, 0, b"\x00\x01") + submit(4, 1, 1, 512))
    raw = replay(work, requests)
    assert struct.unpack_from("<HH", raw, 48 + 8) == host["TEST_IDS"]
    legacy = host["legacy"]
    assert raw[48 + 18:] == (host["completion"](2) + legacy(3, 1, 1, length=2)
                             + legacy(4, 1, 0, host["VENDOR"]))
    print("PASS: device descriptor, configuration and DAP query in one import.")


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        work = Path(temp)
        host["build"](ROOT, work, host["STALLED_UART"], entry=ENTRY)
        check_control(work)
        check_reserved(work)
        check_configuration(work)
        check_import(work)
        check_device_query(work)


if __name__ == "__main__":
    main()
