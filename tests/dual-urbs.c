/* Deterministic scheduling for check-dual-urbs.py. The second worker runs
 * inside a blocked CDC admission or a DAP receive with a deferred IN. */
#include "main/usbip_sessions.h"
#include "components/USBIP/usb_dual.h"
#include "components/USBIP/usbip_uart.h"
#include "worker.inc"

volatile uint8_t DAP_TransferAbort;
static FILE *input[2], *output[2], *uart;
static bool active, nested, stall, rx_fresh;
static bool dtr_closed, hold_until_close, reset_pending, reset_seen;
static int reset_after;
static unsigned ticks;
static uint32_t baud = 115200;
static long interrupt_at, restart_at;
static int fail_role;
static size_t fed;

uint32_t get_timer_count(void) { return ticks * 2000; }
bool usbip_uart_available(void) { assert(active); return true; }
uint32_t usbip_uart_baudrate(void) { assert(active); return baud; }
bool usbip_uart_set_baudrate(uint32_t b) { assert(active); baud = b; return true; }
bool usbip_uart_tx_idle(void) { assert(active); return true; }
void usbip_uart_sample(void) { assert(active); }
bool usbip_uart_take_overrun(void) { assert(active); return false; }
void usbip_uart_flush_rx(void)
{
    assert(active);
    rx_fresh = usbip_cdc_port_open() && dtr_closed;
}
int usbip_uart_read(uint8_t *bytes, size_t capacity)
{
    assert(active && capacity > 0);
    if (!rx_fresh)
        return 0;
    rx_fresh = false;
    bytes[0] = 0x6b;
    return 1;
}
int usbip_uart_write(const uint8_t *bytes, size_t length)
{
    assert(active && !reset_pending);
    if (hold_until_close && usbip_cdc_port_open())
        return 0;
    if (stall) {
        size_t budget = reset_after > 0 ? (size_t)reset_after : 0;
        if (fed == budget)
            return 0;
        if (length > budget - fed)
            length = budget - fed;
    }
    // Permit a full FIFO refill after the scripted stall. Check actual bytes,
    // including the part of the second 64 KiB request that wraps the ring.
    assert(fwrite(bytes, 1, length, uart) == length);
    fed += length;
    return (int)length;
}
void usbip_uart_report(uint32_t session, const char *why, uint64_t accepted,
                       uint64_t sent, size_t dropped, uint64_t rejected, uint64_t rx)
{
    // cancel_write already subtracts the rejected suffix from tx_accepted.
    assert(active && accepted == sent + dropped);
    printf("%s %llu %llu %zu %llu\n", why, accepted, sent, dropped, rejected);
    dtr_closed = !strcmp(why, "dtr");
}

static void run(bool serial)
{
    active = serial;
    usbip_run_device(serial);
    if (serial)
        usbip_cdc_reset();  // worker teardown, separate from DTR
}
static void switch_worker(void)
{
    assert(!nested);
    nested = true;
    bool outer = active;
    run(!outer);
    if (restart_at >= 0) {
        // A second import reuses the same role and descriptor. Only the
        // nested session sees EOF at the specified byte of its input.
        assert(ftell(input[!outer]) == restart_at);
        restart_at = -1;
        run(!outer);
    }
    active = outer;
}
void vTaskDelay(unsigned count)
{
    ++ticks;
    assert(active && count && ticks <= 2);
    if (!stall)
        return;
    if (reset_after >= 0) {
        // The input ends at the second OUT header. Its body still cannot
        // enter the ring when the serial socket reports an error.
        assert(fed == (size_t)reset_after && !usbip_cdc_can_write(USBIP_CDC_MAX_WRITE));
        assert(fgetc(input[1]) == EOF);
        reset_pending = true;
    } else {
        assert(!fed);
    }
    size_t before = fed;
    switch_worker();
    assert(fed == before && usbip_cdc_port_open());
    stall = false;
}
int select(int n, fd_set *set, void *write, void *err, struct timeval *timeout)
{
    assert(*set == usbip_session_fd(active) && n == *set + 1);
    return 1;
}
int usbip_session_fd(bool serial) { assert(serial == active); return serial ? 3 : 0; }
bool usbip_session_lost(bool serial)
{
    assert(serial == active);
    if (serial && reset_pending)
        reset_seen = true;
    return serial && reset_pending;
}
int usbip_session_recv(bool serial, void *data, size_t len)
{
    assert(active == serial);
    if (!serial && !nested && ftell(input[0]) == interrupt_at) {
        // QueueCommands has an IN but no trigger yet. No response may have
        // been produced, even if the other device is about to reconfigure.
        assert(!executions && !notifications);
        switch_worker();
    }
    if (nested && restart_at >= 0) {
        long left = restart_at - ftell(input[serial]);
        assert(left >= 0);
        if ((size_t)left < len)
            len = left;
    }
    return (int)fread(data, 1, len > 13 ? 13 : len, input[serial]);
}
bool usbip_session_send(bool serial, const void *data, size_t len)
{
    assert(serial == active);
    if (serial == fail_role) {
        fail_role = -2;
        return false;
    }
    return fwrite(data, 1, len, output[serial]) == len;
}

int main(int argc, char **argv)
{
    assert(argc == 10);
    bool serial = atoi(argv[1]) != 0;
    stall = atoi(argv[2]) != 0;
    interrupt_at = atol(argv[3]);
    bool interleave = stall || interrupt_at >= 0;
    fail_role = atoi(argv[4]);
    restart_at = atol(argv[7]);
    reset_after = atoi(argv[8]);
    hold_until_close = atoi(argv[9]) != 0;
    static const uint8_t mac[6] = {0x02,0x11,0x22,0x33,0x44,0x55};
    assert(usb_dual_init(mac));
    input[0] = fopen("dap.in","rb");
    input[1] = fopen("cdc.in","rb");
    output[0] = fopen("dap.out","wb");
    output[1] = fopen("cdc.out","wb");
    uart = fopen("uart.out","wb");
    assert(input[0] && input[1] && output[0] && output[1] && uart);
    run(serial);
    assert(nested == interleave && !stall && fail_role < 0);
    assert(reset_seen == (reset_after >= 0));
    assert(restart_at == -1);
    assert(executions == atoi(argv[5]) && DAP_TransferAbort == atoi(argv[6]));
    assert(!notifications && !dap_respond);
    for (int i = 0; i < 2; ++i) {
        assert(fifo[i].head == fifo[i].tail);
        assert(!fclose(input[i]) && !fclose(output[i]));
    }
    assert(!fclose(uart));
    return 0;
}
