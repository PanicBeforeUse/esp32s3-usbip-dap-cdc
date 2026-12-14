# Origins and third-party notices

This experimental ESP32-S3 variant derives from [windowsair/wireless-esp8266-dap at 3c1db6d](https://github.com/windowsair/wireless-esp8266-dap/tree/3c1db6de90b2657fbbccfbc984378486f397da70). The original [MIT license](LICENSE) and copyright notices are retained. Individual components retain their own terms.

Changes from that baseline include the [bulk OUT completion length fix](https://github.com/windowsair/wireless-esp8266-dap/pull/116), a CDC-ACM interface alongside CMSIS-DAP v2, UART1 forwarding, USB/IP session handling, a 16 MiB ESP32-S3 access-point profile, local Wi-Fi settings and offline tests.

| Source | Material and notices |
|---|---|
| [Arm CMSIS](https://github.com/ARM-software/CMSIS_5) | CMSIS-DAP and related code in `components/DAP`. Retain file-specific copyright and license headers, including Arm, Cypress and Espressif. [Apache License 2.0](LICENSES/Apache-2.0.txt). |
| [thevoidnn/esp8266-wifi-cmsis-dap](https://github.com/thevoidnn/esp8266-wifi-cmsis-dap) | Acknowledged by the upstream project. USB/IP headers credit thevoidnn. [Origin notice](LICENSES/CMSIS-DAP-origin.txt) and [Apache License 2.0](LICENSES/Apache-2.0.txt). |
| [KCP](https://github.com/skywind3000/kcp) | `components/kcp/ikcp.c` and `ikcp.h`. [MIT notice](LICENSES/KCP-MIT.txt). |
| SuperHouse Automation | Retain the three-clause BSD notices in [uart_bridge.c](main/uart_bridge.c) and [tcp_netconn.c](main/tcp_netconn.c). |
| [corsacOTA](https://github.com/windowsair/corsacOTA/tree/3d547971b7d7d16b84231834230348100094e801) | Git submodule pinned at `3d547971b7d7d16b84231834230348100094e801`. [MIT license](https://github.com/windowsair/corsacOTA/blob/3d547971b7d7d16b84231834230348100094e801/LICENSE). |
| [ESP-IDF](https://github.com/espressif/esp-idf) and [mDNS](https://components.espressif.com/components/espressif/mdns/versions/1.14.1) | Build dependencies obtained separately. See their respective license files. |

The original project also credits [cezanne/usbip-win](https://github.com/cezanne/usbip-win). Our Windows reference setup uses [usbip-win2](https://github.com/vadimgrn/usbip-win2), installed separately.

## USB device identity

Earlier hardware tests used the upstream example IDs. This source preview supplies no default VID or PID. [Configure your own authorized pair](README.md#build-the-esp32-s3-firmware) in the local build file. The [generated definitions](components/USBIP/probe_usb_ids.h.in) are shared by the USB/IP server and the USB device descriptor.

The numeric settings do not change the bench strings. [The USB handler](components/USBIP/usb_handle.c) reports `windowsair`, `Wireless ESP CMSIS-DAP` and serial `1234`. [CMSIS-DAP information calls](components/DAP/config/DAP_config.h) report `windowsair`, `CMSIS-DAP v2` and `1234` separately. The older KEIL and LPC-Link-II arrays in [usb_descriptor.c](components/USBIP/usb_descriptor.c) are not selected by the handler.

No USB ID assignment, vendor endorsement or product certification is claimed. [Keil's USB guidance](https://www.keil.com/pack/Doc/MW/USB/html/group__usbd.html) excludes its default vendor ID from final products. See the [USB-IF VID policy](https://usb.org/usb-if-policy-regarding-vendor-id-numbers-vids). Before distributing a product, align the manufacturer string with the authorized identity and provide a stable, distinct serial number for each unit. Preserve the [CMSIS-DAP interface identifiers required by Arm](https://arm-software.github.io/CMSIS-DAP/latest/dap_firmware.html).
