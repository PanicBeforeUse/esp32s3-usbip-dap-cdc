#ifndef USBIP_CDC_H
#define USBIP_CDC_H

#include <stdbool.h>

#include "components/USBIP/usb_descriptor.h"
#include "components/USBIP/usbip_defs.h"

#if USB_NATIVE_CDC
#define USBIP_CDC_BUFFER_SIZE 4096
#define USBIP_CDC_PENDING_MAX 8

void usbip_cdc_reset(void);
bool usbip_cdc_port_open(void);
bool usbip_cdc_service(void);
// 0: not a CDC/composite request; 1: completed; -1: transport failure.
int usbip_cdc_control(const usbip_stage2_header *header, const uint8_t *payload);
bool usbip_cdc_submit(const usbip_stage2_header *header, const uint8_t *payload,
                      bool oversized);
bool usbip_cdc_unlink(const usbip_stage2_header *header);
#endif
#endif
