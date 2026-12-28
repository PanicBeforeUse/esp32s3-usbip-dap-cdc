"""Bounded host replay of the S3 SWJ pins command with independent pad levels."""
import subprocess
import tempfile
from pathlib import Path
from runpy import run_path

ROOT = Path(__file__).resolve().parents[1]
compile_fixture = run_path(str(Path(__file__).with_name("msvc.py")))["compile_fixture"]

# Compile the production pin helpers and timer. Writes cannot change the input
# stimulus: a high output with a low pad must time out and report the low pad.
HOST = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#define CONFIG_IDF_TARGET_ESP32S3 1
#define __STATIC_INLINE static inline
#define __STATIC_FORCEINLINE static inline
static int64_t us;
static int64_t esp_timer_get_time(void) { return us; }
#include "main/timer.c"

static unsigned enabled, levels, starts, stops, outputs, latch;
#define gpio_ll_input_enable(dev, pin) (enabled |= 1U << (pin))
#define GPIO_GET_LEVEL(pin) ((enabled & levels) >> (pin) & 1U)
#define SWDIO_GET_IN() ((levels >> 11) & 1U)
#define GPIO_SET_LEVEL_HIGH(pin) (latch |= 1U << (pin))
#define GPIO_SET_LEVEL_LOW(pin) (latch &= ~(1U << (pin)))
#define GPIO_FUNCTION_SET(pin) ((void)0)
#define GPIO_PULL_UP_ONLY_SET(pin) ((void)0)
#define gpio_ll_set_drive_capability(dev, pin, cap) ((void)0)
#define gpio_ll_set_level(dev, pin, level) ((level) ? GPIO_SET_LEVEL_HIGH(pin) : GPIO_SET_LEVEL_LOW(pin))
#define gpio_ll_output_disable(dev, pin) (outputs &= ~(1U << (pin)))
#define gpio_ll_output_enable(dev, pin) (outputs |= 1U << (pin))
#define gpio_ll_od_enable(dev, pin) ((void)0)
#define gpio_ll_od_disable(dev, pin) ((void)0)
#define gpio_ll_pulldown_dis(dev, pin) ((void)0)
#include "components/DAP/config/DAP_config.h"
static const char DAP_FW_Ver[] = "test";
uint8_t SWD_TransferSpeed;
void DAP_SPI_Deinit(void) { ++stops; }
void DAP_SPI_Init(void) { ++starts; levels = 0; }

static unsigned ticks, step, failures, rise_at;
static uint32_t checked_tick(void) {
    uint32_t t = TIMESTAMP_GET();
    if (++ticks > 32) {
        puts("FAIL: wait exceeded 32 timer samples");
        exit(1);
    }
    us += step;
    if (ticks == rise_at) levels |= 1U << 12;
    return t;
}
#define TIMESTAMP_GET() checked_tick()
"""

CASES = r"""
static int check_session(void) {
    const unsigned reset = 1U << PIN_nRESET;
    uint8_t request[] = {0, 0x80, 0, 0, 0, 0}, reply[1];
    DAP_Setup();
    const uint32_t delay = DAP_Data.clock_delay;
    DAP_SWJ_Pins(request, reply);
    if (!(outputs & reset) || (latch & reset)) return 1;
    DAP_Data.debug_port = 1;
    DAP_Data.transfer.match_retry = 777;
    DAP_Data.transfer.match_mask = 0xffffffff;
    DAP_Data.swd_conf.turnaround = 4;
    DAP_Data.clock_delay = 1;
    DAP_TransferAbort = 1;
    SWD_TransferSpeed = kTransfer_SPI;
    stops = 0;
    DAP_EndSession();
    if ((outputs & reset) || !(latch & reset) || stops != 1) return 2;
    if (DAP_Data.debug_port || DAP_Data.transfer.match_retry || DAP_Data.transfer.match_mask ||
        DAP_Data.transfer.retry_count != 100 || DAP_Data.swd_conf.turnaround != 1 ||
        DAP_Data.clock_delay != delay || DAP_TransferAbort || SWD_TransferSpeed != kTransfer_GPIO_normal)
        return 3;
    DAP_EndSession();
    return (outputs & reset) || stops != 1;
}

static void check(const char *name, unsigned value, unsigned select, uint32_t wait,
                  unsigned pads, unsigned expected, unsigned samples, int spi) {
    uint8_t request[] = {value, select, wait, wait >> 8, wait >> 16, wait >> 24};
    uint8_t reply[] = {0xff, 0xaa};
    levels = pads;
    SWD_TransferSpeed = spi ? kTransfer_SPI : 0;
    ticks = starts = stops = 0;
    printf("%s: ", name);
    uint32_t size = DAP_SWJ_Pins(request, reply);
    int ok = size == 0x60001 && reply[0] == expected && reply[1] == 0xaa &&
             ticks == samples && starts == spi && stops == spi;
    printf("%s levels=%02x timer_reads=%u\n", ok ? "ok" : "FAIL", reply[0], ticks);
    failures += !ok;
}

int main(void) {
    timer_init();
    DAP_SETUP();
    uint8_t info[4] = {0};
    us = 123;
    if (DAP_Info(DAP_ID_TIMESTAMP_CLOCK, info) != 4 ||
        memcmp(info, "\x40\x42\x0f\x00", 4) || get_timer_count() != 123) {
        puts("FAIL: expected a 1 MHz clock and microsecond counter");
        ++failures;
    }
    step = 1;
    check("all readable pads, no wait", 0, 0, 0, 0x3e00, 0x8f, 0, 0);
    check("zero wait, output differs", 1, 1, 0, 0, 0, 0, 0);
    check("single match", 2, 2, 4, 1U << 11, 2, 1, 0);
    check("ignore unselected bits", 0x82, 2, 4, 1U << 11, 2, 1, 0);
    check("multiple matches", 0x87, 0x87, 4, 0x3c00, 0x87, 1, 1);
    check("ignore nRESET above nTRST", 0x80, 0x20, 4, 0, 0, 1, 0);
    rise_at = 3;
    check("SWCLK rises during wait", 1, 1, 8, 0, 1, 3, 0);
    rise_at = 0;
    check("SWCLK held low", 1, 1, 4, 0, 0, 5, 0);
    check("SWCLK held high", 0, 1, 4, 1U << 12, 1, 5, 1);
    us = UINT32_MAX - 1;
    check("counter wrap", 3, 3, 4, 1U << 12, 1, 5, 0);
    step = 1000000;
    check("three second cap", 0x20, 0x20, UINT32_MAX, 0, 0, 4, 0);
    if (failures) return 1;
    int status = check_session();
    if (status) {
        printf("FAIL: S3 session cleanup step %d\n", status);
        return 1;
    }
    puts("PASS: nRESET released and DAP defaults restored");
    puts("PASS: S3 SWJ readback, masked levels, timeout, wrap and SPI restore.");
    return 0;
}
"""


def main():
    dap = ROOT / "components/DAP"
    source = (dap / "source/DAP.c").read_text(encoding="utf8")
    header = (dap / "include/DAP.h").read_text(encoding="utf8")
    code = HOST + "".join(line for line in header.splitlines(keepends=True)
                         if line.startswith(("#define DAP_SWJ_", "#define DAP_ID_")))
    code += header[header.index("// DAP Data structure"):header.index("extern uint8_t SWD_TransferSpeed;")]
    code += source[source.index("#define CLOCK_DELAY("):source.index("static const char DAP_FW_Ver")]
    code += source[source.index("// Setup DAP\n"):source.index("\nvoid dap_os_delay(")]
    for declaration in ("static uint8_t DAP_Info(", "static uint32_t DAP_SWJ_Pins("):
        start = source.index(declaration)
        code += source[start:source.index("\n}", start) + 2] + "\n"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        for name in ("sdkconfig.h", "esp_timer.h", "freertos/FreeRTOS.h", "freertos/task.h",
                     "freertos/event_groups.h", "main/wifi_configuration.h",
                     "components/DAP/include/cmsis_compiler.h", "components/DAP/include/gpio_op.h"):
            shim = work / name
            shim.parent.mkdir(parents=True, exist_ok=True)
            shim.touch()
        (work / "swj.c").write_text(code + CASES, encoding="utf8")
        compile_fixture(work, ROOT, '/I. /I"%PROBE_ROOT%" swj.c')
        subprocess.run([str(work / "swj.exe")], check=True, cwd=work, timeout=5)


if __name__ == "__main__":
    main()
