#include "components/USBIP/usbip_cdc.h"

#if USB_NATIVE_CDC

#include <string.h>

#include "lwip/def.h"
#include "main/usbip_server.h"
#include "components/USBIP/usbip_uart.h"

enum {
    CDC_SET_LINE_CODING = 0x20,
    CDC_GET_LINE_CODING = 0x21,
    CDC_SET_CONTROL_LINE_STATE = 0x22,
    CDC_NOTIFY_SERIAL_STATE = 0x20,
    CDC_DTR = 1,
    CDC_RTS = 2,

    // USB/IP status uses the exported device's Linux-style negative errno.
    USBIP_STALL = -32,
    USBIP_IO_ERROR = -5,
    USBIP_NO_SPACE = -28,
    USBIP_TOO_LARGE = -90,
    USBIP_CANCELLED = -104,
    USBIP_SHUTDOWN = -108,
};

struct pending_read {
    uint32_t seqnum; // network order
    uint32_t length;
};

struct read_queue {
    struct pending_read requests[USBIP_CDC_PENDING_MAX];
    size_t count;
};

// The USB/IP socket task owns all of this state, including completions.
static struct {
    uint8_t tx[USBIP_CDC_BUFFER_SIZE];
    size_t tx_used;
    size_t tx_accepted;
    size_t tx_fifo;
    size_t tx_rejected;
    size_t rx_to_usb;
    struct read_queue data;
    struct read_queue notification;
    uint8_t configuration;
    uint8_t control_lines;
    bool notification_dirty;
    bool waiting_tx_idle;
} cdc;
static uint32_t port_session;
static const uint8_t line_coding[] = {0x00, 0xc2, 0x01, 0x00, 0, 0, 8};

bool usbip_cdc_port_open(void)
{
    return (cdc.control_lines & CDC_DTR) != 0;
}

static void close_port(const char *reason)
{
    if (usbip_cdc_port_open())
        usbip_uart_report(port_session, reason, cdc.tx_accepted, cdc.tx_fifo, cdc.tx_used,
                          cdc.tx_rejected, cdc.rx_to_usb);
    cdc.tx_used = 0;
    usbip_uart_flush_rx();
}

void usbip_cdc_reset(void)
{
    close_port("socket");
    cdc.data.count = 0;
    cdc.notification.count = 0;
    cdc.configuration = 0;
    cdc.control_lines = 0;
    cdc.notification_dirty = false;
    cdc.waiting_tx_idle = false;
}

static bool send_all(const void *message, size_t length)
{
    const uint8_t *bytes = message;
    while (length != 0) {
        int sent = usbip_network_send(kSock, bytes, length, 0);
        if (sent <= 0)
            return false;
        bytes += sent;
        length -= sent;
    }
    return true;
}

static bool reply(uint32_t seqnum, int32_t status, const void *payload, uint32_t length)
{
    usbip_stage2_header response = {0};
    response.base.command = htonl(USBIP_STAGE2_RSP_SUBMIT);
    response.base.seqnum = seqnum;
    response.u.ret_submit.status = htonl(status);
    response.u.ret_submit.data_length = htonl(length);
    response.u.ret_submit.number_of_packets = htonl(UINT32_MAX);
    return send_all(&response, sizeof(response)) && (!payload || send_all(payload, length));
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
    if (cdc.notification_dirty && cdc.notification.count) {
        uint8_t serial_state[] = {
            0xa1, CDC_NOTIFY_SERIAL_STATE, 0, 0, USB_CDC_CONTROL_IF, 0, 2, 0,
            (cdc.control_lines & CDC_DTR) ? 3 : 0, 0
        };
        struct pending_read read = remove_read(&cdc.notification, 0);
        if (!reply(read.seqnum, 0, serial_state, sizeof(serial_state)))
            return false;
        cdc.notification_dirty = false;
    }
    return true;
}

bool usbip_cdc_service(void)
{
    if (!usbip_cdc_port_open())
        return true;
    if (cdc.waiting_tx_idle) {
        if (!usbip_uart_tx_idle())
            return true;
        // Discard bytes received with DTR low or while the previous TX drained.
        usbip_uart_flush_rx();
        cdc.waiting_tx_idle = false;
    }

    usbip_uart_sample();
    if (cdc.data.count) {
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
        int sent = usbip_uart_write(cdc.tx, cdc.tx_used);
        if (sent < 0)
            return false;
        cdc.tx_fifo += sent;
        cdc.tx_used -= sent;
        if (sent != 0)
            memmove(cdc.tx, cdc.tx + sent, cdc.tx_used);
    }
    return true;
}

bool usbip_cdc_submit(const usbip_stage2_header *header, const uint8_t *payload, bool oversized)
{
    uint32_t seqnum = header->base.seqnum;
    uint32_t ep = ntohl(header->base.ep);
    uint32_t direction = ntohl(header->base.direction);
    uint32_t length = ntohl(header->u.cmd_submit.data_length);
    if (!cdc.configuration || (ep == USB_CDC_NOTIFY_EP && direction == USBIP_DIR_OUT))
        return reply(seqnum, USBIP_STALL, NULL, 0);
    if (oversized)
        return reply(seqnum, USBIP_TOO_LARGE, NULL, 0);

    if (direction == USBIP_DIR_OUT) {
        if (!usbip_cdc_port_open())
            return reply(seqnum, USBIP_SHUTDOWN, NULL, 0);
        if (length > sizeof(cdc.tx) - cdc.tx_used) {
            cdc.tx_rejected += length;
            return reply(seqnum, USBIP_NO_SPACE, NULL, 0);
        }
        memcpy(cdc.tx + cdc.tx_used, payload, length);
        cdc.tx_used += length;
        cdc.tx_accepted += length;
        return reply(seqnum, 0, NULL, length);
    }
    if (!length)
        return reply(seqnum, 0, NULL, 0);
    if (ep == USB_CDC_NOTIFY_EP && length < 10)
        return reply(seqnum, USBIP_STALL, NULL, 0);
    struct read_queue *queue = ep == USB_CDC_NOTIFY_EP ? &cdc.notification : &cdc.data;
    if (queue->count == USBIP_CDC_PENDING_MAX)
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

bool usbip_cdc_unlink(const usbip_stage2_header *header)
{
    uint32_t seqnum = header->u.cmd_unlink.seqnum;
    bool removed = remove_sequence(&cdc.data, seqnum) || remove_sequence(&cdc.notification, seqnum);
    // A successful UNLINK replaces the pending SUBMIT's completion.
    usbip_stage2_header response = {0};
    response.base.command = htonl(USBIP_STAGE2_RSP_UNLINK);
    response.base.seqnum = header->base.seqnum;
    response.u.ret_unlink.status = htonl(removed ? USBIP_CANCELLED : 0);
    return send_all(&response, sizeof(response));
}

static uint16_t get_le16(const uint8_t *bytes)
{
    return bytes[0] | (uint16_t)bytes[1] << 8;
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

int usbip_cdc_control(const usbip_stage2_header *header, const uint8_t *payload)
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
        if (value > 1 || index || length || transfer)
            return reply(seqnum, USBIP_STALL, NULL, 0) ? 1 : -1;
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
    if (request == USB_REQ_GET_STATUS && (setup[0] == 0x80 || setup[0] == 0x81 || setup[0] == 0x82))
        return control_reply(header, zero, sizeof(zero), length) ? 1 : -1;
    if (setup[0] == 0x81 && request == USB_REQ_GET_INTERFACE && index < USB_INTERFACE_COUNT)
        return control_reply(header, zero, 1, length) ? 1 : -1;
    if (setup[0] == 0x01 && request == USB_REQ_SET_INTERFACE && index < USB_INTERFACE_COUNT)
        return reply(seqnum, (value || length || transfer) ? USBIP_STALL : 0, NULL, 0) ? 1 : -1;
    if (setup[0] != 0x21 && setup[0] != 0xa1)
        return 0;

    bool is_in = ntohl(header->base.direction) == USBIP_DIR_IN;
    if (cdc.configuration && index == USB_CDC_CONTROL_IF && is_in == (setup[0] == 0xa1)) {
        if (setup[0] == 0xa1 && request == CDC_GET_LINE_CODING && value == 0 && length == 7)
            return control_reply(header, line_coding, sizeof(line_coding), length) ? 1 : -1;
        if (setup[0] == 0x21 && request == CDC_SET_LINE_CODING && value == 0 &&
            length == 7 && transfer == 7) {
            if (!memcmp(payload, line_coding, sizeof(line_coding)))
                return reply(seqnum, 0, NULL, 7) ? 1 : -1;
        }
        if (setup[0] == 0x21 && request == CDC_SET_CONTROL_LINE_STATE &&
            value <= (CDC_DTR | CDC_RTS) && !length && !transfer) {
            uint8_t old = cdc.control_lines;
            bool opening = (value & CDC_DTR) && !(old & CDC_DTR);
            if (opening && !usbip_uart_available())
                return reply(seqnum, USBIP_IO_ERROR, NULL, 0) ? 1 : -1;
            if ((old & CDC_DTR) && !(value & CDC_DTR))
                close_port("dtr");
            if (opening) {
                ++port_session;
                cdc.tx_accepted = cdc.tx_fifo = cdc.tx_rejected = cdc.rx_to_usb = 0;
                cdc.waiting_tx_idle = true;
            }
            cdc.control_lines = value;
            if (!reply(seqnum, 0, NULL, 0))
                return -1;
            if ((old ^ value) & CDC_DTR) {
                cdc.notification_dirty = true;
                if (!(value & CDC_DTR) && !release_reads(&cdc.data, USBIP_CANCELLED))
                    return -1;
            }
            return complete_notification() ? 1 : -1;
        }
    }
    return reply(seqnum, USBIP_STALL, NULL, 0) ? 1 : -1;
}

#endif
