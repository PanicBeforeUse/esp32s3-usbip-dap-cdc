#pragma once

#include <stdbool.h>
#include <stddef.h>

// Called once by the listener task before it starts accepting connections.
bool usbip_sessions_start(int affinity);
// Takes ownership even on failure. Generation belongs to the listening socket.
void usbip_sessions_accept(int fd, unsigned generation);

// Called synchronously by the owning worker only. true selects the UART worker.
int usbip_session_fd(bool serial);
bool usbip_session_lost(bool serial);
int usbip_session_recv(bool serial, void *data, size_t len);
bool usbip_session_send(bool serial, const void *data, size_t len);
