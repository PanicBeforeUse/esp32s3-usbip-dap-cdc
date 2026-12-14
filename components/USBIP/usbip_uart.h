#ifndef USBIP_UART_H
#define USBIP_UART_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// The USB/IP socket task is the only caller. UART interrupts own the driver FIFO/ring.
void usbip_uart_init(void);
bool usbip_uart_available(void);
bool usbip_uart_tx_idle(void);
void usbip_uart_flush_rx(void);
int usbip_uart_read(uint8_t *data, size_t capacity);
int usbip_uart_write(const uint8_t *data, size_t length);
void usbip_uart_sample(void);
void usbip_uart_report(uint32_t session, const char *reason, size_t accepted,
                       size_t tx_fifo, size_t dropped, size_t rejected, size_t rx_to_usb);

#endif
