// Host-only scheduling: drive each real queue consumer until it waits for its
// next peer. Deliberately interleave accepts, disconnects and backend cleanup.
#include <setjmp.h>
#include "components/USBIP/usb_dual.h"
#include "components/USBIP/usbip_uart.h"
#include "main/usbip_sessions.h"

enum { pdPASS=1, pdTRUE=1, portMAX_DELAY=999, ESP_OK=0, MSG_DONTWAIT=1 };
typedef unsigned TickType_t;
typedef void *TaskHandle_t;
typedef struct {
    unsigned char data[64];
    size_t size;
    int full, live;
    void (*worker)(void *);
    void *arg;
} mailbox;
typedef mailbox *QueueHandle_t;
static mailbox box[2];
static int failures, attempt, allocated, workers, exited, signalled, enqueue_fail;
static int fail(void) { return ++attempt == failures; }
static unsigned gen;
unsigned wifi_disconnect_count(void) { return gen; }
static int64_t now;
static int64_t esp_timer_get_time(void) { return now; }
static int esp_efuse_mac_get_default(uint8_t *mac) {
    memset(mac, 2, 6);
    return fail() ? -1 : ESP_OK;
}
static QueueHandle_t xQueueCreate(unsigned count, size_t size) {
    assert(count==1 && size<=sizeof(box[0].data) && allocated<2);
    if (fail()) return NULL;
    mailbox *q=&box[allocated++];
    *q=(mailbox){.size=size, .live=1};
    return q;
}
static void vQueueDelete(mailbox *q) {
    assert(q->live && !q->worker && !workers && q==&box[allocated-1]);
    --allocated;
    q->live=0;
}
static int xTaskCreate(void (*worker)(void *), const char *name, unsigned stack,
                       void *arg, int priority, void *handle) {
    assert(workers<2 && allocated==workers+1);
    if (fail()) return 0;
    box[workers].worker=worker;
    box[workers++].arg=arg;
    return pdPASS;
}
static TaskHandle_t xTaskGetCurrentTaskHandle(void) { return box; }
static int uxQueueMessagesWaiting(mailbox *q) { assert(q->live); return q->full; }
static int xQueueSend(mailbox *q,const void *p,int wait) {
    assert(q->live);
    if (enqueue_fail || q->full) return 0;
    memcpy(q->data,p,q->size);
    q->full=1;
    return pdTRUE;
}
static jmp_buf idle[2];
static int xQueuePeek(mailbox *q, void *p, int wait) {
    assert(q->live && wait==portMAX_DELAY);
    if (!q->full) longjmp(idle[q-box],1);
    memcpy(p,q->data,q->size);
    return pdTRUE;
}
static int xQueueReceive(mailbox *q,void *p,int wait) {
    assert(q->live && q->full);
    memcpy(p,q->data,q->size);
    q->full=0;
    return pdTRUE;
}
static void run(int role) {
    mailbox *q=box+role;
    assert(q->full && q->live && q->worker);
    if (!setjmp(idle[role])) q->worker(q->arg);
}
static void xTaskNotifyGive(TaskHandle_t task) {
    assert(task==box && !signalled);
    signalled=1;
}
static void vTaskDelete(void *task) { assert(!task && signalled); ++exited; }
static void ulTaskNotifyTake(int clear,int wait) {
    assert(clear && wait==portMAX_DELAY && !signalled && workers);
    run(workers-1);
    assert(signalled);
    signalled=0;
    box[--workers].worker=NULL;
}

static int uart_ok, uart_started, resets, ends, runs[2], legacy, interleave;
static bool ending_session;
static int worker_idle, dap_respond, discarded;
enum { dap_dataIN_handle=1, dap_dataOUT_handle=2 };
static int xSemaphoreTake(int sem,int wait) {
    assert(!wait);
    worker_idle=0;
    return sem;
}
static void discard_packets(int ring) { discarded|=ring; }
#include "idle.inc"
bool dap_start(int affinity) { assert(workers==2); return !fail(); }
void dap_end_session(void) { assert(box[0].full); ++ends; }
void usbip_uart_init(void) { ++uart_started; }
bool usbip_uart_available(void) { return uart_ok!=0; }
void usbip_cdc_reset(void) { assert(box[1].full); ++resets; }
bool usbip_cdc_configured(void) { abort(); }
int usbip_cdc_control(const usbip_stage2_header *h,const uint8_t *p,bool pending) { abort(); }
bool usb_dual_reply(bool serial,uint32_t seq,int32_t status,const void *p,uint32_t n) { abort(); }
int kSock=-1;
static uint8_t scratch[4144];
uint8_t *usbip_dap_buffer(void) { return scratch; }

typedef struct {
    uint8_t in[40], out[700];
    int len, read, sent, cutoff, closed, stall;
} stream;
static stream sockets[8];
static int socket_error, error_checks;
typedef int fd_set;
struct timeval { long tv_sec, tv_usec; };
#define FD_ZERO(p) (*(p)=-1)
#define FD_SET(fd,p) (*(p)=fd)
static int lwip_select(int n,int *r,int *w,int *x,struct timeval *tv) {
    assert(!r && !w && x && *x==n-1 && *x>=0 && *x<8 && !sockets[*x].closed);
    assert(tv && !tv->tv_sec && !tv->tv_usec);
    ++error_checks;
    if (socket_error<0) { errno=-socket_error; return -1; }
    if (!socket_error) FD_ZERO(x);
    return socket_error;
}
static int select(int n,int *r,int *w,void *x,struct timeval *tv) {
    assert(!tv->tv_sec && tv->tv_usec>0 && tv->tv_usec<=100000);
    now+=tv->tv_usec;
    return 0;
}
static int recv(int fd,void *data,size_t len,int flags) {
    stream *s=&sockets[fd];
    assert(!s->closed && flags==MSG_DONTWAIT);
    if (s->stall==1) { errno=EWOULDBLOCK; return -1; }
    if (s->read==s->len) return 0;
    ((uint8_t *)data)[0]=s->in[s->read++];
    now+=10;
    return 1;
}
static int send(int fd,const void *data,size_t len,int flags) {
    stream *s=&sockets[fd];
    assert(!s->closed && flags==MSG_DONTWAIT);
    if (s->stall==2) { errno=EWOULDBLOCK; return -1; }
    if (s->sent==s->cutoff) return -1;
    assert(s->sent<sizeof(s->out));
    s->out[s->sent++]=*(const uint8_t *)data;
    now+=10;
    return 1;
}
static void close(int fd) { assert(!sockets[fd].closed++); }
#include "main/usbip_sessions.c"

static stream *request(int fd,int role) {
    stream *s=&sockets[fd];
    assert(!s->len || s->closed==1);
    *s=(stream){.len=40,.cutoff=-1};
    memcpy(s->in,"\x01\x11\x80\x03\0\0\0\0" "1-1",11);
    s->in[10]+=(uint8_t)role;
    return s;
}
static void result(int fd,int status,int len) {
    stream *s=&sockets[fd];
    assert(s->closed==1 && s->sent==len);
    if (len>=8)
        assert(!memcmp(s->out,"\1\x11\0\3\0\0\0",7) && s->out[7]==status);
}
static void admit(int fd,int role) {
    request(fd,role);
    usbip_sessions_accept(fd,gen);
    assert(!sockets[fd].closed && !sockets[fd].sent && box[role].full);
}
static usbip_stage1_usb_device listed[2];
static void imported(int fd,int role) {
    result(fd,0,320);
    assert(!memcmp(sockets[fd].out+8, &listed[role], sizeof(listed[role])));
}
void usbip_run_device(bool serial) {
    int fd=usbip_session_fd(serial);
    assert(box[serial].full && sockets[fd].sent==320 && !sockets[fd].closed && kSock==-1);
    ++runs[serial];
    now+=10000000;
    assert(!usbip_session_lost(serial));  // no handshake deadline after import
    if (interleave==4) {
        int checked=error_checks, cursor=sockets[fd].read;
        socket_error=1;
        assert(usbip_session_lost(serial)==serial);
        assert(error_checks==checked+(serial ? 1 : 0));
        socket_error=-EINTR;
        assert(!usbip_session_lost(serial));
        socket_error=-EBADF;
        assert(usbip_session_lost(serial)==serial);
        socket_error=0;
        assert(sockets[fd].read==cursor);
    }
    if (interleave==1 && !serial) {
        request(2,0); usbip_sessions_accept(2,gen); result(2,2,8);
        for (int i=0;i<2;i++) { admit(1,1);run(1);imported(1,1); }
        assert(!sockets[fd].closed && usbip_session_fd(false)==fd);
    }
    if (interleave==2 && serial) {
        admit(0,0);run(0);imported(0,0);
        assert(!sockets[fd].closed && usbip_session_fd(true)==fd);
    }
    if (interleave==3) {
        ++gen;
        uint8_t byte=0;
        assert(usbip_session_lost(serial));
        assert(usbip_session_recv(serial,&byte,1)<0 && !usbip_session_send(serial,&byte,1));
    }
}
int el_dap_work(uint8_t *buf,size_t n) {
    assert(kSock==0 && n==sizeof(scratch) && !memcmp(buf,"\x8a\x65\x6c\x70",4));
    ++legacy; return 0;
}
void el_process_buffer_free(void) {}
int websocket_worker(int fd,uint8_t *buf,uint32_t n) {
    assert(kSock==fd && fd==0 && n==sizeof(scratch) && !memcmp(buf,"GET ",4));
    ++legacy; return 0;
}

int main(void) {
    for (failures=1;failures<=6;failures++) {
        attempt=0;
        assert(!usbip_sessions_start(1));
        assert(!allocated && !workers && !uart_started && !signalled);
    }
    assert(exited==4);
    failures=attempt=0;
    assert(usbip_sessions_start(1) && uart_started==1);
    puts("PASS: dual startup rollback and worker exit");

    stream *s=request(0,0);s->in[3]=5;s->len=8;
    usbip_sessions_accept(0,gen);
    assert(s->closed && s->sent==648);
    assert(!memcmp(s->out, "\x01\x11\x00\x05\0\0\0\0\0\0\0\2", 12));
    // Compare every successful IMPORT with its DEVLIST record, including
    // the synthetic IDs and the fields that determine the host driver.
    const uint8_t *entry = s->out + 12;
    for (int i=0; i<2; ++i) {
        usbip_stage1_usb_device *dev = &listed[i];
        memcpy(dev, entry, sizeof(*dev));
        assert(!memcmp(dev->busid, i ? "1-2" : "1-1", 4));
        assert(ntohs(dev->idVendor)==USBD0_DEV_DESC_IDVENDOR);
        assert(ntohs(dev->idProduct)==(i ? CONFIG_AIDB_CDC_PID : CONFIG_AIDB_DAP_PID));
        assert(dev->bNumInterfaces==i+1);
        entry += sizeof(*dev) + dev->bNumInterfaces * sizeof(usbip_stage1_usb_interface);
    }
    assert(entry==s->out+s->sent);
    request(0,0)->in[39]=1;usbip_sessions_accept(0,gen);result(0,4,8);
    request(0,0)->len=39;usbip_sessions_accept(0,gen);result(0,0,0);
    request(0,0)->in[0]=0;usbip_sessions_accept(0,gen);result(0,0,0);
    request(0,0)->in[7]=1;usbip_sessions_accept(0,gen);result(0,0,0);
    enqueue_fail=1;
    request(0,0);usbip_sessions_accept(0,gen);result(0,1,8);
    enqueue_fail=0;
    assert(!ends && !resets && !box[0].full);
    puts("PASS: exact bus IDs and failed handoff without false success");

    ending_session=true;dap_respond=7;
    admit(0,0);admit(1,1);
    run(0);result(0,2,8);
    run(1);result(1,3,8);
    assert(dap_respond==7 && !ends && !resets && !discarded);
    uart_ok=1;
    admit(1,1);run(1);imported(1,1);
    assert(!ends && resets==1 && ending_session);
    worker_idle=1;
    admit(0,0);run(0);imported(0,0);
    assert(ends==1 && !dap_respond && discarded==3 && !ending_session);
    puts("PASS: DAP late acknowledgement and independent UART readiness");

    interleave=1;admit(0,0);run(0);imported(0,0);
    interleave=2;admit(1,1);run(1);imported(1,1);
    assert(runs[0]==3 && runs[1]==4 && ends==3 && resets==4);
    interleave=0;
    admit(0,0);sockets[0].cutoff=8;run(0);result(0,0,8);
    assert(ends==3);
    puts("PASS: both import orders, reattach, duplicate role, fd reuse and partial send");

    admit(0,0);++gen;run(0);result(0,0,0);
    admit(0,1);now+=HANDSHAKE_US;run(1);result(0,0,0);
    request(0,0)->stall=1;
    int64_t start=now;
    usbip_sessions_accept(0,gen);result(0,0,0);
    assert(now==start+HANDSHAKE_US);
    admit(0,0);sockets[0].stall=2;run(0);result(0,0,0);
    interleave=3;
    admit(0,0);run(0);imported(0,0);
    admit(0,1);run(1);imported(0,1);
    assert(ends==4 && resets==5);
    puts("PASS: association rollover and bounded handshake with idle session");

    interleave=4;
    admit(3,0);run(0);imported(3,0);
    admit(4,1);run(1);imported(4,1);
    interleave=0;
    admit(4,1);run(1);imported(4,1);
    assert(ends==5 && resets==7 && !box[1].full);
    puts("PASS: CDC socket error probe leaves DAP and protocol bytes alone");

    for (int i=0;i<2;i++) {
        s=request(0,0);s->len=4;
        memcpy(s->in,i?"GET ":"\x8a\x65\x6c\x70",4);
        usbip_sessions_accept(0,gen);
        assert(box[0].full && !s->sent);
        run(0);result(0,0,0);
        assert(kSock==-1 && legacy==i+1);
    }
    puts("PASS: legacy DAP owner and preserved protocol prefix");
    return 0;
}
