# Validation scope

## Reference hardware results

The following results refer to earlier bench firmware. The source preview requires local USB IDs and access point configuration. Its output has not yet been tested on a board.

| Test | Evidence | Limits |
|---|---|---|
| USB enumeration | A single import on Windows 11 exposed the WinUSB interface and a COM port. | Requires a functioning USB/IP client and driver. |
| External power | With no USB cable to the PC, the externally powered boards exchanged a checked serial reply and Keil read the target debug port ID. | This was a stationary setup. It did not test electrical protection, moving range or automatic reconnection. |
| Physical UART | The host sent 132 bytes and received 58. Commands 1, 2 and 4 returned the expected sequence and checksum. The STM32 rejected command 3 with a bad checksum. Target counters matched. | These were paced request and reply frames on a test program. Arbitrary bytes sent to an unrelated target need not produce replies. |
| Wireless programming | Keil µVision wrote a first-page test application on an STM32F103C8T6. The full 64 KiB readback matched the expected image. The original program was restored and verified. | This result applies to the tested target and layout. |
| VS Code | An Arm Keil Studio setup using CMSIS Developer Assistant and pyOCD completed a separate programming and restoration test. Both 64 KiB readbacks matched. | The probe image was not re-identified during that test. The default GUI Load button was not tested. |

The VS Code test used a fixed first-page image and serial requests sent one at a time. The target had to be running. The first attempt after programming gave no reply, and the first frame after starting the target was missed. Reopening the port and allowing startup time yielded the expected replies. No speed comparison, unattended workflow or interactive debugging acceptance test was performed in that setup.

## Known issues

- Under load, a breakpoint and stepping succeeded but exiting Keil produced an error. Restarting debug within the same import failed. A later import needed a target reset to recover serial responses.
- Recovery after unexpected Wi-Fi loss is unreliable. A normal detach is a separate case.
- In one target test, four requests sent together produced one reply. The point of loss remains unknown. Allow the target to start and use paced exchanges for the initial check.
- Offline tests exposed incomplete TCP writes and a possible stall when both debug queues fill. The experimental fix has not been integrated. The relationship to the Keil failures remains unproven.

## Offline check

With Python 3.13 and the Visual Studio C++ build tools on Windows, run the following from the root. Check the Visual Studio path in `tests/check-native-serial.py` first.

```powershell
python -B tests/check-physical-uart.py .
```

The test compiles selected firmware paths with simulated transport and UART functions. It uses synthetic IDs in a temporary host build and requires neither local configuration file. It checks that the USB/IP device list, import reply and USB device descriptor encode the same VID/PID in their respective byte orders. It also checks independent byte streams, a debug query during a pending serial read, transfer cancellation, backpressure and reopening. The helper file contains the earlier memory-loopback harness. Use the physical UART entry point above for this configuration.

## Hardware checks for a new build

Record the application hash, ESP-IDF revision, target program, host tools and driver versions. Confirm both interfaces appear after one import. Check target identification, then test known UART requests and replies with a running target program. For a write test, first save and verify the original target contents, check the exact erase range, compare the readback and verify restoration. Close both clients, detach and confirm the import is gone. Report unexpected disconnects and sustained-load tests separately.
