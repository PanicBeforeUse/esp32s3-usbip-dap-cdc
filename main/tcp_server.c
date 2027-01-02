/**
 * @file tcp_server.c
 * @brief Handle main tcp tasks
 * @version 0.1
 * @date 2020-01-22
 *
 * @copyright Copyright (c) 2020
 *
 */
#include <errno.h>
#include <string.h>
#include <stdint.h>
#include <sys/param.h>

#include "main/wifi_configuration.h"
#include "main/tcp_server.h"
#ifdef CONFIG_AIDB_DUAL_USB
#include "main/usbip_sessions.h"
#endif
#include "main/usbip_server.h"
#include "main/websocket_server.h"
#include "main/DAP_handle.h"

#include "components/elaphureLink/elaphureLink_protocol.h"
#include "components/USBIP/usbip_cdc.h"
#include "components/USBIP/usbip_uart.h"

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/event_groups.h"
#include "esp_system.h"
#include "esp_wifi.h"
#ifdef CONFIG_IDF_TARGET_ESP8266
    #include "esp_event_loop.h"
#endif
#include "esp_log.h"
#include "nvs_flash.h"

#include "lwip/err.h"
#include "lwip/sockets.h"
#include "lwip/sys.h"
#include <lwip/netdb.h>

int kSock = -1;

#ifdef AIDB_SINGLE_STA_AP
// The listener and all clients in its backlog share one association.
// Refreshing this value after accept could revive a queued, disconnected peer.
static unsigned peer_generation;

bool tcp_peer_lost(void)
{
    return peer_generation != wifi_disconnect_count();
}

#ifndef CONFIG_AIDB_DUAL_USB
// Poll only for a change of association. No application traffic is required
// to keep a healthy session alive, including while the target is halted.
static bool wait_for_peer(int fd, bool writing)
{
    while (!tcp_peer_lost()) {
        fd_set ready;
        FD_ZERO(&ready);
        FD_SET(fd, &ready);
        struct timeval timeout = {.tv_usec = 250000};
        int n = select(fd + 1, writing ? NULL : &ready, writing ? &ready : NULL, NULL, &timeout);
        if (n)
            return n > 0;
    }
    return false;
}

int tcp_peer_recv(int fd, void *data, size_t length, int flags)
{
    while (!tcp_peer_lost()) {
        int n = recv(fd, data, length, flags | MSG_DONTWAIT);
        if (n >= 0 || errno != EWOULDBLOCK)
            return tcp_peer_lost() ? -1 : n;
        if (!wait_for_peer(fd, false))
            break;
    }
    return -1;
}

int tcp_peer_send(int fd, const void *data, size_t length, int flags)
{
    while (!tcp_peer_lost()) {
        int n = send(fd, data, length, flags | MSG_DONTWAIT);
        if (n >= 0 || errno != EWOULDBLOCK)
            return tcp_peer_lost() ? -1 : n;
        if (!wait_for_peer(fd, true))
            break;
    }
    return -1;
}
#endif
#endif

void tcp_server_task(void *pvParameters)
{
    char addr_str[128];
    int addr_family;
    int ip_protocol;
#ifndef CONFIG_AIDB_DUAL_USB
#if USB_NATIVE_CDC
    // A CDC URB may hold several USB packets; keep it off the task stack.
    static _Alignas(uint32_t) uint8_t tcp_rx_buffer[sizeof(usbip_stage2_header) + USBIP_CDC_BUFFER_SIZE];
    usbip_uart_init();
#else
    uint8_t tcp_rx_buffer[1500] = {0};
#endif
    enum usbip_server_state_t usbip_state = WAIT_DEVLIST;
    uint8_t *data;
    int header;
    int ret, sz;
#endif

    int on = 1;
    while (1)
    {

#ifdef CONFIG_EXAMPLE_IPV4
        struct sockaddr_in destAddr;
        destAddr.sin_addr.s_addr = htonl(INADDR_ANY);
        destAddr.sin_family = AF_INET;
        destAddr.sin_port = htons(PORT);
        addr_family = AF_INET;
        ip_protocol = IPPROTO_IP;
        inet_ntoa_r(destAddr.sin_addr, addr_str, sizeof(addr_str) - 1);
#else // IPV6
        struct sockaddr_in6 destAddr;
        bzero(&destAddr.sin6_addr.un, sizeof(destAddr.sin6_addr.un));
        destAddr.sin6_family = AF_INET6;
        destAddr.sin6_port = htons(PORT);
        addr_family = AF_INET6;
        ip_protocol = IPPROTO_IPV6;
        inet6_ntoa_r(destAddr.sin6_addr, addr_str, sizeof(addr_str) - 1);
#endif

        int listen_sock = socket(addr_family, SOCK_STREAM, ip_protocol);
        if (listen_sock < 0)
        {
            os_printf("Unable to create socket: errno %d\r\n", errno);
            goto restart_listener;
        }
        os_printf("Socket created\r\n");

        setsockopt(listen_sock, SOL_SOCKET, SO_KEEPALIVE, (void *)&on, sizeof(on));
        setsockopt(listen_sock, IPPROTO_TCP, TCP_NODELAY, (void *)&on, sizeof(on));
#ifdef AIDB_SINGLE_STA_AP
        // lwIP inherits REUSEADDR on accepted sockets, so set it before the
        // first bind. An unacknowledged FIN must not block a fresh listener.
        struct timeval timeout = {.tv_usec = 100000};
        if (setsockopt(listen_sock, SOL_SOCKET, SO_REUSEADDR, &on, sizeof(on)) ||
            setsockopt(listen_sock, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)))
            goto restart_listener;
#endif

        int err = bind(listen_sock, (struct sockaddr *)&destAddr, sizeof(destAddr));
        if (err != 0)
        {
            os_printf("Socket unable to bind: errno %d\r\n", errno);
            goto restart_listener;
        }
        os_printf("Socket binded\r\n");

#ifdef AIDB_SINGLE_STA_AP
        peer_generation = wifi_disconnect_count();
#elif defined(CONFIG_AIDB_DUAL_USB)
        const unsigned peer_generation = 0;
#endif
#ifdef CONFIG_AIDB_DUAL_USB
        err = listen(listen_sock, 2);
#else
        err = listen(listen_sock, 1);
#endif
        if (err != 0)
        {
            os_printf("Error occured during listen: errno %d\r\n", errno);
            goto restart_listener;
        }
        os_printf("Socket listening\r\n");

#ifdef CONFIG_EXAMPLE_IPV6
        struct sockaddr_in6 sourceAddr; // Large enough for both IPv4 or IPv6
#else
        struct sockaddr_in sourceAddr;
#endif
        while (!tcp_peer_lost())
        {
            uint32_t addrLen = sizeof(sourceAddr);
            int client = accept(listen_sock, (struct sockaddr *)&sourceAddr, &addrLen);
            if (client < 0)
            {
#ifdef AIDB_SINGLE_STA_AP
                if (errno == EWOULDBLOCK)
                    continue;  // only poll for an association change
#endif
                // A queued peer can disappear before lwIP reads its address.
                // Keep the listener: rebinding can collide with an earlier FIN.
                if (errno == ENOTCONN || errno == ECONNABORTED || errno == ECONNRESET)
                    continue;
                os_printf("Unable to accept connection: errno %d\r\n", errno);
                goto restart_listener;
            }
            if (tcp_peer_lost()) {
                close(client);
                break;
            }
#ifndef CONFIG_AIDB_DUAL_USB
            if (!dap_session_ready()) {
                close(client);
                continue;
            }
#endif
            setsockopt(client, SOL_SOCKET, SO_KEEPALIVE, (void *)&on, sizeof(on));
            setsockopt(client, IPPROTO_TCP, TCP_NODELAY, (void *)&on, sizeof(on));
#ifdef AIDB_SINGLE_STA_AP
            // Also detect a lost TCP peer while the station remains associated.
            int idle = 10, interval = 3, count = 3;
            if (setsockopt(client, IPPROTO_TCP, TCP_KEEPIDLE, &idle, sizeof(idle)) ||
                setsockopt(client, IPPROTO_TCP, TCP_KEEPINTVL, &interval, sizeof(interval)) ||
                setsockopt(client, IPPROTO_TCP, TCP_KEEPCNT, &count, sizeof(count))) {
                close(client);
                continue;
            }
#endif
            os_printf("Socket accepted\r\n");

#ifdef CONFIG_AIDB_DUAL_USB
            usbip_sessions_accept(client, peer_generation);
#else
            kSock = client;
            // Read header
            sz = 4;
            data = &tcp_rx_buffer[0];
            do {
                ret = tcp_peer_recv(kSock, data, sz, 0);
                if (ret <= 0)
                    goto cleanup;
                sz -= ret;
                data += ret;
            } while (sz > 0);

            header = *((int *)(tcp_rx_buffer));
            header = ntohl(header);

            if (header == EL_LINK_IDENTIFIER) {
                el_dap_work(tcp_rx_buffer, sizeof(tcp_rx_buffer));
            } else if ((header & 0xFFFF) == 0x8003 ||
                       (header & 0xFFFF) == 0x8005) { // usbip OP_REQ_DEVLIST/OP_REQ_IMPORT
                if ((header & 0xFFFF) == 0x8005)
                    usbip_state = WAIT_DEVLIST;
                else
                    usbip_state = WAIT_IMPORT;
                usbip_worker(tcp_rx_buffer, sizeof(tcp_rx_buffer), &usbip_state);
            } else if (header == 0x47455420) { // string "GET "
#ifdef CONFIG_USE_WEBSOCKET_DAP
                websocket_worker(kSock, tcp_rx_buffer, sizeof(tcp_rx_buffer));
#endif
            } else {
                os_printf("Unknown protocol\n");
            }

cleanup:
            if (kSock != -1)
            {
                os_printf("Shutting down socket and restarting...\r\n");
                close(kSock);
                kSock = -1;

                el_process_buffer_free();
                dap_end_session();
            }
#endif
        }
        // A normal handover must drain the previous accept queue immediately.
        close(listen_sock);
        continue;

restart_listener:
        // A failed accept also leaves the listening socket open.
        if (listen_sock >= 0)
            close(listen_sock);
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}
