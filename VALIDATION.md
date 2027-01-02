# Validation scope

**This revision is limited to offline validation.** Neither the default composite build nor the optional dual-device build has been tested on hardware in this revision. See [Offline check](#offline-check) and [Hardware checks for a new build](#hardware-checks-for-a-new-build).

## Reference hardware results

The **v0.2.0 composite firmware** ran on a stationary ESP32-S3 and STM32F103C8T6 setup. Windows and an Ubuntu VM each imported the probe and used SWD and the serial port. Keil µVision programmed the target and restored its original firmware. **A Windows serial read pause lost data. One Keil download failed and one debug session ended unexpectedly.** Subsequent successful runs did not explain those failures.

The ESP32-S3 had 16 MiB of flash and used USB power from the PC. The STM32 had its own supply. The boards shared ground, the target UART RX pull-up was enabled, and NRST was disconnected. The probe used one locally configured build throughout these checks. The clients used the probe one at a time. See the [wiring guide](README.zh-CN.md#接线) in Chinese.

| Check | Result on v0.2.0 | Limits |
|---|---|---|
| Clean build and host tests | ESP-IDF 6.1 built the firmware from a fresh checkout. The host tests passed and the invalid USB configurations were rejected. | The clean build used synthetic USB IDs. The hardware build used local settings. |
| Windows 11, usbip-win2 0.9.8.1 | One import exposed WinUSB and a COM port. Both worked after detach and reimport. Serial queries continued during SWD reads and queued DAP commands. | The application waited for each reply before sending the next query. The grouped commands used `DAP_Info`. |
| Windows Wi-Fi interruption | The USB/IP mapping returned without a manual attach. Serial, SWD and grouped DAP commands worked again. | Both applications were closed before the interruption. No active Keil session or flash write was interrupted. |
| Ubuntu VM, kernel USB/IP | Serial queries and SWD reads worked on the first import, after a normal reimport and after Wi-Fi loss. | The serial port was open when Wi-Fi dropped. Its old handle stopped working. The test detached the old mapping and imported the probe again. |
| Serial settings | The probe resumed reception after DTR was lowered and raised. Routine queries used 115200 baud, 8N1. | The offline suite covered all eight rates. Hardware tests used 9600 and 115200. |

### Serial transfers

- **PC to target.** A test client sent USB/IP requests directly. After a 4 KiB write was acknowledged, the client submitted a 64 KiB write followed by `DAP_Info`. The debug reply arrived before the large write completed. The target received all 68 KiB in order at both tested rates. When the client cancelled the second write in a separate run at each rate, only the first 4 KiB arrived. Cancellation cannot recall bytes already handed to the UART hardware.
- **Target to PC.** Windows received the full 64 KiB when a reader kept draining the COM port. In one run with application reads paused, a 64-byte frame was missing after reads resumed. Windows reported no error. The cause remains open.
- **Overflow indication.** A separate client stopped submitting USB/IP serial reads until the probe's receive capacity was exceeded. The probe reported a CDC overrun. This test exercised a different point in the data path from the Windows application pause.

### Keil programming and debugging

Keil µVision 5.43.1.0 used CMSIS-DAP over SWD at 100 kHz. Only the first 1 KiB flash page of the STM32 was programmed. The test compared the full 64 KiB against the expected contents before starting the test program and again before restarting the restored application.

- **Download.** The first attempt reported `Cannot Load Flash Programming Algorithm` and `Erase Failed!RDDI-DAP Error`. Independent readback matched the original program. After reimport, the same project programmed successfully. The test program's counter advanced, and the original program was restored and verified. A separate repeat also succeeded on its first attempt after an OpenOCD read on the same mapping.
- **Debug exit.** One session ended unexpectedly after a single step. The target remained halted. Two subsequent sessions completed normally. A follow-up ran six more breakpoint, single-step and exit cycles on one mapping, including two exits directly from a halted state. The target answered serial queries after each exit. The earlier unexpected exit remains unexplained.

## Known issues and precautions

- **Serial data loss.** Keep reading the port. Use sequence numbers and checksums if gaps matter. A separate earlier test got only one reply to four back-to-back requests. The loss point was not identified.
- **Closing or changing rates.** A successful DTR-low response means the software queue has passed its data to the UART. The last bytes can still be on the wire. Wait for the target's reply before closing. Reopening can discard input received with DTR low. Changing the baud rate clears buffered input. The probe rejects a change while transmission is busy.
- **Connection sharing.** In composite mode, multiple pending serial writes can delay debugging. In dual mode each device has its own TCP connection, but both depend on the same Wi-Fi link and probe. Unread debug replies can interfere with later commands. Stop sending commands if replies no longer match. Save the log, close both clients, detach and reimport. After a failed download, verify the target contents before restarting it.
- **Unexpected disconnect in dual mode.** Detecting a serial connection error discards data still in the software queue. Bytes in the hardware FIFO may still be transmitted. Verify the target state before retrying. A Wi-Fi disassociation invalidates both sessions. Check each import and reopen affected tools.
- **Wi-Fi and recovery.** Occasional long delays remain under investigation. A restored mapping does not guarantee that the previous debug session or breakpoint state survives.
- **Halting the probe itself.** After both ESP32-S3 cores were halted and resumed over JTAG for inspection, USB/IP timed out. Restarting the probe with the same firmware restored service. The cause is unknown. This was separate from halting the STM32 over SWD.

These checks do not establish long-term reliability, lossless sustained throughput, operation in motion or compatibility with other boards.

## Earlier firmware

The following tests used older firmware. The VS Code workflow and external power setup were not repeated for v0.2.0 or this revision.

| Test | Evidence | Limits |
|---|---|---|
| USB enumeration | A single import on Windows 11 exposed the WinUSB interface and a COM port. | Requires a functioning USB/IP client and driver. |
| External power | With no USB cable to the PC, the externally powered boards exchanged a checked serial reply and Keil read the target debug port ID. | This was a stationary setup. It did not test electrical protection, moving range or automatic reconnection. |
| Physical UART | The host sent 132 bytes and received 58. Commands 1, 2 and 4 returned the expected sequence and checksum. The STM32 rejected command 3 with a bad checksum. Target counters matched. | These were paced request and reply frames on a test program. Arbitrary bytes sent to an unrelated target need not produce replies. |
| Wireless programming | Keil µVision wrote a first-page test application on an STM32F103C8T6. The full 64 KiB readback matched the expected image. The original program was restored and verified. | This result applies to the tested target and layout. |
| VS Code | An Arm Keil Studio setup using CMSIS Developer Assistant and pyOCD completed a separate programming and restoration test. Both 64 KiB readbacks matched. | The probe image was not re-identified during that test. The default GUI Load button was not tested. |

The VS Code test used a fixed first-page image and serial requests sent one at a time. The target had to be running. The first attempt after programming gave no reply, and the first frame after starting the target was missed. Reopening the port and allowing startup time yielded the expected replies. No speed comparison, unattended workflow or interactive debugging acceptance test was performed in that setup.

## Offline check

Run these checks from the repository root on Windows with Python 3.13, the Visual Studio C++ build tools and CMake on PATH. If the default in [tests/msvc.py](tests/msvc.py) differs from your installation, set `VCVARS64` to the full path of `vcvars64.bat`. Keep Python assertions enabled.

```powershell
python -I -B tests/run-offline.py
python -I -B tests/check-usb-config.py
```

The first command runs isolated host tests with simulated transport, UART, GPIO and task scheduling. Coverage includes all eight baud rates, DTR transitions, read pauses, backpressure, cancellation, grouped DAP commands, partial TCP writes and reconnection. Simulated startup failures exercise task and queue cleanup. The dual-device tests cover session admission and rollback, the two USB identities and descriptors, independent cancellation with matching request numbers, serial backpressure, disconnects and reconnection.

For the [serial checks](tests/check-physical-uart.py) alone, run `python -I -B tests/check-physical-uart.py .`. They check that a debug query or cancellation can be handled after a maximum-size write while data from the previous acknowledged write is still queued. They also compare the serial output byte for byte and verify that synthetic USB IDs agree across the USB/IP device list, import reply and USB device descriptor.

The second command checks that missing or invalid USB IDs stop configuration, even if old values are cached. It also reuses one CMake build directory while switching from composite to dual, changing the serial PID and switching back. This test simulates the ESP-IDF mode selection and checks the generated header after each change. Neither command requires a board, local USB IDs or Wi-Fi credentials. These simulations cannot establish driver binding, delivery on a physical UART or recovery of an active debug session.

## Hardware checks for a new build

Repeat these checks with your own build, USB IDs and target. Use a setup where it is safe to halt or reset the target.

1. Record the application hash, ESP-IDF revision, target firmware, wiring, host tools and driver versions. Keep configured images, credentials, raw logs and backups private.
2. On Windows and Linux, check both functions after one composite import. For a dual build, import `1-1` (debugger) and `1-2` (serial) separately and together. Verify distinct PIDs and a shared serial number. Detach and reimport each device while checking that the other handle stays usable. Check target identity, serial queries and SWD reads with DTR asserted. Test loss of Wi-Fi separately.
3. At low and typical baud rates, interleave large serial writes with debug queries and cancellation. Check the bytes received by the target, including any already handed to the UART when a write was cancelled. Test sustained traffic and paused reads separately.
4. Before programming the target, verify a backup, the erase range and the recovery procedure. Check Keil download, readback, startup, breakpoint, single step, exit and re-entry within one import. Restore and verify the original target program, then check serial recovery independently.
5. Close both clients, verify that every import has been detached and record which firmware remains on each board.
