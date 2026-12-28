"""Measure USB/IP atomic subcommands against the S3 DAP getters and transfers offline."""
from pathlib import Path
from runpy import run_path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
swj = run_path(str(ROOT / "tests/check-swj-pins.py"))
compile_fixture = run_path(str(Path(__file__).with_name("msvc.py")))["compile_fixture"]

MOCK = r"""
#include <assert.h>

#define DELAY_SLOW_CYCLES 3U
static unsigned delay_calls, delay_iterations;
static void PIN_DELAY_SLOW(uint32_t n) {
    ++delay_calls;
    delay_iterations = n;
}
static unsigned transfers, fault_at, abort_at, wait_at;
static uint32_t last_flags, selected_ir;
extern volatile uint8_t DAP_TransferAbort;
static uint8_t mock_transfer(uint32_t flags, uint32_t *data) {
    last_flags = flags;
    ++transfers;
    if (transfers == abort_at) DAP_TransferAbort = 1;
    if (transfers == wait_at) return DAP_TRANSFER_WAIT;
    if (transfers == fault_at) return DAP_TRANSFER_FAULT;
    if (data && (flags & DAP_TRANSFER_RnW)) *data = 0x12340000U | transfers;
    return DAP_TRANSFER_OK;
}
#define SWD_Transfer mock_transfer
#define JTAG_Transfer mock_transfer
#define JTAG_IR(ir) ((void)(selected_ir = (ir)))
"""

CASES = r"""
#define __attribute__(x)
#include "main/dap_command_size.h"
static void check(const uint8_t *cmd, size_t size, size_t budget) {
    size_t in, out;
    for (size_t n = 0; n < size; ++n)
        assert(!dap_command_size(cmd, n, &in, &out, false));
    assert(dap_command_size(cmd, size, &in, &out, false));
    assert(in == size && out == budget);
}

static void compare_transfer(const uint8_t *cmd, size_t size, size_t budget) {
    uint8_t reply[512];
    check(cmd, size, budget);
    DAP_Data.jtag_dev.count = 1;
    for (unsigned i = 0; i < 2; ++i) {
        DAP_Data.debug_port = i ? DAP_PORT_JTAG : DAP_PORT_SWD;
        uint32_t result = cmd[0] == ID_DAP_Transfer
            ? DAP_Transfer(cmd + 1, reply) : DAP_TransferBlock(cmd + 1, reply);
        assert((result >> 16) + 1 == size);
        assert((result & 0xffffu) + 1 == budget);
    }
}

// The input ends with an independent DAP_Info. A partial command must leave
// its cursor on that ID, even if an AP read failed before consuming write data.
static unsigned failures;
static void interrupted(const uint8_t *cmd, unsigned len, unsigned fault, unsigned cancel,
                        unsigned completed, unsigned status) {
    size_t in, out;
    assert(dap_command_size(cmd, len + 2, &in, &out, false) && in == len);
    assert(cmd[in] == ID_DAP_Info && cmd[in + 1] == DAP_ID_VENDOR);
    uint8_t reply[64] = {0};
    transfers = 0;
    fault_at = fault;
    abort_at = cancel;
    uint32_t result = DAP_Transfer(cmd + 1, reply);
    unsigned used = (result >> 16) + 1;
    if (used != len || reply[0] != completed || reply[1] != status ||
        (result & 0xffffu) + 1 > out || (fault && transfers != fault) ||
        (fault == 2 && cmd[3] == 3 && last_flags != (DP_RDBUFF | DAP_TRANSFER_RnW))) {
        printf("FAIL: port=%u fault=%u abort=%u used=%u/%u completed=%u status=%u\n",
               DAP_Data.debug_port, fault, cancel, used, len, reply[0], reply[1]);
        ++failures;
    }
}

static void check_interruptions(void) {
    const uint8_t read[16] = {5,0,1, 2, 0,1};
    const uint8_t match[16] = {5,0,1, 0x12,1,0,0,0, 0,1};
    const uint8_t write[16] = {5,0,1, 0,1,2,3,4, 0,1};
    const uint8_t posted[24] = {5,0,3, 3, 0,2,3,4,5, 0x12,0,0,0,0, 0,1};
    DAP_Data.jtag_dev.count = 1;
    for (unsigned i = 0; i < 2; ++i) {
        DAP_Data.debug_port = i ? DAP_PORT_JTAG : DAP_PORT_SWD;
        interrupted(read, 4, 1, 0, 0, DAP_TRANSFER_FAULT);
        interrupted(write, 8, 1, 0, 0, DAP_TRANSFER_FAULT);
        interrupted(posted, 14, 2, 0, 1, DAP_TRANSFER_FAULT);
        interrupted(posted, 14, 0, 1, 1, DAP_TRANSFER_OK);
        // No valid data exists on a failed match read. JTAG posts one read first.
        DAP_Data.transfer.match_mask = 0;
        unsigned sample = i ? 2 : 1;
        wait_at = sample;
        interrupted(match, 8, 0, sample, 0, DAP_TRANSFER_WAIT);
        assert(transfers == sample);
        wait_at = 0;
        interrupted(match, 8, sample, 0, 0, DAP_TRANSFER_FAULT);
        interrupted(match, 8, 0, 0, 0, DAP_TRANSFER_OK | DAP_TRANSFER_MISMATCH);
    }
    DAP_Data.jtag_dev.count = 0;
    interrupted(posted, 14, 0, 0, 0, 0);
    assert(transfers == 0);
    DAP_Data.debug_port = DAP_PORT_DISABLED;
    interrupted(posted, 14, 0, 0, 0, 0);
    assert(transfers == 0);
}

// Interrupt a four-word block followed by an independent command. A posted
// read has one extra bus cycle. Only data actually returned belongs in reply.
static void block_case(uint8_t flags, unsigned cancel, unsigned wait,
                       unsigned words, unsigned calls, unsigned status, int drain) {
    uint8_t cmd[23] = {ID_DAP_TransferBlock, 0, 4, 0, flags};
    int read = (flags & DAP_TRANSFER_RnW) != 0;
    int jtag = DAP_Data.debug_port == DAP_PORT_JTAG;
    int posted = read && (jtag || (flags & DAP_TRANSFER_APnDP));
    unsigned len = read ? 5 : 21;
    cmd[len] = ID_DAP_Info;
    cmd[len + 1] = DAP_ID_PACKET_COUNT;
    uint8_t reply[20];
    memset(reply, 0xff, sizeof(reply));
    transfers = selected_ir = 0;
    abort_at = cancel;
    wait_at = wait;
    uint32_t result = DAP_TransferBlock(cmd + 1, reply);
    unsigned used = (result >> 16) + 1;
    unsigned size = 3 + (read ? 4 * words : 0);
    unsigned expected_ir = (drain || !(flags & DAP_TRANSFER_APnDP)) ? JTAG_DPACC : JTAG_APACC;
    if (used != len || cmd[used] != ID_DAP_Info || (result & 0xffffU) != size ||
        reply[0] != words || reply[1] != 0 || reply[2] != status || transfers != calls ||
        last_flags != (drain ? DP_RDBUFF | DAP_TRANSFER_RnW : flags) ||
        (jtag && selected_ir != expected_ir)) {
        printf("FAIL: block port=%u flags=%u abort=%u wait=%u used=%u size=%u words=%u status=%u calls=%u\n",
               DAP_Data.debug_port, flags, cancel, wait, used, result & 0xffffU,
               reply[0], reply[2], transfers);
        ++failures;
        return;
    }
    for (unsigned i = 0; read && i < words; ++i) {
        const uint8_t *p = reply + 3 + 4 * i;
        assert(p[0] == i + 1 + posted && p[1] == 0 && p[2] == 0x34 && p[3] == 0x12);
    }
    assert(reply[size] == 0xff);
    uint8_t info[256];
    assert(DAP_Info(cmd[used + 1], info) == 1 && info[0] == DAP_PACKET_COUNT);
}

static void check_block_interruptions(void) {
    DAP_Data.jtag_dev.count = 1;
    DAP_Data.transfer.retry_count = 3;
    for (unsigned jtag = 0; jtag < 2; ++jtag) {
        DAP_Data.debug_port = jtag ? DAP_PORT_JTAG : DAP_PORT_SWD;
        for (uint8_t ap = 0; ap < 2; ++ap) {
            uint8_t read = ap | DAP_TRANSFER_RnW;
            int posted = jtag || ap;
            // Cancel after the first access and halfway through. Drain only
            // the last posted read, including when the drain itself waits.
            block_case(read, 1, 0, 1, 1 + posted, DAP_TRANSFER_OK, posted);
            block_case(read, 2, 0, 2, 2 + posted, DAP_TRANSFER_OK, posted);
            if (posted) block_case(read, 2, 3, 1, 3, DAP_TRANSFER_WAIT, 1);
            block_case(read, 2, 2, 1 - posted, 2, DAP_TRANSFER_WAIT, 0);
            block_case(read, 4 + posted, 0, 4, 4 + posted, DAP_TRANSFER_OK, posted);
            block_case(read, 0, 0, 4, 4 + posted, DAP_TRANSFER_OK, posted);
            // A successful last write must be checked, even after abort.
            block_case(ap, 2, 0, 2, 3, DAP_TRANSFER_OK, 1);
            block_case(ap, 2, 3, 2, 3, DAP_TRANSFER_WAIT, 1);
            block_case(ap, 2, 2, 1, 2, DAP_TRANSFER_WAIT, 0);
            block_case(ap, 4, 0, 4, 5, DAP_TRANSFER_OK, 1);
            block_case(ap, 0, 0, 4, 5, DAP_TRANSFER_OK, 1);
        }
    }
}

static void check_delay(void) {
    uint8_t duration[] = {0, 0}, status = 0xff;
    assert(DAP_Delay(duration, &status) == 0x20001 && status == DAP_OK);
    if (delay_calls) {
        puts("FAIL: zero delay reached decrement-before-test loop");
        ++failures;
    }
    duration[0] = 1;
    delay_calls = 0;
    assert(DAP_Delay(duration, &status) == 0x20001 && status == DAP_OK);
    assert(delay_calls == 1 && delay_iterations > 0);
}

int main(void) {
    _Static_assert(DAP_JTAG_DEV_CNT == 8, "Update the USB/IP JTAG chain bound");
    size_t in, out;
    uint8_t info[256];
    for (unsigned id = 0; id < 256; ++id) {
        uint8_t cmd[] = {ID_DAP_Info, (uint8_t)id};
        check(cmd, 2, 2u + DAP_Info((uint8_t)id, info));
    }
    // No target accesses. Each tuple is command, bytes consumed, maximum reply.
    const uint8_t fixed[][3] = {{1,3,2},{2,2,2},{3,1,2},{4,6,2},{8,6,2},{9,3,2},
        {10,1,3},{0x10,7,2},{0x11,5,2},{0x13,2,2},{0x16,2,6}};
    for (unsigned i = 0; i < sizeof(fixed) / sizeof(fixed[0]); ++i) {
        uint8_t cmd[7] = {fixed[i][0]};
        check(cmd, fixed[i][1], fixed[i][2]);
    }
    uint8_t unsupported[] = {7, 0x17, 0x1e, 0x21, 0x7e, 0x7f, 0x80, 0xff};
    for (unsigned i = 0; i < sizeof(unsupported); ++i) {
        uint8_t cmd[512] = {unsupported[i]};
        assert(!dap_command_size(cmd, sizeof(cmd), &in, &out, false));
    }

    uint8_t bits[34] = {ID_DAP_SWJ_Sequence, 0};
    check(bits, sizeof(bits), 2);
    bits[1] = 9;
    check(bits, 4, 2);
    uint8_t swd[] = {ID_DAP_SWD_Sequence, 3, 0x80, 9, 0xaa, 0xbb, 0x81};
    uint8_t jtag[14] = {ID_DAP_JTAG_Sequence, 2, 0x80};
    jtag[11] = 0x49;
    check(swd, sizeof(swd), 11);
    check(jtag, sizeof(jtag), 10);
    uint8_t taps[] = {ID_DAP_JTAG_Configure, 8, 4, 4, 4, 4, 4, 4, 4, 4, 4};
    check(taps, 10, 2);
    taps[1] = 9;
    assert(!dap_command_size(taps, sizeof(taps), &in, &out, false));
    taps[1] = 1;
    taps[2] = 0;
    assert(!dap_command_size(taps, sizeof(taps), &in, &out, false));

    // Posted reads, DP read, match mask/value, write, timestamped write.
    uint8_t transfer[] = {5,0,7, 0x83,0x83,0x02, 0x20,0,0,0,0,
                          0x12,0,0,0,0, 0,0,0,0,0, 0x80,0,0,0,0};
    compare_transfer(transfer, sizeof(transfer), 27);
    uint8_t block[509] = {6,0,126,0,0};
    compare_transfer(block, sizeof(block), 4);
    block[4] = 2;
    compare_transfer(block, 5, 508);
    block[2] = block[3] = 255;
    check(block, 5, 262144);
    block[4] = 0;
    assert(!dap_command_size(block, sizeof(block), &in, &out, false));
    uint8_t wrapped[] = {ID_DAP_Vendor8, EL_NATIVE_COMMAND_PASSTHROUGH, 0, 5, 6,0,126,0,2};
    assert(dap_packet_valid(wrapped, sizeof(wrapped), false));
    assert(!dap_packet_valid(wrapped, sizeof(wrapped), true));
    assert(!dap_packet_valid(wrapped, sizeof(wrapped) - 1, false));
    wrapped[6] = 127;
    assert(!dap_packet_valid(wrapped, sizeof(wrapped), false));
    check_interruptions();
    check_block_interruptions();
    check_delay();
    if (failures) return 1;
    puts("PASS: DAP command sizes, 256 Info IDs, SWD/JTAG, truncation, FAULT, transfer/block abort and delay.");
    return 0;
}
"""


def main():
    dap = ROOT / "components/DAP"
    source = (dap / "source/DAP.c").read_text(encoding="utf8")
    header = (dap / "include/DAP.h").read_text(encoding="utf8")
    code = swj["HOST"].split("static const char DAP_FW_Ver")[0]
    code += header[header.index("// DAP Firmware Version"):header.index("#include <stddef.h>")]
    code += header[header.index("// DAP Data structure"):header.index("extern          DAP_Data_t")]
    code += MOCK
    code += source[source.index("DAP_Data_t DAP_Data;"):source.index("// Delay for specified time")]
    code += source[source.index("// Process Delay command"):source.index("// Process Host Status command")]
    code += source[source.index("// Process Transfer Configure command"):source.index("// Process SWD Write ABORT")]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        for name in ("sdkconfig.h", "esp_timer.h", "freertos/FreeRTOS.h", "freertos/task.h",
                     "freertos/event_groups.h", "main/wifi_configuration.h",
                     "components/DAP/include/cmsis_compiler.h", "components/DAP/include/gpio_op.h"):
            shim = work / name
            shim.parent.mkdir(parents=True, exist_ok=True)
            shim.touch()
        (work / "sizes.c").write_text(code + CASES, encoding="utf8")
        compile_fixture(work, ROOT, '/I. /I"%PROBE_ROOT%" sizes.c')
        subprocess.run([str(work / "sizes.exe")], check=True, cwd=work, timeout=5)


if __name__ == "__main__":
    main()
