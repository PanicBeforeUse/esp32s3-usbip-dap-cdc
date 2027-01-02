#include "components/USBIP/usb_dual.h"
#include "components/USBIP/usbip_cdc.h"
#include "components/USBIP/MSOS20_descriptor.h"

#ifdef CONFIG_AIDB_DUAL_USB

#include <string.h>
#include "lwip/def.h"

_Static_assert(CONFIG_AIDB_DAP_PID > 0 && CONFIG_AIDB_DAP_PID <= UINT16_MAX,
               "Set a nonzero, authorized 16-bit AIDB DAP PID");
_Static_assert(CONFIG_AIDB_CDC_PID > 0 && CONFIG_AIDB_CDC_PID <= UINT16_MAX,
               "Set a nonzero, authorized 16-bit AIDB CDC PID");
_Static_assert(CONFIG_AIDB_DAP_PID != CONFIG_AIDB_CDC_PID,
               "DAP and CDC need distinct product IDs");
_Static_assert(USB_NATIVE_CDC && USB_CDC_CONTROL_IF == 0 && USB_CDC_DATA_IF == 1 &&
               USB_INTERFACE_COUNT == 2, "Expected standalone high-speed ACM");

enum {
    USB_RELEASE = 0x0102,
    CONTROL_STALL = -32,
    CONTROL_BUSY = -16,
};

struct usb_role {
    uint8_t devnum;
    uint16_t pid, usb_version;
    uint8_t device_class, subclass;
    const char *product;
    uint8_t interface_count;
    const uint8_t *interfaces;
    size_t interface_bytes;
};

// Stage 1 and EP0 share this definition. Only the legacy composite device
// needs the IAD preceding the existing ACM interface descriptors.
static const struct usb_role roles[] = {
    {
        .devnum = 1, .pid = CONFIG_AIDB_DAP_PID, .usb_version = 0x0210,
        .product = AIDB_DAP_PRODUCT, .interface_count = 1,
        .interfaces = kUSBd0InterfaceDescriptor,
        .interface_bytes = sizeof(kUSBd0InterfaceDescriptor),
    },
    {
        .devnum = 2, .pid = CONFIG_AIDB_CDC_PID, .usb_version = 0x0200,
        .device_class = USB_CDC_CONTROL_CLASS, .subclass = USB_CDC_CONTROL_SUBCLASS,
        .product = "AIDB UART", .interface_count = USB_INTERFACE_COUNT,
        .interfaces = kUSBd0CdcDescriptor + USB_DT_INTERFACE_ASSOCIATION_SIZE,
        .interface_bytes = sizeof(kUSBd0CdcDescriptor) - USB_DT_INTERFACE_ASSOCIATION_SIZE,
    },
};

static char serial_number[13];

const char *usb_dual_serial(void)
{
    return serial_number;
}

bool usb_dual_init(const uint8_t mac[6])
{
    static const char digits[] = "0123456789ABCDEF";
    static const uint8_t zero[6] = {0};
    if (!mac || (mac[0] & 1) || !memcmp(mac, zero, sizeof(zero)))
        return false;
    for (unsigned i = 0; i < 6; ++i) {
        serial_number[2 * i] = digits[mac[i] >> 4];
        serial_number[2 * i + 1] = digits[mac[i] & 15];
    }
    return true;
}

void usb_dual_device(bool serial, usbip_stage1_usb_device *dev)
{
    const struct usb_role *role = &roles[serial];
    static const char path[] = "/sys/devices/pci0000:00/0000:00:01.2/usb1/";
    const char busid[] = {'1', '-', '0' + role->devnum, 0};
    memset(dev, 0, sizeof(*dev));
    memcpy(dev->path, path, sizeof(path) - 1);
    memcpy(dev->path + sizeof(path) - 1, busid, sizeof(busid));
    memcpy(dev->busid, busid, sizeof(busid));
    dev->busnum = htonl(1);
    dev->devnum = htonl(role->devnum);
    dev->speed = htonl(3); // USB_SPEED_HIGH
    dev->idVendor = htons(USBD0_DEV_DESC_IDVENDOR);
    dev->idProduct = htons(role->pid);
    dev->bcdDevice = htons(USB_RELEASE);
    dev->bDeviceClass = role->device_class;
    dev->bDeviceSubClass = role->subclass;
    dev->bConfigurationValue = 1;
    dev->bNumConfigurations = 1;
    dev->bNumInterfaces = role->interface_count;
}

// Look up an interface number or endpoint address in our own immutable
// descriptor data, so DEVLIST and recipient validation follow EP0 exactly.
static const uint8_t *find_descriptor(const struct usb_role *role, uint8_t type,
                                      uint16_t index)
{
    const uint8_t *p = role->interfaces;
    size_t remaining = role->interface_bytes;
    while (remaining >= 3 && p[0] >= 3 && p[0] <= remaining) {
        if (p[1] == type && p[2] == index)
            return p;
        remaining -= p[0];
        p += p[0];
    }
    return NULL;
}

unsigned usb_dual_interfaces(bool serial, usbip_stage1_usb_interface *out)
{
    const struct usb_role *role = &roles[serial];
    for (unsigned i = 0; i < role->interface_count; ++i) {
        const uint8_t *p = find_descriptor(role, USB_DT_INTERFACE, i);
        if (!p || p[0] != USB_DT_INTERFACE_SIZE)
            return 0;
        out[i] = (usbip_stage1_usb_interface){p[5], p[6], p[7], 0};
    }
    return role->interface_count;
}

static bool send_descriptor(bool serial, uint32_t seq, uint16_t value, uint16_t index,
                            uint32_t limit)
{
    const struct usb_role *role = &roles[serial];
    const uint8_t type = value >> 8, number = value & 0xff;
    // Long enough for either configuration and our UTF-16LE strings.
    uint8_t buf[USB_DT_CONFIGURATION_SIZE + sizeof(kUSBd0CdcDescriptor)];
    const uint8_t *data = buf;
    size_t size = 0;

    if (type == USB_DT_STRING && number) {
        const char *strings[] = {NULL, AIDB_USB_MANUFACTURER, role->product, usb_dual_serial()};
        if (index == USB_LANGID_ENGLISH_US && number < sizeof(strings) / sizeof(strings[0])) {
            const char *text = strings[number];
            size_t n = strlen(text);
            if (n && n <= (sizeof(buf) - 2) / 2) {
                size = 2 + 2 * n;
                buf[0] = size;
                buf[1] = USB_DT_STRING;
                for (size_t i = 0; i < n; ++i) {
                    buf[2 + 2 * i] = text[i];
                    buf[3 + 2 * i] = 0;
                }
            }
        }
    } else if (!number && !index) {
        switch (type) {
        case USB_DT_DEVICE: {
            // USB descriptors are little-endian, unlike the stage 1 records.
            const uint8_t device[] = {
                18, USB_DT_DEVICE, role->usb_version & 255, role->usb_version >> 8,
                role->device_class, role->subclass, 0, USBD0_MAX_PACKET0,
                USBD0_DEV_DESC_IDVENDOR & 255, USBD0_DEV_DESC_IDVENDOR >> 8,
                role->pid & 255, role->pid >> 8, USB_RELEASE & 255, USB_RELEASE >> 8,
                1, 2, 3, 1,
            };
            size = sizeof(device);
            memcpy(buf, device, size);
            break;
        }
        case USB_DT_CONFIGURATION: {
            size = USB_DT_CONFIGURATION_SIZE + role->interface_bytes;
            const uint8_t header[] = {
                9, USB_DT_CONFIGURATION, size & 255, size >> 8,
                role->interface_count, 1, 0, USBD0_CFG_DESC_BMATTRIBUTES,
                USBD0_CFG_DESC_BMAXPOWER,
            };
            memcpy(buf, header, sizeof(header));
            memcpy(buf + sizeof(header), role->interfaces, role->interface_bytes);
            break;
        }
        case USB_DT_STRING:
            data = kLangDescriptor;
            size = sizeof(kLangDescriptor);
            break;
        case USB_DT_BOS:
            if (!serial) {
                data = bosDescriptor;
                size = sizeof(bosDescriptor);
            }
            break;
        }
    }
    if (!size)
        return usb_dual_reply(serial, seq, CONTROL_STALL, NULL, 0);
    return usb_dual_reply(serial, seq, 0, data, size < limit ? size : limit);
}

static uint16_t read_le16(const uint8_t *p)
{
    return p[0] | (uint16_t)p[1] << 8;
}

bool usb_dual_control(bool serial, usbip_stage2_header *h, const uint8_t *payload,
                      bool *dap_configured, bool dap_pending)
{
    const struct usb_role *role = &roles[serial];
    const uint8_t *s = h->u.cmd_submit.setup;
    uint8_t kind = s[0], request = s[1];
    uint16_t value = read_le16(s + 2), index = read_le16(s + 4), length = read_le16(s + 6);
    uint32_t seq = h->base.seqnum, transfer = ntohl(h->u.cmd_submit.data_length);
    uint32_t direction = ntohl(h->base.direction);
    if (ntohl(h->base.devid) != (0x10000U | role->devnum) || h->base.ep ||
        direction != (uint32_t)(kind >> 7) || transfer > INT32_MAX ||
        (direction == USBIP_DIR_OUT && transfer && !payload))
        return usb_dual_reply(serial, seq, CONTROL_STALL, NULL, 0);

    // Both wLength and the host's transfer buffer constrain descriptor reads.
    uint32_t limit = length < transfer ? length : transfer;
    if (kind == 0x80 && request == USB_REQ_GET_DESCRIPTOR)
        return send_descriptor(serial, seq, value, index, limit);
    if (!serial && kind == 0xc0 && request == kValueOfbMS_VendorCode &&
        !value && index == MS_OS_20_DESCRIPTOR_INDEX) {
        if (limit > sizeof(msOs20DescriptorSetHeader))
            limit = sizeof(msOs20DescriptorSetHeader);
        return usb_dual_reply(false, seq, 0, msOs20DescriptorSetHeader, limit);
    }

    // Fixed-size replies need space for the whole field. IN buffers can be
    // larger than wLength. OUT requests must carry the exact declared body.
    if (transfer < length || (direction == USBIP_DIR_OUT && transfer != length))
        return usb_dual_reply(serial, seq, CONTROL_STALL, NULL, 0);

    bool set_config = kind == 0 && request == USB_REQ_SET_CONFIGURATION &&
                      value <= 1 && !index && !length;
    bool get_config = kind == 0x80 && request == USB_REQ_GET_CONFIGURATION &&
                      !value && !index && length == 1;
    if (serial && (set_config || get_config || kind == 0x21 || kind == 0xa1)) {
        int result = usbip_cdc_control(h, payload, false);
        if (result)
            return result > 0;
    }
    if (!serial && set_config) {
        if (dap_pending)
            return usb_dual_reply(false, seq, CONTROL_BUSY, NULL, 0);
        if (!usb_dual_reply(false, seq, 0, NULL, 0))
            return false;
        *dap_configured = value != 0;
        return true;
    }

    uint8_t configured = serial ? usbip_cdc_configured() : *dap_configured;
    if (!serial && get_config)
        return usb_dual_reply(false, seq, 0, &configured, 1);
    if (!kind && request == USB_REQ_SET_ADDRESS && !configured &&
        value <= 127 && !index && !length)
        return usb_dual_reply(serial, seq, 0, NULL, 0);

    bool interface = configured && index < role->interface_count;
    bool endpoint = configured && find_descriptor(role, USB_DT_ENDPOINT, index);
    static const uint8_t zero[] = {0, 0};
    if (kind == 0x81 && request == USB_REQ_GET_INTERFACE && interface && !value && length == 1)
        return usb_dual_reply(serial, seq, 0, zero, 1);
    if (kind == 0x01 && request == USB_REQ_SET_INTERFACE && interface && !value && !length)
        return usb_dual_reply(serial, seq, 0, NULL, 0);
    if (kind == 0x02 && request == USB_REQ_CLEAR_FEATURE && endpoint &&
        value == USB_FEAT_ENDPOINT_HALT && !length)
        return usb_dual_reply(serial, seq, 0, NULL, 0);
    if (request == USB_REQ_GET_STATUS && !value && length == 2 &&
        ((kind == 0x80 && !index) || (kind == 0x81 && interface) ||
         (kind == 0x82 && (!index || index == 0x80 || endpoint))))
        return usb_dual_reply(serial, seq, 0, zero, 2);
    return usb_dual_reply(serial, seq, CONTROL_STALL, NULL, 0);
}

#endif
