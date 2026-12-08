/* main.c — ESP32 n°1 : point d'accès Wi-Fi, interface web et relais UART.
 *
 * Ce fichier ne contient que la glue ESP-IDF : Wi-Fi, serveur HTTP, UART et
 * tâche de liaison. Toute la logique du protocole est dans core/webnode.c,
 * testée sur hôte (firmware/web/host/test_webnode.c).
 *
 * Câblage (ESP32 DevKit, UART2) :
 *   GPIO17 (TX) ──> RX du CM4 (UART dédié, /dev/ttyAMA*)
 *   GPIO16 (RX) <── TX du CM4
 *   GND commun obligatoire. 921600 bauds, 8N1, pas de contrôle de flux.
 *   UART0 reste la console de développement (115200).
 *
 * Mémoire statique : webnode_t ≈ 70 Kio (tampon de réponse 64 Kio) + une
 * trame TSP1 (1 Kio) sur la pile de la tâche de liaison (4 Kio).
 */
#include <stdio.h>
#include <string.h>

#include "esp_err.h"
#include "esp_event.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "nvs_flash.h"

#include "driver/uart.h"

#include "tsp1.h"
#include "webnode.h"

/* ------------------------------------------------------------------ */
/* Configuration                                                       */
/* ------------------------------------------------------------------ */

#ifndef CONFIG_WEB_NODE_AP_SSID
#define CONFIG_WEB_NODE_AP_SSID "Telescope"
#endif
#ifndef CONFIG_WEB_NODE_AP_PASSWORD
#define CONFIG_WEB_NODE_AP_PASSWORD "telescope1234"
#endif
#ifndef CONFIG_WEB_NODE_UART_TX_GPIO
#define CONFIG_WEB_NODE_UART_TX_GPIO 17
#endif
#ifndef CONFIG_WEB_NODE_UART_RX_GPIO
#define CONFIG_WEB_NODE_UART_RX_GPIO 16
#endif

#define FW_MAJ 1
#define FW_MIN 0
#define FW_PATCH 0

#define UART_PORT UART_NUM_2
#define UART_BAUD 921600
#define UART_BUF_SIZE 4096
#define PIN_TX CONFIG_WEB_NODE_UART_TX_GPIO
#define PIN_RX CONFIG_WEB_NODE_UART_RX_GPIO

#define LINK_TASK_STACK 4096
#define LINK_TASK_PRIO 12
#define HELLO_PERIOD_MS 2000u
#define PING_PERIOD_MS 5000u
#define HTTP_WAIT_MS 6000u

static const char *TAG = "web_node";

/* Ressources internes du composant (fichiers embarqués par EMBED_FILES). */
extern const char index_html_start[] asm("_binary_index_html_start");
extern const char app_js_start[] asm("_binary_app_js_start");
extern const char style_css_start[] asm("_binary_style_css_start");

static webnode_t s_node;               /* ≈ 70 Kio statiques */
static SemaphoreHandle_t s_lock;       /* protège s_node */
static SemaphoreHandle_t s_gate;       /* une seule requête relayée à la fois */

static uint32_t now_ms(void)
{
    return (uint32_t)(esp_timer_get_time() / 1000);
}

/* ------------------------------------------------------------------ */
/* UART et tâche de liaison                                            */
/* ------------------------------------------------------------------ */

static void uart_init(void)
{
    const uart_config_t cfg = {
        .baud_rate = UART_BAUD,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };

    ESP_ERROR_CHECK(uart_driver_install(UART_PORT, UART_BUF_SIZE, UART_BUF_SIZE,
                                        0, NULL, 0));
    ESP_ERROR_CHECK(uart_param_config(UART_PORT, &cfg));
    ESP_ERROR_CHECK(uart_set_pin(UART_PORT, PIN_TX, PIN_RX, UART_PIN_NO_CHANGE,
                                 UART_PIN_NO_CHANGE));
    ESP_LOGI(TAG, "UART2 : TX=GPIO%d RX=GPIO%d, %d bauds", PIN_TX, PIN_RX,
             UART_BAUD);
}

static void link_task(void *arg)
{
    static tsp1_frame_t frame;
    tsp1_parser_t parser;
    uint8_t rx[256];
    uint8_t tx[TSP1_MAX_FRAME];
    uint32_t last_hello = 0;
    uint32_t last_ping = 0;
    int was_up = 1;

    (void)arg;
    tsp1_parser_init(&parser);

    for (;;) {
        uint32_t now = now_ms();
        int n = uart_read_bytes(UART_PORT, rx, sizeof(rx), pdMS_TO_TICKS(20));

        if (n > 0) {
            xSemaphoreTake(s_lock, portMAX_DELAY);
            for (int i = 0; i < n; i++) {
                int r = tsp1_parser_feed(&parser, rx[i], &frame);

                if (r == TSP1_PARSE_FRAME) {
                    webnode_on_frame(&s_node, &frame, now);
                } else if (r == TSP1_PARSE_CRC_ERROR) {
                    webnode_on_parse_error(&s_node, TSP1_ERR_CRC, now);
                } else if (r == TSP1_PARSE_LEN_ERROR) {
                    webnode_on_parse_error(&s_node, TSP1_ERR_BAD_LEN, now);
                }
            }
            xSemaphoreGive(s_lock);
        }

        xSemaphoreTake(s_lock, portMAX_DELAY);
        webnode_tick(&s_node, now);

        if (!s_node.hello_acked) {
            if ((uint32_t)(now - last_hello) >= HELLO_PERIOD_MS) {
                webnode_send_hello(&s_node, FW_MAJ, FW_MIN, FW_PATCH);
                last_hello = now;
            }
        } else if ((uint32_t)(now - last_ping) >= PING_PERIOD_MS) {
            webnode_ping(&s_node);
            last_ping = now;
        }

        for (;;) {
            int len = webnode_next_tx(&s_node, tx, sizeof(tx), now);

            if (len <= 0) {
                break;
            }
            uart_write_bytes(UART_PORT, (const char *)tx, (size_t)len);
        }

        if (was_up && !webnode_link_up(&s_node, now)) {
            ESP_LOGW(TAG, "liaison CM4 perdue");
            was_up = 0;
        } else if (!was_up && webnode_link_up(&s_node, now)) {
            ESP_LOGI(TAG, "liaison CM4 retablie");
            was_up = 1;
            s_node.hello_acked = 0;  /* on redemande l'identification */
            last_hello = 0;
        }
        xSemaphoreGive(s_lock);
    }
}

/* ------------------------------------------------------------------ */
/* Interface web statique                                              */
/* ------------------------------------------------------------------ */

static esp_err_t asset_handler(httpd_req_t *req, const char *data,
                               const char *type, const char *cache)
{
    httpd_resp_set_type(req, type);
    httpd_resp_set_hdr(req, "Cache-Control", cache);
    return httpd_resp_send(req, data, HTTPD_RESP_USE_STRLEN);
}

static esp_err_t index_handler(httpd_req_t *req)
{
    return asset_handler(req, index_html_start, "text/html; charset=utf-8",
                         "no-store");
}

static esp_err_t app_js_handler(httpd_req_t *req)
{
    return asset_handler(req, app_js_start, "application/javascript; charset=utf-8",
                         "max-age=300");
}

static esp_err_t style_css_handler(httpd_req_t *req)
{
    return asset_handler(req, style_css_start, "text/css; charset=utf-8",
                         "max-age=300");
}

static esp_err_t favicon_handler(httpd_req_t *req)
{
    httpd_resp_set_status(req, "204 No Content");
    return httpd_resp_send(req, NULL, 0);
}

/* ------------------------------------------------------------------ */
/* Relais de l'API                                                     */
/* ------------------------------------------------------------------ */

static const char *reason_phrase(uint16_t code)
{
    switch (code) {
    case 200: return "OK";
    case 201: return "Created";
    case 202: return "Accepted";
    case 204: return "No Content";
    case 400: return "Bad Request";
    case 401: return "Unauthorized";
    case 403: return "Forbidden";
    case 404: return "Not Found";
    case 405: return "Method Not Allowed";
    case 409: return "Conflict";
    case 413: return "Payload Too Large";
    case 414: return "URI Too Long";
    case 422: return "Unprocessable Entity";
    case 429: return "Too Many Requests";
    case 500: return "Internal Server Error";
    case 502: return "Bad Gateway";
    case 503: return "Service Unavailable";
    case 504: return "Gateway Timeout";
    default: return "Erreur";
    }
}

static esp_err_t json_error(httpd_req_t *req, const char *status,
                            const char *code, const char *message)
{
    char body[192];

    snprintf(body, sizeof(body),
             "{\"ok\":false,\"error\":{\"code\":\"%s\",\"message\":\"%s\"}}",
             code, message);
    httpd_resp_set_status(req, status);
    httpd_resp_set_type(req, "application/json");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    return httpd_resp_send(req, body, HTTPD_RESP_USE_STRLEN);
}

/* Construit « /api/chemin?query » à partir de la requête HTTP. */
static esp_err_t build_target(httpd_req_t *req, char *out, size_t out_len)
{
    size_t uri_len = strlen(req->uri);
    size_t base_len = 0;
    char query[192];

    while (base_len < uri_len && req->uri[base_len] != '?') {
        base_len++;
    }
    if (base_len == 0 || base_len >= out_len) {
        return ESP_ERR_INVALID_SIZE;
    }
    memcpy(out, req->uri, base_len);
    out[base_len] = '\0';

    if (httpd_req_get_url_query_str(req, query, sizeof(query)) == ESP_OK) {
        if (base_len + 1u + strlen(query) >= out_len) {
            return ESP_ERR_INVALID_SIZE;
        }
        out[base_len] = '?';
        memcpy(&out[base_len + 1u], query, strlen(query) + 1u);
    }
    return ESP_OK;
}

static esp_err_t relay_request(httpd_req_t *req, uint8_t method)
{
    static uint8_t body[WEBNODE_BODY_MAX];
    char target[WEBNODE_PATH_MAX];
    uint16_t body_len = 0;
    uint32_t now;
    webnode_status_t st;
    const uint8_t *res = NULL;
    uint16_t status = 0;
    uint32_t len = 0;
    uint32_t deadline;
    int timeouts = 0;
    char status_line[32];

    if (build_target(req, target, sizeof(target)) != ESP_OK) {
        return json_error(req, "414 URI Too Long", "BAD_REQUEST",
                          "Chemin de requete trop long.");
    }

    /* Corps JSON, borné par la charge utile d'une trame TSP1. */
    if (req->content_len > WEBNODE_BODY_MAX) {
        return json_error(req, "413 Payload Too Large", "BAD_REQUEST",
                          "Corps de requete trop volumineux.");
    }
    while (body_len < req->content_len) {
        int r = httpd_req_recv(req, (char *)body + body_len,
                               req->content_len - body_len);

        if (r == HTTPD_SOCK_ERR_TIMEOUT) {
            /* Client lent : trois attentes maximum (10 s chacune). */
            if (++timeouts > 3) {
                return json_error(req, "408 Request Timeout", "BAD_REQUEST",
                                  "Corps de requete incomplet.");
            }
            continue;
        }
        if (r <= 0) {
            return json_error(req, "400 Bad Request", "BAD_REQUEST",
                              "Corps de requete illisible.");
        }
        body_len = (uint16_t)(body_len + (uint16_t)r);
    }

    now = now_ms();
    if (!webnode_link_up(&s_node, now)) {
        return json_error(req, "503 Service Unavailable", "LINK",
                          "Calculateur injoignable (liaison UART).");
    }

    /* Une seule requête relayée à la fois : la liaison est en stop-and-wait. */
    if (xSemaphoreTake(s_gate, pdMS_TO_TICKS(HTTP_WAIT_MS)) != pdTRUE) {
        return json_error(req, "503 Service Unavailable", "BUSY",
                          "Calculateur occupe.");
    }

    if (xSemaphoreTake(s_lock, pdMS_TO_TICKS(100)) != pdTRUE) {
        xSemaphoreGive(s_gate);
        return json_error(req, "503 Service Unavailable", "BUSY",
                          "Etat interne indisponible.");
    }
    st = webnode_submit(&s_node, method, target, body, body_len, now);
    xSemaphoreGive(s_lock);

    if (st == WEBNODE_ERR_FULL) {
        xSemaphoreGive(s_gate);
        return json_error(req, "503 Service Unavailable", "BUSY",
                          "File de requetes pleine.");
    }
    if (st == WEBNODE_ERR_TOO_LONG) {
        xSemaphoreGive(s_gate);
        return json_error(req, "414 URI Too Long", "BAD_REQUEST",
                          "Requete trop longue pour la liaison UART.");
    }
    if (st != WEBNODE_OK) {
        xSemaphoreGive(s_gate);
        return json_error(req, "400 Bad Request", "BAD_REQUEST",
                          "Requete invalide.");
    }

    deadline = now_ms() + HTTP_WAIT_MS;
    for (;;) {
        uint32_t t = now_ms();

        if (xSemaphoreTake(s_lock, pdMS_TO_TICKS(50)) == pdTRUE) {
            webnode_tick(&s_node, t);
            res = webnode_result(&s_node, &status, &len);
            xSemaphoreGive(s_lock);
            if (res != NULL) {
                break;
            }
        }
        if ((int32_t)(t - deadline) >= 0) {
            break;
        }
        vTaskDelay(pdMS_TO_TICKS(5));
    }

    if (res == NULL) {
        xSemaphoreGive(s_gate);
        return json_error(req, "504 Gateway Timeout", "LINK",
                          "Pas de reponse du calculateur.");
    }

    /* Le tampon de réponse reste stable tant que result_done n'est pas
     * appelé : il n'est donc pas nécessaire de le copier. */
    snprintf(status_line, sizeof(status_line), "%u %s", (unsigned)status,
             reason_phrase(status));
    httpd_resp_set_status(req, status_line);
    httpd_resp_set_type(req, "application/json");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    httpd_resp_send_chunk(req, (const char *)res, (ssize_t)len);
    httpd_resp_send_chunk(req, NULL, 0);

    if (xSemaphoreTake(s_lock, pdMS_TO_TICKS(100)) == pdTRUE) {
        webnode_result_done(&s_node);
        xSemaphoreGive(s_lock);
    }
    xSemaphoreGive(s_gate);
    return ESP_OK;
}

static esp_err_t api_get_handler(httpd_req_t *req)
{
    return relay_request(req, WEBNODE_METHOD_GET);
}

static esp_err_t api_post_handler(httpd_req_t *req)
{
    return relay_request(req, WEBNODE_METHOD_POST);
}

static esp_err_t not_found_handler(httpd_req_t *req)
{
    return json_error(req, "404 Not Found", "NOT_FOUND",
                      "Ressource inconnue.");
}

/* ------------------------------------------------------------------ */
/* Serveur HTTP                                                        */
/* ------------------------------------------------------------------ */

static void start_httpd(void)
{
    httpd_config_t config = HTTPD_DEFAULT_CONFIG();
    static httpd_handle_t server = NULL;
    const httpd_uri_t routes[] = {
        {.uri = "/", .method = HTTP_GET, .handler = index_handler},
        {.uri = "/index.html", .method = HTTP_GET, .handler = index_handler},
        {.uri = "/app.js", .method = HTTP_GET, .handler = app_js_handler},
        {.uri = "/style.css", .method = HTTP_GET, .handler = style_css_handler},
        {.uri = "/favicon.ico", .method = HTTP_GET, .handler = favicon_handler},
        {.uri = "/api/?*", .method = HTTP_GET, .handler = api_get_handler},
        {.uri = "/api/?*", .method = HTTP_POST, .handler = api_post_handler},
        {.uri = "/*", .method = HTTP_GET, .handler = not_found_handler},
    };

    config.server_port = 80;
    config.max_uri_handlers = (uint16_t)(sizeof(routes) / sizeof(routes[0]));
    config.uri_match_fn = httpd_uri_match_wildcard;
    config.lru_purge_enable = true;
    config.recv_wait_timeout = 10;
    config.send_wait_timeout = 20;
    config.stack_size = 8192;

    ESP_ERROR_CHECK(httpd_start(&server, &config));
    for (size_t i = 0; i < sizeof(routes) / sizeof(routes[0]); i++) {
        ESP_ERROR_CHECK(httpd_register_uri_handler(server, &routes[i]));
    }
    ESP_LOGI(TAG, "interface web sur http://192.168.4.1/");
}

/* ------------------------------------------------------------------ */
/* Wi-Fi                                                               */
/* ------------------------------------------------------------------ */

static void wifi_init_softap(void)
{
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    wifi_config_t wifi_config = {0};
    esp_err_t err = nvs_flash_init();
    size_t pass_len = strlen(CONFIG_WEB_NODE_AP_PASSWORD);

    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);

    if (pass_len < 8u) {
        ESP_LOGE(TAG, "mot de passe WPA2 trop court (8 caracteres minimum)");
        ESP_ERROR_CHECK(ESP_ERR_INVALID_ARG);
    }

    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_ap();

    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    snprintf((char *)wifi_config.ap.ssid, sizeof(wifi_config.ap.ssid), "%s",
             CONFIG_WEB_NODE_AP_SSID);
    snprintf((char *)wifi_config.ap.password, sizeof(wifi_config.ap.password),
             "%s", CONFIG_WEB_NODE_AP_PASSWORD);
    wifi_config.ap.ssid_len = (uint8_t)strlen((const char *)wifi_config.ap.ssid);
    wifi_config.ap.channel = 6;
    wifi_config.ap.max_connection = 4;
    wifi_config.ap.authmode = WIFI_AUTH_WPA2_PSK;
    wifi_config.ap.pmf_cfg.required = false;

    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_AP));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_AP, &wifi_config));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_LOGI(TAG, "point d'acces \"%s\" demarre", CONFIG_WEB_NODE_AP_SSID);
}

/* ------------------------------------------------------------------ */

void app_main(void)
{
    ESP_LOGI(TAG, "demarrage du noeud web (firmware %d.%d.%d)", FW_MAJ, FW_MIN,
             FW_PATCH);

    s_lock = xSemaphoreCreateMutex();
    s_gate = xSemaphoreCreateMutex();
    configASSERT(s_lock != NULL && s_gate != NULL);

    webnode_init(&s_node, now_ms());
    uart_init();
    wifi_init_softap();
    start_httpd();

    xTaskCreate(link_task, "uart_link", LINK_TASK_STACK, NULL, LINK_TASK_PRIO,
                NULL);
}
