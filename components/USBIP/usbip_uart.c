#include "components/USBIP/usbip_uart.h"
#include "components/USBIP/usb_descriptor.h"

#if USB_NATIVE_CDC

#include <inttypes.h>
#include <string.h>
#include "driver/gpio.h"
#include "driver/uart.h"
#include "esp_log.h"
#ifdef ESP_PLATFORM
#include "esp_heap_caps.h"
#endif
#include "main/wifi_configuration.h"
#ifdef CONFIG_IDF_TARGET_ESP32S3
#include "soc/uart_reg.h"
#endif

#if USE_UART_BRIDGE == 1
#error "The legacy TCP UART bridge and native CDC cannot both own UART1"
#endif

enum {
    TARGET_UART = UART_NUM_1,
    TARGET_TX = 17,
    TARGET_RX = 18,
    DEFAULT_BAUD = 115200,
    // A full 16 KiB burst while the host withholds bulk IN (~1.42 s at 115200).
    UART_RX_BYTES = 16384,
    UART_EVENT_COUNT = 64,
};

static const char *const tag = "cdc_uart";
static QueueHandle_t events;
static bool ready;
static uint32_t nominal_baud;
static struct {
    uint64_t fifo_overflow;
    uint64_t buffer_full;
    uint64_t frame_error;
    uint64_t parity_error;
    uint64_t break_events;
    size_t rx_peak;
    UBaseType_t event_peak;
    bool sampled;
    bool overrun_active;
    bool overrun_pending;
} stats;

static bool rate_matches(uint32_t baud)
{
    uint32_t actual;
    if (uart_get_baudrate(TARGET_UART, &actual) != ESP_OK)
        return false;
    // Hardware clock dividers round. Keep the local error within 1%.
    uint32_t delta = actual > baud ? actual - baud : baud - actual;
    return delta <= baud / 100;
}

void usbip_uart_init(void)
{
#ifndef CONFIG_IDF_TARGET_ESP32S3
    ESP_LOGE(tag, "Physical CDC pin assignment requires ESP32-S3");
#else
    const uart_config_t config = {
        .baud_rate = DEFAULT_BAUD,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };
    esp_err_t status = uart_param_config(TARGET_UART, &config);
    if (status == ESP_OK && !rate_matches(DEFAULT_BAUD))
        status = ESP_FAIL;
    if (status == ESP_OK)
        status = uart_set_pin(TARGET_UART, TARGET_TX, TARGET_RX, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE);
    if (status == ESP_OK)
        status = gpio_set_pull_mode(TARGET_RX, GPIO_PULLUP_ONLY);
    if (status == ESP_OK)
        status = uart_driver_install(TARGET_UART, UART_RX_BYTES, 0, UART_EVENT_COUNT, &events, 0);
    if (status == ESP_OK) {
        status = uart_set_rx_full_threshold(TARGET_UART, 64);
        // ESP-IDF 6.1 omits frame errors from the driver's default interrupt mask.
        if (status == ESP_OK)
            status = uart_enable_intr_mask(TARGET_UART, UART_FRM_ERR_INT_ENA_M);
        if (status != ESP_OK) {
            uart_driver_delete(TARGET_UART);
            events = NULL;
        }
    }
    ready = status == ESP_OK;
    nominal_baud = ready ? DEFAULT_BAUD : 0;
    if (ready)
        ESP_LOGI(tag, "UART1 TX17 RX18 115200 8N1, flow control off, frame_error_irq=on");
    else
        ESP_LOGE(tag, "UART1 init failed: %s", esp_err_to_name(status));
#endif
}

bool usbip_uart_available(void)
{
    return ready;
}

uint32_t usbip_uart_baudrate(void)
{
    return nominal_baud;
}

static bool apply_rate(uint32_t baud)
{
    // Drop old-rate RX bytes at the boundary, keeping this session's error
    // counters and pending UART events. A repeated SET never comes here.
    return uart_set_baudrate(TARGET_UART, baud) == ESP_OK &&
           rate_matches(baud) && uart_flush_input(TARGET_UART) == ESP_OK;
}

bool usbip_uart_set_baudrate(uint32_t baud)
{
    if (!ready || !baud)
        return false;
    if (baud == nominal_baud)
        return true;
    if (!apply_rate(baud)) {
        // Even a failed driver call may have touched the divider. Block data
        // until a new SET succeeds if the previous rate cannot be verified.
        if (nominal_baud && !apply_rate(nominal_baud))
            nominal_baud = 0;
        ESP_LOGE(tag, "UART1 set %" PRIu32 " failed, verified baud=%" PRIu32, baud, nominal_baud);
        return false;
    }
    nominal_baud = baud;
    ESP_LOGI(tag, "UART1 baud=%" PRIu32 " 8N1", baud);
    return true;
}

bool usbip_uart_tx_idle(void)
{
    return uart_wait_tx_done(TARGET_UART, 0) == ESP_OK;
}

void usbip_uart_flush_rx(void)
{
    if (ready) {
        if (uart_flush_input(TARGET_UART) != ESP_OK)
            ESP_LOGE(tag, "UART1 input flush failed");
        xQueueReset(events);
    }
    memset(&stats, 0, sizeof(stats));
}

int usbip_uart_read(uint8_t *data, size_t capacity)
{
    int length = uart_read_bytes(TARGET_UART, data, capacity, 0);
    if (length > 0)
        stats.overrun_active = false;
    return length;
}

int usbip_uart_write(const uint8_t *data, size_t length)
{
    return uart_tx_chars(TARGET_UART, (const char *)data, length);
}

void usbip_uart_sample(void)
{
    if (!ready)
        return;
    stats.sampled = true;
    size_t bytes;
    if (uart_get_buffered_data_len(TARGET_UART, &bytes) == ESP_OK && bytes > stats.rx_peak)
        stats.rx_peak = bytes;
    UBaseType_t count = uxQueueMessagesWaiting(events);
    if (count > stats.event_peak)
        stats.event_peak = count;
    uart_event_t event;
    // Bound work per service even if the ISR produces more events while sampling.
    for (UBaseType_t i = 0; i < count && xQueueReceive(events, &event, 0) == pdTRUE; ++i) {
        switch (event.type) {
        case UART_FIFO_OVF:
            ++stats.fifo_overflow;
            // Coalesce repeated FIFO resets until the reader makes progress.
            // The full software ring alone is not evidence of lost bytes.
            if (!stats.overrun_active)
                stats.overrun_pending = true;
            stats.overrun_active = true;
            break;
        case UART_BUFFER_FULL:
            ++stats.buffer_full;
            break;
        case UART_FRAME_ERR:
            ++stats.frame_error;
            break;
        case UART_PARITY_ERR:
            ++stats.parity_error;
            break;
        case UART_BREAK:
            ++stats.break_events;
            break;
        default:
            break;
        }
    }
}

bool usbip_uart_take_overrun(void)
{
    bool pending = stats.overrun_pending;
    stats.overrun_pending = false;
    return pending;
}

void usbip_uart_report(uint32_t session, const char *reason, uint64_t accepted,
                       uint64_t tx_fifo, size_t dropped, uint64_t rejected, uint64_t rx_to_usb)
{
    // An open can close before the previous TX drains and stale RX is flushed.
    if (stats.sampled)
        usbip_uart_sample();
    const char *event_status = !stats.sampled ? "not_started" :
                               stats.event_peak >= UART_EVENT_COUNT ? "queue_full_seen" : "sampled";
    ESP_LOGI(tag, "session=%" PRIu32 " close=%s com_out=%" PRIu64 " uart_tx_fifo=%" PRIu64
             " tx_discard=%zu rejected_out=%" PRIu64 " com_in=%" PRIu64 " rx_peak=%zu"
             " fifo_overflow=%" PRIu64 " rx_full=%" PRIu64 " frame_error=%" PRIu64
             " event_peak=%u/%u parity_error=%" PRIu64 " break_events=%" PRIu64 " event_status=%s",
             session, reason, accepted, tx_fifo, dropped, rejected, rx_to_usb, stats.rx_peak,
             stats.fifo_overflow, stats.buffer_full, stats.frame_error,
             (unsigned)stats.event_peak, (unsigned)UART_EVENT_COUNT,
             stats.parity_error, stats.break_events, event_status);
#ifdef ESP_PLATFORM
    const uint32_t caps = MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT;
    ESP_LOGI(tag, "internal_heap free=%zu min=%zu largest=%zu",
             heap_caps_get_free_size(caps), heap_caps_get_minimum_free_size(caps),
             heap_caps_get_largest_free_block(caps));
#endif
}

#endif
