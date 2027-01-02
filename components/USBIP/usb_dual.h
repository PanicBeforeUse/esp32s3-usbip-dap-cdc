#ifndef AIDB_USB_DUAL_H
#define AIDB_USB_DUAL_H

#include <stdbool.h>
#include "components/USBIP/usbip_defs.h"

#define AIDB_USB_MANUFACTURER "AIDB"
#define AIDB_DAP_PRODUCT "AIDB CMSIS-DAP"
const char *usb_dual_serial(void);

// Call once before listening. Both devices expose the same factory MAC as
// a host-visible USB serial number. Treat enumeration captures accordingly.
bool usb_dual_init(const uint8_t mac[6]);

// Stage 1 wire format. The caller provides room for one DAP or two CDC interfaces.
void usb_dual_device(bool serial, usbip_stage1_usb_device *dev);
unsigned usb_dual_interfaces(bool serial, usbip_stage1_usb_interface *out);

// EP0 SUBMIT in network order. Only the DAP worker supplies configuration state.
// A completed STALL is success here. False indicates transport failure.
bool usb_dual_control(bool serial, usbip_stage2_header *h, const uint8_t *payload,
                      bool *dap_configured, bool dap_pending);

// Supplied by the session transport. Only seqnum is in network order.
// Consume data synchronously. A successful OUT may have length but no data.
bool usb_dual_reply(bool serial, uint32_t seqnum, int32_t status,
                    const void *data, uint32_t length);

#endif
