#include <stdint.h>
#include <string.h>

#include "main/usbip_server.h"
#include "main/kcp_server.h"
#include "main/tcp_netconn.h"
#include "main/DAP_handle.h"
#include "main/wifi_configuration.h"
#include "main/tcp_server.h"

#include "components/USBIP/usb_handle.h"
#include "components/USBIP/usb_descriptor.h"
#include "components/USBIP/usbip_cdc.h"
#if USB_NATIVE_CDC
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "components/DAP/include/DAP.h"
#include "main/dap_command_size.h"
#endif

#include "lwip/err.h"
#include "lwip/sockets.h"
#include "lwip/sys.h"
#include <lwip/netdb.h>

#ifndef likely
#define likely(x)      __builtin_expect(!!(x), 1)
#endif

#ifndef unlikely
#define unlikely(x)    __builtin_expect(!!(x), 0)
#endif

static const char exported_busid[USBIP_BUSID_SIZE] = "1-1";

// attach helper function
static int read_stage1_command(uint8_t *buffer, uint32_t length);
static void handle_device_list(uint8_t *buffer, uint32_t length);
static int handle_device_attach(uint8_t *buffer, uint32_t length);
static void send_stage1_header(uint16_t command, uint32_t status);
static void send_device_list();
static void send_device_info();
static void send_interface_info();

// emulate helper function
static void pack(void *data, int size);
static void unpack(void *data, int size);

#if !USB_NATIVE_CDC
static void handle_unlink(usbip_stage2_header *header);
// unlink helper function
static void send_stage2_unlink(usbip_stage2_header *req_header);
#endif

int usbip_network_send(int s, const void *dataptr, size_t size, int flags) {
#if (USE_KCP == 1)
    return kcp_network_send(dataptr, size);
#elif (USE_TCP_NETCONN == 1)
    return tcp_netconn_send(dataptr, size);
#else // BSD style
    const uint8_t *bytes = dataptr;
    size_t sent = 0;
    while (sent < size) {
        int n = tcp_peer_send(s, bytes + sent, size - sent, flags);
        if (n <= 0 || (size_t)n > size - sent)
            return -1; // This stream cannot be used for another reply.
        sent += n;
    }
    return (int)sent;
#endif
}

// Stage 1 and the legacy control callbacks return void. Latch their
// first write failure until the single socket worker exits this import.
static bool control_send_failed;

static void send_control_bytes(const void *data, size_t size)
{
    if (!control_send_failed && usbip_network_send(kSock, data, size, 0) < 0)
        control_send_failed = true;
}

static int attach(uint8_t *buffer, uint32_t length)
{
    int command = read_stage1_command(buffer, length);
    if (command < 0)
    {
        return -1;
    }

    switch (command)
    {
    case USBIP_STAGE1_CMD_DEVICE_LIST: // OP_REQ_DEVLIST
        handle_device_list(buffer, length);
        break;

    case USBIP_STAGE1_CMD_DEVICE_ATTACH: // OP_REQ_IMPORT
        return handle_device_attach(buffer, length);

    default:
        os_printf("attach Unknown command: %d\r\n", command);
        return -1;
    }
    return 0;
}

static int read_stage1_command(uint8_t *buffer, uint32_t length)
{
    if (length < sizeof(usbip_stage1_header))
    {
        return -1;
    }
    usbip_stage1_header *req = (usbip_stage1_header *)buffer;
    uint16_t expected = (length == sizeof(*req)) ? USBIP_STAGE1_CMD_DEVICE_LIST
                                                 : USBIP_STAGE1_CMD_DEVICE_ATTACH;
    if (ntohs(req->command) != (0x8000U | expected) || req->status)
        return -1;
    return expected;
}

static void handle_device_list(uint8_t *buffer, uint32_t length)
{
    os_printf("Handling dev list request...\r\n");
    send_stage1_header(USBIP_STAGE1_CMD_DEVICE_LIST, 0);
    send_device_list();
}

static int handle_device_attach(uint8_t *buffer, uint32_t length)
{
    os_printf("Handling dev attach request...\r\n");

    // OP_REQ_IMPORT must name the exact NUL-padded ID from OP_REP_DEVLIST.
    if (length != sizeof(usbip_stage1_header) + sizeof(exported_busid) ||
        memcmp(buffer + sizeof(usbip_stage1_header), exported_busid, sizeof(exported_busid))) {
        send_stage1_header(USBIP_STAGE1_CMD_DEVICE_ATTACH, 4); // ST_NODEV
        return -1; // no device body, no transition to WAIT_URB
    }

    send_stage1_header(USBIP_STAGE1_CMD_DEVICE_ATTACH, 0);
    send_device_info();
    return 0;
}

static void send_stage1_header(uint16_t command, uint32_t status)
{
    os_printf("Sending header...\r\n");
    usbip_stage1_header header;
    header.version = htons(273); ////TODO:  273???
    // may be : https://github.com/Oxalin/usbip_windows/issues/4

    header.command = htons(command);
    header.status = htonl(status);

    send_control_bytes(&header, sizeof(header));
}

static void send_device_list()
{
    os_printf("Sending device list...\r\n");

    // send device list size:
    os_printf("Sending device list size...\r\n");
    usbip_stage1_response_devlist response_devlist;

    // we have only 1 device, so:
    response_devlist.list_size = htonl(1);

    send_control_bytes(&response_devlist, sizeof(response_devlist));

    // may be foreach:

    {
        // send device info:
        send_device_info();
        // send device interfaces: // (1)
        send_interface_info();
    }
}

static void send_device_info()
{
    os_printf("Sending device info...\r\n");
    usbip_stage1_usb_device device = {0};

    strcpy(device.path, "/sys/devices/pci0000:00/0000:00:01.2/usb1/1-1");
    memcpy(device.busid, exported_busid, sizeof(exported_busid));

    device.busnum = htonl(1);
    device.devnum = htonl(1);
    device.speed = htonl(3); // See usb_device_speed enum

    device.idVendor = htons(USBD0_DEV_DESC_IDVENDOR);
    device.idProduct = htons(USBD0_DEV_DESC_IDPRODUCT);
    device.bcdDevice = htons(USBD0_DEV_DESC_BCDDEVICE);

    device.bDeviceClass = USB_DEVICE_CLASS;
    device.bDeviceSubClass = USB_DEVICE_SUBCLASS;
    device.bDeviceProtocol = USB_DEVICE_PROTOCOL;

    device.bConfigurationValue = 1;
    device.bNumConfigurations = 1;
    device.bNumInterfaces = USB_INTERFACE_COUNT;

    send_control_bytes(&device, sizeof(device));
}

static void send_interface_info()
{
    os_printf("Sending interface info...\r\n");
    static const usbip_stage1_usb_interface interfaces[USB_INTERFACE_COUNT] = {
        {USBD_CUSTOM_CLASS0_IF0_CLASS, USBD_CUSTOM_CLASS0_IF0_SUBCLASS,
         USBD_CUSTOM_CLASS0_IF0_PROTOCOL, 0},
#if USB_NATIVE_CDC
        {USB_CDC_CONTROL_CLASS, USB_CDC_CONTROL_SUBCLASS, USB_CDC_CONTROL_PROTOCOL, 0},
        {USB_CDC_DATA_CLASS, 0, 0, 0},
#endif
    };
    send_control_bytes(interfaces, sizeof(interfaces));
}

#if USB_NATIVE_CDC
// One socket task owns these reads. A paired read reserves its command
// until the reply is sent or discarded, even after a successful UNLINK.
// Surplus reads complete empty in FIFO order and cannot claim future replies.
static struct pending_dap_read {
    uint32_t seqnum, devid;
    int32_t capacity;
    bool paired, cancelled;
} dap_reads[DAP_PACKET_COUNT];
static unsigned dap_read_count, dap_reserved;

static void defer_dap_read(const usbip_stage2_header *header, bool paired)
{
    dap_reads[dap_read_count++] = (struct pending_dap_read){
        header->base.seqnum, header->base.devid, header->u.cmd_submit.data_length, paired, false};
    if (paired)
        ++dap_reserved;
}

static bool cancel_dap_read(uint32_t seqnum)
{
    for (unsigned i = 0; i < dap_read_count; ++i) {
        if (!dap_reads[i].cancelled && dap_reads[i].seqnum == seqnum) {
            if (dap_reads[i].paired) {
                dap_reads[i].cancelled = true; // consume its eventual reply
            } else {
                --dap_read_count;
                memmove(&dap_reads[i], &dap_reads[i + 1], (dap_read_count - i) * sizeof(*dap_reads));
            }
            return true;
        }
    }
    return false;
}

static bool service_dap_reads(unsigned *outstanding)
{
    // The TCP receive buffer may already contain a partial header or payload.
    static struct {
        usbip_stage2_header header;
        uint8_t payload[DAP_PACKET_SIZE];
    } reply;
    while (dap_read_count) {
        struct pending_dap_read *read = &dap_reads[0];
        reply.header = (usbip_stage2_header){0};
        reply.header.base.seqnum = read->seqnum;
        reply.header.base.devid = read->devid;
        reply.header.base.direction = htonl(USBIP_DIR_IN);
        reply.header.base.ep = htonl(1);
        reply.header.u.cmd_submit.data_length = read->capacity;
        if (read->paired) {
            int result = fast_reply(read->cancelled ? NULL : (uint8_t *)&reply, 0, 1);
            if (result < 0)
                break;
            if (!result)
                return false;
            --dap_reserved;
            --*outstanding;
        } else if (!read->cancelled && !send_stage2_submit_data_fast(&reply.header, NULL, 0)) {
            return false;
        }
        --dap_read_count;
        memmove(dap_reads, dap_reads + 1, dap_read_count * sizeof(*dap_reads));
    }
    return true;
}
#endif

static int recv_urb(uint8_t *bytes, size_t length, unsigned *outstanding)
{
#if USB_NATIVE_CDC
    while (usbip_cdc_needs_service() || dap_read_count) {
        if (tcp_peer_lost() || !service_dap_reads(outstanding) || !usbip_cdc_service()) {
            errno = EIO;
            return -1;
        }
        fd_set ready;
        FD_ZERO(&ready);
        FD_SET(kSock, &ready);
        struct timeval timeout = {.tv_usec = 2000};
        int result = select(kSock + 1, &ready, NULL, NULL, &timeout);
        if (result < 0)
            return -1;
        if (result > 0)
            break;
    }
#endif
    return tcp_peer_recv(kSock, bytes, length, 0);
}

static int usbip_urb_process(uint8_t *base, uint32_t length)
{
    usbip_stage2_header *header = (usbip_stage2_header *)base;
    uint8_t *data;
    uint32_t command, dir, ep;
    uint32_t unlink_count = 0;
    bool may_has_data;
    int sz, ret;
    unsigned dap_req_num = 0;
#if USB_NATIVE_CDC
    unsigned queued = 0;
    dap_reserved = dap_read_count = 0;
#endif
    if (length <= sizeof(*header))
        return -1;
    uint32_t payload_capacity = length - sizeof(*header);

    while (1) {
        if (control_send_failed)
            return -1;
        // header
        data = base;
        sz = 48; // for USBIP_CMD_SUBMIT/USBIP_CMD_UNLINK
        do {
            ret = recv_urb(data, sz, &dap_req_num);
            if (ret <= 0)
                goto out;
            sz -= ret;
            data += ret;
        } while (sz > 0);

        command = ntohl(header->base.command);
        dir = ntohl(header->base.direction);
        ep = ntohl(header->base.ep);
        if (command == USBIP_STAGE2_REQ_SUBMIT && dir > USBIP_DIR_IN)
            return -1;
        may_has_data = (command == USBIP_STAGE2_REQ_SUBMIT && dir == USBIP_DIR_OUT);
        uint32_t remaining = may_has_data ? ntohl(header->u.cmd_submit.data_length) : 0;
        if (remaining > INT32_MAX)
            return -1;
        bool oversized = remaining > payload_capacity;
#if USB_NATIVE_CDC
        bool writing = ep == USB_CDC_DATA_EP && remaining && usbip_cdc_port_open() &&
                       remaining <= USBIP_CDC_MAX_WRITE;
        if (writing) {
            // Never reject a valid bulk OUT for transient pressure. At the
            // admission limit leave its body in TCP and service existing work.
            while (!usbip_cdc_can_write(remaining)) {
                if (tcp_peer_lost() || !service_dap_reads(&dap_req_num) || !usbip_cdc_service())
                    return -1;
                vTaskDelay(1);
            }
            oversized = false;
        }
#endif
        if (oversized) {
#if USB_NATIVE_CDC
            if (ep != USB_CDC_DATA_EP)
                return -1;
#else
            return -1;
#endif
        }

        while (remaining) {
            uint32_t chunk = remaining < payload_capacity ? remaining : payload_capacity;
#if USB_NATIVE_CDC
            if (writing)
                data = usbip_cdc_write_span(ntohl(header->u.cmd_submit.data_length) - remaining, &chunk);
#endif
            ret = recv_urb(data, chunk, &dap_req_num);
            if (ret <= 0)
                goto out;
            remaining -= ret;
            // Consume oversized CDC writes to keep the TCP stream framed.
            if (!oversized)
                data += ret;
        }

        if (likely(command == USBIP_STAGE2_REQ_SUBMIT)) {
#if USB_NATIVE_CDC
            // The ACM and debug interfaces share one USB configuration.
            if ((ep == 1 || ep == 2) && !usbip_cdc_configured()) {
                unpack(base, sizeof(*header));
                send_stage2_submit(header, -32, 0); // EPIPE
                continue;
            }
            if (ep == 1 && dir == USBIP_DIR_IN && dap_read_count) {
                if (dap_read_count == DAP_PACKET_COUNT) {
                    unpack(base, sizeof(*header));
                    send_stage2_submit(header, -28, 0); // ENOSPC
                } else {
                    defer_dap_read(header, dap_req_num > dap_reserved && header->u.cmd_submit.data_length != 0);
                }
                continue;
            }
#endif
            // Zero-length transfers complete USB framing only. Do not
            // enqueue stale data or consume a pending response.
            if (ep == 1 && header->u.cmd_submit.data_length == 0) {
                if (!send_stage2_submit_data_fast(header, NULL, 0))
                    return -1;
                continue;
            }
            if (likely(ep == 1 && dir == USBIP_DIR_IN)) {
#if USB_NATIVE_CDC
                // Give short commands one scheduler tick. Continue servicing
                // the socket even with DTR low: the host may open CDC next.
                int result = fast_reply(base, 1, dap_req_num);
                if (result < 0) {
                    defer_dap_read(header, true);
                    continue;
                }
                if (!result)
                    return -1;
#else
                if (fast_reply(base, portMAX_DELAY, dap_req_num) <= 0)
                    return -1;
#endif
                if (dap_req_num > 0)
                    dap_req_num--;
            } else if (likely(ep == 1 && dir == USBIP_DIR_OUT)) {
                uint32_t size = ntohl(header->u.cmd_submit.data_length);
                if (size > DAP_PACKET_SIZE || payload_capacity < DAP_PACKET_SIZE) {
                    unpack(base, sizeof(*header));
                    send_stage2_submit(header, -90, 0); // EMSGSIZE
                    continue;
                }
#if USB_NATIVE_CDC
                const uint8_t *request = base + sizeof(*header);
                if (request[0] == ID_DAP_TransferAbort) {
                    // Interrupt the active transfer even with a full window.
                    // Only acknowledge USB OUT. Do not publish queued commands
                    // or consume a DAP reply slot. Each transfer clears on entry.
                    DAP_TransferAbort = 1U;
                    if (!send_stage2_submit_data_fast(header, NULL, size))
                        return -1;
                    continue;
                }
#endif
                // Count accepted requests across both queues, including
                // the command being executed and replies awaiting a read.
                if (dap_req_num >= DAP_PACKET_COUNT) {
                    unpack(base, sizeof(*header));
                    send_stage2_submit(header, -28, 0); // ENOSPC
                    continue;
                }
                unsigned publish = 1;
#if USB_NATIVE_CDC
                // Keep QueueCommands at the tail of this session's input ring,
                // without worker notifications. Reserve room for a trigger even
                // if the host only sends QueueCommands and never reads.
                bool queue = request[0] == ID_DAP_QueueCommands;
                if (queue && queued + 1 >= DAP_PACKET_COUNT) {
                    unpack(base, sizeof(*header));
                    send_stage2_submit(header, -28, 0); // ENOSPC
                    continue;
                }
                if (!dap_packet_valid(request, size, queued != 0)) {
                    unpack(base, sizeof(*header));
                    send_stage2_submit(header, -22, 0); // EINVAL, retain earlier packets
                    continue;
                }
                if (queue) {
                    ++queued;
                    publish = 0;
                } else {
                    publish += queued;
                    queued = 0;
                }
#endif
                // Queue items have a fixed size. Never pass bytes left by
                // a previous URB to the command decoder.
                memset(base + sizeof(*header) + size, 0, DAP_PACKET_SIZE - size);
                dap_req_num++;
                if (!handle_dap_data_request(header, length, publish))
                    return -1;
#if USB_NATIVE_CDC
            } else if (ep == USB_CDC_DATA_EP || ep == USB_CDC_NOTIFY_EP) {
                if (!usbip_cdc_submit(header, oversized))
                    return -1;
#endif
            } else if (ep == 0) {
                const uint8_t *setup = header->u.cmd_submit.setup;
                if ((setup[6] || setup[7] || header->u.cmd_submit.data_length) &&
                    (setup[0] >> 7) != dir) {
                    unpack(base, sizeof(*header));
                    send_stage2_submit(header, -32, 0); // EPIPE
                    continue;
                }
#if USB_NATIVE_CDC
                int handled = usbip_cdc_control(header, base + sizeof(*header), dap_req_num > 0);
                if (handled < 0)
                    return -1;
                if (handled)
                    continue;
#endif
                unpack(base, sizeof(usbip_stage2_header));
                handleUSBControlRequest(header);
            } else {
                // The WinUSB descriptor exposes 0x82 but no SWO samples.
                // The regular completion helper expects host-order fields.
                unpack(base, sizeof(*header));
                int32_t status = -32; // -EPIPE: no such endpoint or direction
#if USE_WINUSB
                if (ep == 2 && dir == USBIP_DIR_IN)
                    status = 0;
#endif
                send_stage2_submit(header, status, 0);
            }
        } else if (command == USBIP_STAGE2_REQ_UNLINK) {
            if (unlink_count == 0 || unlink_count % 100 == 0)
                os_printf("unlink\r\n");
            unlink_count++;
#if USB_NATIVE_CDC
            bool cancelled = cancel_dap_read(header->u.cmd_unlink.seqnum);
            if (!usbip_cdc_unlink(header, cancelled))
                return -1;
#else
            unpack(base, sizeof(usbip_stage2_header));
            handle_unlink(header);
#endif
        } else {
            os_printf("emulate unknown command:%u\r\n", (unsigned int)command);
            return -1;
        }
    }

out:
    if (ret < 0)
        os_printf("recv failed: errno %d\r\n", errno);
    return ret;
}

int usbip_worker(uint8_t *base, uint32_t length, enum usbip_server_state_t *state)
{
    control_send_failed = false;
    uint8_t *data;
    int pre_read_sz = 4;
    int sz, ret;

    // OP_REQ_DEVLIST status field
    if (*state == WAIT_DEVLIST) {
        data = base + 4;
        sz = 8 - pre_read_sz;
        do {
            ret = tcp_peer_recv(kSock, data, sz, 0);
            if (ret <= 0)
                return ret;
            sz -= ret;
            data += ret;
        } while (sz > 0);

        ret = attach(base, 8);
        if (control_send_failed)
            return -1;
        if (ret)
            return ret;

        pre_read_sz = 0;
    }

    *state = WAIT_IMPORT;
    // OP_REQ_IMPORT
    data = base + pre_read_sz;
    sz = 40 - pre_read_sz;
    do {
        ret = tcp_peer_recv(kSock, data, sz, 0);
        if (ret <= 0)
            return ret;
        sz -= ret;
        data += ret;
    } while (sz > 0);

    ret = attach(base, 40);
    if (control_send_failed)
        return -1;
    if (ret)
        return ret;

    // URB process
    *state = WAIT_URB;
#if USB_NATIVE_CDC
    usbip_cdc_reset();
#endif
    ret = usbip_urb_process(base, length);
#if USB_NATIVE_CDC
    usbip_cdc_reset();
#endif
    if (ret) {
        *state = WAIT_DEVLIST;
        return ret;
    }

    return 0;
}

/**
 * @brief Pack the following packets(Offset 0x00 - 0x28):
 *       - cmd_submit
 *       - ret_submit
 *       - cmd_unlink
 *       - ret_unlink
 *
 * @param data Point to packets header
 * @param size Packets header size
 */
static void pack(void *data, int size)
{

    // Ignore the setup field
    int sz = (size / sizeof(uint32_t)) - 2;
    uint32_t *ptr = (uint32_t *)data;

    for (int i = 0; i < sz; i++)
    {

        ptr[i] = htonl(ptr[i]);
    }
}

/**
 * @brief Unack the following packets(Offset 0x00 - 0x28):
 *       - cmd_submit
 *       - ret_submit
 *       - cmd_unlink
 *       - ret_unlink
 *
 * @param data Point to packets header
 * @param size  packets header size
 */
static void unpack(void *data, int size)
{

    // Ignore the setup field
    int sz = (size / sizeof(uint32_t)) - 2;
    uint32_t *ptr = (uint32_t *)data;

    for (int i = 0; i < sz; i++)
    {
        ptr[i] = ntohl(ptr[i]);
    }
}

void send_stage2_submit(usbip_stage2_header *req_header, int32_t status, int32_t data_length)
{

    req_header->base.command = USBIP_STAGE2_RSP_SUBMIT;
    req_header->base.direction = !(req_header->base.direction);

    memset(&(req_header->u.ret_submit), 0, sizeof(usbip_stage2_header_ret_submit));

    req_header->u.ret_submit.status = status;
    req_header->u.ret_submit.data_length = data_length;
    // already unpacked
    pack(req_header, sizeof(usbip_stage2_header));
    send_control_bytes(req_header, sizeof(*req_header));
}

void send_stage2_submit_data(usbip_stage2_header *req_header, int32_t status, const void *const data, int32_t data_length)
{

    send_stage2_submit(req_header, status, data_length);

    if (data_length)
    {
        send_control_bytes(data, data_length);
    }
}

bool send_stage2_submit_data_fast(usbip_stage2_header *req_header, const void *const data, int32_t data_length)
{
    uint8_t * send_buf = (uint8_t *)req_header;
    const uint32_t capacity = ntohl(req_header->u.cmd_submit.data_length);

    req_header->base.command = PP_HTONL(USBIP_STAGE2_RSP_SUBMIT);
    req_header->base.direction = htonl(!(req_header->base.direction));

    memset(&(req_header->u.ret_submit), 0, sizeof(usbip_stage2_header_ret_submit));
    if (data && (capacity > INT32_MAX || (uint32_t)data_length > capacity ||
                 (uint32_t)data_length > DAP_PACKET_SIZE)) {
        // One read completes one DAP reply. Never spill into the next read.
        req_header->u.ret_submit.status = htonl(-75); // EOVERFLOW
        data_length = 0;
    }
    req_header->u.ret_submit.data_length = htonl(data_length);

    // An OUT completion reports a byte count without carrying reply data.
    size_t send_length = sizeof(usbip_stage2_header);
    if (data && data_length) {
        memcpy(&send_buf[send_length], data, data_length);
        send_length += data_length;
    }
    return usbip_network_send(kSock, send_buf, send_length, 0) >= 0;
}


#if !USB_NATIVE_CDC
static void handle_unlink(usbip_stage2_header *header)
{
    handle_dap_unlink();
    send_stage2_unlink(header);
}

static void send_stage2_unlink(usbip_stage2_header *req_header)
{

    req_header->base.command = USBIP_STAGE2_RSP_UNLINK;
    req_header->base.direction = USBIP_DIR_OUT;

    memset(&(req_header->u.ret_unlink), 0, sizeof(usbip_stage2_header_ret_unlink));

    // To be more precise, the value is `-ECONNRESET`, but usbip-win only cares if it is a
    // non zero value. A non-zero value indicates that our UNLINK operation was "successful",
    // but the host driver's may behave differently, or may even ignore this state. For consistent
    // behavior, we use non-zero value here. See also comments regarding `handle_dap_unlink()`.
    req_header->u.ret_unlink.status = -1;

    pack(req_header, sizeof(usbip_stage2_header));

    send_control_bytes(req_header, sizeof(*req_header));
}
#endif
