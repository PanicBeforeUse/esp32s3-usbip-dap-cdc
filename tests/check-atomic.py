"""Replay fragmented USB/IP atomic commands with the actual server and DAP worker."""
from pathlib import Path
from runpy import run_path
import subprocess
import tempfile

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
host = run_path(str(TOOLS / "check-native-serial.py"))
replay = run_path(str(TOOLS / "ep1_fixture.py"))
submit, legacy, control, completion, unlink, error = (
    host[k] for k in ("submit", "legacy", "control", "completion", "unlink", "dap_error"))
COUNT, SIZE = b"\0\xfe", b"\0\xff"
A, B = b"\0\1\x0a", b"\0\2\0\2"
Q, E = b"\x7e", b"\x7f"


def build(work):
    # Keep the worker eager. Record the precise socket position at execution
    # to catch early execution even if a reply would only be read much later.
    queue = replay["MOCK_QUEUE"].split("static int DAP_ProcessCommand(")[0]
    queue = queue.replace("#define portMAX_DELAY 0", "#define portMAX_DELAY 0x7fffffff")
    queue = queue.replace("    assert(fifo[queue].head < fifo[queue].tail);", """
    if (fifo[queue].head == fifo[queue].tail) {
        assert(queue == dap_dataOUT_handle && wait != portMAX_DELAY);
        *length = 0;
        return NULL;
    }""")
    queue += r"""
static long barrier;
static uint32_t DAP_ProcessCommand(const uint8_t *command, uint8_t *response)
{
    assert(ftell(input) >= barrier);
    ++executions;
    if (*command == ID_DAP_TransferBlock) {
        // Simulate a full response only for the exact-fit control.
        assert(command[2] == 127 && command[3] == 0 && command[4] == 2);
        memset(response, 0, DAP_PACKET_SIZE);
        response[0] = ID_DAP_TransferBlock;
        response[1] = 127;
        response[3] = DAP_TRANSFER_OK;
        return (5U << 16) | DAP_PACKET_SIZE;
    }
    if (*command == ID_DAP_Invalid) {
        response[0] = ID_DAP_Invalid;
        return (1U << 16) | 1U;
    }
    assert(*command == ID_DAP_Info);
    response[0] = *command;
    response[1] = DAP_Info(command[1], response + 2);
    return (2U << 16) | (2U + response[1]);
}
"""
    entry = replay["RUN"].replace("tag_replies = atoi(argv[1]) != 0;", "barrier = atol(argv[1]);")
    entry = entry.replace("defer_worker = atoi(argv[2]) != 0;", "int held = atoi(argv[2]);")
    entry = entry.replace("assert(argc == 3);", "assert(argc == 4);")
    entry = entry.replace("assert(!fclose(input)", "assert(DAP_TransferAbort == atoi(argv[3]));\n    assert(!fclose(input)")
    entry = entry.replace("== fifo[dap_dataIN_handle].tail", "+ held == fifo[dap_dataIN_handle].tail")
    replay["build"](ROOT, work, socket_support=host["STALLED_UART"] + "\n#define pdMS_TO_TICKS(ms) (ms)\n",
                    mock_queue=queue, entry=entry)


def run(work, requests, expected, calls, replies, barrier=0, held=0, abort=False):
    (work / "requests.bin").write_bytes(requests)
    stats = subprocess.check_output([str(work / "probe.exe"), str(barrier), str(held), str(int(abort))],
                                    cwd=work, text=True, timeout=5)
    assert stats.strip() == f"{calls} {replies} 0", stats
    actual = (work / "replies.bin").read_bytes()
    if actual != expected:
        pos = next((i for i, pair in enumerate(zip(actual, expected)) if pair[0] != pair[1]),
                   min(len(actual), len(expected)))
        raise AssertionError(f"@{pos}: {actual[pos:pos+24].hex()} != {expected[pos:pos+24].hex()}")


def check(work):
    # A standalone command has the same byte budget as a queued trigger.
    # Nothing rejected can consume an execution or leave a stale response.
    bad = [b"\0", b"\x11", b"\x12\x10\0", b"\x05\0\1\0",
           b"\x06\0\1\0\0", b"\x06\0\x80\0\2", b"\x1d\1", b"\x14\1\x08"]
    req = b"".join(submit(i, 1, 0, cmd) for i, cmd in enumerate(bad, 1))
    rsp = b"".join(error(i, 1, -22) for i in range(1, len(bad) + 1))
    for seq, (cmd, result) in enumerate((
            (COUNT.ljust(512, b"\xa5"), A),
            (b"\x06\0\x7f\0\2", b"\x06\x7f\0\1" + bytes(508)),
            (b"\xff", b"\xff"), (SIZE, B)), 20):
        req += submit(seq, 1, 0, cmd) + submit(seq + 10, 1, 1, 512)
        rsp += legacy(seq, 1, 1, length=len(cmd)) + legacy(seq + 10, 1, 0, result)
    run(work, req, rsp, 4, 4, sum(48 + len(cmd) for cmd in bad) + 1)
    print("PASS: standalone request length, reply budget, padding and next command.")

    for payload, answer, count in (
            (E + b"\2" + COUNT + SIZE, E + b"\2" + A + B, 2),
            ((E + b"\1" + COUNT).ljust(512, b"\xa5"), E + b"\1" + A, 1),
            (E + b"\xaa" + COUNT * 170, E + b"\xaa" + A * 170, 170),
            (E + b"\0", E + b"\0", 0)):
        run(work, submit(1, 1, 0, payload) + submit(2, 1, 1, 512),
            legacy(1, 1, 1, length=len(payload)) + legacy(2, 1, 0, answer), count, 1)

    # Empty OUT, EP0, cancelled IN and malformed triggers must leave both
    # packets pending. Include an exactly 513-byte response and a short write.
    req = submit(1, 1, 0, Q + b"\1" + COUNT) + submit(2, 1, 1, 512)
    rsp = legacy(1, 1, 1, length=4)
    req += control(3, 0x80, 8, length=1) + submit(4, 1, 0, b"") + unlink(5, 2)
    rsp += completion(3, data=b"\1") + legacy(4, 1, 1) + completion(5, -104, link=True)
    req += submit(6, 1, 0, Q + b"\1" + SIZE)
    rsp += legacy(6, 1, 1, length=4)
    for seq, bad in enumerate([Q, E, E + b"\2" + COUNT, E + b"\1" + Q + b"\0",
                               Q + b"\1" + E + b"\0", E + b"\xaa" + COUNT * 169 + SIZE,
                               E + b"\1\x06\0\xff\xff\2", b"\5\0\1\0\0", b"\0"], 10):
        req += submit(seq, 1, 0, bad)
        rsp += error(seq, 1, -22)
    run(work, req, rsp, 0, 0, len(req) + 1, 2)
    for trigger, answer in ((COUNT, A), (E + b"\1" + COUNT, E + b"\1" + A)):
        batch = req + submit(30, 1, 0, trigger)
        reads = submit(31, 1, 1, 512) + submit(32, 1, 1, 512)
        expected = rsp + legacy(30, 1, 1, length=len(trigger))
        expected += legacy(31, 1, 0, E + b"\1" + B) + legacy(32, 1, 0, answer)
        run(work, batch + reads, expected, 3, 3, len(batch))

    req = b"".join(submit(i, 1, 0, Q + b"\1" + SIZE) for i in range(1, 11))
    rsp = b"".join(legacy(i, 1, 1, length=4) for i in range(1, 10)) + error(10, 1, -28)
    req += submit(11, 1, 0, COUNT)
    rsp += legacy(11, 1, 1, length=2)
    barrier = len(req)
    for i in range(12, 22):
        req += submit(i, 1, 1, 512)
        rsp += legacy(i, 1, 0, A if i == 21 else E + b"\1" + B)
    run(work, req, rsp, 10, 10, barrier)

    # TransferAbort bypasses command credits. Only the OUT completes.
    # It must not start a queued batch or steal a pending IN.
    abort = submit(40, 1, 0, b"\x07")
    ack = legacy(40, 1, 1, length=1)
    run(work, abort, ack, 0, 0, abort=True)
    run(work, req[:barrier] + abort + req[barrier:],
        rsp[:11 * 48] + ack + rsp[11 * 48:], 10, 10, barrier, abort=True)
    queued = submit(1, 1, 0, Q + b"\1" + COUNT) + submit(2, 1, 1, 512)
    prefix = queued + abort + submit(3, 1, 0, SIZE)
    replies = legacy(1, 1, 1, length=4) + ack + legacy(3, 1, 1, length=2)
    replies += legacy(2, 1, 0, E + b"\1" + A) + legacy(4, 1, 0, B)
    run(work, prefix + submit(4, 1, 1, 512), replies, 2, 2, len(prefix), abort=True)
    run(work, submit(1, 1, 0, E + b"\1\x07"), error(1, 1, -22), 0, 0)
    print("PASS: TransferAbort bypasses full window, pending IN and queued batches.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        build(Path(tmp))
        check(Path(tmp))
    print("PASS: atomic FIFO, trigger timing, UNLINK, malformed and full batches.")
