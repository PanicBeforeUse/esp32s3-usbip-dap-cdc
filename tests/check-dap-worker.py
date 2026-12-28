"""Exercise DAP startup and session cleanup on a deterministic FreeRTOS substitute. No devices."""
from pathlib import Path
import re
import subprocess
import tempfile
from runpy import run_path

ROOT = Path(__file__).resolve().parents[1]
compile_fixture = run_path(str(Path(__file__).with_name("msvc.py")))["compile_fixture"]

HOST = r"""
#include <assert.h>
#include <setjmp.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define USE_MDNS 1
#define USE_WINUSB 1
#define DAP_PACKET_SIZE 512
#define DAP_PACKET_COUNT 10
#define DAP_TASK_AFFINITY 1
#define ESP_ERROR_CHECK(...) ((void)0)
#define uart_bridge_init() ((void)0)
#define wifi_init() ((void)0)
#define timer_init() ((void)0)
#define DAP_Setup() ((void)0)
#define mdns_setup() ((void)0)
#define pdTRUE 1
#define pdFALSE 0
#define pdPASS 1
#define portMAX_DELAY UINT32_MAX
#define pdMS_TO_TICKS(ms) (ms)
#define RINGBUF_TYPE_BYTEBUF 1
#define ID_DAP_QueueCommands 0x7e
#define ID_DAP_ExecuteCommands 0x7f
#define xRingbufferGetMaxItemSize(q) 0
#define NO_SIGNAL 0
#define RESET_HANDLE 1
typedef void *TaskHandle_t;
typedef int *SemaphoreHandle_t;
typedef unsigned TickType_t;
enum { eSetValueWithOverwrite = 3 };
typedef struct {
    unsigned head, used, size;
    uint8_t bytes[];
} Ring;
typedef Ring *RingbufHandle_t;
TaskHandle_t kDAPTaskHandle;
static jmp_buf blocked, tcp_blocked;
static int listeners, workers, allocations, rings, fail_ring, fail_mux, fail_task, fail_idle;
static int fail_tcp, tcp_alive, tcp_errors, dap_errors, bridges;
static int mux, idle, has_idle, paused, executed;
static unsigned notices;
static void (*worker)(void *);
static void os_printf(const char *fmt, ...) {
    if (strstr(fmt, "TCP task creation failed")) ++tcp_errors;
    if (strstr(fmt, "DAP startup failed")) ++dap_errors;
}
static void listen_on(int netconn) {
    assert(netconn == USE_TCP_NETCONN && kDAPTaskHandle && workers == 1 && rings == 2);
    ++listeners;
    longjmp(tcp_blocked, 1);
}
static void tcp_server_task(void *arg) { listen_on(0); }
static void tcp_netconn_task() { listen_on(1); }
static void uart_bridge_task(void *arg) { abort(); }
static int xTaskCreate(void (*run)(void *), const char *name,
        int stack, void *arg, int priority, TaskHandle_t *out) {
    assert(run == uart_bridge_task && kDAPTaskHandle);
    ++bridges;
    return pdPASS;
}
static void schedule(void) { if (!setjmp(blocked)) worker(NULL); }
static int xTaskCreatePinnedToCore(void (*run)(void *), const char *name,
        int stack, void *arg, int priority, TaskHandle_t *out, int core) {
    if (!strcmp(name, "tcp_server")) {
        assert(stack == 4096 && priority == 14 && core == DAP_TASK_AFFINITY);
        if (fail_tcp) return -1;
        ++tcp_alive;
        if (!setjmp(tcp_blocked)) {
            run(arg);  // Preempt app_main immediately.
            abort();   // FreeRTOS tasks must not return.
        }
        return pdPASS;
    }
    if (fail_task) return 0;
    ++workers;
    *out = &workers;
    worker = run;
    schedule();
    return pdPASS;
}
static void vTaskDelete(void *arg) {
    assert(!arg && tcp_alive == 1 && !kDAPTaskHandle);
    --tcp_alive;
    longjmp(tcp_blocked, 1);
}
static SemaphoreHandle_t xSemaphoreCreateMutex(void) {
    if (fail_mux) return NULL;
    mux = 1;
    return &mux;
}
static SemaphoreHandle_t xSemaphoreCreateBinary(void) {
    if (fail_idle) return NULL;
    has_idle = 1;
    return &idle;
}
static void vSemaphoreDelete(int *s) {
    if (s == &idle) has_idle = 0;
    *s = 0;
}
static void finish_inflight(void);
static int xSemaphoreTake(int *s, unsigned wait) {
    if (s == &idle && !*s && wait) {
        assert(wait < portMAX_DELAY);
        if (!paused) {
            finish_inflight();
            schedule();
        }
    }
    if (!*s) return pdFALSE;
    *s = 0;
    return pdTRUE;
}
static int xSemaphoreGive(int *s) { assert(!*s); *s = 1; return pdTRUE; }
static Ring *xRingbufferCreate(size_t size, int type) {
    if (++allocations == fail_ring) return NULL;
    ++rings;
    Ring *q = calloc(1, sizeof(*q) + size);
    q->size = size;
    return q;
}
static void vRingbufferDelete(Ring *p) { assert(p); --rings; free(p); }
static int xRingbufferSend(Ring *q, const void *p, size_t n, unsigned wait) {
    assert(q->used + n <= q->size);
    memcpy(q->bytes + (q->head + q->used) % q->size, p, n);
    q->used += n;
    return pdTRUE;
}
static void *xRingbufferReceiveUpTo(Ring *q, size_t *n, unsigned wait, size_t max) {
    if (!q->used) { *n = 0; return NULL; }
    *n = q->used < max ? q->used : max;
    if (*n > q->size - q->head) *n = q->size - q->head;
    q->used -= *n;
    void *p = q->bytes + q->head;
    q->head = (q->head + *n) % q->size;
    return p;
}
#define vRingbufferReturnItem(...) ((void)0)
static int xTaskNotifyGive(void *task) { ++notices; return pdTRUE; }
static int xTaskNotify(void *task, uint32_t count, int mode) {
    assert(task && mode == eSetValueWithOverwrite);
    notices = count;
    return pdTRUE;
}
static unsigned ulTaskNotifyTake(int clear, unsigned wait) {
    if (!notices && wait) longjmp(blocked, 1);
    unsigned count = notices;
    if (count) notices = clear ? 0 : count - 1;
    return count;
}
static unsigned DAP_ProcessCommand(const uint8_t *req, uint8_t *rsp) {
    ++executed;
    *rsp = *req;
    return 1;
}
"""

CHECK = r"""
static int inflight;
static int held_reset, releases;
static void DAP_EndSession(void) {
    assert(!inflight);
    held_reset = 0;
    ++releases;
}
static void finish_inflight(void) {
    if (inflight) {
        DapPacket_t packet = {0};
        xRingbufferSend(dap_dataOUT_handle, &packet, sizeof(packet), 0);
        ++dap_respond;
        inflight = 0;
    }
}
static int notifications_pending_or_dirty(void) {
    return dap_dataIN_handle->used || dap_dataOUT_handle->used || dap_respond || notices || inflight;
}
static int reconnect(void) {
    DapPacket_t old = {0}, fresh = {0};
    fresh.buf[0] = 0x11;
    for (int n = 0; n < DAP_BUFFER_NUM; ++n) {
        xRingbufferSend(dap_dataIN_handle, &old, sizeof(old), 0);
        // The tail may contain QueueCommands awaiting a trigger.
        if (n + 1 < DAP_BUFFER_NUM) xTaskNotifyGive(kDAPTaskHandle);
        xRingbufferSend(dap_dataOUT_handle, &old, sizeof(old), 0);
        ++dap_respond;
    }
    inflight = 1; // One old command is about to publish to the full OUT ring.
    held_reset = 1;
    disconnect();
    if (paused) {
        if (dap_session_ready() || !held_reset || releases) return 2;
        finish_inflight();
        schedule();
    }
    if (!dap_session_ready()) return 3;
    if (held_reset || releases != 1) {
        puts("FAIL: previous session still owns nRESET after worker acknowledgement");
        return 6;
    }
    printf("after acknowledgement: IN=%u OUT=%u stale=%d notices=%u executed=%d\n",
           dap_dataIN_handle->used, dap_dataOUT_handle->used, dap_respond, notices, executed);
    if (notifications_pending_or_dirty()) return 3;
    for (int i = 0; i < 20; ++i) {
        xRingbufferSend(dap_dataIN_handle, &fresh, sizeof(fresh), 0);
        xTaskNotifyGive(kDAPTaskHandle);
        schedule();
        size_t n;
        DapPacket_t *reply = xRingbufferReceiveUpTo(dap_dataOUT_handle, &n, 0, sizeof(fresh));
        if (!reply || n != sizeof(fresh) || reply->buf[0] != 0x11 ||
            executed != i + 1 || dap_respond != 1) return 4;
        vRingbufferReturnItem(dap_dataOUT_handle, reply);
        --dap_respond;
        paused = 0;
        disconnect();
        if (!dap_session_ready() || notifications_pending_or_dirty()) return 5;
        if (releases != i + 2) return 7;
    }
    return allocations != 2;
}
int main(int argc, char **argv) {
    assert(argc == 2);
    fail_ring = atoi(argv[1]);
    fail_mux = !strcmp(argv[1], "mutex");
    fail_idle = !strcmp(argv[1], "idle");
    fail_task = !strcmp(argv[1], "task");
    fail_tcp = !strcmp(argv[1], "tcp");
    paused = !strcmp(argv[1], "delayed");
    app_main();
    if (paused || !strcmp(argv[1], "full")) return reconnect();
    int wanted = !strcmp(argv[1], "ok");
    printf("%s: TCP=%d listeners=%d workers=%d rings=%d mutex=%d idle=%d errors=%d bridges=%d\n",
           argv[1], tcp_alive, listeners, workers, rings, mux, has_idle, tcp_errors, bridges);
    return tcp_alive != wanted || listeners != wanted || workers != wanted ||
           !!kDAPTaskHandle != wanted || rings != 2 * wanted || mux != wanted ||
           has_idle != wanted || tcp_errors != fail_tcp || dap_errors != (!wanted && !fail_tcp) ||
           bridges != wanted * USE_UART_BRIDGE;
}
"""


def main():
    source = (ROOT / "main/DAP_handle.c").read_text(encoding="utf8")
    startup = (ROOT / "main/main.c").read_text(encoding="utf8")
    # Pull in production startup and worker lifecycle, excluding protocol handlers.
    body = source[source.index("\n", source.index("#include <lwip/netdb.h>")):re.search(
        r"\n(?:void|bool|int) handle_dap_data_request\(", source).start()]
    start = source.rindex("\n", 0, source.rindex("void DAP_Thread("))
    body += source[start:source.index("\n}", start) + 2] + "\n"
    body += startup[startup.index("\n}", startup.index("void mdns_setup(")) + 2:]
    tcp = (ROOT / "main/tcp_server.c").read_text(encoding="utf8")
    close = tcp.split("el_process_buffer_free();", 1)[1].split("\n            }", 1)[0]
    if "dap_end_session();" not in close:
        body += "#define dap_session_ready() true\n"  # Prior asynchronous reset.
    elif "if (!dap_session_ready())" not in tcp:
        raise SystemExit("Missing connection readiness check")
    body += "\nstatic void disconnect(void) {" + close + "\n}\n"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        (work / "worker.c").write_text(HOST + "static void DAP_EndSession(void);\n" + body + CHECK, encoding="utf8")
        modes = [(name, bridge) for name in ("BSD", "netconn") for bridge in (0, 1)]
        builds = [
            f"/DUSE_TCP_NETCONN={int(name == 'netconn')} "
            f"/DUSE_UART_BRIDGE={bridge} /Fe:{name}{bridge}.exe worker.c"
            for name, bridge in modes
        ]
        compile_fixture(work, ROOT, *builds)
        failures = []
        for name, bridge in modes:
            print(f"{name}, UART bridge={bridge}", flush=True)
            for case in ("1", "2", "mutex", "task", "idle", "tcp", "ok", "full", "delayed"):
                result = subprocess.run([str(work / f"{name}{bridge}.exe"), case], cwd=work, timeout=5)
                if result.returncode:
                    failures.append((name, bridge, case))
        if failures:
            raise SystemExit(f"Failed worker checks: {failures}")
    print("PASS: DAP session isolation, full queues, timeout and late acknowledgement")
    print("PASS: DAP release before session reuse")
    print("PASS: DAP startup allocation failures and healthy startup")
    print("PASS: BSD TCP task startup and rollback")
    print("PASS: netconn TCP task startup and rollback")


if __name__ == "__main__":
    main()
