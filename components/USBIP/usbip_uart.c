#include "components/USBIP/usbip_uart.h"
#include "components/USBIP/usb_descriptor.h"

#if USB_NATIVE_CDC

#include <inttypes.h>
#include <string.h>
#include "driver/gpio.h"
#include "driver/uart.h"
#include "esp_log.h"
#include "main/wifi_configuration.h"

#if USE_UART_BRIDGE == 1
#error "The legacy TCP UART bridge and native CDC cannot both own UART1"
#endif

enum {
    TARGET_UART = UART_NUM_1,
    TARGET_TX = 17,
    TARGET_RX = 18,
    UART_RX_BYTES = 8192,
    UART_EVENT_COUNT = 64,
};

static const char *const tag = "cdc_uart";
static QueueHandle_t events;
static bool ready;
static struct {
    unsigned fifo_overflow;
    unsigned buffer_full;
    unsigned frame_error;
    size_t rx_peak;
    UBaseType_t event_peak;
} stats;

void usbip_uart_init(void)
{
#ifndef CONFIG_IDF_TARGET_ESP32S3
    ESP_LOGE(tag, "Physical CDC pin assignment requires ESP32-S3");
#else
    const uart_config_t config = {
        .baud_rate = 115200,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };
    esp_err_t status = uart_param_config(TARGET_UART, &config);
    if (status == ESP_OK)
        status = uart_set_pin(TARGET_UART, TARGET_TX, TARGET_RX, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE);
    if (status == ESP_OK)
        status = gpio_set_pull_mode(TARGET_RX, GPIO_PULLUP_ONLY);
    if (status == ESP_OK)
        status = uart_driver_install(TARGET_UART, UART_RX_BYTES, 0, UART_EVENT_COUNT, &events, 0);
    if (status == ESP_OK) {
        status = uart_set_rx_full_threshold(TARGET_UART, 64);
        if (status != ESP_OK) {
            uart_driver_delete(TARGET_UART);
            events = NULL;
        }
    }
    ready = status == ESP_OK;
    if (ready)
        ESP_LOGI(tag, "UART1 TX17 RX18 115200 8N1, flow control off");
    else
        ESP_LOGE(tag, "UART1 init failed: %s", esp_err_to_name(status));
#endif
}

bool usbip_uart_available(void)
{
    return ready;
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
    return uart_read_bytes(TARGET_UART, data, capacity, 0);
}

int usbip_uart_write(const uint8_t *data, size_t length)
{
    return uart_tx_chars(TARGET_UART, (const char *)data, length);
}

void usbip_uart_sample(void)
{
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
            break;
        case UART_BUFFER_FULL:
            ++stats.buffer_full;
            break;
        case UART_FRAME_ERR:
            ++stats.frame_error;
            break;
        default:
            break;
        }
    }
}

void usbip_uart_report(uint32_t session, const char *reason, size_t accepted,
                       size_t tx_fifo, size_t dropped, size_t rejected, size_t rx_to_usb)
{
    usbip_uart_sample();
    ESP_LOGI(tag, "session=%" PRIu32 " close=%s com_out=%zu uart_tx_fifo=%zu tx_discard=%zu"
             " rejected_out=%zu com_in=%zu rx_peak=%zu fifo_overflow=%u rx_full=%u"
             " frame_error=%u event_peak=%u/%u",
             session, reason, accepted, tx_fifo, dropped, rejected, rx_to_usb, stats.rx_peak,
             stats.fifo_overflow, stats.buffer_full, stats.frame_error,
             (unsigned)stats.event_peak, UART_EVENT_COUNT);
}

#endif
