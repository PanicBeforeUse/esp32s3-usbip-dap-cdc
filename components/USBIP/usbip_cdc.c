#include "components/USBIP/usbip_cdc.h"

#if USB_NATIVE_CDC

#include <string.h>

#include "lwip/def.h"
#include "main/timer.h"
#include "main/usbip_server.h"
#include "components/USBIP/usbip_uart.h"
#ifdef CONFIG_AIDB_DUAL_USB
#include "main/usbip_sessions.h"
#include "components/USBIP/usb_dual.h"
#endif

enum {
    CDC_SET_LINE_CODING = 0x20,
    CDC_GET_LINE_CODING = 0x21,
    CDC_SET_CONTROL_LINE_STATE = 0x22,
    CDC_NOTIFY_SERIAL_STATE = 0x20,
    CDC_STATE_OVERRUN = 0x40,
    CDC_DTR = 1,
    CDC_RTS = 2,

    // USB/IP status uses the exported device's Linux-style negative errno.
    USBIP_STALL = -32,
    USBIP_IO_ERROR = -5,
    USBIP_BUSY = -16,
    USBIP_NO_SPACE = -28,
    USBIP_TOO_LARGE = -90,
    USBIP_CANCELLED = -104,
    USBIP_SHUTDOWN = -108,
    USBIP_TIMEOUT = -110,

    // At 9600 8N1, even 4096 bytes plus a full S3 FIFO take about 4.4 s.
    CDC_CLOSE_TIMEOUT_US = 5000000,
    CDC_TX_STALL_US = 5000000,
    CDC_PENDING_WRITES = 16,
};

struct pending_write {
    uint32_t seqnum; // network order
    uint32_t length;
    uint64_t end;   // exclusive position in the session's accepted byte stream
};

struct pending_read {
    uint32_t seqnum; // network order
    uint32_t length;
};

struct read_queue {
    struct pending_read *requests;
    size_t capacity;
    size_t count;
};

// The USB/IP socket task owns all of this state, including completions.
static struct {
    // An ACK can leave up to USBIP_CDC_BUFFER_SIZE bytes waiting for UART.
    // Keep room for the next full OUT as well, so that acknowledged tail
    // cannot hold up DAP or UNLINK behind it on the same TCP stream.
    uint8_t tx[USBIP_CDC_MAX_WRITE + USBIP_CDC_BUFFER_SIZE];
    size_t tx_head;
    size_t tx_used;
    struct pending_write writes[CDC_PENDING_WRITES];
    size_t write_count;
    uint32_t last_progress_us;
    uint64_t tx_accepted;
    uint64_t tx_fifo;
    uint64_t tx_rejected;
    uint64_t rx_to_usb;
    struct read_queue data;
    struct read_queue notification;
    uint8_t configuration;
    uint8_t control_lines;
    bool notification_dirty;
    bool waiting_tx_idle;
    bool closing;
    uint32_t close_seqnum; // network order, valid only while closing
    uint32_t close_started_us;
} cdc;
static uint32_t port_session;

bool usbip_cdc_configured(void)
{
    return cdc.configuration != 0;
}

bool usbip_cdc_port_open(void)
{
    return (cdc.control_lines & CDC_DTR) != 0;
}

bool usbip_cdc_needs_service(void)
{
    return usbip_cdc_port_open() || cdc.closing;
}

static void close_port(const char *reason)
{
    if (usbip_cdc_needs_service())
        usbip_uart_report(port_session, reason, cdc.tx_accepted, cdc.tx_fifo, cdc.tx_used,
                          cdc.tx_rejected, cdc.rx_to_usb);
    cdc.closing = false;
    cdc.tx_head = cdc.tx_used = cdc.write_count = 0;
    usbip_uart_flush_rx();
}

void usbip_cdc_reset(void)
{
    // Linux cdc_acm posts 16 data reads and immediately resubmits rejected
    // ones. Keep only their metadata, independently of the notification queue.
    static struct pending_read data[16], notification[8];

    close_port("socket");
    cdc.data = (struct read_queue){data, sizeof(data) / sizeof(data[0]), 0};
    cdc.notification = (struct read_queue){notification, sizeof(notification) / sizeof(notification[0]), 0};
    cdc.configuration = 0;
    cdc.control_lines = 0;
    cdc.notification_dirty = false;
    cdc.waiting_tx_idle = false;
}

static bool send_all(const void *message, size_t length)
{
#ifdef CONFIG_AIDB_DUAL_USB
    return usbip_session_send(true, message, length);
#else
    const uint8_t *bytes = message;
    while (length != 0) {
        int sent = usbip_network_send(kSock, bytes, length, 0);
        if (sent <= 0)
            return false;
        bytes += sent;
        length -= sent;
    }
    return true;
#endif
}

static bool reply(uint32_t seqnum, int32_t status, const void *payload, uint32_t length)
{
#ifdef CONFIG_AIDB_DUAL_USB
    return usb_dual_reply(true, seqnum, status, payload, length);
#else
    usbip_stage2_header response = {0};
    response.base.command = htonl(USBIP_STAGE2_RSP_SUBMIT);
    response.base.seqnum = seqnum;
    response.u.ret_submit.status = htonl(status);
    response.u.ret_submit.data_length = htonl(length);
    response.u.ret_submit.number_of_packets = htonl(UINT32_MAX);
    return send_all(&response, sizeof(response)) && (!payload || send_all(payload, length));
#endif
}

static struct pending_read remove_read(struct read_queue *queue, size_t index)
{
    struct pending_read read = queue->requests[index];
    --queue->count;
    memmove(queue->requests + index, queue->requests + index + 1,
            (queue->count - index) * sizeof(read));
    return read;
}

static bool release_reads(struct read_queue *queue, int status)
{
    while (queue->count) {
        if (!reply(remove_read(queue, 0).seqnum, status, NULL, 0))
            return false;
    }
    return true;
}

static bool complete_notification(void)
{
    // Keep the control completion ahead of its serial-state notification.
    if (!cdc.closing && cdc.notification.count) {
        // Leave overruns latched while no interrupt IN is posted. Report
        // them out of band even if the host has stopped bulk reads.
        bool overrun = usbip_cdc_port_open() && usbip_uart_take_overrun();
        if (!cdc.notification_dirty && !overrun)
            return true;
        uint8_t serial_state[] = {
            0xa1, CDC_NOTIFY_SERIAL_STATE, 0, 0, USB_CDC_CONTROL_IF, 0, 2, 0,
            (usbip_cdc_port_open() ? 3 : 0) | (overrun ? CDC_STATE_OVERRUN : 0), 0
        };
        struct pending_read read = remove_read(&cdc.notification, 0);
        if (!reply(read.seqnum, 0, serial_state, sizeof(serial_state)))
            return false;
        cdc.notification_dirty = false;
    }
    return true;
}

bool usbip_cdc_can_write(uint32_t length)
{
    return length <= sizeof(cdc.tx) - cdc.tx_used && cdc.write_count < CDC_PENDING_WRITES;
}

uint8_t *usbip_cdc_write_span(uint32_t offset, uint32_t *length)
{
    // Servicing UART while receiving advances head and reduces used equally.
    // The tail therefore stays put until this entire request has arrived.
    size_t pos = (cdc.tx_head + cdc.tx_used + offset) % sizeof(cdc.tx);
    if (*length > sizeof(cdc.tx) - pos)
        *length = sizeof(cdc.tx) - pos;
    return cdc.tx + pos;
}

static void remove_write(size_t index)
{
    --cdc.write_count;
    memmove(cdc.writes + index, cdc.writes + index + 1,
            (cdc.write_count - index) * sizeof(cdc.writes[0]));
    if (!cdc.write_count && cdc.closing)
        cdc.close_started_us = get_timer_count();
}

static bool complete_writes(int status)
{
    while (cdc.write_count) {
        struct pending_write w = cdc.writes[0];
        if (!status && w.end > cdc.tx_fifo + USBIP_CDC_BUFFER_SIZE)
            break;
        if (!reply(w.seqnum, status, NULL, status ? 0 : w.length))
            return false;
        remove_write(0);
    }
    return true;
}

static bool cancel_write(uint32_t seqnum)
{
    for (size_t i = 0; i < cdc.write_count; ++i) {
        struct pending_write w = cdc.writes[i];
        if (w.seqnum != seqnum)
            continue;
        // Bytes already in the hardware FIFO cannot be recalled. Excise
        // just the untransmitted suffix and preserve later requests in order.
        size_t end = w.end - cdc.tx_fifo;
        size_t n = end < w.length ? end : w.length;
        for (size_t j = end; j < cdc.tx_used; ++j)
            cdc.tx[(cdc.tx_head + j - n) % sizeof(cdc.tx)] = cdc.tx[(cdc.tx_head + j) % sizeof(cdc.tx)];
        cdc.tx_used -= n;
        cdc.tx_accepted -= n;
        cdc.tx_rejected += n;
        remove_write(i);
        for (; i < cdc.write_count; ++i)
            cdc.writes[i].end -= n;
        return true;
    }
    return false;
}

static bool finish_close(int status)
{
    uint32_t seqnum = cdc.close_seqnum;
    if (!complete_writes(status))
        return false;
    close_port("dtr");
    return reply(seqnum, status, NULL, 0) && complete_notification();
}

bool usbip_cdc_service(void)
{
    if (!usbip_cdc_needs_service() || !usbip_uart_baudrate())
        return true;
    // Large transfers can legitimately take longer than the close timeout.
    // Limit stalls while the host still has OUTs pending, then bound the tail.
    if (cdc.tx_used && (!cdc.closing || cdc.write_count) &&
        get_timer_count() - cdc.last_progress_us >= CDC_TX_STALL_US)
        return cdc.closing && finish_close(USBIP_TIMEOUT);
    if (cdc.closing && !cdc.write_count && get_timer_count() - cdc.close_started_us >= CDC_CLOSE_TIMEOUT_US)
        return finish_close(USBIP_TIMEOUT);
    if (cdc.waiting_tx_idle) {
        if (!usbip_uart_tx_idle())
            return true;
        // Discard bytes received with DTR low or while the previous TX drained.
        usbip_uart_flush_rx();
        cdc.waiting_tx_idle = false;
    }

    usbip_uart_sample();
    if (!complete_notification())
        return false;
    if (!cdc.closing && cdc.data.count) {
        uint8_t rx[512];
        struct pending_read read = cdc.data.requests[0];
        size_t capacity = read.length < sizeof(rx) ? read.length : sizeof(rx);
        int length = usbip_uart_read(rx, capacity);
        if (length < 0)
            return false;
        if (length > 0) {
            remove_read(&cdc.data, 0);
            if (!reply(read.seqnum, 0, rx, length))
                return false;
            cdc.rx_to_usb += length;
        }
    }
    if (cdc.tx_used) {
        size_t span = sizeof(cdc.tx) - cdc.tx_head;
        int sent = usbip_uart_write(cdc.tx + cdc.tx_head, cdc.tx_used < span ? cdc.tx_used : span);
        if (sent < 0)
            return cdc.closing && finish_close(USBIP_IO_ERROR);
        cdc.tx_head = (cdc.tx_head + sent) % sizeof(cdc.tx);
        cdc.tx_fifo += sent;
        cdc.tx_used -= sent;
        if (sent)
            cdc.last_progress_us = get_timer_count();
        if (!complete_writes(0))
            return false;
    }
    // Hardware may still be shifting out bytes. The next open already waits
    // for TX idle before flushing stale input and serving the new session.
    if (cdc.closing && !cdc.tx_used)
        return finish_close(0);
    return true;
}

bool usbip_cdc_submit(const usbip_stage2_header *header, bool oversized)
{
    uint32_t seqnum = header->base.seqnum;
    uint32_t ep = ntohl(header->base.ep);
    uint32_t direction = ntohl(header->base.direction);
    uint32_t length = ntohl(header->u.cmd_submit.data_length);
    if (!cdc.configuration || (ep == USB_CDC_NOTIFY_EP && direction == USBIP_DIR_OUT))
        return reply(seqnum, USBIP_STALL, NULL, 0);
    if (oversized)
        return reply(seqnum, USBIP_TOO_LARGE, NULL, 0);
    if (ep == USB_CDC_DATA_EP && !usbip_uart_baudrate())
        return reply(seqnum, USBIP_IO_ERROR, NULL, 0);

    if (direction == USBIP_DIR_OUT) {
        if (!usbip_cdc_port_open())
            return reply(seqnum, USBIP_SHUTDOWN, NULL, 0);
        if (!length)
            return reply(seqnum, 0, NULL, 0);
        if (!usbip_cdc_can_write(length))
            return false; // admission invariant, never publish a partial OUT
        if (!cdc.tx_used)
            cdc.last_progress_us = get_timer_count();
        cdc.tx_used += length;
        cdc.tx_accepted += length;
        if (cdc.tx_used <= USBIP_CDC_BUFFER_SIZE)
            return reply(seqnum, 0, NULL, length);
        cdc.writes[cdc.write_count++] = (struct pending_write){seqnum, length, cdc.tx_accepted};
        return true;
    }
    if (!length)
        return reply(seqnum, 0, NULL, 0);
    if (ep == USB_CDC_NOTIFY_EP && length < 10)
        return reply(seqnum, USBIP_STALL, NULL, 0);
    struct read_queue *queue = ep == USB_CDC_NOTIFY_EP ? &cdc.notification : &cdc.data;
    if (queue->count == queue->capacity)
        return reply(seqnum, USBIP_NO_SPACE, NULL, 0);
    queue->requests[queue->count++] = (struct pending_read){seqnum, length};
    return complete_notification();
}

static bool remove_sequence(struct read_queue *queue, uint32_t seqnum)
{
    for (size_t i = 0; i < queue->count; ++i) {
        if (queue->requests[i].seqnum == seqnum) {
            remove_read(queue, i);
            return true;
        }
    }
    return false;
}

bool usbip_cdc_unlink(const usbip_stage2_header *header, bool dap_cancelled)
{
    uint32_t seqnum = header->u.cmd_unlink.seqnum;
    bool removed = dap_cancelled || cancel_write(seqnum) || remove_sequence(&cdc.data, seqnum) ||
                   remove_sequence(&cdc.notification, seqnum);
    bool cancelled_close = !removed && cdc.closing && cdc.close_seqnum == seqnum;
    if (cancelled_close) {
        if (!complete_writes(USBIP_SHUTDOWN))
            return false;
        close_port("unlink");
        removed = true;
    }
    // A successful UNLINK replaces the pending SUBMIT's completion.
    usbip_stage2_header response = {0};
    response.base.command = htonl(USBIP_STAGE2_RSP_UNLINK);
    response.base.seqnum = header->base.seqnum;
    response.u.ret_unlink.status = htonl(removed ? USBIP_CANCELLED : 0);
    return send_all(&response, sizeof(response)) && (!cancelled_close || complete_notification());
}

static uint16_t get_le16(const uint8_t *bytes)
{
    return bytes[0] | (uint16_t)bytes[1] << 8;
}

static bool set_line_coding(uint32_t seqnum, const uint8_t *data)
{
    uint32_t baud = get_le16(data) | ((uint32_t)get_le16(data + 2) << 16);
    if (data[4] != 0 || data[5] != 0 || data[6] != 8)
        return reply(seqnum, USBIP_STALL, NULL, 0);
    switch (baud) {
    case 9600: case 19200: case 38400: case 57600:
    case 115200: case 230400: case 460800: case 921600:
        break;
    default:
        return reply(seqnum, USBIP_STALL, NULL, 0);
    }
    // DTR may still be low. Never wait for TX here: this same task drains
    // cdc.tx and services DAP. A repeated SET must not flush live RX.
    if (baud == usbip_uart_baudrate())
        return reply(seqnum, 0, NULL, 7);
    if (!usbip_uart_available())
        return reply(seqnum, USBIP_IO_ERROR, NULL, 0);
    if (cdc.tx_used || !usbip_uart_tx_idle())
        return reply(seqnum, USBIP_BUSY, NULL, 0);
    if (!usbip_uart_set_baudrate(baud)) {
        if (!reply(seqnum, USBIP_IO_ERROR, NULL, 0))
            return false;
        return usbip_uart_baudrate() || release_reads(&cdc.data, USBIP_IO_ERROR);
    }
    return reply(seqnum, 0, NULL, 7);
}

static bool control_reply(const usbip_stage2_header *header, const void *payload,
                          uint32_t size, uint16_t requested)
{
    uint32_t transfer = ntohl(header->u.cmd_submit.data_length);
    if (size > requested)
        size = requested;
    if (size > transfer)
        size = transfer;
    return reply(header->base.seqnum, 0, payload, size);
}

int usbip_cdc_control(const usbip_stage2_header *header, const uint8_t *payload,
                      bool dap_pending)
{
    const uint8_t *setup = header->u.cmd_submit.setup;
    uint8_t request = setup[1];
    uint16_t value = get_le16(setup + 2);
    uint16_t index = get_le16(setup + 4);
    uint16_t length = get_le16(setup + 6);
    uint32_t transfer = ntohl(header->u.cmd_submit.data_length);
    uint32_t seqnum = header->base.seqnum;
    const uint8_t zero[] = {0, 0};

    if (setup[0] == 0x00 && request == USB_REQ_SET_CONFIGURATION) {
        if (value > 1 || index || length || transfer || ntohl(header->base.direction) != USBIP_DIR_OUT)
            return reply(seqnum, USBIP_STALL, NULL, 0) ? 1 : -1;
        // Do not orphan a DAP response or expose it after reconfiguration.
        if (dap_pending)
            return reply(seqnum, USBIP_BUSY, NULL, 0) ? 1 : -1;
        if (!complete_writes(USBIP_SHUTDOWN) ||
            (cdc.closing && !reply(cdc.close_seqnum, USBIP_SHUTDOWN, NULL, 0)))
            return -1;
        if (!reply(seqnum, 0, NULL, 0) ||
            !release_reads(&cdc.data, USBIP_SHUTDOWN) ||
            !release_reads(&cdc.notification, USBIP_SHUTDOWN))
            return -1;
        close_port("configuration");
        cdc.control_lines = 0;
        cdc.notification_dirty = false;
        cdc.waiting_tx_idle = false;
        cdc.configuration = value;
        return 1;
    }
    if (setup[0] == 0x80 && request == USB_REQ_GET_CONFIGURATION)
        return control_reply(header, &cdc.configuration, 1, length) ? 1 : -1;
    // Reject unknown interfaces here instead of falling back to the legacy
    // single-interface handler, which would acknowledge an empty reply.
    if ((setup[0] == 0x81 || setup[0] == 0x01) && index >= USB_INTERFACE_COUNT)
        return reply(seqnum, USBIP_STALL, NULL, 0) ? 1 : -1;
    if (request == USB_REQ_GET_STATUS && (setup[0] == 0x80 || setup[0] == 0x81 || setup[0] == 0x82))
        return control_reply(header, zero, sizeof(zero), length) ? 1 : -1;
    if (setup[0] == 0x81 && request == USB_REQ_GET_INTERFACE)
        return control_reply(header, zero, 1, length) ? 1 : -1;
    if (setup[0] == 0x01 && request == USB_REQ_SET_INTERFACE)
        return reply(seqnum, (value || length || transfer) ? USBIP_STALL : 0, NULL, 0) ? 1 : -1;
    if (setup[0] != 0x21 && setup[0] != 0xa1)
        return 0;

    bool is_in = ntohl(header->base.direction) == USBIP_DIR_IN;
    if (cdc.configuration && index == USB_CDC_CONTROL_IF && is_in == (setup[0] == 0xa1)) {
        if (setup[0] == 0xa1 && request == CDC_GET_LINE_CODING && value == 0 && length == 7) {
            uint32_t baud = usbip_uart_baudrate();
            if (!baud)
                return reply(seqnum, USBIP_IO_ERROR, NULL, 0) ? 1 : -1;
            const uint8_t coding[] = {
                (uint8_t)baud, (uint8_t)(baud >> 8), (uint8_t)(baud >> 16), (uint8_t)(baud >> 24),
                0, 0, 8
            };
            return control_reply(header, coding, sizeof(coding), length) ? 1 : -1;
        }
        if (setup[0] == 0x21 && request == CDC_SET_LINE_CODING && value == 0 &&
            length == 7 && transfer == 7)
            return set_line_coding(seqnum, payload) ? 1 : -1;
        if (setup[0] == 0x21 && request == CDC_SET_CONTROL_LINE_STATE &&
            value <= (CDC_DTR | CDC_RTS) && !length && !transfer) {
            uint8_t old = cdc.control_lines;
            bool opening = (value & CDC_DTR) && !(old & CDC_DTR);
            if (cdc.closing)
                return reply(seqnum, USBIP_BUSY, NULL, 0) ? 1 : -1;
            if (opening && !usbip_uart_baudrate())
                return reply(seqnum, USBIP_IO_ERROR, NULL, 0) ? 1 : -1;
            if ((old & CDC_DTR) && !(value & CDC_DTR)) {
                // Stop admitting OUT immediately. Defer only the control
                // completion, not the shared DAP/CDC socket task.
                if (cdc.tx_used) {
                    cdc.control_lines = value;
                    cdc.closing = true;
                    cdc.close_seqnum = seqnum;
                    cdc.close_started_us = get_timer_count();
                    cdc.notification_dirty = true;
                    return 1;
                }
                close_port("dtr");
            }
            if (opening) {
                ++port_session;
                cdc.tx_accepted = cdc.tx_fifo = cdc.tx_rejected = cdc.rx_to_usb = 0;
                cdc.waiting_tx_idle = true;
            }
            cdc.control_lines = value;
            if (!reply(seqnum, 0, NULL, 0))
                return -1;
            // DTR can toggle on an open COM handle. Keep posted IN requests
            // across the pause: Windows may not replace a cancelled read.
            if ((old ^ value) & CDC_DTR)
                cdc.notification_dirty = true;
            return complete_notification() ? 1 : -1;
        }
    }
    return reply(seqnum, USBIP_STALL, NULL, 0) ? 1 : -1;
}

#endif
