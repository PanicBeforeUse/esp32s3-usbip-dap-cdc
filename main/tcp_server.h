#ifndef __TCP_SERVER_H__
#define __TCP_SERVER_H__

void tcp_server_task(void *pvParameters);

#ifdef AIDB_SINGLE_STA_AP
#include <stdbool.h>
#include <stddef.h>

unsigned wifi_disconnect_count(void);
bool tcp_peer_lost(void);
int tcp_peer_recv(int fd, void *data, size_t length, int flags);
int tcp_peer_send(int fd, const void *data, size_t length, int flags);
#else
#define tcp_peer_lost() 0
#define tcp_peer_recv recv
#define tcp_peer_send send
#endif

#endif
