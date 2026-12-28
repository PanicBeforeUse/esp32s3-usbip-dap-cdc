"""Exercise the production TCP listener with scripted socket errors, offline."""
import subprocess
import tempfile
from pathlib import Path
from runpy import run_path

ROOT = Path(__file__).resolve().parents[1]
compile_fixture = run_path(str(Path(__file__).with_name("msvc.py")))["compile_fixture"]

HOST = r"""
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CONFIG_EXAMPLE_IPV4 1
#define USB_NATIVE_CDC 1
#define USBIP_CDC_BUFFER_SIZE 512
typedef uint8_t usbip_stage2_header[48];
enum usbip_server_state_t {WAIT_DEVLIST, WAIT_IMPORT};
struct sockaddr_in { struct { int s_addr; } sin_addr; int sin_family, sin_port; };
enum {AF_INET, SOCK_STREAM, IPPROTO_IP, INADDR_ANY, PORT, EL_LINK_IDENTIFIER};
#define htonl(x) (x)
#define htons(x) (x)
#define ntohl(x) (x)
#define inet_ntoa_r(...) ((void)0)
#define setsockopt(...) ((void)0)
#define os_printf(...) ((void)0)
#define el_dap_work(...) exit(2)
#define el_process_buffer_free() ((void)0)
#define dap_end_session() ((void)0)
#define dap_session_ready() 1
#define pdMS_TO_TICKS(ms) ((ms) / 10)
static int uart_init, listener, client, attempts, failures, delays, served, released;
static const char *fault;
static int peer_error;
#define CHECK(x) do { if (!(x)) { printf("%s: FAIL %s\n", fault, #x); exit(1); } } while (0)
#define usbip_uart_init() (++uart_init)
#define vTaskDelete(task) CHECK(0 && "listener task exited")

/* Fail the named operation twice, then allow two clients on the same listener. */
static int fail(const char *stage) {
    if (strcmp(fault, stage) || failures == 2) return 0;
    ++failures;
    return 1;
}
static int socket(int family, int type, int protocol) {
    CHECK(!listener && !client);
    CHECK(attempts == delays);
    CHECK(++attempts <= 3);
    if (fail("socket")) return -1;
    listener = 1;
    return 0;  /* Descriptor zero is valid. */
}
static int bind(int fd, void *addr, int size) {
    // lwIP tcp_bind refuses the old local port while the first client's
    // FIN is unacknowledged. A queued peer's error must not trigger rebind.
    if (released && peer_error) {
        printf("%s: FAIL rebind while first client is in FIN_WAIT_1 (EADDRINUSE)\n", fault);
        exit(1);
    }
    return fail("bind") ? -1 : 0;
}
#define listen(fd, n) (fail("listen") ? -1 : 0)
static int accept(int fd, void *addr, uint32_t *length) {
    CHECK(fd == 0 && listener && !client);
    if (fail("accept")) { errno = EINVAL; return -1; }
    if (released == 1 && peer_error && failures < 2) {
        ++failures;
        errno = peer_error;
        return -1;
    }
    if (released == 2) {
        CHECK(served == 2 && uart_init == 1);
        CHECK(failures == (strcmp(fault, "normal") ? 2 : 0));
        CHECK(delays == (peer_error ? 0 : failures));
        printf("%s: recovered after %d failures, two clients served\n", fault, failures);
        exit(0);
    }
    client = 1;
    return 7;
}
static int recv(int fd, uint8_t *p, int size, int flags) {
    CHECK(client && fd == 7 && size == 4);
    uint32_t header = 0x8005;
    memcpy(p, &header, 4);
    return 4;
}
#define usbip_worker(...) (++served)
static void close(int fd) {
    if (fd == 0) {
        CHECK(listener && !client && failures > delays);
        listener = 0;
    } else {
        CHECK(client && fd == 7 && served == released + 1);
        client = 0;
        ++released;
    }
}
static void vTaskDelay(int ticks) {
    CHECK(ticks > 0 && !listener && !client && failures == delays + 1);
    ++delays;
}
"""

DRIVER = r"""
int main(int argc, char **argv) {
    fault = argv[1];
    if (!strcmp(fault, "peer-gone")) peer_error = ENOTCONN;
    if (!strcmp(fault, "peer-abort")) peer_error = ECONNABORTED;
    if (!strcmp(fault, "peer-reset")) peer_error = ECONNRESET;
    tcp_server_task(NULL);
    return 1;
}
"""


def main():
    source = (ROOT / "main/tcp_server.c").read_text(encoding="utf8")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        header = (ROOT / "main/tcp_server.h").read_text(encoding="utf8")
        body = header + "\n" + source[source.index("int kSock ="):]
        (work / "listener.c").write_text(HOST + body + DRIVER, encoding="utf8")
        compile_fixture(work, ROOT, "listener.c")
        codes = [subprocess.run([str(work / "listener.exe"), fault], cwd=work, timeout=5).returncode
                 for fault in ("normal", "socket", "bind", "listen", "accept",
                               "peer-gone", "peer-abort", "peer-reset")]
        if any(codes):
            raise SystemExit("TCP listener recovery failed")
    print("PASS: TCP listener recovery after socket, bind, listen and accept errors.")


if __name__ == "__main__":
    main()
