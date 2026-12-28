#ifndef USBIP_CDC_H
#define USBIP_CDC_H

#include <stdbool.h>

#include "components/USBIP/usb_descriptor.h"
#include "components/USBIP/usbip_defs.h"

#if USB_NATIVE_CDC
#define USBIP_CDC_BUFFER_SIZE 4096
#define USBIP_CDC_MAX_WRITE (64U * 1024U)

void usbip_cdc_reset(void);
bool usbip_cdc_configured(void);
bool usbip_cdc_port_open(void);
bool usbip_cdc_needs_service(void);
bool usbip_cdc_service(void);
// 0: not a CDC/composite request; 1: handled (possibly deferred); -1: transport failure.
int usbip_cdc_control(const usbip_stage2_header *header, const uint8_t *payload,
                      bool dap_pending);
// Single socket task: fill spans at the ring tail, publish only on full SUBMIT.
bool usbip_cdc_can_write(uint32_t length);
uint8_t *usbip_cdc_write_span(uint32_t offset, uint32_t *length);
bool usbip_cdc_submit(const usbip_stage2_header *header, bool oversized);
bool usbip_cdc_unlink(const usbip_stage2_header *header, bool dap_cancelled);
#endif
#endif
