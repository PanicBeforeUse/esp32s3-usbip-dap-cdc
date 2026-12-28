#ifndef USBIP_UART_H
#define USBIP_UART_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// The USB/IP socket task is the only caller. UART interrupts own the driver FIFO/ring.
void usbip_uart_init(void);
bool usbip_uart_available(void);
// Verified nominal 8N1 rate, or zero if the hardware state is unknown.
uint32_t usbip_uart_baudrate(void);
// Caller owns the empty software queue and has checked hardware TX idle.
bool usbip_uart_set_baudrate(uint32_t baud);
bool usbip_uart_tx_idle(void);
void usbip_uart_flush_rx(void);
int usbip_uart_read(uint8_t *data, size_t capacity);
int usbip_uart_write(const uint8_t *data, size_t length);
void usbip_uart_sample(void);
// Consume one or more confirmed RX FIFO overruns since the previous notice.
bool usbip_uart_take_overrun(void);
void usbip_uart_report(uint32_t session, const char *reason, uint64_t accepted,
                       uint64_t tx_fifo, size_t dropped, uint64_t rejected, uint64_t rx_to_usb);

#endif
