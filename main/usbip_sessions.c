// Independent USB/IP imports on one listener. Stage one owns a peer only
// until a successful enqueue. All further I/O and cleanup run on its worker.
#include <errno.h>
#include <stdint.h>
#include <string.h>

#include "main/wifi_configuration.h"
#include "main/usbip_sessions.h"
#include "main/usbip_server.h"
#include "main/tcp_server.h"
#include "main/websocket_server.h"
#include "main/DAP_handle.h"
#include "components/elaphureLink/elaphureLink_protocol.h"
#include "components/USBIP/usb_dual.h"
#include "components/USBIP/usbip_cdc.h"
#include "components/USBIP/usbip_uart.h"

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "esp_mac.h"
#include "esp_timer.h"
#include "lwip/sockets.h"

#if !USB_NATIVE_CDC || USE_TCP_NETCONN || USE_KCP
#error Dual USB/IP requires high-speed WinUSB and BSD sockets
#endif

enum {
    DAP = 0, CDC = 1, NUM_ROLES = 2,
    USBIP_VERSION = 0x0111,
    ST_NA = 1, ST_DEV_BUSY = 2, ST_DEV_ERR = 3, ST_NODEV = 4,
    HANDSHAKE_US = 2000000, POLL_US = 100000,
};
static const uint32_t OP_REQ = 0x8000U;
typedef struct {
    int fd;
    unsigned generation;
    int64_t deadline;
    uint32_t prefix;
} peer_t;

typedef struct {
    QueueHandle_t inbox;
    peer_t current;  // never read or modified by the listener or the other worker
} channel_t;

static channel_t channels[NUM_ROLES];
static TaskHandle_t startup_task;

static bool expired(const peer_t *peer)
{
#ifdef AIDB_SINGLE_STA_AP
    if (peer->generation != wifi_disconnect_count())
        return true;
#endif
    return peer->deadline && esp_timer_get_time() >= peer->deadline;
}

static bool wait_peer(const peer_t *peer, bool tx)
{
    while (!expired(peer)) {
        int64_t left = peer->deadline ? peer->deadline - esp_timer_get_time() : POLL_US;
        if (left <= 0)
            return false;
        struct timeval timeout = {.tv_usec = left < POLL_US ? (long)left : POLL_US};
        fd_set fds;
        FD_ZERO(&fds);
        FD_SET(peer->fd, &fds);
        int n = select(peer->fd + 1, tx ? NULL : &fds, tx ? &fds : NULL, NULL, &timeout);
        if (n)
            return n > 0;
    }
    return false;
}

static int read_peer(const peer_t *peer, void *data, size_t length)
{
    while (!expired(peer)) {
        int n = recv(peer->fd, data, length, MSG_DONTWAIT);
        if (n >= 0 || errno != EWOULDBLOCK)
            return expired(peer) ? -1 : n;
        if (!wait_peer(peer, false))
            break;
    }
    return -1;
}

static bool read_exact(const peer_t *peer, void *data, size_t length)
{
    uint8_t *p = data;
    while (length) {
        int n = read_peer(peer, p, length);
        if (n <= 0)
            return false;
        p += n;
        length -= n;
    }
    return true;
}

static bool send_exact(const peer_t *peer, const void *data, size_t length)
{
    const uint8_t *p = data;
    while (length && !expired(peer)) {
        int n = send(peer->fd, p, length, MSG_DONTWAIT);
        if (n < 0 && errno == EWOULDBLOCK && wait_peer(peer, true))
            continue;
        if (n <= 0)
            return false;
        p += n;
        length -= n;
    }
    return !length && !expired(peer);
}

int usbip_session_fd(bool serial)
{
    return channels[serial].current.fd;
}

bool usbip_session_lost(bool serial)
{
    const peer_t *peer = &channels[serial].current;
    if (expired(peer))
        return true;
    if (!serial)
        return false;

    // While waiting for CDC OUT space we cannot recv the next payload.
    // lwIP reports a fatal socket error even with unread data queued.
    // Ordinary read readiness (including FIN) must not abort a DTR drain.
    fd_set errors;
    FD_ZERO(&errors);
    FD_SET(peer->fd, &errors);
    struct timeval nowait = {0};
    int n = lwip_select(peer->fd + 1, NULL, NULL, &errors, &nowait);
    return n > 0 || (n < 0 && errno != EINTR);
}

int usbip_session_recv(bool serial, void *data, size_t length)
{
    return read_peer(&channels[serial].current, data, length);
}

bool usbip_session_send(bool serial, const void *data, size_t length)
{
    return send_exact(&channels[serial].current, data, length);
}

static bool reply_header(const peer_t *peer, uint16_t command, uint32_t status)
{
    usbip_stage1_header h = {htons(USBIP_VERSION), htons(command), htonl(status)};
    return send_exact(peer, &h, sizeof(h));
}

static bool device_info(const peer_t *peer, bool serial, bool listing)
{
    usbip_stage1_usb_device device;
    usb_dual_device(serial, &device);
    if (!send_exact(peer, &device, sizeof(device)))
        return false;
    if (!listing)
        return true;
    usbip_stage1_usb_interface interfaces[2];
    unsigned count = usb_dual_interfaces(serial, interfaces);
    return count == device.bNumInterfaces && count > 0 && count <= 2 &&
           send_exact(peer, interfaces, count * sizeof(*interfaces));
}

static bool handoff(peer_t *peer)
{
    if (!read_exact(peer, &peer->prefix, sizeof(peer->prefix)))
        return false;

    uint32_t word = ntohl(peer->prefix);
    uint32_t op = word & 0xffff;
    bool serial = false;
    bool usb = word != EL_LINK_IDENTIFIER;
#ifdef CONFIG_USE_WEBSOCKET_DAP
    usb = usb && word != 0x47455420;  // "GET "
#endif
    if (usb) {
        uint32_t status;
        if (word >> 16 != USBIP_VERSION || !read_exact(peer, &status, sizeof(status)) || status)
            return false;
        if (op == (OP_REQ | USBIP_STAGE1_CMD_DEVICE_LIST)) {
            uint32_t count = htonl(NUM_ROLES);
            if (reply_header(peer, USBIP_STAGE1_CMD_DEVICE_LIST, 0) &&
                send_exact(peer, &count, sizeof(count)) && device_info(peer, DAP, true))
                device_info(peer, CDC, true);
            return false;
        }
        char busid[USBIP_BUSID_SIZE];
        if (op != (OP_REQ | USBIP_STAGE1_CMD_DEVICE_ATTACH) || !read_exact(peer, busid, sizeof(busid)))
            return false;
        usbip_stage1_usb_device device;
        usb_dual_device(DAP, &device);
        if (memcmp(device.busid, busid, sizeof(busid))) {
            usb_dual_device(CDC, &device);
            if (memcmp(device.busid, busid, sizeof(busid))) {
                reply_header(peer, USBIP_STAGE1_CMD_DEVICE_ATTACH, ST_NODEV);
                return false;
            }
            serial = true;
        }
    }

    // Only this task offers peers. The one-slot queue stays full until close
    // AND backend teardown. No lock is held across a socket or UART wait.
    QueueHandle_t inbox = channels[serial].inbox;
    bool busy = uxQueueMessagesWaiting(inbox) != 0;
    if (!busy && !expired(peer) && xQueueSend(inbox, peer, 0) == pdTRUE)
        return true;
    if (usb)
        reply_header(peer, USBIP_STAGE1_CMD_DEVICE_ATTACH, busy ? ST_DEV_BUSY : ST_NA);
    return false;
}

void usbip_sessions_accept(int fd, unsigned generation)
{
    peer_t peer = {.fd = fd, .generation = generation, .deadline = esp_timer_get_time() + HANDSHAKE_US};
    if (!handoff(&peer))
        close(fd);
}

static void legacy_debug(const peer_t *peer)
{
    uint8_t *buffer = usbip_dap_buffer();
    size_t length = sizeof(usbip_stage2_header) + USBIP_CDC_BUFFER_SIZE;
    memcpy(buffer, &peer->prefix, sizeof(peer->prefix));
    kSock = peer->fd; // Private to the debug worker while using a legacy protocol.
    if (ntohl(peer->prefix) == EL_LINK_IDENTIFIER) {
        el_dap_work(buffer, length);
        el_process_buffer_free();
    }
#ifdef CONFIG_USE_WEBSOCKET_DAP
    else {
        websocket_worker(peer->fd, buffer, length);
    }
#endif
    kSock = -1;
}

static void serve(peer_t *peer, bool serial)
{
    bool usb = ntohl(peer->prefix) == ((USBIP_VERSION << 16) | OP_REQ | USBIP_STAGE1_CMD_DEVICE_ATTACH);
    if (!expired(peer)) {
        bool ready = serial ? usbip_uart_available() : dap_session_ready();
        if (!ready) {
            if (usb)
                reply_header(peer, USBIP_STAGE1_CMD_DEVICE_ATTACH, serial ? ST_DEV_ERR : ST_DEV_BUSY);
        } else if (!expired(peer) && (!usb ||
                   (reply_header(peer, USBIP_STAGE1_CMD_DEVICE_ATTACH, 0) && device_info(peer, serial, false)))) {
            peer->deadline = 0; // A healthy debug session may stay at a breakpoint indefinitely.
            if (usb)
                usbip_run_device(serial);
            else
                legacy_debug(peer);
            close(peer->fd);
            if (serial)
                usbip_cdc_reset();
            else
                dap_end_session();
            return;
        }
    }
    close(peer->fd);
}

static void session_worker(void *arg)
{
    channel_t *channel = arg;
    for (;;) {
        if (xQueuePeek(channel->inbox, &channel->current, portMAX_DELAY) != pdTRUE)
            continue;
        if (channel->current.fd < 0) {
            // Startup rollback. No further references to channel or queue.
            xTaskNotifyGive(startup_task);
            vTaskDelete(NULL);
            return;
        }
        serve(&channel->current, channel == &channels[CDC]);
        peer_t retired;
        xQueueReceive(channel->inbox, &retired, portMAX_DELAY);
    }
}

bool usbip_sessions_start(int affinity)
{
    uint8_t mac[6];
    if (esp_efuse_mac_get_default(mac) != ESP_OK || !usb_dual_init(mac))
        return false;

    startup_task = xTaskGetCurrentTaskHandle();
    unsigned started = 0;
    for (unsigned i = 0; i < NUM_ROLES; ++i) {
        channel_t *channel = &channels[i];
        channel->inbox = xQueueCreate(1, sizeof(peer_t));
        if (!channel->inbox ||
            xTaskCreate(session_worker, i == CDC ? "usbip_cdc" : "usbip_dap", 5120,
                        channel, 14, NULL) != pdPASS)
            goto rollback;
        ++started;
    }
    if (!dap_start(affinity))
        goto rollback;
    usbip_uart_init(); // DAP remains usable if the UART hardware is unavailable.
    return true;

rollback:
    // There is no listener yet, so all started workers have empty inboxes.
    while (started) {
        peer_t stop = {.fd = -1};
        xQueueSend(channels[--started].inbox, &stop, portMAX_DELAY);
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
    }
    for (unsigned i = NUM_ROLES; i; --i) {
        channel_t *channel = &channels[i - 1];
        if (channel->inbox)
            vQueueDelete(channel->inbox);
        channel->inbox = NULL;
    }
    return false;
}
