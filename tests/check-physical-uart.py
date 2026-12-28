"""Replay the physical UART candidate with independent UART RX/TX and TCP input."""
import argparse
import json
import runpy
import struct
from pathlib import Path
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
    UART_PIN_NO_CHANGE = -1, GPIO_PULLUP_ONLY = 1, ESP_OK = 0, ESP_FAIL = -1, pdTRUE = 1,
    UART_FIFO_OVF = 1, UART_BUFFER_FULL = 2, UART_FRAME_ERR = 3,
    UART_BREAK, UART_PARITY_ERR, UART_DATA
};
// S3 interrupt enable bit, deliberately distinct from the queue event enum.
#define UART_FRM_ERR_INT_ENA_M (1u << 3)
#define ESP_LOGI(tag, ...) do { printf(__VA_ARGS__); putchar('\n'); } while (0)
#define ESP_LOGE(tag, ...) do { fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } while (0)
#define esp_err_to_name(error) "simulated error"
#define CONFIG_IDF_TARGET_ESP32S3 1
#define USE_UART_BRIDGE 0

static uint8_t uart_rx[16384], uart_tx[131072], burst[1688];
static size_t rx_used, tx_used;
static int tx_capacity, tx_idle_calls, rx_during_tx, session;
static int install_calls, flush_calls;
static long burst_end, dtr_low, reopen_end, fresh_end;
static unsigned polls;
static bool injected_low, reopened, fresh;
static uart_event_t queue[64];
static unsigned pending, masked_frames, dropped_events, deletes;
static uint32_t enabled;
static bool fail_enable, inject_during_read;
static const char *baud_case;
static uint32_t hw_baud;
static unsigned changes;
static bool injected_new_rate;
static bool long_session;
static void seed_totals(void);

static bool testing(const char *name)
{
    return baud_case && !strcmp(baud_case, name);
}

static void post(int type)
{
    if (type == UART_FRAME_ERR && !(enabled & UART_FRM_ERR_INT_ENA_M)) {
        ++masked_frames;
        return;
    }
    if (pending == 64) {
        ++dropped_events;
        return;
    }
    queue[pending++].type = type;
}

static esp_err_t uart_param_config(int port, const uart_config_t *cfg)
{
    assert(port == 1 && cfg->baud_rate == 115200 && cfg->data_bits == 8);
    assert(cfg->parity == 0 && cfg->stop_bits == 1 && cfg->flow_ctrl == 0);
    hw_baud = cfg->baud_rate;
    return ESP_OK;
}
static esp_err_t uart_set_baudrate(int port, uint32_t baud)
{
    assert(port == 1 && baud_case);
    ++changes;
    hw_baud = baud;
    if (testing("rates")) {
        static const uint32_t sequence[] = {9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600};
        assert(changes <= sizeof(sequence) / sizeof(sequence[0]));
        assert(baud == sequence[changes - 1]);
    }
    if (testing("lost") && changes <= 2)
        return 1;
    return testing("set-error") && changes == 1;
}
static esp_err_t uart_get_baudrate(int port, uint32_t *baud)
{
    assert(port == 1);
    *baud = hw_baud;
    if (testing("rates") && hw_baud == 921600)
        *baud = 921659; // Clock divider rounding; GET must retain the nominal value.
    if (testing("wrong-rate") && changes == 1)
        *baud = 4800;
    return testing("read-error") && changes == 1;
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
    assert(port == 1 && rx == sizeof(uart_rx) && tx == 0 && queue_len == 64 && flags == 0);
    *handle = &install_calls;
    ++install_calls;
    enabled = 0; // As in ESP-IDF 6.1, frame errors are off at install.
    pending = 0;
    return ESP_OK;
}
static esp_err_t uart_driver_delete(int port)
{
    assert(port == 1);
    ++deletes;
    enabled = 0;
    return ESP_OK;
}
static esp_err_t uart_enable_intr_mask(int port, uint32_t mask)
{
    assert(port == 1 && install_calls > deletes && mask == UART_FRM_ERR_INT_ENA_M);
    if (fail_enable)
        return 1;
    enabled |= mask;
    return ESP_OK;
}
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
    if (baud_case)
        return testing("fifo-busy") && ++tx_idle_calls > 1;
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
    if (testing("flush-error") && changes == 1)
        return 1;
    rx_used = 0;
    return ESP_OK;
}
static esp_err_t uart_get_buffered_data_len(int port, size_t *bytes)
{
    assert(port == 1);
    *bytes = rx_used;
    return ESP_OK;
}
static void xQueueReset(QueueHandle_t handle)
{
    assert(handle == &install_calls);
    pending = 0;
}
static UBaseType_t uxQueueMessagesWaiting(QueueHandle_t handle)
{
    assert(handle == &install_calls);
    return pending;
}
static int xQueueReceive(QueueHandle_t handle, uart_event_t *event, int ticks)
{
    assert(handle == &install_calls && ticks == 0);
    if (!pending)
        return 0;
    *event = queue[0];
    --pending;
    memmove(queue, queue + 1, pending * sizeof(*queue));
    if (inject_during_read) {
        inject_during_read = false;
        post(UART_FRAME_ERR);
    }
    return pdTRUE;
}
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
    if (testing("close-fail") && !usbip_cdc_port_open())
        return -1;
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
// Once closed and drained, the worker can block in recv again.
static int uart_fixture_recv(int sock, uint8_t *bytes, size_t length, int flags)
{
    if (!baud_case && session == 1 && ftell(input) == dtr_low && !injected_low) {
        assert(!usbip_cdc_port_open());
        injected_low = true;
        inject("low", 3);
        assert(usbip_cdc_service() && rx_used == 3);
    }
    return recv(sock, bytes, length, flags);
}
#define recv uart_fixture_recv
// A serialized host can submit its next maximum OUT as soon as it sees
// the previous ACK. Measure any extra drain required before DAP or UNLINK.
static unsigned ack_ticks;
static size_t ack_fifo;
static bool saw_ack;
static int uart_fixture_send(int sock, const void *bytes, size_t length, int flags)
{
    if ((testing("flow-full") || testing("flow-next") || testing("flow-cancel-max")) &&
        length >= sizeof(usbip_stage2_header)) {
        usbip_stage2_header header;
        memcpy(&header, bytes, sizeof(header));
        uint32_t seq = ntohl(header.base.seqnum);
        if (seq == 10 && ntohl(header.base.command) == USBIP_STAGE2_RSP_SUBMIT) {
            // Delaying the first ACK until empty would mask the regression.
            if (testing("flow-next"))
                assert(tx_used >= 65536 - 4096 && tx_used < 65536);
            else
                assert(!tx_used);
            saw_ack = true;
            ack_ticks = polls;
            ack_fifo = tx_used;
        }
        if ((seq == 6 && ntohl(header.base.ep) == 1) ||
            (seq == 7 && ntohl(header.base.command) == USBIP_STAGE2_RSP_UNLINK)) {
            assert(saw_ack);
            printf("%s after ACK: ticks=%u fifo=%zu\n", baud_case, polls - ack_ticks, tx_used - ack_fifo);
        }
    }
    return send(sock, bytes, length, flags);
}
#define send uart_fixture_send
// A full admission window and an idle socket must both advance the FIFO.
static void flow_tick(void)
{
    assert(baud_case && !strncmp(baud_case, "flow-", 5) && ++polls < 20000);
    uart_time_us += 2000;
    tx_capacity = (polls % 2 || testing("flow-stall") || testing("flow-close-stall") ||
                   testing("flow-idle-stall")) ? 0 : 46;
}
#define vTaskDelay(ticks) flow_tick()
static int select(int n, fd_set *set, void *write, void *err, struct timeval *timeout)
{
    assert(*set == kSock && timeout->tv_usec == 2000);
    if (long_session) {
        seed_totals();
        long_session = false;
    }
    if (baud_case) {
        if (!strncmp(baud_case, "rx-", 3)) {
            // Wait until configure, open, initial notification and the
            // fourth request have arrived. No bulk read has been posted.
            if (ftell(input) == 40 + 4 * 48 && polls < 258) {
                uint8_t data[64];
                if (polls < 256) {
                    memset(data, (int)polls, sizeof(data));
                    inject(data, sizeof(data));
                    if (rx_used == sizeof(uart_rx))
                        post(UART_BUFFER_FULL);
                } else if (!testing("rx-full")) {
                    post(UART_FIFO_OVF);
                }
                ++polls;
                return 0;
            }
            if (testing("rx-rearm") && polls == 258 && rx_used == sizeof(uart_rx) - 512) {
                ++polls;
                post(UART_FIFO_OVF);
                return 0;
            }
        }
        // Stop after IMPORT, configuration, DTR and the first OUT. The
        // 64 KiB write needs UART progress before the host gets its ACK.
        if ((testing("flow-next") && !saw_ack && ftell(input) == 40 + 3 * 48 + 65536) ||
            (testing("flow-idle-stall") && ftell(input) == 40 + 3 * 48 + 4096) ||
            (!strncmp(baud_case, "flow-", 5) && !usbip_cdc_port_open())) {
            flow_tick();
            return 0;
        }
        if (testing("close-drain") && !usbip_cdc_port_open() && tx_used < 4096) {
            // No more network traffic until close completes. Alternate full
            // FIFO and partial writes, crossing the microsecond counter wrap.
            assert(++polls < 2500);
            uart_time_us += 2000;
            tx_capacity = polls % 2 ? 0 : 4;
            return 0;
        }
        if (testing("linux-rx") && polls < 16) {
            uint8_t byte = (uint8_t)++polls;
            inject(&byte, 1);
            return 0;
        }
        if (testing("rates") && polls++ == 0) {
            inject("old", 3);
            post(UART_FRAME_ERR);
        }
        if (testing("rates") && hw_baud == 921600 && !injected_new_rate) {
            assert(!rx_used);
            inject("fresh", 5);
            injected_new_rate = true;
        }
        return 1;
    }
    long offset = ftell(input);
    if (session == 1 && offset == dtr_low && !uart_time_us) {
        uart_time_us = 6000000;  // FIFO still blocked at the close deadline
        return 0;
    }
    // This input is independent of anything that was written into UART TX.
    if (session == 1 && offset == burst_end && polls < 60) {
        if (polls++ == 0) {
            inject(burst, sizeof(burst));
            post(UART_FRAME_ERR);
        }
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
static void seed_totals(void)
{
    // First DTR open has flushed the old RX. Cross the boundary through the
    // normal CDC transfer and UART event paths without sending 4 GiB.
    assert(usbip_cdc_port_open() && !cdc.tx_used && !cdc.waiting_tx_idle);
    cdc.tx_accepted = cdc.tx_fifo = cdc.tx_rejected = cdc.rx_to_usb = UINT32_MAX;
    stats.frame_error = stats.fifo_overflow = stats.buffer_full = UINT32_MAX;
    stats.parity_error = stats.break_events = UINT32_MAX;
    post(UART_FIFO_OVF); post(UART_BUFFER_FULL); post(UART_PARITY_ERR); post(UART_BREAK);
}

static void check_events(void)
{
    usbip_uart_init();
    assert(usbip_uart_available());
    // An aborted open can close while waiting for the preceding TX to drain.
    post(UART_FRAME_ERR);
    usbip_uart_report(10, "dtr", 0, 0, 0, 0, 0);
    usbip_uart_flush_rx();
    usbip_uart_sample();
    post(UART_DATA);
    usbip_uart_report(11, "dtr", 0, 0, 0, 0, 0);
    usbip_uart_flush_rx();
    usbip_uart_sample();
    post(UART_FRAME_ERR);
    usbip_uart_report(12, "dtr", 0, 0, 0, 0, 0);
    usbip_uart_flush_rx();
    usbip_uart_sample();
    post(UART_FIFO_OVF);
    post(UART_BUFFER_FULL);
    post(UART_BREAK);
    post(UART_PARITY_ERR);
    post(UART_FRAME_ERR);
    inject_during_read = true;
    usbip_uart_sample();
    printf("deferred_events=%u\n", pending);
    usbip_uart_report(13, "socket", 0, 0, 0, 0, 0);
    usbip_uart_flush_rx();
    usbip_uart_sample();
    for (int i = 0; i < 64; ++i)
        post(UART_DATA);
    post(UART_FRAME_ERR);
    usbip_uart_sample();
    usbip_uart_report(14, "socket", 0, 0, 0, 0, 0);
    usbip_uart_flush_rx();
    usbip_uart_sample();
    usbip_uart_report(15, "dtr", 0, 0, 0, 0, 0);
    printf("masked=%u dropped=%u\n", masked_frames, dropped_events);
}

int main(int argc, char **argv)
{
    if (argc == 3 && !strcmp(argv[1], "baud")) {
        baud_case = argv[2];
        uint32_t aligned[(48 + USBIP_CDC_BUFFER_SIZE) / 4] = {0};
        output = fopen("baud-reply.bin", "wb");
        assert(output);
        usbip_uart_init();
        if (!strncmp(baud_case, "close-", 6)) {
            tx_capacity = 128;
            uart_time_us = UINT32_MAX - 500000;
        }
        if (!strncmp(baud_case, "flow-", 5)) {
            tx_capacity = testing("flow-cancel") ? 128 : 0;
            uart_time_us = UINT32_MAX - 500000;
        }
        for (int i = 0; i < 2; ++i) {
            input = fopen(i ? "baud-reconnect.bin" : "baud.bin", "rb");
            assert(input && fread(aligned, 1, 4, input) == 4);
            enum usbip_server_state_t state = WAIT_IMPORT;
            int result = usbip_worker((uint8_t *)aligned, sizeof(aligned), &state);
            if (!i && (testing("flow-stall") || testing("flow-idle-stall")))
                assert(result < 0 && state == WAIT_DEVLIST && polls >= 2500);
            else
                assert(result == 0 && state == WAIT_URB);
            assert(!dap_respond && !fclose(input));
        }
        assert(!fclose(output) && install_calls == 1 && !deletes);
        if (!strncmp(baud_case, "close-", 6) || !strncmp(baud_case, "flow-", 5)) {
            FILE *wire = fopen("close.bin", "wb");
            assert(wire && fwrite(uart_tx, 1, tx_used, wire) == tx_used && !fclose(wire));
        }
        printf("baud=%u changes=%u\n", (unsigned)hw_baud, changes);
        return 0;
    }
    if (argc == 2 && !strcmp(argv[1], "events")) {
        check_events();
        return 0;
    }
    if (argc == 2 && !strcmp(argv[1], "enable-failure")) {
        fail_enable = true;
        usbip_uart_init();
        usbip_uart_sample(); // Cleanup must leave no event queue to access.
        printf("available=%d deletes=%u\n", usbip_uart_available(), deletes);
        return 0;
    }
    long_session = argc == 2 && !strcmp(argv[1], "long");
    FILE *fixture = fopen("stimulus.bin", "rb");
    FILE *offsets = fopen("offsets.txt", "r");
    output = fopen("reply.bin", "wb");
    assert(fixture && offsets && output);
    assert(fread(burst, 1, sizeof(burst), fixture) == sizeof(burst));
    assert(fscanf(offsets, "%ld %ld %ld %ld", &burst_end, &dtr_low, &reopen_end, &fresh_end) == 4);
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
    assert(injected_low && reopened && fresh);
    assert(!fclose(output) && rx_during_tx >= 2 && install_calls == 1 && !deletes && flush_calls >= 8);
    FILE *wire = fopen("uart-tx.bin", "wb");
    assert(wire && fwrite(uart_tx, 1, tx_used, wire) == tx_used && !fclose(wire));
    return 0;
}
"""


def simulate(work, *args):
    result = subprocess.run([str(work / "probe.exe"), *args], cwd=work, capture_output=True,
                            text=True, timeout=30)
    print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, end="")
    result.check_returncode()
    return result.stdout


def sessions(log):
    rows = [dict(pair.split("=", 1) for pair in line.split())
            for line in log.splitlines() if line.startswith("session=")]
    if len({row["session"] for row in rows}) != len(rows):
        raise AssertionError("duplicate session reports")
    return {int(row["session"]): row for row in rows}


def check_events(work):
    log = simulate(work, "events")
    failed = simulate(work, "enable-failure")
    rows = sessions(log)
    assert set(rows) == set(range(10, 16))
    if rows[12]["frame_error"] != "1":
        raise AssertionError("An injected UART frame error must reach the close report exactly once")
    assert "masked=0 dropped=1" in log and "deferred_events=1" in log
    assert "available=0 deletes=1" in failed
    assert rows[10]["event_status"] == "not_started" and rows[10]["frame_error"] == "0"
    for key in ("fifo_overflow", "rx_full", "frame_error", "parity_error", "break_events"):
        assert rows[11][key] == rows[15][key] == "0"
        assert rows[12][key] == ("1" if key == "frame_error" else "0")
        assert rows[13][key] == ("2" if key == "frame_error" else "1")
    assert rows[11]["event_status"] == rows[12]["event_status"] == "sampled"
    assert rows[13]["event_peak"] == "5/64"
    assert rows[14]["frame_error"] == "0" and rows[14]["event_peak"] == "64/64"
    assert rows[14]["event_status"] == "queue_full_seen"
    assert rows[15]["event_status"] == "sampled" and rows[15]["event_peak"] == "0/64"
    print("PASS: UART error events, saturated queue, deferred event, reset and enable failure.")
    return rows


def check_baud(work):
    rates = [9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600]

    def line(rate):
        return rate.to_bytes(4, "little") + b"\x00\x00\x08"

    def set_rate(seq, data):
        return control(seq, 0x21, 0x20, index=1, length=7, payload=data)

    def get_rate(seq):
        return control(seq, 0xa1, 0x21, index=1, length=7)

    for case in ("rates", "queued", "fifo-busy", "set-error", "read-error",
                 "wrong-rate", "flush-error", "lost"):
        requests = IMPORT + control(1, 0, 9, value=1) + get_rate(2)
        expected = completion(1) + completion(2, data=LINE)
        final, changes = 115200, 0
        if case == "rates":
            # Windows may configure the line before asserting DTR.
            requests += set_rate(3, line(9600)) + get_rate(4)
            expected += completion(3, length=7) + completion(4, data=line(9600))
        requests += control(5, 0x21, 0x22, value=3, index=1)
        expected += completion(5)
        if case == "rates":
            for seq, rate in enumerate(rates[1:], 10):
                requests += set_rate(seq, line(rate)) + get_rate(seq + 10)
                expected += completion(seq, length=7) + completion(seq + 10, data=line(rate))
            final, changes = rates[-1], len(rates)
            for seq, bad in enumerate((ALTERNATE, line(0), line(12345), line(9600)[:6],
                                       line(9600) + b"x", line(0xffffffff)), 30):
                requests += set_rate(seq, bad)
                expected += completion(seq, -32)
            # Neither rejected requests nor a redundant SET may flush fresh data.
            requests += set_rate(36, line(final)) + submit(37, 4, 1, 8)
            expected += completion(36, length=7) + completion(37, data=b"fresh")
            requests += submit(40, 4, 1, 8) + unlink(41, 40)
            expected += completion(41, -104, link=True)
            requests += control(42, 0x21, 0x22, index=1) + get_rate(43)
            expected += completion(42) + completion(43, data=line(final))
        else:
            if case == "queued":
                requests += submit(6, 4, 0, b"pending")
                expected += completion(6, length=7)
            if case == "lost":
                requests += submit(6, 4, 1, 8)
            requests += set_rate(7, LINE) + set_rate(8, line(9600)) + get_rate(9)
            busy = case in ("queued", "fifo-busy")
            changes = 0 if busy else 2
            expected += completion(7, length=7) + completion(8, -16 if busy else -5)
            if case == "lost":
                requests += submit(10, 4, 0, b"unsafe") + set_rate(11, line(19200))
                expected += completion(6, -5) + completion(9, -5) + completion(10, -5) + completion(11, length=7)
                final, changes = 19200, 3
            else:
                expected += completion(9, data=LINE)
        requests += submit(50, 1, 0, b"\x00\x01") + submit(51, 1, 1, 512)
        expected += legacy(50, 1, 1, length=2) + legacy(51, 1, 0, VENDOR)
        (work / "baud.bin").write_bytes(requests)
        (work / "baud-reconnect.bin").write_bytes(IMPORT + control(52, 0, 9, value=1) + get_rate(53))
        log = simulate(work, "baud", case)
        raw = (work / "baud-reply.bin").read_bytes()
        attach = raw[:320]
        assert attach[:8] == bytes.fromhex("0111000300000000")
        assert raw[320:] == expected + attach + completion(52) + completion(53, data=line(final)), case
        assert f"baud={final} changes={changes}\n" in log, case
        if case == "rates":
            assert sessions(log)[1]["frame_error"] == "1"
    print("PASS: online baud rates, busy TX, rollback, RX boundary, DAP and re-import.")


def check_linux_reads(work):
    # Linux cdc_acm posts 16 reads in one burst before asserting DTR.
    def read(seq):
        return struct.pack("!10I8x", 1, seq, 0x10001, 1, 4, 0x200, 1024, 0, 0, 0)

    for cancel in (False, True):
        order = list(range(93, 109))
        first = IMPORT + control(91, 0, 9, value=1) + submit(92, 3, 1, 16)
        first += b"".join(read(i) for i in order)
        expected = completion(91)
        if cancel:
            # The 17th read fails. Cancel a non-head read, fill just its slot.
            first += read(110) + unlink(111, 101) + read(112) + read(113)
            expected += completion(110, -28) + completion(111, -104, link=True) + completion(113, -28)
            order.remove(101)
            order.append(112)
        first += struct.pack("!10I8s", 1, 109, 0x10001, 0, 0, 0, 0, 0, 0, 0,
                             bytes.fromhex("2122030001000000"))
        expected += completion(109) + completion(92, data=bytes.fromhex("a1200000010002000300"))
        expected += b"".join(completion(i, data=bytes([b])) for b, i in enumerate(order, 1))

        # Deconfigure with both queues full, then repeat across EOF instead.
        for base in (120, 150):
            first += b"".join(read(i) for i in range(base, base + 16))
            first += b"".join(submit(i, 3, 1, 16) for i in range(base + 16, base + 25))
            expected += completion(base + 24, -28)
            if base == 120:
                first += control(145, 0, 9) + control(146, 0, 9, value=1)
                expected += completion(145)
                expected += b"".join(completion(i, -108) for i in range(120, 144))
                expected += completion(146)
        second = IMPORT + unlink(175, 165) + unlink(176, 173) + control(177, 0, 9, value=1)
        (work / "baud.bin").write_bytes(first)
        (work / "baud-reconnect.bin").write_bytes(second)
        simulate(work, "baud", "linux-rx")
        raw = (work / "baud-reply.bin").read_bytes()
        attach = raw[:320]
        assert attach[:8] == bytes.fromhex("0111000300000000")
        expected += attach + completion(175, link=True) + completion(176, link=True) + completion(177)
        actual = raw[320:]
        if actual != expected:
            pos = next((i for i, pair in enumerate(zip(actual, expected)) if pair[0] != pair[1]),
                       min(len(actual), len(expected)))
            raise AssertionError(f"Linux EP4 mismatch @{pos}: "
                                 f"{actual[pos:pos+24].hex()} != {expected[pos:pos+24].hex()}")
    print("PASS: Linux EP4 burst, FIFO delivery, cancellation, 16/8 limits, deconfigure and reconnect.")


def check_close(work):
    payload = bytes(range(256)) * 16
    configure = control(1, 0, 9, value=1)
    opening = control(2, 0x21, 0x22, value=3, index=1)
    closing = control(4, 0x21, 0x22, value=2, index=1)
    for case in ("drain", "fail", "unlink", "config", "eof", "parallel"):
        first = IMPORT + configure + opening + submit(3, 4, 0, payload) + closing
        expected = completion(1) + completion(2) + completion(3, length=len(payload))
        if case == "drain":
            expected += completion(4)
        elif case == "fail":
            expected += completion(4, -5)
        elif case in ("unlink", "parallel"):
            if case == "parallel":
                # While DTR is down the DAP channel still works. No new TX
                # or re-open may overwrite an unfinished close.
                first += submit(13, 3, 1, 16) + unlink(14, 99)
                expected += completion(14, link=True)
                first += submit(5, 1, 0, b"\x00\x01") + submit(6, 1, 1, 512)
                first += submit(7, 4, 0, b"new") + control(8, 0x21, 0x22, value=3, index=1)
                expected += legacy(5, 1, 1, length=2) + legacy(6, 1, 0, VENDOR)
                expected += completion(7, -108) + completion(8, -16)
            first += unlink(9, 4) + unlink(10, 4)
            expected += completion(9, -104, link=True)
            if case == "parallel":
                expected += completion(13, data=bytes.fromhex("a1200000010002000000"))
            expected += completion(10, link=True)
        elif case == "config":
            first += control(11, 0, 9)
            expected += completion(4, -108) + completion(11)
        (work / "baud.bin").write_bytes(first)
        (work / "baud-reconnect.bin").write_bytes(IMPORT + configure + unlink(12, 4))
        rows = sessions(simulate(work, "baud", "close-" + case))
        raw = (work / "baud-reply.bin").read_bytes()
        accepted = len(payload) if case == "drain" else 128
        assert (work / "close.bin").read_bytes() == payload[:accepted], case
        assert raw[320:] == expected + raw[:320] + completion(1) + completion(12, link=True), case
        assert set(rows) == {1} and int(rows[1]["com_out"]) == len(payload)
        assert int(rows[1]["uart_tx_fifo"]) == accepted
        assert int(rows[1]["tx_discard"]) == len(payload) - accepted
    print("PASS: immediate DTR close drains TX without host traffic; error, cancel, configuration, EOF, DAP.")


def check_rx_overrun(work):
    configure = control(1, 0, 9, value=1)
    opening = control(2, 0x21, 0x22, value=3, index=1)
    state = bytes.fromhex("a1 20 00 00 01 00 02 00")
    high, low, overrun = (state + bytes((bits, 0)) for bits in (3, 0, 0x43))
    burst = b"".join(bytes([i]) * 64 for i in range(256))
    for case in ("full", "posted", "late", "rearm", "reset"):
        requests = IMPORT + configure + opening + submit(3, 3, 1, 16)
        expected = completion(1) + completion(2) + completion(3, data=high)
        if case in ("late", "reset"):
            requests += control(4, 0x80, 8, length=1)
            expected += completion(4, data=b"\x01")
        else:
            requests += submit(4, 3, 1, 16)
            if case != "full":
                expected += completion(4, data=overrun)
                requests += submit(5, 3, 1, 16)
        # The error notification is independent of DAP and the raw byte stream.
        requests += submit(6, 1, 0, b"\x00\x01") + submit(7, 1, 1, 512)
        expected += legacy(6, 1, 1, length=2) + legacy(7, 1, 0, VENDOR)
        for seq, offset in enumerate(range(0, len(burst), 512), 10):
            requests += submit(seq, 4, 1, 512)
            expected += completion(seq, data=burst[offset:offset+512])
            if case == "rearm" and offset == 0:
                expected += completion(5, data=overrun)
        if case == "late":
            requests += submit(50, 3, 1, 16)
            expected += completion(50, data=overrun)
        requests += control(51, 0x21, 0x22, index=1)
        expected += completion(51)
        if case in ("full", "posted"):
            expected += completion(4 if case == "full" else 5, data=low)
        if case == "reset":
            requests += opening + submit(52, 3, 1, 16)
            expected += completion(2) + completion(52, data=high)
        (work / "baud.bin").write_bytes(requests)
        (work / "baud-reconnect.bin").write_bytes(IMPORT + configure)
        rows = sessions(simulate(work, "baud", "rx-" + case))
        raw = (work / "baud-reply.bin").read_bytes()
        assert raw[320:] == expected + raw[:320] + completion(1), case
        assert rows[1]["rx_full"] == "1" and rows[1]["com_in"] == "16384"
        assert rows[1]["fifo_overflow"] == {"full": "0", "rearm": "3"}.get(case, "2")
    print("PASS: 16 KiB RX pause, FIFO overrun, coalescing, rearm, delayed notification and DTR reset.")


def check_flow(work):
    configure = control(1, 0, 9, value=1)
    opening = control(2, 0x21, 0x22, value=3, index=1)
    closing = control(3, 0x21, 0x22, index=1)
    # Non-repeating across URB boundaries, including after the TX ring wraps.
    payload = bytes((i ^ (i >> 8) ^ (i >> 16)) & 255 for i in range(131072))
    after_ack = {}

    def replay(case, requests, expected, wire):
        (work / "baud.bin").write_bytes(IMPORT + configure + opening + requests)
        (work / "baud-reconnect.bin").write_bytes(IMPORT + configure + unlink(4, 10))
        log = simulate(work, "baud", "flow-" + case)
        rows = sessions(log)
        raw = (work / "baud-reply.bin").read_bytes()
        expected = completion(1) + completion(2) + expected + raw[:320] + completion(1) + completion(4, link=True)
        assert raw[320:] == expected, case
        assert (work / "close.bin").read_bytes() == wire, case
        assert set(rows) == {1} and int(rows[1]["uart_tx_fifo"]) == len(wire), case
        assert int(rows[1]["com_out"]) == len(wire) + int(rows[1]["tx_discard"]), case
        if case in ("full", "next", "cancel-max"):
            marker = f"flow-{case} after ACK: "
            after_ack[case] = [line[len(marker):] for line in log.splitlines() if line.startswith(marker)]
        return rows[1]

    # Windows can submit a whole 64 KiB write. Linux cdc_acm splits it.
    # The mock grants no TX space until pressure forces a wait or DTR falls.
    for case, sizes in (("one", [65536]), ("linux", [10240] * 6 + [4096]),
                        ("chunks", [1024] * 64), ("wrap", [60001, 10113, 55777]),
                        ("full", [4096, 65536])):
        requests = expected = b""
        offset = 0
        for seq, length in enumerate(sizes, 10):
            requests += submit(seq, 4, 0, payload[offset:offset + length])
            if offset <= 4096 < offset + length:
                # DAP completes ahead of the first deferred OUT.
                requests += submit(5, 1, 0, b"\x00\x01") + submit(6, 1, 1, 512)
                expected += legacy(5, 1, 1, length=2) + legacy(6, 1, 0, VENDOR)
            offset += length
            expected += completion(seq, length=length)
        row = replay(case, requests + closing, expected + completion(3), payload[:offset])
        assert row["close"] == "dtr" and row["tx_discard"] == row["rejected_out"] == "0", case

    # A second 64 KiB write is released only after the first ACK. Its body
    # straddles the end of the ring while the first write is still draining.
    requests = submit(10, 4, 0, payload[:65536]) + submit(11, 4, 0, payload[65536:])
    requests += submit(5, 1, 0, b"\x00\x01") + submit(6, 1, 1, 512) + closing
    expected = completion(10, length=65536) + legacy(5, 1, 1, length=2) + legacy(6, 1, 0, VENDOR)
    replay("next", requests, expected + completion(11, length=65536) + completion(3), payload)

    # UNLINK can follow a maximum write while the ACKed prefix is still queued.
    prefix = payload[:4096]
    maximum = submit(11, 4, 0, payload[4096:69632])
    requests = submit(10, 4, 0, prefix) + maximum + unlink(7, 11) + closing
    row = replay("cancel-max", requests, completion(10, length=4096) +
                 completion(7, -104, link=True) + completion(3), prefix)
    assert row["rejected_out"] == "65536" and row["tx_discard"] == "0"
    assert after_ack == {k: ["ticks=0 fifo=0"] for k in ("full", "next", "cancel-max")}, after_ack
    print("PASS: maximum CDC write after ACK, DAP and UNLINK without UART progress.")

    blocks = [payload[i:i + 10240] for i in range(0, 30720, 10240)]
    requests = b"".join(submit(i, 4, 0, block) for i, block in enumerate(blocks, 10))
    for cancelled in (10, 11):
        # The 128 bytes already in the FIFO cannot be recalled.
        kept = [i for i in range(10, 13) if i != cancelled]
        wire = (payload[:128] if cancelled == 10 else b"") + b"".join(blocks[i - 10] for i in kept)
        expected = completion(7, -104, link=True) + completion(8, link=True)
        expected += b"".join(completion(i, length=10240) for i in kept)
        row = replay("cancel", requests + unlink(7, cancelled) + unlink(8, cancelled) + closing,
                     expected + completion(3), wire)
        assert int(row["rejected_out"]) == 30720 - len(wire) and row["tx_discard"] == "0"

    shutdown = b"".join(completion(i, -108) for i in range(10, 13))
    replay("config", requests + control(9, 0, 9), shutdown + completion(9), b"")
    replay("eof", requests, b"", b"")
    replay("partial", submit(10, 4, 0, payload[:65536])[:-1], b"", b"")
    timeout = b"".join(completion(i, -110) for i in range(10, 13))
    replay("close-stall", requests + closing, timeout + completion(3, -110), b"")
    # A stalled UART must time out even with no deferred OUTs and an idle host.
    row = replay("idle-stall", submit(10, 4, 0, prefix), completion(10, length=4096), b"")
    assert row["tx_discard"] == "4096"
    # One byte beyond the window still requires real backpressure.
    for initial in (4096, 65536):
        requests = submit(10, 4, 0, payload[:initial]) + submit(11, 4, 0, payload[:65536])
        requests += submit(12, 4, 0, b"X")
        expected = completion(10, length=4096) if initial == 4096 else b""
        row = replay("stall", requests, expected, b"")
        assert int(row["tx_discard"]) == (69632 if initial == 4096 else 65536)
    print("PASS: CDC TX pacing, 64 KiB requests, ring wrap, DAP, cancel, deconfigure, EOF and stalled FIFO.")


def run(work, evidence):
    check_rx_overrun(work)
    check_flow(work)
    check_close(work)
    check_linux_reads(work)
    checks = check_events(work)
    check_baud(work)
    first = LIST + IMPORT + b"".join((
        control(33, 0x80, 6, 0x0100, length=18),  # GET_DESCRIPTOR(Device)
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
        submit(14, 4, 0, bytes(4096)), submit(15, 4, 0, b"X"), unlink(32, 15),
        submit(16, 4, 0, bytes(65537)),
        submit(17, 4, 1, 32), submit(18, 4, 1, 32),
        control(19, 0x21, 0x22, value=2, index=1),
    ))
    dtr_low = len(first)
    # Cancel only 17. The Windows host may never post another read after raising DTR.
    first += b"".join((
        unlink(20, 17), submit(21, 4, 0, b"closed"), unlink(22, 17),
        control(23, 0x21, 0x22, value=3, index=1),
    ))
    reopen_end = len(first)
    first += unlink(31, 18) + submit(24, 4, 1, 32) + submit(25, 4, 0, b"old")
    second = IMPORT + b"".join((
        control(26, 0x80, 8, length=1), unlink(27, 24),
        control(28, 0, 9, value=1), submit(29, 4, 1, 32),
        control(30, 0x21, 0x22, value=3, index=1),
    ))
    fresh_end = len(second)
    (work / "first.bin").write_bytes(first)
    (work / "second.bin").write_bytes(second)
    (work / "stimulus.bin").write_bytes(RX)
    (work / "offsets.txt").write_text(f"{burst_end} {dtr_low} {reopen_end} {fresh_end}", encoding="ascii")
    reports = sessions(simulate(work))
    assert set(reports) == {1, 2, 3}
    assert [reports[i]["close"] for i in (1, 2, 3)] == ["dtr", "socket", "socket"]
    assert [reports[i]["frame_error"] for i in (1, 2, 3)] == ["1", "0", "0"]
    assert all(reports[i]["event_status"] == "sampled" for i in (1, 2, 3))
    raw = (work / "reply.bin").read_bytes()
    exported_device = raw[12:324]
    # USB/IP exports network byte order. USB device descriptors use little endian.
    ids = common["TEST_IDS"]
    assert struct.unpack_from("!HH", exported_device, 300) == ids
    assert exported_device[-6:] == bytes.fromhex("ef0201010103")
    attach = bytes.fromhex("0111000300000000") + exported_device
    assert raw[336:656] == attach
    device = bytes.fromhex("12011002ef020140") + struct.pack("<HH", *ids) + bytes.fromhex("010101020301")
    descriptor = legacy(33, 0, 0, device)[:40] + bytes.fromhex("8006000100001200") + device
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
        completion(14, length=4096), completion(32, -104, link=True), completion(16, -90),
        completion(19, -110), completion(20, -104, link=True), completion(21, -108), completion(22, link=True),
        completion(23), completion(18, data=NEW), completion(31, link=True), completion(25, length=3),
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
    extended = sessions(simulate(work, "long"))
    for key in ("com_out", "uart_tx_fifo", "rejected_out", "com_in"):
        assert int(extended[1][key]) == 0xffffffff + int(reports[1][key]), (key, extended[1])
    for key in ("frame_error", "fifo_overflow", "rx_full", "parity_error", "break_events"):
        assert int(extended[1][key]) == 1 << 32, (key, extended[1])
    assert extended[1]["tx_discard"] == reports[1]["tx_discard"] == "4096"
    assert extended[2] == reports[2] and extended[3] == reports[3]
    assert (work / "reply.bin").read_bytes() == raw and (work / "uart-tx.bin").read_bytes() == TX
    print("PASS: UART session totals beyond 4 GiB, DTR reopen and socket reset.")
    if evidence is not None:
        evidence.mkdir()
        (evidence / "uart-events.json").write_text(
            json.dumps({"injected": checks, "cdc": reports}, indent=2) + "\n", encoding="utf-8")
        for name, data in (("com-out.bin", TX), ("uart-tx.bin", tx_wire),
                           ("uart-rx-injected.bin", RX), ("com-in.bin", rx_usb)):
            (evidence / name).write_bytes(data)
    print("PASS: USB/IP LIST and IMPORT agree with the USB device descriptor VID/PID.")
    print("PASS: distinct 1688-byte COM OUT -> UART TX and UART RX -> COM IN. RX progressed during short TX writes.")
    print("PASS: CDC IN pending during DAP 00 01; OUT actual_length=2 and windowsair.")
    print("PASS: 8N1 line coding, TX backpressure, oversized OUT framing, DTR close, UNLINK and reconnect.")
    print("PASS: residual RX during previous TX drain discarded, no old queued TX on reopen.")
    print("PASS: DTR resume delivers only fresh RX on the original read; low, duplicate and late UNLINK.")


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("firmware", type=Path)
    args.add_argument("--evidence", type=Path, help="New directory for replay bytes and UART event reports")
    options = args.parse_args()
    firmware = options.firmware.resolve()
    # MSVC x64 size_t is 64-bit, ESP32-S3 size_t is 32-bit. Do not let a
    # host-width total silently pass the runtime rollover test on x64.
    cdc = (firmware / "components/USBIP/usbip_cdc.c").read_text(encoding="utf-8")
    for field in ("tx_accepted", "tx_fifo", "tx_rejected", "rx_to_usb"):
        assert f"uint64_t {field};" in cdc, f"CDC total needs explicit 64-bit storage: {field}"
    uart_api = (firmware / "components/USBIP/usbip_uart.h").read_text(encoding="utf-8")
    for arg in ("accepted", "tx_fifo", "rejected", "rx_to_usb"):
        assert f"uint64_t {arg}" in uart_api, f"UART report would truncate {arg}"
    uart = (firmware / "components/USBIP/usbip_uart.c").read_text(encoding="utf-8")
    includes = {"driver/gpio.h", "driver/uart.h", "esp_log.h", "main/wifi_configuration.h",
                "soc/uart_reg.h"}
    adapter = "\n".join(line for line in uart.splitlines()
                        if not any(line == f'#include "{header}"' for header in includes))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        work = Path(directory)
        build(firmware, work, FAKE_UART + adapter + "\n", RUN)
        run(work, options.evidence)


if __name__ == "__main__":
    main()
