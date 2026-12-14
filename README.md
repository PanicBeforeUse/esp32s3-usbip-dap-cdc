# ESP32-S3 USB/IP — CMSIS-DAP v2 + CDC-ACM

**Wireless programming and UART pass-through on a single ESP32-S3.** One USB/IP import gives Windows a debug probe and a standard COM port.

The ESP32-S3 runs the USB/IP server. The PC needs [usbip-win2](https://github.com/vadimgrn/usbip-win2), with no probe-specific bridge service or radio dongle. Applications can open the COM port independently of the programmer.

**Experimental firmware.** The original bench build was tested with an STM32F103C8T6. The new image still needs hardware verification. [USB IDs required before building](#build-the-esp32-s3-firmware) · [Test coverage and limitations](VALIDATION.md) · [中文说明](README.zh-CN.md)

```text
Keil or pyOCD  ── WinUSB ──┐                            ┌─ SWD  ── STM32
                            ├─ USB/IP over Wi-Fi ── ESP32-S3
Serial terminal ─ usbser ──┘                            └─ UART ── STM32
```

## When this helps

**A mobile robot or a hard-to-reach target.** Mount the probe next to the controller. Leave the short SWD, UART and ground wires in place. Power both boards on the robot and connect the PC over Wi-Fi. You can monitor serial output as the robot moves, then park it to update the firmware without reconnecting a USB cable.

This removes the wired debug connection to the PC when there are no other conductive paths through power, a console cable or instruments. The probe and target share ground. No isolation voltage or electrical protection rating is claimed. The reference tests used a stationary bench.

**A repeatable VS Code workflow.** With Arm Keil Studio and [CMSIS Developer Assistant](https://marketplace.visualstudio.com/items?itemName=Arm.cmsis-developer-assistant), an agent such as Codex can call VS Code tools through the Model Context Protocol (MCP). Build the target application, confirm the target and write range, program it over Wi-Fi, verify the readback, then run a serial request and check the reply. This reduces switching between a programmer, terminal and editor. MCP runs on the PC. The probe uses standard USB interfaces.

The probe access point supports one client on 2.4 GHz channel 1. Keep access limited to a trusted host. For a cloud-based agent, provide a separate Internet route if needed.

## Reference setup

Use an ESP32-S3 with 16 MiB flash. The table describes the tested STM32 setup with 3.3 V logic and a common ground. The power supply is separate from the signal table.

| ESP32-S3 | Target | Function |
|---|---|---|
| GPIO11 | SWDIO | Debug data |
| GPIO12 | SWCLK | Debug clock |
| GPIO17 TX | PA10 RX | PC to target |
| GPIO18 RX | PA9 TX | Target to PC |
| GND | GND | Signal reference |

GPIO13 is defined as reset and was left disconnected on this bench. The UART is fixed at 115200 baud, 8 data bits, no parity, 1 stop bit and no flow control.

## Build the ESP32-S3 firmware

**Supply a USB vendor ID (VID) and product ID (PID) you are authorized to use.** Windows reads these identifiers even when the probe is imported over Wi-Fi. The source license does not assign the upstream example IDs to this project. [Keil excludes its default VID from final products](https://www.keil.com/pack/Doc/MW/USB/html/group__usbd.html). Both fields in the [template](usb_ids.example.cmake) are deliberately empty, with no fallback. You can still run the [offline test](VALIDATION.md#offline-check) without USB IDs.

Use a Git clone of `esp32s3-usbip-dap-cdc` with its submodule metadata and an activated ESP-IDF 6.1 PowerShell environment. The reference IDF commit is `fff9895c82d744c7237be8847347bdd1b07c6643`. The dependency lock selects Espressif mDNS 1.14.1. Git must fetch the pinned corsacOTA submodule on first setup.

```powershell
git submodule update --init -- components/corsacOTA
if (!(Test-Path usb_ids.local.cmake)) {
    Copy-Item usb_ids.example.cmake usb_ids.local.cmake
}
if (!(Test-Path main/wifi_local.h)) {
    Copy-Item main/wifi_local.example.h main/wifi_local.h
}
```

1. In `usb_ids.local.cmake` at the repository root, fill in the quoted values for `PROBE_USB_VID` and `PROBE_USB_PID`. Each takes `0x` followed by four hexadecimal digits, including leading zeros. Enter the numbers in their usual order. CMake stops on a missing file, blank or malformed value, or zero VID. Format checks cannot verify authorization. Use the PID assigned under your VID.
2. In `main/wifi_local.h`, set a 1–32 byte access point name and define `PROBE_AP_PASSWORD` using a unique 8–63 byte ASCII password.

Git ignores both local files. Leave the templates unconfigured. Keep compiled images private because they contain the access point credentials. Build from the repository root.

```powershell
idf.py -B build-bench -D SDKCONFIG=sdkconfig.bench -D 'SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.bench.defaults' -D IDF_TARGET=esp32s3 build
python -m esptool --chip esp32s3 image-info build-bench/wireless_esp_dap.bin
```

The application image is for the **ESP32-S3 probe**. For a dedicated board with a matching flash layout and a verified backup, the ESP-IDF `flash` action in the same build directory writes the probe bootloader, partition table and application. Check the selected port, partition layout and recovery plan before writing. Use your target's own firmware when programming the STM32.

## Use the probe on Windows

Check that the composite device hardware IDs in Device Manager match your local VID and PID. Update any tool filters that use the old pair. The preview still uses the [bench manufacturer string and fixed serial number](THIRD_PARTY_NOTICES.md#usb-device-identity). Use a single probe and confirm the target before programming.

1. Install [usbip-win2](https://github.com/vadimgrn/usbip-win2/releases/tag/v.0.9.8.1) and complete the driver setup. The reference setup used Windows 11 and usbip-win2 0.9.8.1.
2. Join the ESP32-S3 access point. Use a trusted network. In PowerShell, check existing imports first, then import the probe once.

   ```powershell
   $usbip = 'C:/Program Files/USBip/usbip.exe'
   & $usbip port
   & $usbip attach -r 192.168.4.1 -b 1-1 --once --receive-mode zero-copy
   & $usbip port
   ```

3. Record the new USB/IP port. In Device Manager find the new COM port and the WinUSB debug interface. Use CMSIS-DAP and SWD, starting at 100 kHz. Check target identification before writing anything. Open the wireless COM port at 115200 8N1. The wired console on the ESP32-S3 is a separate port.
4. Close the terminal and programmer. Run `& $usbip detach -p <port>` with the USB/IP port number from step 3, then verify removal with `& $usbip port`. The COM number is different from the USB/IP import number.

## Acknowledgments

We thank the developers and contributors of these projects.

- [windowsair/wireless-esp8266-dap](https://github.com/windowsair/wireless-esp8266-dap) provided the firmware base. We added native UART pass-through alongside the debug interface and contributed the bulk OUT byte-count fix upstream in [PR #116](https://github.com/windowsair/wireless-esp8266-dap/pull/116).
- [vadimgrn/usbip-win2](https://github.com/vadimgrn/usbip-win2) provides the Windows USB/IP client and virtual USB drivers used in our reference setup. They let Windows discover both the debug interface and the serial port over Wi-Fi.
- [cezanne/usbip-win](https://github.com/cezanne/usbip-win) provided the v0.3.5 client we used for compatibility testing on PR #116.

## License

This independent community project uses the upstream [MIT License](LICENSE) without additional conditions. Third-party components retain their own licenses. See [third-party notices](THIRD_PARTY_NOTICES.md). The Windows USB/IP drivers are installed separately and are not distributed in this repository.
