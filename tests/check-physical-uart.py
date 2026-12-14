"""Replay the physical UART candidate with independent UART RX/TX and TCP input."""
import argparse
import runpy
from pathlib import Path
import struct
import subprocess
import tempfile

common = runpy.run_path(str(Path(__file__).with_name("check-native-serial.py")))
build, submit, control, completion, legacy, unlink = (common[k] for k in
    ("build", "submit", "control", "completion", "legacy", "unlink"))
IMPORT, LIST, TX, LINE, ALTERNATE, VENDOR = (common[k] for k in
    ("IMPORT", "LIST", "PAYLOAD", "LINE", "ALTERNATE", "VENDOR"))
RX = (bytes(range(255, -1, -1)) * 7)[:1688]
NEW = bytes.fromhex("00 ff 0d 0a")

FAKE_UART = r"""
typedef int esp_err_t;
typedef void *QueueHandle_t;
typedef unsigned UBaseType_t;
typedef struct { int baud_rate, data_bits, parity, stop_bits, flow_ctrl, source_clk; } uart_config_t;
typedef struct { int type; } uart_event_t;
enum {
    UART_NUM_1 = 1, UART_DATA_8_BITS = 8, UART_PARITY_DISABLE = 0,
    UART_STOP_BITS_1 = 1, UART_HW_FLOWCTRL_DISABLE = 0, UART_SCLK_DEFAULT = 0,
    UART_PIN_NO_CHANGE = -1, GPIO_PULLUP_ONLY = 1, ESP_OK = 0, pdTRUE = 1,
    UART_FIFO_OVF = 1, UART_BUFFER_FULL = 2, UART_FRAME_ERR = 3
};
#define ESP_LOGI(tag, ...) ((void)0)
#define ESP_LOGE(tag, ...) ((void)0)
#define CONFIG_IDF_TARGET_ESP32S3 1
#define USE_UART_BRIDGE 0

static uint8_t uart_rx[8192], uart_tx[8192], burst[1688];
static size_t rx_used, tx_used;
static int tx_capacity, tx_idle_calls, rx_during_tx, session;
static int install_calls, flush_calls;
static long burst_end, reopen_end, fresh_end;
static unsigned polls;
static bool reopened, fresh;

static esp_err_t uart_param_config(int port, const uart_config_t *cfg)
{
    assert(port == 1 && cfg->baud_rate == 115200 && cfg->data_bits == 8);
    assert(cfg->parity == 0 && cfg->stop_bits == 1 && cfg->flow_ctrl == 0);
    return ESP_OK;
}
static esp_err_t uart_set_pin(int port, int tx, int rx, int rts, int cts)
{
    assert(port == 1 && tx == 17 && rx == 18 && rts == -1 && cts == -1);
    return ESP_OK;
}
static esp_err_t gpio_set_pull_mode(int pin, int mode)
{
    assert(pin == 18 && mode == GPIO_PULLUP_ONLY);
    return ESP_OK;
}
static esp_err_t uart_driver_install(int port, int rx, int tx, int queue_len,
                                      QueueHandle_t *handle, int flags)
{
    assert(port == 1 && rx == 8192 && tx == 0 && queue_len == 64 && flags == 0);
    *handle = &install_calls;
    ++install_calls;
    return ESP_OK;
}
static esp_err_t uart_driver_delete(int port) { abort(); }
static esp_err_t uart_set_rx_full_threshold(int port, int threshold)
{
    assert(port == 1 && threshold == 64);
    return ESP_OK;
}
static void inject(const void *bytes, size_t length)
{
    assert(rx_used + length <= sizeof(uart_rx));
    memcpy(uart_rx + rx_used, bytes, length);
    rx_used += length;
}
static esp_err_t uart_wait_tx_done(int port, int ticks)
{
    assert(port == 1 && ticks == 0);
    if (++tx_idle_calls == 2) {
        inject("stale bytes while the previous TX drains", 39);
        return 1;
    }
    return ESP_OK;
}
static esp_err_t uart_flush_input(int port)
{
    assert(port == 1);
    ++flush_calls;
    rx_used = 0;
    return ESP_OK;
}
static esp_err_t uart_get_buffered_data_len(int port, size_t *bytes)
{
    assert(port == 1);
    *bytes = rx_used;
    return ESP_OK;
}
static void xQueueReset(QueueHandle_t handle) { assert(handle == &install_calls); }
static UBaseType_t uxQueueMessagesWaiting(QueueHandle_t handle) { return 0; }
static int xQueueReceive(QueueHandle_t handle, uart_event_t *event, int ticks) { return 0; }
static int uart_read_bytes(int port, uint8_t *bytes, size_t length, int ticks)
{
    assert(port == 1 && ticks == 0 && length <= 512);
    if (length > rx_used)
        length = rx_used;
    if (length && tx_used > 0 && tx_used < sizeof(burst))
        ++rx_during_tx;
    memcpy(bytes, uart_rx, length);
    rx_used -= length;
    memmove(uart_rx, uart_rx + length, rx_used);
    return (int)length;
}
static int uart_tx_chars(int port, const char *bytes, uint32_t length)
{
    assert(port == 1);
    if (length > (size_t)tx_capacity)
        length = tx_capacity;
    assert(tx_used + length <= sizeof(uart_tx));
    memcpy(uart_tx + tx_used, bytes, length);
    tx_used += length;
    tx_capacity -= length;
    return (int)length;
}

typedef int fd_set;
struct timeval { int tv_sec, tv_usec; };
#define FD_ZERO(set) (*(set) = -1)
#define FD_SET(socket, set) (*(set) = (socket))
static int select(int n, fd_set *set, void *write, void *err, struct timeval *timeout)
{
    assert(*set == kSock && timeout->tv_usec == 2000);
    long offset = ftell(input);
    // This input is independent of anything that was written into UART TX.
    if (session == 1 && offset == burst_end && polls < 60) {
        if (polls++ == 0)
            inject(burst, sizeof(burst));
        tx_capacity = 29;
        return 0;
    }
    if (session == 1 && offset == burst_end)
        tx_capacity = 0;
    if (session == 1 && offset == reopen_end && tx_idle_calls < 3)
        return 0;
    if (session == 1 && offset == reopen_end && !reopened && tx_idle_calls >= 3) {
        static const uint8_t marker[] = {0x00, 0xff, 0x0d, 0x0a};
        reopened = true;
        inject(marker, sizeof(marker));
        return 0;
    }
    if (session == 2 && offset == fresh_end && !fresh) {
        fresh = true;
        inject("new", 3);
        return 0;
    }
    return 1;
}
"""

RUN = r"""
int main(void)
{
    FILE *fixture = fopen("stimulus.bin", "rb");
    FILE *offsets = fopen("offsets.txt", "r");
    output = fopen("reply.bin", "wb");
    assert(fixture && offsets && output);
    assert(fread(burst, 1, sizeof(burst), fixture) == sizeof(burst));
    assert(fscanf(offsets, "%ld %ld %ld", &burst_end, &reopen_end, &fresh_end) == 3);
    assert(!fclose(fixture) && !fclose(offsets));
    uint32_t aligned[(48 + USBIP_CDC_BUFFER_SIZE) / 4] = {0};
    usbip_uart_init();
    for (session = 1; session <= 2; ++session) {
        input = fopen(session == 1 ? "first.bin" : "second.bin", "rb");
        assert(input && fread(aligned, 1, 4, input) == 4);
        enum usbip_server_state_t state = session == 1 ? WAIT_DEVLIST : WAIT_IMPORT;
        assert(usbip_worker((uint8_t *)aligned, sizeof(aligned), &state) == 0);
        assert(state == WAIT_URB && !dap_respond && !rx_used);
        assert(!fclose(input));
    }
    assert(!fclose(output) && rx_during_tx >= 2 && install_calls == 1 && flush_calls >= 8);
    FILE *wire = fopen("uart-tx.bin", "wb");
    assert(wire && fwrite(uart_tx, 1, tx_used, wire) == tx_used && !fclose(wire));
    return 0;
}
"""


def run(work, evidence):
    first = LIST + IMPORT + b"".join((
        control(31, 0x80, 6, 0x0100, length=18),  # GET_DESCRIPTOR(Device)
        control(1, 0, 9, value=1), control(2, 0x21, 0x20, index=1, length=7, payload=ALTERNATE),
        control(3, 0x21, 0x20, index=1, length=7, payload=LINE),
        control(4, 0xa1, 0x21, index=1, length=7),
        submit(5, 3, 1, 16), submit(6, 4, 1, 4096),
        control(7, 0x21, 0x22, value=3, index=1),
        submit(8, 1, 0, b"\x00\x01"), submit(9, 1, 1, 512),
        submit(10, 4, 1, 4096), submit(11, 4, 1, 4096), submit(12, 4, 1, 4096),
        submit(13, 4, 0, TX),
    ))
    burst_end = len(first)
    first += b"".join((
        submit(14, 4, 0, bytes(4096)), submit(15, 4, 0, b"X"), submit(16, 4, 0, bytes(4097)),
        submit(17, 4, 1, 32), submit(18, 4, 1, 32), unlink(19, 17),
        control(20, 0x21, 0x22, value=2, index=1), submit(21, 4, 0, b"closed"),
        submit(22, 4, 1, 32), control(23, 0x21, 0x22, value=3, index=1),
    ))
    reopen_end = len(first)
    first += submit(24, 4, 1, 32) + submit(25, 4, 0, b"old")
    second = IMPORT + b"".join((
        control(26, 0x80, 8, length=1), unlink(27, 24),
        control(28, 0, 9, value=1), submit(29, 4, 1, 32),
        control(30, 0x21, 0x22, value=3, index=1),
    ))
    fresh_end = len(second)
    (work / "first.bin").write_bytes(first)
    (work / "second.bin").write_bytes(second)
    (work / "stimulus.bin").write_bytes(RX)
    (work / "offsets.txt").write_text(f"{burst_end} {reopen_end} {fresh_end}", encoding="ascii")
    subprocess.run([str(work / "probe.exe")], cwd=work, check=True)
    raw = (work / "reply.bin").read_bytes()
    exported_device = raw[12:324]
    # USB/IP exports network byte order. USB device descriptors use little endian.
    ids = common["TEST_IDS"]
    assert struct.unpack_from("!HH", exported_device, 300) == ids
    assert exported_device[-6:] == bytes.fromhex("ef0201010103")
    attach = bytes.fromhex("0111000300000000") + exported_device
    assert raw[336:656] == attach
    device = bytes.fromhex("12011002ef020140") + struct.pack("<HH", *ids) + bytes.fromhex("010101020301")
    descriptor = legacy(31, 0, 0, device)[:40] + bytes.fromhex("8006000100001200") + device
    notify = bytes.fromhex("a1200000010002000300")
    before_rx = b"".join((
        descriptor,
        completion(1), completion(2, -32), completion(3, length=7), completion(4, data=LINE),
        completion(7), completion(5, data=notify),
        legacy(8, 1, 1, length=2), legacy(9, 1, 0, VENDOR),
        completion(13, length=1688),
    ))
    burst_replies = (completion(6, data=RX[:512]), completion(10, data=RX[512:1024]),
                     completion(11, data=RX[1024:1536]), completion(12, data=RX[1536:]))
    expected = before_rx + b"".join(burst_replies) + b"".join((
        completion(14, length=4096), completion(15, -28), completion(16, -90),
        completion(19, -104, link=True), completion(20), completion(18, -104),
        completion(21, -108), completion(23), completion(22, data=NEW), completion(25, length=3),
        attach, completion(26, data=b"\x00"), completion(27, link=True),
        completion(28), completion(30), completion(29, data=b"new"),
    ))
    actual = raw[656:]
    if actual != expected:
        i = next((i for i, pair in enumerate(zip(actual, expected)) if pair[0] != pair[1]),
                 min(len(actual), len(expected)))
        raise AssertionError(f"USB/IP mismatch @{i}: {actual[i:i+24].hex()} != {expected[i:i+24].hex()}, "
                             f"length {len(actual)}/{len(expected)}")
    tx_wire = (work / "uart-tx.bin").read_bytes()
    assert tx_wire == TX
    rx_usb = bytearray()
    offset = len(before_rx)
    for frame in burst_replies:
        rx_usb.extend(actual[offset + 48:offset + len(frame)])
        offset += len(frame)
    assert bytes(rx_usb) == RX and bytes(rx_usb) != TX
    if evidence is not None:
        evidence.mkdir()
        for name, data in (("com-out.bin", TX), ("uart-tx.bin", tx_wire),
                           ("uart-rx-injected.bin", RX), ("com-in.bin", rx_usb)):
            (evidence / name).write_bytes(data)
    print("PASS: USB/IP LIST and IMPORT agree with the USB device descriptor VID/PID.")
    print("PASS: distinct 1688-byte COM OUT -> UART TX and UART RX -> COM IN. RX progressed during short TX writes.")
    print("PASS: CDC IN pending during DAP 00 01; OUT actual_length=2 and windowsair.")
    print("PASS: fixed line coding, TX backpressure, oversized OUT framing, DTR close, UNLINK and reconnect.")
    print("PASS: residual RX during previous TX drain discarded, no old queued TX on reopen.")


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("firmware", type=Path)
    args.add_argument("--evidence", type=Path, help="New directory for raw UART replay bytes")
    options = args.parse_args()
    firmware = options.firmware.resolve()
    uart = (firmware / "components/USBIP/usbip_uart.c").read_text(encoding="utf-8")
    includes = {"driver/gpio.h", "driver/uart.h", "esp_log.h", "main/wifi_configuration.h"}
    adapter = "\n".join(line for line in uart.splitlines()
                        if not any(line == f'#include "{header}"' for header in includes))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        work = Path(directory)
        build(firmware, work, FAKE_UART + adapter + "\n", RUN)
        run(work, options.evidence)


if __name__ == "__main__":
    main()
