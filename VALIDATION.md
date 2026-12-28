# Validation scope

**The current ESP32-S3 firmware has passed offline checks and a clean build. Hardware verification is pending.** The last board run predates the serial transmit queue change and the TCP startup fix.

| Firmware | What was checked | What remains open |
|---|---|---|
| Current candidate | 15/15 host test groups, 10/10 invalid USB configurations rejected, clean ESP-IDF 6.1 build with synthetic USB IDs | Hardware tests with the final configuration, including Windows, Ubuntu and Keil |
| Previous candidate | Windows 11 and Ubuntu VM imports, serial queries and SWD reads. Windows also exercised queued DAP commands during serial traffic. | Neither of the two latest fixes was present. No target programming or interactive Keil session. |
| Earlier bench firmware | Separate Keil and VS Code programming, readback and restoration tests | These results apply only to the setups described below. |

## Reference hardware results

### Previous candidate

One locally configured ESP32-S3 image ran throughout the Windows and Ubuntu checks. The probe had 16 MiB of flash. The STM32F103C8T6 ran its existing program with its UART RX pull-up enabled. The boards shared ground and NRST was disconnected. The test used 115200 baud, 8N1 and 100 kHz SWD. See the [wiring guide](README.zh-CN.md#接线) (Chinese).

| Scenario | Observed behavior | Scope |
|---|---|---|
| Windows 11, initial import | One composite device exposed WinUSB and a COM port. Serial queries, DAP requests and SWD reads returned the expected results. | One serial query at a time. |
| Windows 11, detach and reimport | Serial queries continued to receive matching replies while the host read the target over SWD and executed queued DAP commands. | Short functional check with a running target. |
| Windows 11, Wi-Fi interruption | In one completed run with usbip-win2 0.9.8.1, the mapping returned without a manual attach. Serial, SWD and DAP checks passed after recovery. | Both clients were closed before disconnection. This did not test interruption of a write or recovery of an active Keil session. |
| Ubuntu VM, kernel USB/IP | Both initial import and reimport returned periodic serial data and a matching query reply. SWD read the running target with the port open. Both imports detached cleanly. | One query per import. No Wi-Fi interruption test. |

The DAP checks used `DAP_Info` with single-packet execution and queued commands. They did not exercise grouped flash writes. Target flash readbacks before and after the Windows recovery checks matched the reference program. The test never wrote target flash.

### Earlier bench firmware

| Test | Evidence | Limits |
|---|---|---|
| USB enumeration | A single import on Windows 11 exposed the WinUSB interface and a COM port. | Requires a functioning USB/IP client and driver. |
| External power | With no USB cable to the PC, the externally powered boards exchanged a checked serial reply and Keil read the target debug port ID. | This was a stationary setup. It did not test electrical protection, moving range or automatic reconnection. |
| Physical UART | The host sent 132 bytes and received 58. Commands 1, 2 and 4 returned the expected sequence and checksum. The STM32 rejected command 3 with a bad checksum. Target counters matched. | These were paced request and reply frames on a test program. Arbitrary bytes sent to an unrelated target need not produce replies. |
| Wireless programming | Keil µVision wrote a first-page test application on an STM32F103C8T6. The full 64 KiB readback matched the expected image. The original program was restored and verified. | This result applies to the tested target and layout. |
| VS Code | An Arm Keil Studio setup using CMSIS Developer Assistant and pyOCD completed a separate programming and restoration test. Both 64 KiB readbacks matched. | The probe image was not re-identified during that test. The default GUI Load button was not tested. |

The VS Code test used a fixed first-page image and serial requests sent one at a time. The target had to be running. The first attempt after programming gave no reply, and the first frame after starting the target was missed. Reopening the port and allowing startup time yielded the expected replies. No speed comparison, unattended workflow or interactive debugging acceptance test was performed in that setup.

## Known issues

- **Concurrent writes.** Serial and debug requests share one connection. Multiple outstanding writes can still fill the transmit queue and delay a later debug request.
- **Serial reception.** On Windows over USB/IP, pausing reads can leave gaps after the host resumes. Read continuously and check sequence numbers when missing bytes matter. In one earlier target test, four requests sent together produced one reply. The loss point remains unknown.
- **Serial close and rate changes.** When DTR falls, a normal control response means the software queue has handed its data to the UART. The hardware may still be transmitting. Wait for the target's reply before closing. Reopening can discard data received with DTR low. Switching to a different baud rate clears buffered input. The probe rejects the change if the transmitter is busy.
- **Wireless and debug recovery.** Occasional long delays remain under investigation. Unread debug replies can interfere with later commands. If replies no longer match, stop both clients and detach before reimporting. A returning mapping does not guarantee that the original Keil session or breakpoints will survive.
- **Earlier Keil failures.** Under load, a breakpoint and stepping worked but exiting Keil produced an error. Restarting debug in the same import failed. One later import required a target reset to restore serial replies. The role of partial TCP writes and full debug queues in those failures remains unknown.

## Offline check

Run these checks from the repository root on Windows with Python 3.13, the Visual Studio C++ build tools and CMake on PATH. If the default in [tests/msvc.py](tests/msvc.py) differs from your installation, set `VCVARS64` to the full path of `vcvars64.bat`. Keep Python assertions enabled.

```powershell
python -I -B tests/run-offline.py
python -I -B tests/check-usb-config.py
```

The first command runs isolated host tests with simulated transport, UART, GPIO and task scheduling. Coverage includes all eight baud rates, DTR transitions, read pauses, backpressure, cancellation, grouped DAP commands, partial TCP writes and reconnection. Four simulated startup configurations also checked that TCP task creation failure reports an error and leaves no DAP task or queues allocated.

For the [serial checks](tests/check-physical-uart.py) alone, run `python -I -B tests/check-physical-uart.py .`. They check that a debug query or cancellation can be handled after a maximum-size write while data from the previous acknowledged write is still queued. They also compare the serial output byte for byte and verify that synthetic USB IDs agree across the USB/IP device list, import reply and USB device descriptor.

The second command checks that missing or invalid USB IDs stop configuration, even if old values are cached. Neither command requires a board, local USB IDs or Wi-Fi credentials. The separate ESP-IDF build used local dependencies and synthetic IDs for offline validation only.

## Hardware checks for a new build

**Pending for the current candidate.** Run these checks on the final build with authorized local USB IDs and settings.

1. Record the application hash, ESP-IDF revision, target firmware, wiring, host tools and driver versions. Keep configured images, credentials, raw logs and backups private.
2. On Windows and Linux, verify both functions after a single import. Check target identity, serial queries in both directions and SWD reads with DTR asserted. Detach and reimport normally before testing unexpected Wi-Fi loss.
3. At low and typical baud rates, interleave large serial writes with debug queries and cancellation. Check the bytes received by the target, including any already handed to the UART when a write was cancelled. Test sustained traffic and paused reads separately.
4. Before programming the target, verify a backup, the erase range and the recovery procedure. Check Keil download, readback, startup, breakpoint, single step, exit and re-entry within one import. Restore and verify the original target program, then check serial recovery independently.
5. Close both clients, verify the final detach and record which firmware remains on each board.
