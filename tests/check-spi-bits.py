"""Replay the production SPI paths of SWJ/SWD sequences with simulated S3 registers."""
from pathlib import Path
from runpy import run_path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
compile_fixture = run_path(str(Path(__file__).with_name("msvc.py")))["compile_fixture"]

HOST = r"""
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "components/DAP/include/spi_op.h"
#define CONFIG_IDF_TARGET_ESP32S3 1
#define __STATIC_FORCEINLINE static inline
#define DAP_SWD 1
#define DAP_JTAG 0
#define USE_SPI_SIO 1
static struct {
    struct { unsigned usr_mosi, usr_miso, usr_command, usr_addr, sio; } user;
    struct { uint32_t ms_data_bitlen : 18; } ms_dlen;
    uint32_t data_buf[16];
} GPSPI2;
static unsigned clocks, calls;
static void exchange(void) {
    ++calls;
    clocks = GPSPI2.ms_dlen.ms_data_bitlen + 1u;
    if (GPSPI2.user.usr_miso) {
        if (!GPSPI2.user.sio) abort();
        GPSPI2.data_buf[0] = 0xc3a5d7ffu;
        GPSPI2.data_buf[1] = 0xeb8fb9f1u;
    }
}
"""

CASES = r"""
#define CHECK(expr) do { if (!(expr)) { \
    printf("FAIL at %u bits, line %d: %s\n", n, __LINE__, #expr); return 1; \
} } while (0)
static void reset(void) {
    memset(&GPSPI2, 0, sizeof GPSPI2);
    memset(GPSPI2.data_buf, 0x55, sizeof GPSPI2.data_buf);
    calls = clocks = 0;
}

int main(void) {
    const uint8_t stimulus[] = {0xff,0xd7,0xa5,0xc3,0xf1,0xb9,0x8f,0xeb};
    uint8_t request[40], reply[12];
    for (unsigned n = 1; n <= 64; ++n) {
        reset();
        memset(reply, 0x5a, sizeof reply);
        request[0] = 1;
        request[1] = 0x80u | (n & 63u);
        unsigned bytes = (n+7u)/8u;
        uint32_t size = DAP_SWD_Sequence(request, reply+1);
        CHECK(size == 0x20001u + bytes && calls == 1 && clocks == n);
        CHECK(GPSPI2.user.usr_miso && !GPSPI2.user.usr_mosi && !GPSPI2.user.sio);
        CHECK(reply[0] == 0x5a && reply[1] == 0 && reply[2+bytes] == 0x5a);
        for (unsigned bit = 0; bit < bytes*8; ++bit) {
            unsigned expected = bit < n && (stimulus[bit/8] & (1u << (bit%8)));
            CHECK(((reply[2+bit/8] >> (bit%8)) & 1u) == expected);
        }
    }
    for (unsigned n = 1; n <= 256; ++n) {
        for (unsigned swd = 0; swd <= (n <= 64); ++swd) {
            reset();
            memset(reply, 0x5a, sizeof reply);
            unsigned bytes = (n+7u)/8u, header = 1+swd;
            request[0] = swd ? 1 : (uint8_t)n;
            if (swd) request[1] = n & 63u;
            for (unsigned i = 0; i < bytes; ++i) request[header+i] = (uint8_t)(0xffu - 17u*i);
            request[header+bytes] = 0x1d;  // following command
            uint32_t size = swd ? DAP_SWD_Sequence(request, reply+1)
                                : DAP_SWJ_Sequence(request, reply+1);
            CHECK(size == (((header+bytes)<<16) | 1u) && calls == 1 && clocks == n);
            CHECK(GPSPI2.user.usr_mosi && !GPSPI2.user.usr_miso);
            CHECK(reply[0] == 0x5a && reply[1] == 0 && reply[2] == 0x5a);
            CHECK(memcmp(GPSPI2.data_buf, request+header, bytes) == 0);
            const uint8_t *reg = (const uint8_t *)GPSPI2.data_buf;
            for (unsigned i = bytes; i < sizeof GPSPI2.data_buf; ++i) {
                CHECK(reg[i] == (i < ((bytes+3u)&~3u) ? 0 : 0x55));
            }
        }
    }
    puts("PASS: S3 SPI SWJ 1..256 and SWD 1..64");
    return 0;
}
"""


def function(source, declaration):
    start = source.index(declaration)
    if source[start:source.index("\n", start)].endswith(";"):
        start = source.index(declaration, start + 1)
    return source[start:source.index("\n}", start) + 2] + "\n"


def main():
    dap = ROOT / "components/DAP"
    spi = (dap / "source/spi_op.c").read_text(encoding="utf8")
    swd = (dap / "source/SW_DP.c").read_text(encoding="utf8")
    cmd = (dap / "source/DAP.c").read_text(encoding="utf8")
    header = (dap / "include/DAP.h").read_text(encoding="utf8")
    code = HOST + "".join(line for line in header.splitlines(keepends=True)
                          if line.startswith(("#define SWD_SEQUENCE_", "#define DAP_OK ")))
    code += spi[spi.index("#ifdef CONFIG_IDF_TARGET_ESP8266"):spi.index("__STATIC_FORCEINLINE int div_round_up")]
    code += "\n#undef START_AND_WAIT_SPI_TRANSMISSION_DONE\n#define START_AND_WAIT_SPI_TRANSMISSION_DONE() exchange()\n"
    for decl in ("__STATIC_FORCEINLINE int div_round_up", "void DAP_SPI_WriteBits(", "void DAP_SPI_ReadBits("):
        code += function(spi, decl)
    for bus in ("SWJ", "SWD"):
        code += function(swd, f"void {bus}_Sequence_SPI (uint32_t")
        code += f"#define {bus}_Sequence {bus}_Sequence_SPI\n"
        code += function(cmd, f"static uint32_t DAP_{bus}_Sequence(")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        (work / "bits.c").write_text(code + CASES, encoding="utf8")
        compile_fixture(work, ROOT, '/I"%PROBE_ROOT%" bits.c')
        subprocess.run([str(work / "bits.exe")], check=True, cwd=work, timeout=5)


if __name__ == "__main__":
    main()
