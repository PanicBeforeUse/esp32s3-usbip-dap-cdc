# ESP32-S3 USB/IP — CMSIS-DAP v2 + CDC-ACM

**Flash an STM32 and use its serial port over Wi-Fi with one ESP32-S3.** Join the probe’s Wi-Fi network and import the probe over USB/IP. By default one composite USB device provides a CMSIS-DAP v2 debugger and a standard COM port (CDC-ACM) on Windows. Build in **dual-device mode** to attach and detach the debugger and serial port independently. The PC needs a USB/IP driver. No dedicated wireless receiver is required.

**Experimental. Choose dual mode for Keil debugging during heavy serial writes.** When we queued large writes back to back, Keil breakpoint checks failed in composite mode. In one case the STM32 stayed halted after exit. Dual mode passed the [concurrent tests](#current-revision), but the STM32 may still miss serial data while halted. Both modes passed routine serial and SWD checks on Windows and in an Ubuntu VM, as well as Keil programming and debugging on Windows.

[Build](#build-the-esp32-s3-firmware) · [Wiring](#wiring) · [Windows](#use-the-probe-on-windows) · [Linux](#use-the-probe-on-linux) · [First checks](#first-checks) · [Baud rates](#changing-the-baud-rate) · [DAP commands](#grouping-dap-commands) · [Troubleshooting](#troubleshooting) · [Validation](VALIDATION.md) · [Releases](https://github.com/PanicBeforeUse/esp32s3-usbip-dap-cdc/releases) · [中文](README.zh-CN.md)

## When this helps

**How far should your robot car go? The USB cable shouldn’t get a vote.**

You’re getting ready for an electronics competition. Your car keeps drifting wide on the first turn. You want to plot the left and right wheel speeds, but the cable runs out before the car reaches the corner.

Change two lines of code. Carry the car back to the desk, plug in the debugger, flash, unplug, put the car back on the starting line. And before you power up the motors, check the USB isolator again. One wiring mistake could feed current back into the PC.

**Let the probe ride along. Leave the PC on the desk.** Mount an ESP32-S3 board with 16 MiB of flash next to the controller. Connect SWD and UART with a few jumper wires, power the probe from the car and join its Wi-Fi network from the PC. A breadboard is optional.

- **Plug in once.** Leave the probe wired to the controller. The same device handles debugging and serial traffic, so you can skip the separate wireless serial module.
- **Plot on the move, flash at a standstill.** Have the controller send wheel speeds over UART. Try opening the new COM port in [VOFA+](https://vofa.plus/) and matching the plot to your data format. Stop the car and disable the motor drive before flashing.
- **Hand off repetitive steps to Codex.** With VS Code, Arm Keil Studio and [CMSIS Developer Assistant](https://marketplace.visualstudio.com/items?itemName=Arm.cmsis-developer-assistant), Codex can help edit code and call tools through the Model Context Protocol (MCP). Confirm the target and write range before letting it flash and check the serial reply.

```text
+------------ PC ------------+
|      Codex (optional)      |
|             | MCP          |
|  VS Code + Arm Keil Studio |
|             |              |
|      USB/IP client         |
+-------------+--------------+
              | Wi-Fi
+-------------+--------------+
|          ESP32-S3          |
|         /        \         |
|       SWD        UART      |
|         \        /         |
|           STM32            |
| Mobile device, local power |
+----------------------------+
```

> **Current can’t flow back over Wi-Fi. It can still find another cable.** With independent power on the car and no other cables, supplies or instruments linking the two sides, there’s no direct electrical path to the PC. The probe and controller still share ground. A wiring mistake can damage both. This project has no isolation or protection rating and cannot replace a rated USB isolator.

[Testing](VALIDATION.md) used a stationary bench. VOFA+ compatibility, range in motion and resistance to interference remain untested. Check your competition’s rules on wireless links, internet access and AI tools.

## Choosing a USB mode

| Workflow | Recommendation |
|---|---|
| Routine flashing, debugging, reading logs or sending one command at a time | Use the default composite device. One import gives you both functions. |
| Queuing large writes from the PC to the target while using breakpoints or single-stepping | Choose dual mode. Debug requests use a separate TCP connection. |
| Attaching or detaching the debugger and serial port independently | Choose dual mode. Both connections still share Wi-Fi. |

**Consider how many writes are pending and whether debugging can wait for them.** Sending a file one block at a time and queuing the whole file can affect debugging differently. At 115200 baud with 8N1 framing, the UART carries at most 11.25 KiB/s. Sending 64 KiB takes about 5.69 seconds. Dual mode separates debug traffic without changing the UART rate.

In our [Windows test at 115200 baud](VALIDATION.md#serial-burst-size-and-debug-latency), the median `DAP_Info` round trip in composite mode rose from **6.64 ms at 68 KiB** to **153.08 ms at 70 KiB**. At 80 KiB it took **1.05 s in composite mode** and **7.64 ms in dual mode**. Allow for variation across hosts and write patterns. We [tested Keil separately](VALIDATION.md#concurrent-serial-writes-and-keil-debugging). To change modes, [rebuild and flash the probe](#build-the-esp32-s3-firmware).

## Reference setup

| Task | Suggested tools |
|---|---|
| Build and install the probe firmware | Git, [ESP-IDF 6.1](https://docs.espressif.com/projects/esp-idf/en/stable/esp32s3/get-started/index.html) and a USB cable for the ESP32-S3 |
| Develop for STM32 | Windows 11, [usbip-win2](https://github.com/vadimgrn/usbip-win2/releases/tag/v.0.9.8.1) and either VS Code with the [Arm Keil Studio Pack](https://marketplace.visualstudio.com/items?itemName=Arm.keil-studio-pack) or Keil µVision with a serial terminal |
| Optional AI assistance | Add [CMSIS Developer Assistant](https://marketplace.visualstudio.com/items?itemName=Arm.cmsis-developer-assistant) to VS Code for access to build, flash and serial tools via MCP |

MCP tools run on the PC. If you already have a probe and only need serial access, install the USB/IP client, driver and a terminal. Download dependencies, drivers and device packs before joining the probe’s network. Cloud-based assistants need a separate route to the internet.

> **Suggested first prompt for an assistant**
>
> Start with a read-only review of the configuration and test coverage. Identify the firmware for each board, the ports you can see, missing dependencies and recovery options. Don’t display passwords or fill in missing USB IDs. Before writing anything, show me the target, image, erase range and backup verification results. Wait for my approval before erasing or writing.

## Build the ESP32-S3 firmware

**Check your USB IDs first.** You need a vendor ID (VID) you’re authorized to use and one product ID (PID) assigned by that vendor for the composite device, or two distinct nonzero PIDs for dual-device mode. Windows uses them even over Wi-Fi. The source license grants no rights to upstream IDs, so the template leaves the fields blank. If you don’t have IDs yet, you can still clone the repository and run the [offline checks](VALIDATION.md#offline-check) without a board. See the [USB-IF policy](https://usb.org/usb-if-policy-regarding-vendor-id-numbers-vids) and [Keil’s notes on default IDs](https://www.keil.com/pack/Doc/MW/USB/html/group__usbd.html).

### 1. Clone the repository

Open an ESP-IDF 6.1 PowerShell session in the parent directory for your project. The reference build used ESP-IDF `fff9895c82d744c7237be8847347bdd1b07c6643` and the locked Espressif mDNS 1.14.1 component. Copy the repository URL from **Code → HTTPS** on GitHub. Use Git to fetch the pinned `corsacOTA` submodule. The ZIP download omits its contents.

```powershell
$repo = Read-Host 'Paste the HTTPS clone URL for this repository'
git clone --recurse-submodules -- $repo esp32s3-usbip-dap-cdc
if ($LASTEXITCODE -ne 0) { throw 'Clone failed. Check the repository URL and submodule.' }
Set-Location esp32s3-usbip-dap-cdc
git submodule status -- components/corsacOTA
```

The submodule revision should start with `3d54797`, with no leading `-` or `+`. If the submodule is missing from an existing clone, run `git submodule update --init -- components/corsacOTA` from the repository root.

### 2. Configure your local copies

```powershell
if (-not (Test-Path usb_ids.local.cmake)) {
    Copy-Item usb_ids.example.cmake usb_ids.local.cmake
}
if (-not (Test-Path main/wifi_local.h)) {
    Copy-Item main/wifi_local.example.h main/wifi_local.h
}
if (-not (Test-Path sdkconfig)) {
    Copy-Item sdkconfig.bench sdkconfig
}
```

| File | Setting | Value |
|---|---|---|
| `usb_ids.local.cmake` | `PROBE_USB_VID` | Required. A nonzero vendor ID written as `0x` followed by four hexadecimal digits |
| `usb_ids.local.cmake` | `PROBE_USB_PID` | Composite only. The assigned product ID in the same format, including leading zeros |
| `usb_ids.local.cmake` | `PROBE_USB_DAP_PID`, `PROBE_USB_CDC_PID` | Dual only. The debugger and serial PIDs, respectively, in the same format |
| `main/wifi_local.h` | `PROBE_AP_SSID` | Wi-Fi network name, 1–32 bytes. Defaults to `ESP32S3-DAP` |
| `main/wifi_local.h` | `PROBE_AP_PASSWORD` | Remove the leading `//` and replace the example with a unique password of 8–63 ASCII characters |

**Before switching modes**, wait for the last important reply, end the debug session and close the serial terminal. Follow the detach steps for [Windows](#first-checks) or [Linux](#use-the-probe-on-linux). Release every import belonging to this probe and check that it has disappeared from the list. Leave other devices attached.

**Upgrading from v0.2.0?** The commands above preserve an existing `sdkconfig`, including its old TCP settings. Back it up, make a fresh copy of this revision's `sdkconfig.bench` as `sdkconfig`, then reapply your local settings. Keep `CONFIG_LWIP_TCP_WND_DEFAULT=23040` and `CONFIG_LWIP_TCP_RECVMBOX_SIZE=32` in both modes.

**Choose a mode.** Edit only the local copies. Keep the tracked profile and templates unchanged.

- **Composite (default)** — Leave `CONFIG_AIDB_DUAL_USB` disabled. Set the VID and `PROBE_USB_PID`. Leave the two standalone PIDs blank.
- **Dual** — Set `CONFIG_AIDB_DUAL_USB=y` in `sdkconfig`. Replace the existing entry or add a new line if absent. Set the VID and both standalone PIDs. Leave `PROBE_USB_PID` blank. If upgrading, check for missing fields against the [USB template](usb_ids.example.cmake).

**To return to composite mode**, replace `CONFIG_AIDB_DUAL_USB=y` in `sdkconfig` with `# CONFIG_AIDB_DUAL_USB is not set`. Keep the VID, restore `PROBE_USB_PID` and clear both `PROBE_USB_DAP_PID` and `PROBE_USB_CDC_PID`.

After each mode change, follow steps 3 and 4 to rebuild and flash the **ESP32-S3** over USB. Rejoin its Wi-Fi network and import the devices you need. Check the hardware IDs and port assignments again. In composite mode `1-1` provides both functions. In dual mode `1-1` is the debugger and `1-2` is the serial port. Port numbers can change.

Git ignores `sdkconfig` and the local USB and [Wi-Fi](main/wifi_local.example.h) settings. **The compiled firmware contains your Wi-Fi password.** Keep it private. The build cannot check authorization. In dual mode the USB serial number exposes the probe’s factory MAC address. Redact it from logs and screenshots. See [USB device identity](THIRD_PARTY_NOTICES.md#usb-device-identity).

### 3. Build and inspect the image

```powershell
idf.py -B build-bench -D SDKCONFIG=sdkconfig -D 'SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.bench.defaults' -D IDF_TARGET=esp32s3 build
if ($LASTEXITCODE -ne 0) { throw 'Build failed. Stop before flashing.' }
python -m esptool --chip esp32s3 image-info build-bench/wireless_esp_dap.bin
Get-Content build-bench/flash_args
```

Check that the image targets the ESP32-S3 with 16 MiB of flash and passes verification. Review the generated write list. A first installation should include the bootloader, partition table and application.

### 4. Flash the ESP32-S3 over USB

**This overwrites data on the probe.** Connect only the ESP32-S3. Check the wired port, flash capacity, partition layout and every write range. Back up anything you need and verify that you can restore it. If anything is uncertain, stop here. The [ESP-IDF flash command](https://docs.espressif.com/projects/esp-idf/en/stable/esp32s3/api-guides/tools/idf-py.html) reuses the build directory above.

```powershell
$probePort = Read-Host 'Enter the wired ESP32-S3 port (COM followed by its number)'
if ($probePort -notmatch '^COM[0-9]+$') { throw 'Check the wired ESP32-S3 port.' }
idf.py -B build-bench -p $probePort flash
```

After verification and boot, look for your Wi-Fi network. The reference configuration also prints `2.4 GHz AP` and `TX17 RX18 115200 8N1` on the ESP32-S3’s native USB console.

## Wiring

Power down both boards first. The reference setup uses **3.3 V logic**. Check each board’s supply requirements separately. The table covers signals and ground only. All GPIO numbers refer to the probe. Find the target’s RX and TX from its schematic and firmware. To remove the wired path to the PC, check the car’s power supply before disconnecting USB and any other conductive links.

| ESP32-S3 probe | Direction | Target signal |
|---|:---:|---|
| GPIO11 (SWDIO) | ↔ | SWDIO |
| GPIO12 (SWCLK) | → | SWCLK |
| GPIO17 (TX) | → | RX |
| GPIO18 (RX) | ← | TX |
| GND | Common ground | GND |

GPIO13 is reserved for reset and was left unconnected on the bench. The probe pins and Wi-Fi channel are fixed. You can change the baud rate from the PC.

**Keep the target’s RX line high when idle.** During probe startup or reset, GPIO17 can briefly stop driving the line. Noise on a floating RX input can look like a start bit, causing stray bytes or framing errors that disrupt the first command. If nothing else reliably holds RX high, enable the target’s internal pull-up before enabling UART reception. It only takes effect once the target configures the pin. If RX must stay high from power-on, choose an external pull-up appropriate for the circuit.

## Use the probe on Windows

**Install the [usbip-win2 client and driver](https://github.com/vadimgrn/usbip-win2/releases/tag/v.0.9.8.1)** and restart if prompted. The bench used version 0.9.8.1. Power both boards and join the network you configured. The probe accepts one client on channel 1 in the 2.4 GHz band. Use it only in a trusted environment.

**Check existing imports** in PowerShell. Adjust the path if you installed the client elsewhere.

```powershell
$usbip = 'C:/Program Files/USBip/usbip.exe'
& $usbip port
```

**Attach only the devices you need.** Each accepts one import at a time. Check the firmware mode and skip any device already listed. Record each new **USB/IP port number** for detaching later.

In composite mode, `1-1` provides both functions. In dual mode, `1-1` is the debugger only (`AIDB CMSIS-DAP`). Skip this command for serial-only use in dual mode.

```powershell
& $usbip attach -r 192.168.4.1 -b 1-1 --once --receive-mode zero-copy
& $usbip port
```

For serial access in dual mode, attach `1-2` (`AIDB UART`).

```powershell
& $usbip attach -r 192.168.4.1 -b 1-2 --once --receive-mode zero-copy
& $usbip port
```

**Check Device Manager.** Match the VID and PID of each import to your local settings. For each device you attached, check the relevant driver or port. The debugger uses WinUSB and the serial port appears as a COM port. In dual mode the two devices have different PIDs and the same serial number. Update any tools that filter on old IDs.

```text
  Keil / pyOCD          Serial terminal
       |                       |
    WinUSB               USB Serial
       +-----------+-----------+
          USB/IP (usbip-win2)
                   |
            Wi-Fi / TCP/IP
                   |
        ESP32-S3 USB/IP server
       +-----------+-----------+
  CMSIS-DAP v2             CDC-ACM
       | SWD                   | UART
       +--------- STM32 -------+
```

Keep the three ports straight. The **wired COM port** flashes the ESP32-S3. The **wireless COM port** carries STM32 serial data. The **USB/IP port number** identifies this import.

## Use the probe on Linux

With the Linux `usbip` client and `vhci_hcd` available, join the probe’s Wi-Fi and check `usbip port`. The bus IDs match Windows. Attach only missing devices. In dual mode you can run either command or both.

- `sudo usbip attach -r 192.168.4.1 -b 1-1` imports the composite device or the debugger in dual mode.
- `sudo usbip attach -r 192.168.4.1 -b 1-2` imports the serial port in dual mode only.

Match the imported VID/PID and serial number before selecting `/dev/ttyACM*`. After closing the relevant tool, use `sudo usbip detach -p PORT` with the local port number from `usbip port` for each device you want to release.

## First checks

Start with a read-only check. For serial logs alone, skip to step 2.

1. **Identify the target.** In Keil µVision or a tool such as pyOCD in VS Code, disable automatic downloads, select CMSIS-DAP and SWD, and start at 100 kHz. A debug port ID confirms communication. Check the actual chip and flash capacity separately.
2. **Check both serial directions.** Open the wireless port (COM on Windows, `/dev/ttyACM*` on Linux) at the target’s baud rate. The probe starts at **115200, 8 data bits, no parity, 1 stop bit, no flow control**. Assert **DTR (Data Terminal Ready)** to enable forwarding. Wait for the target to start. Send a harmless query it supports and check the reply before sending another. Boot logs alone confirm only the target-to-PC direction.
3. **Program the STM32 over Wi-Fi (optional).** Verify the target project, recoverable backup, erase range and flash algorithm. Use Keil’s **Download** command or a configured pyOCD workflow to write **the STM32 project’s image**. Never write the probe’s `wireless_esp_dap.bin` to the STM32. Compare a readback with the intended image, start the application and check its version, heartbeat or serial reply. After a temporary test, restore and verify the original firmware. Erase coverage depends on the project and tool settings.
4. **Disconnect.** Wait for the last reply you need. Close the tools using the device you want to release. In dual mode you can keep the other device attached. On Windows, run the following once per import you want to release and check the final list.

```powershell
& $usbip port
$importPort = Read-Host 'Enter the USB/IP port number for this import'
if ($importPort -notmatch '^[0-9]+$') { throw 'Check the USB/IP port number.' }
& $usbip detach -p $importPort
& $usbip port
```

### Changing the baud rate

Switched the target from 115200 to 9600? Set the same rate in your terminal. You can leave the probe firmware alone. It supports **9600, 19200, 38400, 57600, 115200, 230400, 460800 and 921600** and returns to 115200 on reboot. The target firmware controls its own UART. The v0.2.0 checks covered all eight rates offline. Hardware checks used 9600 and 115200.

Pause traffic in both directions, let transmissions finish and read any remaining data first. The probe rejects changes while transmitting and clears its receive buffer when switching to a different rate. Keep DTR asserted during use. Data received while DTR is low may be discarded when forwarding resumes.

**For important commands, wait for the target’s reply before closing the port.** If the terminal lowers DTR on close, the probe stops accepting new writes. Normally it acknowledges the DTR request once it has handed all queued bytes to the UART hardware. The hardware may still be sending the last few bytes. A successful close doesn’t confirm delivery. Cancelling a pending write cannot recall bytes already passed to the UART hardware.

### Grouping DAP commands

If you’re writing host software, use `DAP_ExecuteCommands` to run several commands in one packet. For multiple packets, queue them with `DAP_QueueCommands` and trigger execution with `DAP_ExecuteCommands`. The probe has 10 request slots. Work in progress and unread replies also occupy slots. Starting empty, queue at most nine packets and reserve one slot for the trigger. Check each result. A later failure won’t undo earlier operations on the target.

## Bench results

### Current revision

We built each mode separately and tested both on the same stationary bench.

| Check | Results and limits |
|---|---|
| Windows | USB/IP import, serial exchanges and SWD reads worked in both modes. The first attempt to join Wi-Fi in composite mode failed. A retry succeeded. We did not test Wi-Fi loss on Windows this time. |
| Ubuntu VM | Both modes worked on first import, after a normal reimport and after Wi-Fi loss. The old serial handle became invalid. We imported the device again and reopened the port. |
| Routine Keil µVision use | Both modes passed programming, independent full-flash readback, startup and restoration of the original application. Breakpoints, memory reads, single-stepping and normal exit also worked. |
| Keil during back-to-back large serial writes on Windows | We tested two loads once each per mode. Both composite runs failed the breakpoint check. In one, the STM32 stayed halted after exit. We verified its state and performed a controlled reset. In both dual runs, we hit the breakpoint, read memory and stepped while writes were still in progress. |

**A completed write does not confirm receipt by the STM32.** In both dual runs, the target application's receive state was consistent with an invalid input line. The cause is unknown. While halted, the STM32 may miss incoming bytes. Pause critical traffic before halting, confirm the target is running before resuming transfers and verify replies or checksums. We did not test heavy concurrent traffic on Linux, long-term reliability or continuation of an active Keil session after Wi-Fi loss.

### v0.2.0 composite firmware

We tested v0.2.0 on a stationary bench with an ESP32-S3 (16 MiB flash) and an STM32F103C8T6. The PC powered the probe over USB. The target had a separate supply. See [Validation](VALIDATION.md) for the scope and repeatable checks.

- **Windows 11.** Both functions appeared under one composite device. Serial queries worked alongside SWD reads and grouped DAP commands. Detaching, reattaching and toggling DTR worked. With both tools closed, the import returned after a Wi-Fi interruption without a manual attach. Reopening the tools worked. Recovery of a live Keil session or its breakpoints remains untested.
- **Ubuntu VM.** The kernel USB/IP client handled serial traffic and SWD reads together. Normal reimport worked. Losing Wi-Fi with the serial port open invalidated the old handle. Reimporting and reopening the port restored communication.
- **Large serial writes.** Direct USB/IP tests from Windows at 115200 and 9600 baud checked the bytes received by the target, including a cancellation case. At both rates, a DAP reply arrived before the large write finished. Those tests did not cover other cancellation points, multiple outstanding writes or every supported baud rate.
- **Serial data loss.** In one Windows test, one 64-byte frame went missing when the application paused reading. The host reported no error. A separate direct USB/IP test deliberately exceeded the receive capacity and got an overrun indication. The cause of the Windows loss remains unknown.
- **Keil µVision.** The first download reported `Erase Failed!RDDI-DAP Error`. A full readback showed the original flash contents were intact. After a fresh import, we programmed and ran a test image that changed only the first flash page, then restored the original application. Independent full-flash readbacks confirmed both images. In a separate incident, the debug session ended unexpectedly after the first single-step and left the target halted. Follow-up tests covered programming, breakpoints, stepping, normal exit and re-entry. In six follow-up cycles on one import, the target answered serial queries after every exit, including two exits directly from a halted state. **Neither failure recurred in follow-up tests. Both causes remain unknown.**
- **Probe diagnostics.** After we deliberately halted the ESP32-S3 cores for inspection, USB/IP connections timed out. Restarting the probe with the same firmware restored service. The cause is unclear.

Wireless replies can occasionally take a long time. In composite mode, serial and debug traffic share a TCP connection, so multiple pending writes can delay debug requests. Dual mode gives each device its own TCP connection. Both still share Wi-Fi and probe resources. Unread DAP replies can also affect later commands. Earlier VS Code tests covered a configured programming workflow and one serial query at a time. The default GUI buttons, unattended operation and long-term reliability remain unverified.

## Troubleshooting

| Symptom | What to check first |
|---|---|
| Build stops at the USB ID check | Check the mode, ID format and nonzero VID. Dual mode needs distinct nonzero PIDs and an empty composite PID. Use the offline checks until you can confirm authorization. |
| Wi-Fi is visible but the COM port is missing | Check the driver and USB Serial binding. Look for `1-1` in composite mode or `1-2` in dual mode. Attach only the missing device. |
| No reply to the first command | Check that the target is running, then check the COM port, DTR, both baud rates, crossed TX/RX and the target RX pull-up. Wait for startup and try a harmless query. |
| Rate change fails or text is garbled | Drain old data, wait for transmission to finish and match the target to a supported rate. |
| Missing data after a burst or a pause | Keep reading continuously. Send one query at a time and check sequence numbers or checksums where possible. Some replies also went missing in earlier burst tests. Sustained lossless transfer is unproven. |
| Keil reports an error, exits unexpectedly or gets mismatched replies | Stop sending commands. Save the error and logs, check whether the target is halted and verify flash contents after a failed download. Avoid blind retries, resets or resumes. Once you’ve recorded the state, close both tools, check the import number, detach, reattach and start a fresh session. |
| Wi-Fi drops | Pause writes. Check power and target state. Once Wi-Fi returns, run `& $usbip port` before attaching again. Recheck the device and target even if the import returns on its own. |

**Unexpected serial disconnect in dual mode.** When the probe detects a connection error, it discards unsent data in its software queue. Bytes already handed to the UART hardware may still reach the target. Check what the target actually did before retrying a write. Losing the Wi-Fi association invalidates both sessions. Check each mapping after reconnection and reopen the tools you need.

## Acknowledgments

Thanks to the developers and contributors behind these projects.

- [windowsair/wireless-esp8266-dap](https://github.com/windowsair/wireless-esp8266-dap) provided the firmware base. We added native serial forwarding alongside the debug interface and contributed a fix for the debug bulk OUT completion length in [PR #116](https://github.com/windowsair/wireless-esp8266-dap/pull/116).
- Arm provides the [CMSIS-DAP reference firmware](https://github.com/ARM-software/CMSIS-DAP). We ported the CMSIS-DAP command handling as part of the windowsair firmware above. See [Third-party notices](THIRD_PARTY_NOTICES.md) for provenance and licenses.
- [vadimgrn/usbip-win2](https://github.com/vadimgrn/usbip-win2) provided the Windows USB/IP client and virtual USB driver used on the bench.
- [cezanne/usbip-win](https://github.com/cezanne/usbip-win) v0.3.5 was used for compatibility testing of PR #116.

## License

This project retains the upstream [MIT License](LICENSE) with no additional conditions. Third-party components retain their own licenses. See [Third-party notices](THIRD_PARTY_NOTICES.md). Install the Windows USB/IP driver separately. This repository does not distribute it.

## Disclaimer

This project is provided as is, without any guarantee of suitability for a particular purpose or compatibility with specific devices. Check power, logic levels, wiring, target, firmware and erase and write ranges before use. Back up important data and verify that you can restore it. To the extent permitted by applicable law, the authors and contributors accept no liability for damage to the target, probe, PC or other equipment, or for loss of programs or data arising from use of this project.
