#ifndef __USB_DESCRIPTOR_H__
#define __USB_DESCRIPTOR_H__

#include <stdint.h>
#ifdef ESP_PLATFORM
#include "sdkconfig.h"
#endif
#include <probe_usb_ids.h>

#include "main/dap_configuration.h"

// This product candidate uses the existing USB/IP high-speed WinUSB mode.
#define USB_NATIVE_CDC (USE_WINUSB == 1 && USE_USB_3_0 == 0)
#if USB_NATIVE_CDC
#define USB_DEVICE_CLASS 0xef
#define USB_DEVICE_SUBCLASS 0x02
#define USB_DEVICE_PROTOCOL 0x01
#ifdef CONFIG_AIDB_DUAL_USB
// These indices belong to the standalone ACM device. DAP has its own IF0.
#define USB_INTERFACE_COUNT 2
#define USB_CDC_CONTROL_IF 0
#define USB_CDC_DATA_IF 1
#else
#define USB_INTERFACE_COUNT 3
#define USB_CDC_CONTROL_IF 1
#define USB_CDC_DATA_IF 2
#endif
#define USB_CDC_CONTROL_CLASS 0x02
#define USB_CDC_CONTROL_SUBCLASS 0x02
#define USB_CDC_CONTROL_PROTOCOL 0x01
#define USB_CDC_DATA_CLASS 0x0a
#define USB_CDC_NOTIFY_EP 3
#define USB_CDC_DATA_EP 4
extern const uint8_t kUSBd0CdcDescriptor[66];
#else
#define USB_DEVICE_CLASS 0
#define USB_DEVICE_SUBCLASS 0
#define USB_DEVICE_PROTOCOL 0
#define USB_INTERFACE_COUNT 1
#endif

// Device Release Number in binary-coded decimal (bcdDevice).
#define USBD0_DEV_DESC_BCDDEVICE (USB_NATIVE_CDC ? 0x0101 : 0x0100)

// Maximum packet size for Endpoint 0 (bMaxPacketSize0).
#define USBD0_MAX_PACKET0 64

// If disabled Serial Number String will not be assigned to USB Device.
#define USBD0_STR_DESC_SER_EN 1

// bmAttributes
#define USBD0_CFG_DESC_BMATTRIBUTES 0x80

// bMaxPower
#define USBD0_CFG_DESC_BMAXPOWER 250

// Interface Number
#define USBD_CUSTOM_CLASS0_IF0_NUM 0

// Alternate Setting
#define USBD_CUSTOM_CLASS0_IF0_ALT 0

// Class Code
#if (USE_WINUSB == 1)
#define USBD_CUSTOM_CLASS0_IF0_CLASS 0xFF // 0xFF: Vendor Specific
#else
#define USBD_CUSTOM_CLASS0_IF0_CLASS 0x03 // 0x03: HID class
#endif

// Subclass Code
#define USBD_CUSTOM_CLASS0_IF0_SUBCLASS 0x00

// Protocol Code
#define USBD_CUSTOM_CLASS0_IF0_PROTOCOL 0x00

/////////////////////////////////////////////

// common part
extern const uint8_t kUSBd0DeviceDescriptor[0x12];
extern const uint8_t kLangDescriptor[0x04];
extern const uint8_t kManufacturerString[0x28];
extern const uint8_t kProductString[0x18];
extern const uint8_t kSerialNumberString[0x1A];

#if (USE_WINUSB == 1)

#if (USE_USB_3_0 == 1)
extern const uint8_t kUSBd0InterfaceDescriptor[0x30];
#else
extern const uint8_t kUSBd0InterfaceDescriptor[0x1E];
#endif // USE_USB_3_0 == 1

extern const uint8_t kUSBd0ConfigDescriptor[0x09];
extern const uint8_t kInterfaceString[0x2C];

#else
extern const uint8_t kUSBd0InterfaceDescriptor[0x20];
extern const uint8_t kUSBd0ConfigDescriptor[0x09];
extern const uint8_t kInterfaceString[0x2C];
extern const uint8_t kHidReportDescriptor[0x21];

#endif

#endif
