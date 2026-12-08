/* Accès UART aux TMC2209 (mode PDN_UART, adressage MS1/MS2).
 *
 * Une seule paire TX/RX partagée par les deux drivers : chaque trame porte
 * l'adresse du driver (0 ou 1). Les réponses sont lues après un court délai,
 * en ignorant l'écho des octets émis (TX et RX sont réunis par 1 kΩ).
 */
#ifndef TMC2209_H
#define TMC2209_H

#include <stdbool.h>
#include <stdint.h>

#include "driver/uart.h"
#include "esp_err.h"

#define TMC2209_REG_GCONF 0x00
#define TMC2209_REG_IHOLD_IRUN 0x10
#define TMC2209_REG_TPOWERDOWN 0x11
#define TMC2209_REG_TPWMTHRS 0x13
#define TMC2209_REG_CHOPCONF 0x6C
#define TMC2209_REG_DRV_STATUS 0x6F
#define TMC2209_REG_SG_RESULT 0x41
#define TMC2209_REG_TSTEP 0x6D

typedef struct {
    uart_port_t uart;
    uint8_t addr;
    bool present;
} tmc2209_t;

typedef struct {
    uint32_t drv_status;
    bool otpw; /* surchauffe imminente */
    bool ot;   /* surchauffe coupure */
    bool s2ga; /* court-circuit phase A bas */
    bool s2gb; /* court-circuit phase B bas */
    bool ola;  /* circuit ouvert A */
    bool olb;  /* circuit ouvert B */
    bool stst; /* moteur à l'arrêt (pas de courant de charge) */
} tmc2209_status_t;

uint8_t tmc2209_crc8(const uint8_t *data, uint8_t len);

void tmc2209_init(tmc2209_t *dev, uart_port_t uart, uint8_t addr);
esp_err_t tmc2209_write(tmc2209_t *dev, uint8_t reg, uint32_t value);
esp_err_t tmc2209_read(tmc2209_t *dev, uint8_t reg, uint32_t *value);

/* Configure les courants, le micro-pas et le mode de découpe. */
esp_err_t tmc2209_configure(tmc2209_t *dev, uint16_t run_ma, uint16_t hold_ma,
                            uint8_t microsteps);

esp_err_t tmc2209_read_status(tmc2209_t *dev, tmc2209_status_t *st);

/* Courant RMS → champ CS (0..31), formule du datasheet (Rsense = 0,11 Ω). */
uint8_t tmc2209_current_scale(uint16_t rms_ma, uint16_t r_sense_mohm);

#endif /* TMC2209_H */
