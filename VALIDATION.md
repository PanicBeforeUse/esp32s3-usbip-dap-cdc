# Validation scope

**Both modes passed the [offline checks](#offline-check), separate ESP-IDF builds and routine hardware checks.** With large serial writes queued back to back, Keil breakpoint checks failed in composite mode and passed in dual mode. Use dual mode for this workload. Follow the [hardware checklist](#hardware-checks-for-a-new-build) when testing a new build.

## Reference hardware results

### Current revision

The clean ESP-IDF 6.1 builds used synthetic USB IDs. For the bench tests, we built a separate ESP32-S3 image for each mode with local settings and verified each image by readback. Windows (usbip-win2 0.9.8.1, zero-copy) and an Ubuntu 24 VM (kernel USB/IP) took turns importing the same probe connected to an STM32.

| Check | Composite (default) | Dual |
|---|---|---|
| Windows USB/IP, serial queries and SWD reads | Passed on retry. The first Wi-Fi connection failed before import. | Passed |
| Ubuntu VM with kernel USB/IP | Passed on first import, normal reimport and recovery after Wi-Fi loss | Passed the same checks |
| Keil µVision programming and restoration | Passed in stages. A test script stopped after programming. We continued with independent readback without repeating the download. | Passed in one sequence |
| Routine Keil debugging | Breakpoint, memory read, single-step and exit checks passed | Passed the same checks |
| Keil during consecutive large serial writes on Windows | Breakpoint check failed at both loads. The target remained halted after one exit. | Breakpoint, memory read and single-step completed during the writes at both loads. |

On Ubuntu, Wi-Fi loss invalidated the open serial handle. We reimported the probe and reopened the port. This revision's tests did not cover Wi-Fi loss on Windows, continuation of an active Keil session after a disconnect or heavy concurrent traffic on Linux.

For each mode, the test application changed only the first flash page. We independently checked the full flash contents and startup of both the test image and the restored original. Routine debug sessions covered exiting while running and while halted. The target ran and answered serial queries after normal exits.

#### Serial burst size and debug latency

At 115200 baud, another 2 KiB made a noticeable difference in composite mode. The median `DAP_Info` round trip rose from **6.64 ms at 68 KiB** to **153.08 ms at 70 KiB**. For example, if you need a reply within 100 ms, even the 69 KiB samples ranged from 57.22 to 115.22 ms. Use dual mode when you need to debug during large queued writes. Even in dual mode, one query took 135.97 ms at 112 KiB. The host and write pattern matter. These numbers cannot guarantee a safe size for other setups.

We ran the composite firmware first, then the dual firmware on the same Windows setup. Each trial queued a burst of carriage returns from the PC in asynchronous writes of up to 64 KiB, at 115200 baud with 8N1 framing. About 40 ms after submitting the last write we sent one `DAP_Info` packet count query. For the idle trials we used the same delay without a write. We timed the host call through receipt of the matching reply, including any queueing during that call. The query talks to the probe without reading the STM32. We waited for the serial line to drain and checked a fresh application reply before the next trial.

<details>
<summary>All 27 burst sizes in KiB. Times in ms, shown as median [minimum, maximum].</summary>

All 222 timed queries returned the expected reply. We excluded three warm-ups per mode. The first sweep ran in ascending order, then we used the same shuffled schedules in both modes. We repeated sizes near the expected change in latency more often.

| Queued KiB | Trials per mode | Composite model | Composite measured | Dual measured |
|---:|---:|---:|---:|---:|
| 0 | 5 | 13.38 | 13.38 [5.66, 22.42] | 4.74 [2.76, 11.31] |
| 4 | 3 | 13.38 | 7.64 [6.29, 8.10] | 6.25 [4.56, 8.26] |
| 16 | 3 | 13.38 | 4.08 [3.44, 10.73] | 4.45 [3.54, 6.20] |
| 32 | 3 | 13.38 | 8.62 [5.68, 9.00] | 3.04 [2.88, 4.66] |
| 48 | 3 | 13.38 | 13.26 [3.65, 36.32] | 3.43 [2.91, 5.16] |
| 56 | 3 | 13.38 | 3.22 [3.16, 10.60] | 4.42 [3.74, 5.66] |
| 60 | 5 | 13.38 | 6.68 [3.40, 18.44] | 3.49 [2.65, 9.25] |
| 61 | 5 | 13.38 | 5.71 [3.16, 21.77] | 5.64 [2.90, 11.92] |
| 62 | 5 | 13.38 | 11.13 [4.82, 21.88] | 4.69 [3.05, 9.75] |
| 63 | 5 | 13.38 | 4.56 [3.02, 13.68] | 6.07 [3.18, 9.01] |
| 64 | 5 | 13.38 | 4.01 [3.27, 10.26] | 6.43 [2.81, 10.50] |
| 65 | 5 | 13.38 | 5.68 [2.94, 14.98] | 9.83 [3.21, 49.51] |
| 66 | 5 | 13.38 | 8.31 [5.91, 10.01] | 5.50 [2.95, 8.97] |
| 67 | 5 | 13.38 | 3.92 [3.04, 22.76] | 7.27 [3.16, 13.53] |
| 68 | 5 | 13.38 | 6.64 [2.97, 32.91] | 5.62 [3.51, 18.67] |
| 69 | 5 | 62.27 | 65.78 [57.22, 115.22] | 7.51 [2.70, 12.55] |
| 70 | 5 | 151.16 | 153.08 [148.34, 176.42] | 4.34 [2.74, 19.42] |
| 72 | 5 | 328.94 | 344.66 [326.89, 350.94] | 10.54 [5.05, 13.83] |
| 76 | 5 | 684.49 | 695.83 [688.47, 702.76] | 7.60 [3.02, 12.51] |
| 80 | 5 | 1040.05 | 1047.52 [1035.01, 1063.99] | 7.64 [2.79, 10.03] |
| 96 | 3 | 2462.27 | 2484.72 [2475.07, 2514.43] | 6.86 [6.11, 13.13] |
| 112 | 3 | 3884.49 | 3912.30 [3905.14, 3912.58] | 43.72 [5.15, 135.97] |
| 128 | 3 | 5306.72 | 5322.52 [5319.40, 5330.28] | 15.18 [10.52, 19.45] |
| 160 | 3 | 8151.16 | 8164.49 [8162.15, 8165.92] | 4.52 [3.32, 7.57] |
| 192 | 3 | 10995.61 | 11031.32 [11026.58, 11035.48] | 7.17 [5.36, 9.32] |
| 256 | 3 | 16684.49 | 16709.49 [16701.18, 16789.90] | 7.50 [3.41, 8.00] |
| 384 | 3 | 28062.27 | 28074.48 [28074.38, 28086.41] | 7.96 [3.54, 13.47] |

</details>

**How the model works.** At 8N1, the UART takes 10 bits per byte, so 115200 baud gives 11.25 KiB/s. The composite firmware has a 68 KiB software transmit buffer. The UART still sends the entire burst. Debug traffic on the same connection can proceed once the remaining serial data fits in the buffer.

For a burst of `Q` KiB, the estimate in milliseconds is `T₀ + max(0, (Q − 68) × 1000 / 11.25 − 40)`. We used the composite idle median of 13.3836 ms for `T₀`. The table rounds times to two decimal places. At the nominal line rate the UART can drain 0.45 KiB in the 40 ms before timing starts. This puts the model's turning point at **68.45 KiB**. The model assumes an instant burst and steady draining. It ignores host scheduling, packet boundaries, hardware FIFO and Wi-Fi variation. For the tested sizes from 80 KiB up, the largest absolute gap between this estimate and the composite median was 35.72 ms. The two connections in dual mode share Wi-Fi but have separate queues. The model only describes composite mode.

#### Concurrent serial writes and Keil debugging

We tested Keil separately on Windows at 115200 baud, 8N1. We queued three or six consecutive 64 KiB writes (192 KiB and 384 KiB), once per size and mode.

In both composite runs, Keil reported that the target was still running and the breakpoint check failed. Each trace contained a request to cancel a debug transfer and a successful USB/IP response for the original transfer. The traces do not establish who requested cancellation or why the breakpoint check failed. After one exit, independent checks showed that the STM32 was halted. We verified the target and program before a controlled reset. The other run ended with the target running.

Both dual runs completed the debug checks while serial writes were pending. The host reported complete writes in both modes. In both dual runs, the target application's receive state suggested an invalid input line. We sent a newline to clear it before checking that the application answered serial queries again. We did not count every byte received by the STM32 or capture its UART error flags, so the cause remains unknown.

### v0.2.0 composite firmware

The **v0.2.0 composite firmware** ran on a stationary ESP32-S3 and STM32F103C8T6 setup. Windows and an Ubuntu VM each imported the probe and used SWD and the serial port. Keil µVision programmed the target and restored its original firmware. **A Windows serial read pause lost data. One Keil download failed and one debug session ended unexpectedly.** Subsequent successful runs did not explain those failures.

The ESP32-S3 had 16 MiB of flash and used USB power from the PC. The STM32 had its own supply. The boards shared ground, the target UART RX pull-up was enabled, and NRST was disconnected. The probe used one locally configured build throughout these checks. The clients used the probe one at a time. See the [wiring guide](README.zh-CN.md#接线) in Chinese.

| Check | Result on v0.2.0 | Limits |
|---|---|---|
| Clean build and host tests | ESP-IDF 6.1 built the firmware from a fresh checkout. The host tests passed and the invalid USB configurations were rejected. | The clean build used synthetic USB IDs. The hardware build used local settings. |
| Windows 11, usbip-win2 0.9.8.1 | One import exposed WinUSB and a COM port. Both worked after detach and reimport. Serial queries continued during SWD reads and queued DAP commands. | The application waited for each reply before sending the next query. The grouped commands used `DAP_Info`. |
| Windows Wi-Fi interruption | The USB/IP mapping returned without a manual attach. Serial, SWD and grouped DAP commands worked again. | Both applications were closed before the interruption. No active Keil session or flash write was interrupted. |
| Ubuntu VM, kernel USB/IP | Serial queries and SWD reads worked on the first import, after a normal reimport and after Wi-Fi loss. | The serial port was open when Wi-Fi dropped. Its old handle stopped working. The test detached the old mapping and imported the probe again. |
| Serial settings | The probe resumed reception after DTR was lowered and raised. Routine queries used 115200 baud, 8N1. | The offline suite covered all eight rates. Hardware tests used 9600 and 115200. |

#### Serial transfers

- **PC to target.** A test client sent USB/IP requests directly. After a 4 KiB write was acknowledged, the client submitted a 64 KiB write followed by `DAP_Info`. The debug reply arrived before the large write completed. The target received all 68 KiB in order at both tested rates. When the client cancelled the second write in a separate run at each rate, only the first 4 KiB arrived. Cancellation cannot recall bytes already handed to the UART hardware.
- **Target to PC.** Windows received the full 64 KiB when a reader kept draining the COM port. In one run with application reads paused, a 64-byte frame was missing after reads resumed. Windows reported no error. The cause remains open.
- **Overflow indication.** A separate client stopped submitting USB/IP serial reads until the probe's receive capacity was exceeded. The probe reported a CDC overrun. This test exercised a different point in the data path from the Windows application pause.

#### Keil programming and debugging

Keil µVision 5.43.1.0 used CMSIS-DAP over SWD at 100 kHz. Only the first 1 KiB flash page of the STM32 was programmed. The test compared the full 64 KiB against the expected contents before starting the test program and again before restarting the restored application.

- **Download.** The first attempt reported `Cannot Load Flash Programming Algorithm` and `Erase Failed!RDDI-DAP Error`. Independent readback matched the original program. After reimport, the same project programmed successfully. The test program's counter advanced, and the original program was restored and verified. A separate repeat also succeeded on its first attempt after an OpenOCD read on the same mapping.
- **Debug exit.** One session ended unexpectedly after a single step. The target remained halted. Two subsequent sessions completed normally. A follow-up ran six more breakpoint, single-step and exit cycles on one mapping, including two exits directly from a halted state. The target answered serial queries after each exit. The earlier unexpected exit remains unexplained.

## Known issues and precautions

- **Serial data loss.** Keep reading the port. Use sequence numbers and checksums if gaps matter. A separate earlier test got only one reply to four back-to-back requests. The loss point was not identified.
- **Closing or changing rates.** A successful DTR-low response means the software queue has passed its data to the UART. The last bytes can still be on the wire. Wait for the target's reply before closing. Reopening can discard input received with DTR low. Changing the baud rate clears buffered input. The probe rejects a change while transmission is busy.
- **Concurrent debugging.** Composite mode shares one TCP connection. Pending serial writes can delay debug requests and Keil breakpoint checks can fail. Use dual mode for concurrent bulk writes. Each device gets a separate connection, but they still share Wi-Fi and probe resources. If debugging fails, stop writes and save the log. Check whether the target is halted before deciding how to recover. After a failed download, verify flash contents before restarting. If replies no longer match, close both tools, detach and reimport.
- **Halting the STM32.** In either mode the application may be unable to service its UART while halted. A successful host write does not prove that the target received every byte. Pause critical traffic before halting. Confirm the target is running before resuming transfers and check replies, sequence numbers or checksums.
- **Unexpected disconnect in dual mode.** Detecting a serial connection error discards data still in the software queue. Bytes in the hardware FIFO may still be transmitted. Verify the target state before retrying. A Wi-Fi disassociation invalidates both sessions. Check each import and reopen affected tools.
- **Wi-Fi and recovery.** Occasional long delays remain under investigation. A restored mapping does not guarantee that the previous debug session or breakpoint state survives.
- **Halting the probe itself (v0.2.0).** After both ESP32-S3 cores were halted and resumed over JTAG for inspection, USB/IP timed out. Restarting the probe with the same firmware restored service. The cause is unknown. This was separate from halting the STM32 over SWD.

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
3. At low and typical baud rates, interleave large serial writes with debug queries and cancellation. Check the bytes received by the target, including any already handed to the UART when a write was cancelled. Test sustained traffic and paused reads separately. If you test breakpoints during writes, use disposable test data. Check the target's running state after exit and verify UART reception independently.
4. Before programming the target, verify a backup, the erase range and the recovery procedure. Check Keil download, readback, startup, breakpoint, single step, exit and re-entry within one import. Restore and verify the original target program, then check serial recovery independently.
5. Close both clients, verify that every import has been detached and record which firmware remains on each board.
