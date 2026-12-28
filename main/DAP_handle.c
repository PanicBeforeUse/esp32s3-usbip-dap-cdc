/**
 * @file DAP_handle.c
 * @brief Handle DAP packets and transaction push
 * @version 0.5
 * @change: 2020.02.04 first version
 *          2020.11.11 support WinUSB mode
 *          2021.02.17 support SWO
 *          2021.10.03 try to handle unlink behavior
 *
 * @copyright Copyright (c) 2021
 *
 */

#include <stdint.h>
#include <string.h>

#include "main/usbip_server.h"
#include "main/DAP_handle.h"
#include "main/dap_configuration.h"
#include "main/wifi_configuration.h"

#include "components/USBIP/usb_descriptor.h"
#include "components/DAP/include/DAP.h"
#include "components/DAP/include/swo.h"

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/ringbuf.h"
#include "freertos/semphr.h"

#include "lwip/err.h"
#include "lwip/sockets.h"
#include "lwip/sys.h"
#include <lwip/netdb.h>

#if ((USE_MDNS == 1) || (USE_OTA == 1))
    #define DAP_BUFFER_NUM DAP_PACKET_COUNT
#else
    #define DAP_BUFFER_NUM 20
#endif

#if DAP_PACKET_COUNT > DAP_BUFFER_NUM
#error The advertised DAP window must fit in each ring
#endif

#if (USE_WINUSB == 1)
typedef struct
{
    uint32_t length;
    uint8_t buf[DAP_PACKET_SIZE];
} DapPacket_t;
#else
typedef struct
{
    uint8_t buf[DAP_PACKET_SIZE];
} DapPacket_t;
#endif

#define DAP_HANDLE_SIZE (sizeof(DapPacket_t))


extern int kSock;
extern TaskHandle_t kDAPTaskHandle;

static DapPacket_t DAPDataProcessed;
static int dap_respond = 0;

// SWO Trace
static uint8_t *swo_data_to_send = NULL;
static uint32_t swo_data_num;

// DAP handle
static RingbufHandle_t dap_dataIN_handle = NULL;
static RingbufHandle_t dap_dataOUT_handle = NULL;
static SemaphoreHandle_t data_response_mux = NULL;


// The single transport task owns the session. Only it sends work notifications.
// Counts cannot reach this marker: each normal notification owns one ring slot.
#define DAP_SESSION_END UINT32_MAX
static SemaphoreHandle_t worker_idle;
static bool ending_session;
static void DAP_Thread(void *argument);

bool dap_start(int affinity)
{
    data_response_mux = xSemaphoreCreateMutex();
    worker_idle = xSemaphoreCreateBinary();
    dap_dataIN_handle = xRingbufferCreate(DAP_HANDLE_SIZE * DAP_BUFFER_NUM, RINGBUF_TYPE_BYTEBUF);
    dap_dataOUT_handle = xRingbufferCreate(DAP_HANDLE_SIZE * DAP_BUFFER_NUM, RINGBUF_TYPE_BYTEBUF);
    if (data_response_mux && worker_idle && dap_dataIN_handle && dap_dataOUT_handle &&
        xTaskCreatePinnedToCore(DAP_Thread, "DAP_Task", 2048, NULL, 10,
                                &kDAPTaskHandle, affinity) == pdPASS)
        return true;

    if (dap_dataIN_handle) vRingbufferDelete(dap_dataIN_handle);
    if (dap_dataOUT_handle) vRingbufferDelete(dap_dataOUT_handle);
    if (worker_idle) vSemaphoreDelete(worker_idle);
    if (data_response_mux) vSemaphoreDelete(data_response_mux);
    dap_dataIN_handle = dap_dataOUT_handle = NULL;
    worker_idle = data_response_mux = NULL;
    kDAPTaskHandle = NULL;
    return false;
}

static void discard_packets(RingbufHandle_t ring)
{
    size_t size;
    void *item;
    while ((item = xRingbufferReceiveUpTo(ring, &size, 0, DAP_HANDLE_SIZE)) != NULL)
        vRingbufferReturnItem(ring, item);
}

static bool finish_session(TickType_t wait)
{
    if (!ending_session)
        return true;
    if (xSemaphoreTake(worker_idle, wait) != pdTRUE)
        return false;

    // The worker finished its current command and cannot dequeue until notified.
    discard_packets(dap_dataIN_handle);
    discard_packets(dap_dataOUT_handle);
    dap_respond = 0;
    ending_session = false;
    return true;
}

bool dap_session_ready(void)
{
    // A late acknowledgement is safe to consume on the next accept.
    return finish_session(0);
}

void dap_end_session(void)
{
    ending_session = true;
    xTaskNotify(kDAPTaskHandle, DAP_SESSION_END, eSetValueWithOverwrite);
    // Make room for the last in-flight reply even if the host stopped reading.
    discard_packets(dap_dataOUT_handle);
    // Allow the 3 s SWJ wait to finish. Longer commands may acknowledge later.
    if (!finish_session(pdMS_TO_TICKS(4000)))
        os_printf("DAP still busy; declining connections until idle.\r\n");
}

bool handle_dap_data_request(usbip_stage2_header *header, uint32_t length, unsigned publish)
{
    if (length < sizeof(*header) + DAP_PACKET_SIZE)
        return false;
    uint8_t *data_in = (uint8_t *)header + sizeof(*header);
    int32_t actual_length = 0;
#if (USE_WINUSB == 1)
    actual_length = (int32_t)ntohl(header->u.cmd_submit.data_length);
    data_in -= sizeof(uint32_t); // reserve the unused request length field
#endif

    // The single transport task reserved a credit before this call. Only
    // publish the request after its completion. Never block the IN consumer.
    if (!send_stage2_submit_data_fast(header, NULL, actual_length))
        return false;
    if (xRingbufferSend(dap_dataIN_handle, data_in, DAP_HANDLE_SIZE, 0) != pdTRUE)
        return false;
    // A trigger releases the complete FIFO prefix, including itself.
    for (unsigned i = 0; i < publish; ++i)
        xTaskNotifyGive(kDAPTaskHandle);
    return true;
}

void handle_swo_trace_response(usbip_stage2_header *header)
{
#if (SWO_FUNCTION_ENABLE == 1)
    if (kSwoTransferBusy)
    {
        // busy indicates that there is data to be send
        os_printf("swo use data\r\n");
        send_stage2_submit_data(header, 0, (void *)swo_data_to_send, swo_data_num);
        SWO_TransferComplete();
    }
    else
    {
        // nothing to send.
        send_stage2_submit(header, 0, 0);
    }
#else
    send_stage2_submit(header, 0, 0);
#endif
}

// SWO Data Queue Transfer
//   buf:    pointer to buffer with data
//   num:    number of bytes to transfer
void SWO_QueueTransfer(uint8_t *buf, uint32_t num)
{
    swo_data_to_send = buf;
    swo_data_num = num;
}

static void DAP_Thread(void *argument)
{
    size_t packetSize;
    int resLength;
    DapPacket_t *item;

    for (;;)
    {

        while (1)
        {
            if (ulTaskNotifyTake(pdFALSE, portMAX_DELAY) == DAP_SESSION_END) {
                // The first take decremented the marker. Drop its remainder
                // before acknowledging, while the transport cannot submit work.
                ulTaskNotifyTake(pdTRUE, 0);
                DAP_EndSession();
                xSemaphoreGive(worker_idle);
                continue;
            }

            packetSize = 0;
            item = (DapPacket_t *)xRingbufferReceiveUpTo(dap_dataIN_handle, &packetSize,
                                                         pdMS_TO_TICKS(1), DAP_HANDLE_SIZE);
            if (packetSize == 0)
            {
                break;
            }

            else if (packetSize < DAP_HANDLE_SIZE)
            {
                os_printf("Wrong data in packet size:%d , data in remain: %d\r\n", packetSize, (int)xRingbufferGetMaxItemSize(dap_dataIN_handle));
                vRingbufferReturnItem(dap_dataIN_handle, (void *)item);
                break;
                // This may not happen because there is a semaphore acquisition
            }

            if (item->buf[0] == ID_DAP_QueueCommands)
            {
                item->buf[0] = ID_DAP_ExecuteCommands;
            }

#if USB_NATIVE_CDC
            resLength = DAP_ExecuteCommand(item->buf, DAPDataProcessed.buf);
#else
            resLength = DAP_ProcessCommand(item->buf, DAPDataProcessed.buf);
#endif
            resLength &= 0xFFFF; // response length in lower 16 bits

            vRingbufferReturnItem(dap_dataIN_handle, (void *)item); // process done.

            // now prepare to reply
#if (USE_WINUSB == 1)
            DAPDataProcessed.length = resLength;
#endif
            xRingbufferSend(dap_dataOUT_handle, (void *)&DAPDataProcessed, DAP_HANDLE_SIZE, portMAX_DELAY);

            if (xSemaphoreTake(data_response_mux, portMAX_DELAY) == pdTRUE)
            {
                ++dap_respond;
                xSemaphoreGive(data_response_mux);
            }
        }
    }
}

int fast_reply(uint8_t *buf, uint32_t wait, int dap_req_num)
{
    usbip_stage2_header *buf_header = (usbip_stage2_header *)buf;

    if (dap_req_num > 0) {
        DapPacket_t *item;
        size_t packetSize = 0;
        item = (DapPacket_t *)xRingbufferReceiveUpTo(dap_dataOUT_handle, &packetSize,
                                                     wait, DAP_HANDLE_SIZE);
        if (!item)
            return wait == portMAX_DELAY ? 0 : -1;
        if (packetSize == DAP_HANDLE_SIZE) {
#if (USE_WINUSB == 1)
            bool ok = !buf || send_stage2_submit_data_fast(buf_header, item->buf, item->length);
#else
            bool ok = !buf || send_stage2_submit_data_fast(buf_header, item->buf, DAP_HANDLE_SIZE);
#endif

            if (xSemaphoreTake(data_response_mux, portMAX_DELAY) == pdTRUE) {
                --dap_respond;
                xSemaphoreGive(data_response_mux);
            }

            vRingbufferReturnItem(dap_dataOUT_handle, (void *)item);
            return ok;
        } else if (packetSize > 0) {
            os_printf("Wrong data out packet size:%d!\r\n", packetSize);
        }
        ////TODO: fast reply
    } else {
        return send_stage2_submit_data_fast(buf_header, NULL, 0);
    }

    return 0;
}

void handle_dap_unlink()
{
    // `USBIP_CMD_UNLINK` means calling `usb_unlink_urb()` or `usb_kill_urb()`.
    // Note that execution of an URB is inherently an asynchronous operation, and there may be
    // synchronization problems in the following solutions.

    // One of the reasons this happens is that the host wants to abort the URB transfer operation
    // as soon as possible. USBIP network fluctuations will also cause this error, but I don't know
    // whether this is the main reason.

    // Unlink may be applied to zero length URB of "DIR_IN", or a URB containing data.
    // In the case of unlink, for the new "DIR_IN" request, it may always return an older response,
    // which will lead to panic. This code is a compromise for eliminating the lagging response
    // caused by UNLINK. It will clean up the buffers that may have data for return to the host.
    // In general, we assume that there is at most one piece of data that has not yet been returned.
    if (dap_respond > 0)
    {
        DapPacket_t *item;
        size_t packetSize = 0;
        item = (DapPacket_t *)xRingbufferReceiveUpTo(dap_dataOUT_handle, &packetSize,
                                                     pdMS_TO_TICKS(10), DAP_HANDLE_SIZE);
        if (packetSize == DAP_HANDLE_SIZE)
        {
            if (xSemaphoreTake(data_response_mux, portMAX_DELAY) == pdTRUE)
            {
                --dap_respond;
                xSemaphoreGive(data_response_mux);
            }

            vRingbufferReturnItem(dap_dataOUT_handle, (void *)item);
        }
    }
}
