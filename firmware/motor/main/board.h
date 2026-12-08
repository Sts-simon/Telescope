/* Carte ESP32 n°2 — cartographie et constantes.
 *
 * Ces valeurs doivent rester identiques aux constantes du CM4
 * (cm4/telescope/config.py) : elles définissent le repère mécanique commun
 * (docs/protocole-uart.md §6).
 */
#ifndef BOARD_H
#define BOARD_H

/* --- Version ------------------------------------------------------------ */
#define MOTOR_FW_MAJOR 1
#define MOTOR_FW_MINOR 0
#define MOTOR_FW_PATCH 0
#define MOTOR_PROTO_VER 1

/* --- Liaison CM4 -------------------------------------------------------- */
#define MOTOR_UART_PORT 1
#define MOTOR_UART_BAUD 115200
#define MOTOR_UART_TX_PIN 25
#define MOTOR_UART_RX_PIN 26
#define MOTOR_UART_RX_BUF 2048

/* --- Tambours moteurs --------------------------------------------------- */
/* AD : STEP 32 / DIR 33 / EN 27 ; DEC : STEP 14 / DIR 12 / EN 13. */
#define AD_STEP_PIN 32
#define AD_DIR_PIN 33
#define AD_EN_PIN 27
#define DEC_STEP_PIN 14
#define DEC_DIR_PIN 12
#define DEC_EN_PIN 13
#define DIR_INVERT_AD 0 /* 1 si le câblage inverse le sens */
#define DIR_INVERT_DEC 0
#define STEP_PULSE_US 3
#define DRIVER_ENABLE_LEVEL 0 /* TMC2209 : EN actif bas */

/* --- TMC2209 (UART unique, adresses MS1/MS2) --------------------------- */
#define TMC_AD_ADDR 0
#define TMC_DEC_ADDR 1
#define TMC_R_SENSE_MOHM 110
#define TMC_RUN_CURRENT_MA 900
#define TMC_HOLD_CURRENT_MA 450
#define TMC_MICROSTEPS 16

/* --- Capteurs ----------------------------------------------------------- */
/* GPIO 34-39 : entrées seules, sans pull-up interne (10 kΩ externes
 * obligatoires). Contact vers GND => actif à l'état bas. */
#define AD_HOME_PIN 34
#define DEC_HOME_PIN 35
#define ESTOP_PIN 39
#define SENSOR_ACTIVE_LOW 1
#define ESTOP_ACTIVE_LOW 1

#define STATUS_LED_PIN 2

/* --- Mécanique ---------------------------------------------------------- */
#define STEPS_PER_DEG 1600 /* 200 pas × 16 µpas × 180 / 360 */
#define AD_LIMIT_MIN (-180 * STEPS_PER_DEG)
#define AD_LIMIT_MAX (180 * STEPS_PER_DEG)
#define DEC_LIMIT_MIN (-95 * STEPS_PER_DEG)
#define DEC_LIMIT_MAX (95 * STEPS_PER_DEG)
#define HOME_OFFSET_AD 0
#define HOME_OFFSET_DEC 0
#define HOME_RATE_SEARCH 400
#define HOME_RATE_BACKOFF 100
#define HOME_MAX_TRAVEL 40000
#define HOME_TIMEOUT_MS 180000

/* --- Cadence ------------------------------------------------------------ */
#define TICK_PERIOD_MS 1
#define TICK_TASK_STACK 4096
#define TICK_TASK_PRIORITY 10
#define DRIVER_POLL_MS 200 /* lecture DRV_STATUS */
#define VBUS_MV_NOMINAL 12000

#endif /* BOARD_H */
