"""Exercise actual EP1 dispatch under two bounded, deterministic task schedules."""
from pathlib import Path
from runpy import run_path
import subprocess
import tempfile

if not __debug__:
    raise SystemExit("Assertions required")

HERE = Path(__file__).resolve().parent
native = run_path(str(HERE / "check-native-serial.py"))
replay = run_path(str(HERE / "ep1_fixture.py"))
submit, legacy = native["submit"], native["legacy"]


def check(work, deferred, count):
    # A single stream, no intervening reads. Count capacity over both rings.
    requests = [native["control"](1, 0, 9, value=1)]
    expected = [native["completion"](1)]
    for i in range(count):
        requests.append(submit(10 + i, 1, 0, replay["COMMAND"]))
        if i < 10:
            expected.append(legacy(10 + i, 1, 1, length=len(replay["COMMAND"])))
        else:
            expected.append(native["dap_error"](10 + i, 1, -28))
    # Control traffic still works when all credits are in use.
    requests.append(native["control"](50, 0x80, 8, length=1))
    expected.append(native["completion"](50, data=b"\x01"))
    for i in range(11):
        requests.append(submit(60 + i, 1, 1, 512))
        data = bytearray(replay["REPLY"])
        data[3] = i + 1
        expected.append(legacy(60 + i, 1, 0, bytes(data)))
        if not i:
            # A single completion permits exactly one new command.
            requests.extend([submit(seq, 1, 0, replay["COMMAND"]) for seq in (80, 81)])
            expected.extend([legacy(80, 1, 1, length=len(replay["COMMAND"])),
                             native["dap_error"](81, 1, -28)])
    requests.append(submit(90, 1, 1, 512))
    expected.append(legacy(90, 1, 0))
    (work / "requests.bin").write_bytes(b"".join(requests))
    stats = subprocess.check_output([str(work / "probe.exe"), "1", str(deferred)],
                                    cwd=work, text=True, timeout=5)
    assert stats.strip() == "11 11 0", stats
    assert (work / "replies.bin").read_bytes() == b"".join(expected)
    print(f"deferred={deferred}, OUT={count}, refused={count - 10 + 1}, FIFO drained")


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as name:
        work = Path(name)
        replay["build"](HERE.parent, work, socket_support=native["STALLED_UART"] +
                        "\n#define pdMS_TO_TICKS(ms) (ms)\n")
        for delayed in (0, 1):
            for count in (22, 21, 11, 10):
                check(work, delayed, count)
    print("PASS: EP1 admission window, bounded queues and recovery.")


if __name__ == "__main__":
    main()
