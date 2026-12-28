"""Exercise the single-station AP session through the real TCP and USB/IP loops."""
from pathlib import Path
from runpy import run_path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
host = run_path(str(ROOT / "tests/check-native-serial.py"))
control, submit = host["control"], host["submit"]

# Simulate event delivery on this thread, including inside select/accept.
SOCKETS = r"""
typedef unsigned atomic_uint;
#define atomic_fetch_add_explicit(p, x, order) (*(p) += (x))
#define atomic_load_explicit(p, order) (*(p))
typedef int esp_event_base_t;
#define CONFIG_EXAMPLE_IPV4 1
struct sockaddr_in { struct { int s_addr; } sin_addr; int sin_family, sin_port; };
struct timeval { int tv_sec, tv_usec; };
enum {AF_INET, SOCK_STREAM, IPPROTO_IP, INADDR_ANY, PORT, EL_LINK_IDENTIFIER,
      SOL_SOCKET, SO_KEEPALIVE, IPPROTO_TCP, TCP_NODELAY, TCP_KEEPIDLE,
      TCP_KEEPINTVL, TCP_KEEPCNT, MSG_DONTWAIT, SO_REUSEADDR, SO_RCVTIMEO};
#define inet_ntoa_r(...) ((void)0)
// Include declarations before replacing the alternate transport with stubs.
#include "components/elaphureLink/elaphureLink_protocol.h"
#define el_dap_work(...) abort()
#define el_process_buffer_free() ((void)0)
#define usbip_uart_init() ((void)0)
#define vTaskDelay(...) abort()
#define dap_session_ready() 1
#define dap_end_session() do { ++ends; dap_respond = 0; } while (0)
static int ends, closes, option_count, attempts, offset, waits, lost, reports;
static int listeners, retired, reuse, timed, protected_binds, polls, queued, stale;
static char mode;
static int socket(int family, int type, int protocol)
{
    assert(listeners == retired && ++listeners <= 2);
    reuse = timed = 0;
    return 1;
}
static int bind(int fd, void *addr, int length)
{
    assert(fd == 1);
    protected_binds += reuse;
    return 0;
}
#define listen(...) 0
static int setsockopt(int fd, int level, int option, const void *p, size_t length)
{
    if (option == SO_REUSEADDR) {
        assert(fd == 1 && level == SOL_SOCKET && *(const int *)p == 1);
        reuse = 1;
    }
    if (option == SO_RCVTIMEO) {
        const struct timeval *t = p;
        assert(fd == 1 && level == SOL_SOCKET && length == sizeof(*t));
        assert(!t->tv_sec && t->tv_usec > 0 && t->tv_usec <= 250000);
        timed = 1;
    }
    if (option == TCP_KEEPIDLE || option == TCP_KEEPINTVL || option == TCP_KEEPCNT) {
        assert(fd == 7 && level == IPPROTO_TCP && *(const int *)p > 0);
        ++option_count;
    }
    return 0;
}
static void disconnect(void)
{
    station_left(NULL, 0, 0, NULL);
    lost = 1;
}
static int accept(int listener, void *address, uint32_t *size)
{
    assert(listener == 1 && closes == ends);
    if (closes == 2) {
        assert(protected_binds == listeners && timed && !queued && !stale);
        assert(retired == (mode != 'i' && mode != 'w' && mode != 'u'));
        assert(option_count == 6);
        assert(reports == (mode == 'c'));
        exit(0);
    }
    if (queued || (mode == 'a' && !retired)) {
        if (!queued) disconnect();  // disassociation while accept is returning
        stale = 1;
        return 7;
    }
    if ((mode == 'p' || mode == 'u') && polls < 20) {
        // An idle listener survives timeouts and ordinary transient failures.
        static int errors[] = {ENOTCONN, ECONNABORTED, ECONNRESET, EWOULDBLOCK};
        errno = errors[polls++ % 4];
        if (mode == 'p' && polls == 20) {
            disconnect();
            disconnect();  // another association came and went during the wait
        }
        return -1;
    }
    if (mode == 'p') assert(retired == 1);
    lost = 0;
    input = fopen(closes ? "next.bin" : "old.bin", "rb");
    output = fopen(closes ? "next.reply" : "old.reply", "wb");
    assert(input && output);
    return 7;  // same descriptor reused
}
static void close(int fd)
{
    if (fd == 1) {
        assert(!stale);
        queued = 0;  // closing lwIP's listener drains its entire accept mailbox
        ++retired;
        return;
    }
    if (stale) { stale = 0; return; }
    assert(fd == 7 && !usbip_cdc_port_open() && !usbip_cdc_configured());
    if (!closes && mode == 'r' && offset == 138) assert(dap_respond == 1);
    if (!closes && mode == 't' && dap_respond) {
        fputs("FAIL: DAP request published after disconnect during OUT completion\n", stderr);
        exit(2);
    }
    if (!closes && (mode == 'i' || mode == 'w')) assert(!lost && waits == 2000);
    else if (!closes && mode != 'a' && mode != 'p' && mode != 'u') assert(lost);
    else assert(!lost);
    assert(!fclose(input) && !fclose(output));
    ++closes;
}
static int transfer(FILE *file, void *data, size_t size, int flags, int writing)
{
    if (stale) {
        fputs("FAIL: old queued connection reached USB/IP after disassociation\n", stderr);
        exit(2);
    }
    assert(!lost && ++attempts < 1000 && flags == MSG_DONTWAIT);
    long at = ftell(file);
    if (!closes && mode == 'q' && !writing && at == offset) {
        // An earlier IMPORT is already queued behind the active client.
        queued = 1;
        disconnect();
        errno = EWOULDBLOCK;
        return -1;
    }
    if (!closes && (writing ? mode == 's' || mode == 'w' : mode == 'r' || mode == 'i')) {
        if (at == offset && waits < 2000) { errno = EWOULDBLOCK; return -1; }
        if (at < offset && at + size > offset) size = offset - at;
    }
    if (size > 13) size = 13;
    int result = (int)(writing ? fwrite(data, 1, size, file) : fread(data, 1, size, file));
    if (!closes && (writing ? mode == 't' : mode == 'x') && ftell(file) == offset)
        disconnect();  // receive or transmit completed concurrently with disassociation
    return result;
}
static int recv(int fd, void *data, size_t size, int flags)
{ return transfer(input, data, size, flags, 0); }
static int send(int fd, const void *data, size_t size, int flags)
{ return transfer(output, (void *)data, size, flags, 1); }
typedef int fd_set;
#define FD_ZERO(p) (*(p) = -1)
#define FD_SET(fd, p) (*(p) = (fd))
static int select(int n, fd_set *r, fd_set *w, void *error, struct timeval *timeout)
{
    assert(!lost && n == 8 && !closes && !timeout->tv_sec && timeout->tv_usec > 0);
    if (timeout->tv_usec == 2000) {
        assert(r && !w && mode == 'c');
        if (ftell(input) < offset) return 1;
    } else {
        assert(timeout->tv_usec <= 250000 && (!!w == (mode == 's' || mode == 'w')));
        assert(++waits <= 2000);
        if (mode == 'i' || mode == 'w') return waits == 2000;
    }
    disconnect();
    return 0;
}
"""

ENTRY = r"""
int main(int argc, char **argv)
{
    assert(argc == 3);
    mode = argv[1][0];
    offset = atoi(argv[2]);
    tcp_server_task(NULL);
    return 1;
}
"""


def build(work):
    main_dir = ROOT / "main"
    ap = (main_dir / "bench_softap.c").read_text(encoding="utf8")
    assert "#define AIDB_SINGLE_STA_AP 1" in (main_dir / "wifi_configuration.h").read_text(encoding="utf8")
    assert "WIFI_EVENT_AP_STADISCONNECTED" in ap
    events = ap[ap.index("static atomic_uint"):ap.index("void wifi_init(")]
    server = (ROOT / "main/tcp_server.c").read_text(encoding="utf8")
    build_probe = host["build"]
    env = build_probe.__globals__
    env["PREFIX"] = "#define AIDB_SINGLE_STA_AP 1\n" + env["PREFIX"].split("int kSock;")[0]
    env["PREFIX"] += "static FILE *input, *output;\n"
    stubs = host["STALLED_UART"]
    uart = stubs[stubs.index("bool usbip_uart_available"):stubs.index("    assert(!tx_fifo")]
    support = ('#include "components/USBIP/usbip_uart.h"\n'
               + SOCKETS.replace("static void disconnect(", events + "static void disconnect(")
               + uart + '    assert(!strcmp(reason, "socket")); ++reports;\n}\n')
    # The mock close hook inspects the same pending-DAP counter as the queue.
    env["QUEUE"] = env["QUEUE"].replace("static int dap_respond;", "")
    build_probe(ROOT, work, "static int dap_respond;\n" + support, server[server.index("int kSock ="):] + ENTRY)


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        work = Path(temp)
        build(work)
        request = (host["IMPORT"] + control(1, 0, 9, 1)
                   + submit(2, 1, 0, b"\0\1") + submit(3, 1, 1, 512))
        result = (host["completion"](1) + host["legacy"](2, 1, 1, length=2)
                  + host["legacy"](3, 1, 0, host["VENDOR"]))
        (work / "next.bin").write_bytes(request)
        for mode, offset in (("q", len(request)), ("a", 0), ("p", 0), ("u", 0),
                             ("r", 0), ("r", 2), ("r", 21), ("r", 40), ("r", 137),
                             ("r", 138), ("x", 138), ("s", 28), ("s", 431),
                             ("i", 88), ("w", 48), ("c", 136), ("t", 416)):
            old = request
            if mode == "c":
                old = request[:88] + control(2, 0x21, 0x22, 3, 1)
            (work / "old.bin").write_bytes(old)
            subprocess.run([str(work / "probe.exe"), mode, str(offset)], cwd=work,
                           check=True, timeout=5)
            reply = (work / "next.reply").read_bytes()
            assert reply[:8] == bytes.fromhex("0111000300000000") and reply[320:] == result
            partial = (work / "old.reply").read_bytes()
            if mode in ("i", "w", "q", "a", "p", "u"):
                assert partial == reply
            if mode == "s":
                assert partial == reply[:offset]
            if mode == "x":
                assert partial == reply[:368]
            print("checked", mode, offset)
    print("PASS: SoftAP session recovery during queued import, accept, header, import, URB, DTR poll and send;"
          " idle, backpressure and reused descriptors.")


if __name__ == "__main__":
    main()
