#include "tmc2209.h"

#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#define TMC_SYNC 0x05u
#define TMC_WRITE 0x80u
#define TMC_REPLY_BYTES 8u
#define TMC_READ_TIMEOUT_MS 5

uint8_t tmc2209_crc8(const uint8_t *data, uint8_t len)
{
    uint8_t crc = 0;
    for (uint8_t i = 0; i < len; i++) {
        uint8_t b = data[i];
        for (int bit = 0; bit < 8; bit++) {
            if (((crc >> 7) ^ (b & 0x01u)) != 0u) {
                crc = (uint8_t)((crc << 1) ^ 0x07u);
            } else {
                crc = (uint8_t)(crc << 1);
            }
            b = (uint8_t)(b >> 1);
        }
    }
    return crc;
}

void tmc2209_init(tmc2209_t *dev, uart_port_t uart, uint8_t addr)
{
    dev->uart = uart;
    dev->addr = addr;
    dev->present = false;
}

esp_err_t tmc2209_write(tmc2209_t *dev, uint8_t reg, uint32_t value)
{
    uint8_t msg[8];
    msg[0] = TMC_SYNC;
    msg[1] = dev->addr;
    msg[2] = (uint8_t)(reg | TMC_WRITE);
    msg[3] = (uint8_t)(value >> 24);
    msg[4] = (uint8_t)(value >> 16);
    msg[5] = (uint8_t)(value >> 8);
    msg[6] = (uint8_t)value;
    msg[7] = tmc2209_crc8(msg, 7);

    int written = uart_write_bytes(dev->uart, (const char *)msg, sizeof msg);
    if (written != (int)sizeof msg) {
        return ESP_FAIL;
    }
    return uart_wait_tx_done(dev->uart, pdMS_TO_TICKS(TMC_READ_TIMEOUT_MS));
}

esp_err_t tmc2209_read(tmc2209_t *dev, uint8_t reg, uint32_t *value)
{
    uint8_t req[4];
    req[0] = TMC_SYNC;
    req[1] = dev->addr;
    req[2] = reg;
    req[3] = tmc2209_crc8(req, 3);

    if (uart_write_bytes(dev->uart, (const char *)req, sizeof req) != (int)sizeof req) {
        return ESP_FAIL;
    }
    if (uart_wait_tx_done(dev->uart, pdMS_TO_TICKS(TMC_READ_TIMEOUT_MS)) != ESP_OK) {
        return ESP_FAIL;
    }

    /* TX et RX sont réunis : les 4 octets de requête reviennent en écho.
     * On lit donc jusqu'à 12 octets et on garde les 8 derniers. */
    uint8_t buf[12];
    int got = 0;
    TickType_t deadline = xTaskGetTickCount() + pdMS_TO_TICKS(TMC_READ_TIMEOUT_MS);
    while (got < (int)sizeof buf && xTaskGetTickCount() < deadline) {
        int n = uart_read_bytes(dev->uart, &buf[got], (uint32_t)(sizeof buf - (size_t)got),
                                pdMS_TO_TICKS(1));
        if (n > 0) {
            got += n;
        }
    }
    if (got < (int)TMC_REPLY_BYTES) {
        return ESP_ERR_TIMEOUT;
    }

    const uint8_t *rep = &buf[got - TMC_REPLY_BYTES];
    if (rep[0] != TMC_SYNC || tmc2209_crc8(rep, 7) != rep[7]) {
        return ESP_ERR_INVALID_CRC;
    }
    *value = ((uint32_t)rep[3] << 24) | ((uint32_t)rep[4] << 16) |
             ((uint32_t)rep[5] << 8) | (uint32_t)rep[6];
    dev->present = true;
    return ESP_OK;
}

uint8_t tmc2209_current_scale(uint16_t rms_ma, uint16_t r_sense_mohm)
{
    /* CS+1 = I_rms · 32 · √2 · (Rsense + 20 mΩ) / V_fs, V_fs = 0,325 V.
     * Avec Rsense = 110 mΩ : CS+1 = I_rms(mA) × 18,11 / 1000. */
    uint32_t num = (uint32_t)rms_ma * 1811u * (uint32_t)(r_sense_mohm + 20u);
    uint32_t den = 100000u * 130u;
    uint32_t cs = num / den;
    if (cs == 0u) {
        return 0;
    }
    cs -= 1u;
    if (cs > 31u) {
        cs = 31u;
    }
    return (uint8_t)cs;
}

esp_err_t tmc2209_configure(tmc2209_t *dev, uint16_t run_ma, uint16_t hold_ma,
                            uint8_t microsteps)
{
    uint8_t mres;
    switch (microsteps) {
    case 8:
        mres = 5;
        break;
    case 16:
        mres = 4;
        break;
    case 32:
        mres = 3;
        break;
    case 64:
        mres = 2;
        break;
    default:
        mres = 4;
        break;
    }

    uint8_t irun = tmc2209_current_scale(run_ma, 110);
    uint8_t ihold = tmc2209_current_scale(hold_ma, 110);

    /* pdn_disable = 1 (UART seul), mstep_reg_select = 1 (MRES du registre),
     * multistep_filt = 1 (filtrage des STEP). */
    esp_err_t err = tmc2209_write(dev, TMC2209_REG_GCONF, 0x000001C0u);
    if (err != ESP_OK) {
        return err;
    }

    /* IHOLD 4:0, IRUN 12:8, IHOLDDELAY 19:16 = 8 (0,8 s). */
    uint32_t ihold_irun = (uint32_t)ihold | ((uint32_t)irun << 8) | (8u << 16);
    err = tmc2209_write(dev, TMC2209_REG_IHOLD_IRUN, ihold_irun);
    if (err != ESP_OK) {
        return err;
    }

    /* Réduction du courant après 10 × 2^8 / f_pwm ≈ 0,3 s d'immobilité. */
    err = tmc2209_write(dev, TMC2209_REG_TPOWERDOWN, 10u);
    if (err != ESP_OK) {
        return err;
    }

    /* CHOPCONF : TOFF=5, HSTRT=4, HEND=1, TBL=2, MRES, intpol=1.
     * SpreadCycle (stealthChop désactivé) pour un couple constant. */
    uint32_t chopconf = 5u | (4u << 4) | (1u << 7) | (2u << 15) |
                        ((uint32_t)mres << 24) | (1u << 28);
    return tmc2209_write(dev, TMC2209_REG_CHOPCONF, chopconf);
}

esp_err_t tmc2209_read_status(tmc2209_t *dev, tmc2209_status_t *st)
{
    uint32_t v = 0;
    esp_err_t err = tmc2209_read(dev, TMC2209_REG_DRV_STATUS, &v);
    if (err != ESP_OK) {
        memset(st, 0, sizeof *st);
        return err;
    }
    st->drv_status = v;
    st->otpw = (v & (1u << 0)) != 0u;
    st->ot = (v & (1u << 1)) != 0u;
    st->s2ga = (v & (1u << 2)) != 0u;
    st->s2gb = (v & (1u << 3)) != 0u;
    st->ola = (v & (1u << 4)) != 0u;
    st->olb = (v & (1u << 5)) != 0u;
    st->stst = (v & (1u << 31)) != 0u;
    return ESP_OK;
}
