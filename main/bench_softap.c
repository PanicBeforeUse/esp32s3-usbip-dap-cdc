#include <stdatomic.h>
#include <string.h>

#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "main/wifi_configuration.h"
#include "main/wifi_handle.h"
#include "main/tcp_server.h"

// The event task never reads or closes a socket. A rapid re-association
// must not erase the disconnect before the server task observes it.
static atomic_uint disconnects;

static void station_left(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    atomic_fetch_add_explicit(&disconnects, 1, memory_order_relaxed);
}

unsigned wifi_disconnect_count(void)
{
    return atomic_load_explicit(&disconnects, memory_order_relaxed);
}

void wifi_init(void)
{
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_t *netif = esp_netif_create_default_wifi_ap();
    if (netif == NULL) {
        ESP_ERROR_CHECK(ESP_ERR_NO_MEM);
    }

    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_AP));

    wifi_config_t wifi = { 0 };
    size_t ssid_length = strlen(wifi_list[0].ssid);
    size_t password_length = strlen(wifi_list[0].password);
    if (ssid_length == 0 || ssid_length > sizeof(wifi.ap.ssid) ||
        password_length < 8 || password_length >= sizeof(wifi.ap.password)) {
        ESP_ERROR_CHECK(ESP_ERR_INVALID_ARG);
    }
    memcpy(wifi.ap.ssid, wifi_list[0].ssid, ssid_length);
    memcpy(wifi.ap.password, wifi_list[0].password, password_length);
    wifi.ap.ssid_len = (uint8_t)ssid_length;
    wifi.ap.channel = 1;
    wifi.ap.max_connection = 1;
    wifi.ap.authmode = WIFI_AUTH_WPA2_PSK;
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_AP, &wifi));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_AP_STADISCONNECTED,
                                               station_left, NULL));
    ESP_ERROR_CHECK(esp_wifi_start());

    esp_netif_ip_info_t ip = { 0 };
    ESP_ERROR_CHECK(esp_netif_get_ip_info(netif, &ip));
    ESP_LOGI("bench_wifi", "2.4 GHz AP %.*s channel %u, IP " IPSTR,
             (int)ssid_length, (const char *)wifi.ap.ssid,
             (unsigned)wifi.ap.channel, IP2STR(&ip.ip));
}
