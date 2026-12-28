"""Shared simulated EP1 queues and worker for host-side tests."""
from pathlib import Path
import runpy

TOOLS = Path(__file__).resolve().parent
COMMAND = bytes.fromhex("05000205f0ed00e00f")
REPLY = bytes.fromhex("05020101000101")

MOCK_QUEUE = r"""
#define DAP_HANDLE_SIZE sizeof(DapPacket_t)
#define portMAX_DELAY 0
#define pdTRUE 1
enum { dap_dataIN_handle, dap_dataOUT_handle, kDAPTaskHandle, data_response_mux };
static DapPacket_t DAPDataProcessed;
static int dap_respond;
static bool tag_replies, defer_worker;
static unsigned executions, response_pushes, notifications;
enum { slots = 10 };
static struct { DapPacket_t entries[slots]; size_t head, tail; } fifo[2];

static void worker_step(void);
static int xRingbufferSend(int queue, const void *bytes, size_t length, int wait)
{
    assert(length == DAP_HANDLE_SIZE);
    if (fifo[queue].tail - fifo[queue].head == slots) {
        fprintf(stderr, "FIFO %d capacity exceeded\n", queue);
        exit(42);
    }
    memcpy(&fifo[queue].entries[fifo[queue].tail++ % slots], bytes, length);
    if (queue == dap_dataOUT_handle)
        ++response_pushes;
    return pdTRUE;
}
static void *xRingbufferReceiveUpTo(int queue, size_t *length, int wait, size_t capacity)
{
    assert(capacity == DAP_HANDLE_SIZE);
    if (queue == dap_dataOUT_handle && fifo[queue].head == fifo[queue].tail && notifications)
        worker_step();
    assert(fifo[queue].head < fifo[queue].tail);
    *length = DAP_HANDLE_SIZE;
    return &fifo[queue].entries[fifo[queue].head++ % slots];
}
static int xSemaphoreTake(int lock, int ticks) { return pdTRUE; }
static void xSemaphoreGive(int lock) { }
static void vRingbufferReturnItem(int queue, void *item) { }
static void xTaskNotifyGive(int task)
{
    ++notifications;
    if (!defer_worker)
        worker_step();
}
static int DAP_ProcessCommand(const uint8_t *command, uint8_t *response)
{
    static const uint8_t request[] = {5, 0, 2, 5, 0xf0, 0xed, 0, 0xe0, 0x0f};
    static const uint8_t recorded[] = {5, 2, 1, 1, 0, 1, 1};
    assert(!memcmp(command, request, sizeof(request)));
    memcpy(response, recorded, sizeof(recorded));
    ++executions;
    if (tag_replies)
        response[3] = (uint8_t)executions;
    return sizeof(recorded);
}
"""

RUN = r"""
int main(int argc, char **argv)
{
    assert(argc == 3);
    tag_replies = atoi(argv[1]) != 0;
    defer_worker = atoi(argv[2]) != 0;
    input = fopen("requests.bin", "rb");
    output = fopen("replies.bin", "wb");
    assert(input && output);
    // These slices start after the host completed SET_CONFIGURATION.
    cdc.configuration = 1;
    uint32_t aligned[(48 + USBIP_CDC_BUFFER_SIZE) / 4] = {0};
    assert(usbip_urb_process((uint8_t *)aligned, sizeof(aligned)) == 0);
    while (notifications)
        worker_step();
    assert(fifo[dap_dataIN_handle].head == fifo[dap_dataIN_handle].tail);
    assert(!fclose(input) && !fclose(output));
    printf("%u %u %d\n", executions, response_pushes, dap_respond);
    return 0;
}
"""


def build(firmware, work, socket_support, mock_queue=MOCK_QUEUE, entry=RUN):
    fixture = runpy.run_path(str(TOOLS / "check-native-serial.py"))
    code = (firmware / "main/DAP_handle.c").read_text(encoding="utf-8")
    dap = (firmware / "components/DAP/source/DAP.c").read_text(encoding="utf-8")
    execute = fixture["function"](dap, "uint32_t DAP_ExecuteCommand")
    # Reuse the actual WinUSB packet declaration and worker's per-command body.
    start = code.index("typedef struct", code.index("#if (USE_WINUSB == 1)"))
    packet = code[start:code.index("#else", start)]
    start = code.index("            packetSize = 0;", code.index("void DAP_Thread("))
    body = code[start:code.index("\n        }\n    }\n}", start)]
    worker = ("\nstatic void worker_step(void) {\n"
              "    assert(notifications);\n    --notifications;\n"
              "    size_t packetSize;\n    int resLength;\n    DapPacket_t *item;\n"
              "    do {\n" + body + "\n    } while (0);\n}\n")
    compile_probe = fixture["build"]
    compile_probe.__globals__["QUEUE"] = packet + mock_queue + execute + worker
    compile_probe(firmware, work, socket_support, entry)
