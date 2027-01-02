#pragma once

// Legacy elaphureLink and WebSocket share the DAP worker and its association.
// Both protocols use socket flags 0. Preserve the original path in other builds.
#include "sdkconfig.h"
#include "lwip/sockets.h"
#ifdef CONFIG_AIDB_DUAL_USB
#include "main/usbip_sessions.h"

static inline int dap_peer_recv(int fd, void *p, size_t size, int flags)
{
    if (flags || fd != usbip_session_fd(false))
        return -1;
    return usbip_session_recv(false, p, size);
}

static inline int dap_peer_send(int fd, const void *p, size_t size, int flags)
{
    if (flags || fd != usbip_session_fd(false) || !usbip_session_send(false, p, size))
        return -1;
    return (int)size;
}
#else
#define dap_peer_recv recv
#define dap_peer_send send
#endif
