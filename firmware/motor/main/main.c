/* ESP32 n°2 — contrôle temps réel des deux axes.
 *
 * Seule couche dépendante d'ESP-IDF : horloge, GPIO, UART, TMC2209.
 * Toute la logique (planification, référencement, protocole) est dans
 * core/, compilée et testée sur hôte.
 *
 * Boucle : 1 kHz (CONFIG_FREERTOS_HZ=1000).
 *   1. lecture non bloquante de l'UART, alimentation de l'analyseur ;
 *   2. exécution des commandes (acquittement + action) ;
 *   3. avance des axes (1 ms), supervision de liaison, trames différées ;
 *   4. impulsion STEP/DIR des pas générés ;
 *   5. lecture périodique de DRV_STATUS et de l'arrêt d'urgence physique.
 */
#include <stdbool.h>

#include "driver/gpio.h"
#include "driver/uart.h"
#include "esp_log.h"
#include "esp_rom_sys.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "board.h"
#include "motor_proto.h"
#include "tmc2209.h"
#include "tsp1.h"

static const char *TAG = "motor";

static motor_ctx_t s_ctx;
static tsp1_parser_t s_parser;
static uint8_t s_rx_byte[128];

static tmc2209_t s_tmc_ad;
static tmc2209_t s_tmc_dec;

static uint32_t s_now_ms;
static uint32_t s_last_driver_poll_ms;

/* ---------------------------------------------------------------------- */
/* GPIO                                                                    */
/* ---------------------------------------------------------------------- */

static bool sensor_active(int pin)
{
    int level = gpio_get_level((gpio_num_t)pin);
    return SENSOR_ACTIVE_LOW ? (level == 0) : (level != 0);
}

static void set_drivers_enabled(bool enabled)
{
    int level = enabled ? DRIVER_ENABLE_LEVEL : !DRIVER_ENABLE_LEVEL;
    gpio_set_level((gpio_num_t)AD_EN_PIN, level);
    gpio_set_level((gpio_num_t)DEC_EN_PIN, level);
}

static void board_gpio_init(void)
{
    gpio_config_t out_cfg = {
        .pin_bit_mask = (1ULL << AD_STEP_PIN) | (1ULL << AD_DIR_PIN) | (1ULL << AD_EN_PIN) |
                        (1ULL << DEC_STEP_PIN) | (1ULL << DEC_DIR_PIN) | (1ULL << DEC_EN_PIN) |
                        (1ULL << STATUS_LED_PIN),
        .mode = GPIO_MODE_OUTPUT,
        .pull_up_en = GPIO_PULLUP_DISABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE,
    };
    ESP_ERROR_CHECK(gpio_config(&out_cfg));

    /* GPIO 34/35/39 : entrées seules, sans pull-up interne (10 kΩ externes). */
    gpio_config_t in_cfg = {
        .pin_bit_mask = (1ULL << AD_HOME_PIN) | (1ULL << DEC_HOME_PIN) | (1ULL << ESTOP_PIN),
        .mode = GPIO_MODE_INPUT,
        .pull_up_en = GPIO_PULLUP_DISABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE,
    };
    ESP_ERROR_CHECK(gpio_config(&in_cfg));

    set_drivers_enabled(false);
}

/* ---------------------------------------------------------------------- */
/* UART                                                                    */
/* ---------------------------------------------------------------------- */

static void link_send(const uint8_t *buf, size_t len, void *user)
{
    (void)user;
    uart_write_bytes((uart_port_t)MOTOR_UART_PORT, (const char *)buf, len);
}

static void motor_uart_init(void)
{
    const uart_config_t cfg = {
        .baud_rate = MOTOR_UART_BAUD,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };
    ESP_ERROR_CHECK(uart_driver_install((uart_port_t)MOTOR_UART_PORT, MOTOR_UART_RX_BUF, 0, 0,
                                        NULL, 0));
    ESP_ERROR_CHECK(uart_param_config((uart_port_t)MOTOR_UART_PORT, &cfg));
    ESP_ERROR_CHECK(uart_set_pin((uart_port_t)MOTOR_UART_PORT, MOTOR_UART_TX_PIN,
                                 MOTOR_UART_RX_PIN, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE));
}

/* ---------------------------------------------------------------------- */
/* Drivers                                                                 */
/* ---------------------------------------------------------------------- */

static void tmc_init(void)
{
    tmc2209_init(&s_tmc_ad, (uart_port_t)MOTOR_UART_PORT, TMC_AD_ADDR);
    tmc2209_init(&s_tmc_dec, (uart_port_t)MOTOR_UART_PORT, TMC_DEC_ADDR);

    esp_err_t err = tmc2209_configure(&s_tmc_ad, TMC_RUN_CURRENT_MA, TMC_HOLD_CURRENT_MA,
                                      TMC_MICROSTEPS);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "TMC AD absent (erreur %d) : axes inutilisables", (int)err);
    }
    err = tmc2209_configure(&s_tmc_dec, TMC_RUN_CURRENT_MA, TMC_HOLD_CURRENT_MA, TMC_MICROSTEPS);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "TMC DEC absent (erreur %d)", (int)err);
    }
    set_drivers_enabled(true);
}

static void poll_drivers(void)
{
    tmc2209_status_t st;
    if (tmc2209_read_status(&s_tmc_ad, &st) == ESP_OK) {
        bool fault = st.ot || st.s2ga || st.s2gb || st.ola || st.olb;
        motor_proto_set_driver_fault(&s_ctx, TSP1_AXIS_AD, fault);
        if (fault) {
            ESP_LOGE(TAG, "défaut driver AD : OT=%d S2GA=%d S2GB=%d OLA=%d OLB=%d",
                     (int)st.ot, (int)st.s2ga, (int)st.s2gb, (int)st.ola, (int)st.olb);
        }
    }
    if (tmc2209_read_status(&s_tmc_dec, &st) == ESP_OK) {
        bool fault = st.ot || st.s2ga || st.s2gb || st.ola || st.olb;
        motor_proto_set_driver_fault(&s_ctx, TSP1_AXIS_DEC, fault);
        if (fault) {
            ESP_LOGE(TAG, "défaut driver DEC : OT=%d S2GA=%d S2GB=%d OLA=%d OLB=%d",
                     (int)st.ot, (int)st.s2ga, (int)st.s2gb, (int)st.ola, (int)st.olb);
        }
    }
}

/* ---------------------------------------------------------------------- */
/* Génération des pas                                                      */
/* ---------------------------------------------------------------------- */

static void emit_steps(int step_pin, int dir_pin, int dir_invert, int16_t steps)
{
    if (steps == 0) {
        return;
    }
    int level = (steps > 0) ? 1 : 0;
    if (dir_invert != 0) {
        level = !level;
    }
    gpio_set_level((gpio_num_t)dir_pin, level);

    int count = (steps > 0) ? steps : -steps;
    for (int i = 0; i < count; i++) {
        gpio_set_level((gpio_num_t)step_pin, 1);
        esp_rom_delay_us(STEP_PULSE_US);
        gpio_set_level((gpio_num_t)step_pin, 0);
        esp_rom_delay_us(STEP_PULSE_US);
    }
}

/* ---------------------------------------------------------------------- */
/* Tâche temps réel                                                        */
/* ---------------------------------------------------------------------- */

static void motor_task(void *arg)
{
    (void)arg;
    TickType_t last_wake = xTaskGetTickCount();

    for (;;) {
        /* 1. Octets disponibles (au plus 128 par tick à 115200 bauds). */
        int n = uart_read_bytes((uart_port_t)MOTOR_UART_PORT, s_rx_byte, sizeof s_rx_byte, 0);
        for (int i = 0; i < n; i++) {
            tsp1_frame_t frame;
            int r = tsp1_parser_feed(&s_parser, s_rx_byte[i], &frame);
            if (r == TSP1_PARSE_FRAME) {
                /* rx_ms = instant de réception : la trame est traitée dans la
                 * même milliseconde, donc le TTL ne peut expirer que si le
                 * CM4 a daté sa commande plus tôt que son émission. */
                motor_proto_handle(&s_ctx, &frame, s_now_ms, s_now_ms);
            } else if (r == TSP1_PARSE_CRC_ERROR) {
                ESP_LOGW(TAG, "trame CRC invalide");
            }
        }

        /* 2. Arrêt d'urgence physique, prioritaire sur toute commande. */
        motor_proto_set_estop_input(&s_ctx, sensor_active(ESTOP_PIN) ? 1 : 0);
        set_drivers_enabled(s_ctx.estop == 0);

        /* 3. Axes, supervision de liaison, trames différées. */
        motor_proto_tick(&s_ctx, s_now_ms, TICK_PERIOD_MS,
                         sensor_active(AD_HOME_PIN) ? 1 : 0,
                         sensor_active(DEC_HOME_PIN) ? 1 : 0);

        /* 4. Impulsions moteur. */
        emit_steps(AD_STEP_PIN, AD_DIR_PIN, DIR_INVERT_AD, s_ctx.steps_ad);
        emit_steps(DEC_STEP_PIN, DEC_DIR_PIN, DIR_INVERT_DEC, s_ctx.steps_dec);

        /* 5. Diagnostic des drivers. */
        if (s_now_ms - s_last_driver_poll_ms >= DRIVER_POLL_MS) {
            s_last_driver_poll_ms = s_now_ms;
            poll_drivers();
        }
        gpio_set_level((gpio_num_t)STATUS_LED_PIN, (s_ctx.estop == 0) ? 1 : 0);

        s_now_ms += TICK_PERIOD_MS;
        vTaskDelayUntil(&last_wake, pdMS_TO_TICKS(TICK_PERIOD_MS));
    }
}

void app_main(void)
{
    board_gpio_init();
    motor_uart_init();
    tsp1_parser_init(&s_parser);
    motor_proto_init(&s_ctx, link_send, NULL);

    s_tmc_ad.present = false;
    s_tmc_dec.present = false;
    tmc_init();

    axis_set_limits(&s_ctx.ad, AD_LIMIT_MIN, AD_LIMIT_MAX);
    axis_set_limits(&s_ctx.dec, DEC_LIMIT_MIN, DEC_LIMIT_MAX);
    s_ctx.ad.home_offset = HOME_OFFSET_AD;
    s_ctx.dec.home_offset = HOME_OFFSET_DEC;
    s_ctx.ad.home_max_travel = HOME_MAX_TRAVEL;
    s_ctx.dec.home_max_travel = HOME_MAX_TRAVEL;
    s_ctx.ad.home_timeout_ms = HOME_TIMEOUT_MS;
    s_ctx.dec.home_timeout_ms = HOME_TIMEOUT_MS;
    s_ctx.vbus_mv = VBUS_MV_NOMINAL;
    s_ctx.fw_major = MOTOR_FW_MAJOR;
    s_ctx.fw_minor = MOTOR_FW_MINOR;
    s_ctx.fw_patch = MOTOR_FW_PATCH;

    ESP_LOGI(TAG, "contrôleur moteur v%d.%d.%d, protocole %d, %d µpas/deg",
             MOTOR_FW_MAJOR, MOTOR_FW_MINOR, MOTOR_FW_PATCH, MOTOR_PROTO_VER, STEPS_PER_DEG);

    xTaskCreate(motor_task, "motor", TICK_TASK_STACK, NULL, TICK_TASK_PRIORITY, NULL);
}
