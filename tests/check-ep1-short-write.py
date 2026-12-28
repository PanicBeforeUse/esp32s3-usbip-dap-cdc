"""Inject TCP short writes and hard failures into two USB/IP imports, offline."""
import os
from pathlib import Path
from runpy import run_path
import subprocess
import tempfile

if not __debug__:
    raise SystemExit("Assertions required")

ROOT = Path(__file__).resolve().parents[1]
fixture = run_path(str(ROOT / "tests/check-native-serial.py"))
submit, control = fixture["submit"], fixture["control"]
legacy, completion = fixture["legacy"], fixture["completion"]

SEND = r"""
static int budget, failure, fragment, calls_after_failure, failed, published, borrowed;
static int send(int sock, const void *bytes, size_t length, int flags)
{
    if (failed) ++calls_after_failure;
    if (!budget) { failed = 1; return failure; }
    size_t n = length;
    if (n > fragment) n = fragment;
    if (n > budget) n = budget;
    assert(fwrite(bytes, 1, n, output) == n);
    budget -= n;
    return (int)n;
}
"""

RUN = r"""
int main(int argc, char **argv)
{
    assert(argc == 4);
    uint32_t aligned[(48 + USBIP_CDC_BUFFER_SIZE) / 4] = {0};
    for (int i = 0; i < 2; ++i) {
        budget = i ? 9999 : atoi(argv[1]);
        failure = atoi(argv[2]);
        fragment = i ? 9999 : atoi(argv[3]);
        failed = calls_after_failure = published = borrowed = 0;
        input = fopen("input.bin", "rb");
        output = fopen(i ? "retry.bin" : "initial.bin", "wb");
        assert(input && output && fread(aligned, 1, 4, input) == 4);
        enum usbip_server_state_t state = WAIT_IMPORT;
        int rc = usbip_worker((uint8_t *)aligned, sizeof(aligned), &state);
        printf("%d %d %d %d %d %ld\n", rc, failed, calls_after_failure, published, borrowed, ftell(input));
        assert(!fclose(input) && !fclose(output));
        assert(!dap_respond);
    }
    return 0;
}
"""


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as name:
        work = Path(name)
        build = fixture["build"]
        env = build.__globals__
        env["PREFIX"] = env["PREFIX"].split("static int send(")[0] + SEND
        env["QUEUE"] = (env["QUEUE"].replace("++dap_respond;", "++dap_respond; ++published;")
                        .replace("return &packet;", "++borrowed; return &packet;")
                        .replace("assert(item == &packet);", "assert(item == &packet); --borrowed;"))
        build(ROOT, work, fixture["STALLED_UART"], RUN)
        stream = (fixture["IMPORT"] + control(1, 0, 9, 1) + submit(2, 1, 0, b"\x00\x01") +
                  submit(3, 1, 1, 512) + submit(4, 1, 1, 512))
        (work / "input.bin").write_bytes(stream)

        def run(limit, failure, fragment):
            result = subprocess.check_output([str(work / "probe.exe"), str(limit), str(failure),
                                              str(fragment)], cwd=work, text=True, timeout=6)
            first, retry = result.splitlines()
            assert retry == f"0 0 0 1 0 {len(stream)}", retry
            reference = (work / "retry.bin").read_bytes()
            assert reference[:8] == bytes.fromhex("0111000300000000")
            assert reference[320:] == (completion(1) + legacy(2, 1, 1, length=2)
                                       + legacy(3, 1, 0, fixture["VENDOR"]) + legacy(4, 1, 0))
            assert (work / "initial.bin").read_bytes() == reference[:limit]
            return first

        for step in (1, 13, 48, 9999):
            assert run(9999, -1, step) == f"0 0 0 1 0 {len(stream)}"
        for failure in (0, -1):
            for limit, published, consumed in ((4, 0, 40), (45, 0, 40), (340, 0, 88),
                                               (381, 0, 138), (464, 1, 186), (487, 1, 234)):
                assert run(limit, failure, 13) == f"-1 1 0 {published} 0 {consumed}"
    print("PASS: TCP partial sends, failure isolation, EP1 ownership and re-import.")


if __name__ == "__main__":
    main()
