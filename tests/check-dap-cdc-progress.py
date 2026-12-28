"""Delay one DAP reply while a USB/IP host continually replenishes CDC reads."""
from pathlib import Path
from runpy import run_path
import struct
import subprocess
import tempfile

ap = run_path(str(Path(__file__).with_name("check-softap-session.py")))
host = ap["host"]

# Keep the SoftAP connection, handover and cleanup checks. The host prepares a
# tail of consecutive reads but cannot send one until a full reply unlocks it.
IO = r"""
static unsigned now_ms, delay_ms, drop_ms, rx_head, rx_tail, rx_peak, excess;
static unsigned completed, dap_at, produced;
static long allowed;
static void advance(unsigned elapsed)
{
    now_ms += elapsed;
    if (drop_ms && now_ms >= drop_ms && !lost)
        disconnect();
    unsigned until = now_ms < 1000 ? now_ms : 1000;
    unsigned next = until * 11520 / 1000;  // 115200 8N1
    unsigned space = 8192 - (rx_tail - rx_head);
    unsigned added = next - produced;
    if (added > space) {
        excess += added - space;
        added = space;
    }
    rx_tail += added;
    produced = next;
    if (rx_tail - rx_head > rx_peak)
        rx_peak = rx_tail - rx_head;
}
static int recv(int fd, void *data, size_t size, int flags)
{
    assert(!lost && flags == MSG_DONTWAIT);
    if (!closes && ftell(input) >= allowed) {
        errno = EWOULDBLOCK;
        return -1;
    }
    return (int)fread(data, 1, size > 13 ? 13 : size, input);
}
static int send(int fd, const void *data, size_t size, int flags)
{
    static unsigned char stream[65536];
    static unsigned used, parsed = 320;
    assert(!lost && flags == MSG_DONTWAIT);
    if (size > 13) size = 13;
    assert(fwrite(data, 1, size, output) == size);
    if (closes) return (int)size;

    assert(used + size <= sizeof(stream));
    memcpy(stream + used, data, size);
    used += size;
    while (used >= parsed + 48) {
        uint32_t fields[7];
        memcpy(fields, stream + parsed, sizeof(fields));
        unsigned seq = ntohl(fields[1]), length = ntohl(fields[6]);
        unsigned payload = seq == 3 ? 0 : length;  // EP1 OUT has no reply body.
        assert(payload <= 1024);
        if (used < parsed + 48 + payload) break;
        if (seq >= 100) {
            assert(seq == 100 + completed && payload > 0 && fields[5] == 0);
            ++completed;
            allowed += 48;
        }
        if (seq == 4) dap_at = now_ms;
        parsed += 48 + payload;
    }
    return (int)size;
}
typedef int fd_set;
#define FD_ZERO(p) (*(p) = -1)
#define FD_SET(fd, p) (*(p) = (fd))
static int select(int n, fd_set *r, fd_set *w, void *error, struct timeval *timeout)
{
    assert(!closes && !lost && r && !w && ++polls < 20000);
    if (ftell(input) < allowed) return 1;
    assert(timeout && timeout->tv_usec > 0 && timeout->tv_usec <= 250000);
    advance((timeout->tv_usec + 999) / 1000);
    if (!lost && now_ms >= 1100) disconnect();
    return 0;
}
#define pdMS_TO_TICKS(ms) (ms)
"""

READ = r"""int usbip_uart_read(uint8_t *data, size_t capacity)
{
    size_t n = rx_tail - rx_head;
    if (n > capacity) n = capacity;
    for (size_t i = 0; i < n; ++i)
        data[i] = (uint8_t)((rx_head + i) % 251);
    rx_head += (unsigned)n;
    return (int)n;
}
"""

# The fixture computes DAP_Info synchronously but withholds the result until
# the worker's scheduled completion. Time also advances in a blocking take.
RECEIVE = r"""static void *xRingbufferReceiveUpTo(int queue, size_t *length, int wait, size_t capacity)
{
    assert(dap_respond == 1 && capacity == DAP_HANDLE_SIZE);
    if (!closes && now_ms < delay_ms) {
        unsigned remaining = delay_ms - now_ms;
        advance((unsigned)wait < remaining ? (unsigned)wait : remaining);
        if (now_ms < delay_ms) {
            *length = 0;
            return NULL;
        }
    }
    *length = DAP_HANDLE_SIZE;
    return &packet;
}
"""

ENTRY = r"""
int main(int argc, char **argv)
{
    assert(argc == 4);
    mode = 'c';
    allowed = atol(argv[1]);
    delay_ms = atoi(argv[2]);
    drop_ms = atoi(argv[3]);
    tcp_server_task(NULL);
    return 1;
}
"""


def build(work):
    # Use the real socket loop, CDC service and fast_reply from the same
    # firmware fixture as check-softap-session. Only its peripheral stubs vary.
    env = ap["build"].__globals__
    env["SOCKETS"] = ap["SOCKETS"].split("static int transfer(")[0] + IO
    env["ENTRY"] = ENTRY
    uart = host["STALLED_UART"]
    host["STALLED_UART"] = (uart[:uart.index("int usbip_uart_read(")] + READ
                            + uart[uart.index("int usbip_uart_write("):]).replace(
        "    assert(!tx_fifo", '    printf("%u %u %u %u %u\\n", now_ms, dap_at, completed, rx_peak, excess);\n'
        "    assert(!tx_fifo")
    compiler = host["build"].__globals__
    queue = compiler["QUEUE"].replace("#define portMAX_DELAY 0", "#define portMAX_DELAY 0x7fffffff")
    compiler["QUEUE"] = (queue[:queue.index("static void *xRingbufferReceiveUpTo")] + RECEIVE
                         + queue[queue.index("static int xSemaphoreTake"):])
    ap["build"](work)


def run(work, delay, drop, late_open=False):
    control, submit, legacy = host["control"], host["submit"], host["legacy"]
    prefix = host["IMPORT"] + control(1, 0, 9, 1)
    dap = submit(3, 1, 0, b"\x00\x01") + submit(4, 1, 1, 512)
    reads = b"".join(submit(seq, 4, 1, 1024) for seq in range(100, 1300))
    dtr = control(2, 0x21, 0x22, 3, 1)
    first = prefix + reads[:16 * 48] + (dap + dtr if late_open else dtr + dap)
    (work / "old.bin").write_bytes(first + reads[16 * 48:])
    (work / "next.bin").write_bytes(prefix + submit(5, 1, 0, b"\x00\x01") + submit(6, 1, 1, 512))
    result = subprocess.check_output([str(work / "probe.exe"), str(len(first)), str(delay), str(drop)],
                                     cwd=work, timeout=5, text=True)
    close_ms, dap_ms, count, peak, excess = map(int, result.split())
    old, new = ((work / name).read_bytes() for name in ("old.reply", "next.reply"))
    assert old[:8] == bytes.fromhex("0111000300000000") and old[:320] == new[:320]
    assert new[320:] == (host["completion"](1) + legacy(5, 1, 1, length=2)
                         + legacy(6, 1, 0, host["VENDOR"]))
    ack = legacy(3, 1, 1, length=2)
    opened = host["completion"](2)
    start = host["completion"](1) + (ack + opened if late_open else opened + ack)
    assert old[320:].startswith(start)
    offset = 320 + len(start)
    data = bytearray()
    expected_seq, dap_count = 100, 0
    while offset < len(old):
        seq = struct.unpack_from("!I", old, offset + 4)[0]
        if seq == 4:
            expected = legacy(4, 1, 0, host["VENDOR"])
            dap_count += 1
        else:
            n = struct.unpack_from("!I", old, offset + 24)[0]
            assert 0 < n <= 512
            chunk = bytes(i % 251 for i in range(len(data), len(data) + n))
            expected = host["completion"](expected_seq, data=chunk)
            expected_seq += 1
            data.extend(chunk)
        assert old.startswith(expected, offset), (seq, offset)
        offset += len(expected)
    assert count == expected_seq - 100
    print(f"delay={delay} drop={drop} late_open={late_open} close={close_ms} dap={dap_ms} reads={count} "
          f"bytes={len(data)} peak={peak} excess={excess} reimport=ok")
    if drop:
        return close_ms < delay and dap_count == 0 and 0 < len(data) <= drop * 11520 // 1000
    return dap_count == 1 and delay <= dap_ms < 1100 and len(data) == 11520 and not excess


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        work = Path(temp)
        build(work)
        results = [run(work, delay, drop) for delay, drop in ((0, 0), (1000, 0), (1000, 100))]
        results.append(run(work, 1000, 0, late_open=True))
        if not all(results):
            raise SystemExit("FAIL: CDC stalled or ownership lost while awaiting DAP")
    print("PASS: continuous CDC reads during pending EP1, response timing and re-import.")


if __name__ == "__main__":
    main()
