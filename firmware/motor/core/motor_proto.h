#ifndef MOTOR_PROTO_H
#define MOTOR_PROTO_H

#include <stddef.h>
#include <stdint.h>

#include "axis.h"
#include "tsp1.h"

/* Supervision de liaison (docs/protocole-uart.md §4). */
#define LINK_TIMEOUT_MOVE_MS 1500u
#define LINK_TIMEOUT_TRACK_MS 5000u

/* Durées par défaut du référencement, si la trame ne les précise pas. */
#define HOME_RATE_SEARCH_DEFAULT 400
#define HOME_RATE_BACKOFF_DEFAULT 100

/* Résultats MOVE_DONE. */
#define MOVE_RESULT_OK 0u
#define MOVE_RESULT_STOPPED 1u
#define MOVE_RESULT_LIMIT 2u
#define MOVE_RESULT_DRIVER 3u
#define MOVE_RESULT_LINK_LOSS 4u

typedef void (*motor_send_fn)(const uint8_t *buf, size_t len, void *user);

typedef struct {
    axis_t ad;
    axis_t dec;

    motor_send_fn send;
    void *send_user;

    uint32_t uptime_ms;
    uint32_t last_rx_ms;
    uint16_t vbus_mv;
    uint16_t temp_cx10;

    uint8_t estop;       /* 1 = arrêt d'urgence engagé */
    uint8_t estop_input; /* 1 = bouton physique encore actif */
    uint8_t link_loss;

    uint8_t seq_ring[8];
    uint8_t seq_count;
    uint8_t seq_next;

    uint8_t move_mask;   /* axes encore en mouvement */
    uint8_t move_report; /* masque d'origine pour MOVE_DONE */
    uint8_t move_result;
    uint8_t move_seq;

    uint8_t stop_mask;
    uint8_t stop_seq;

    uint8_t home_mask;
    uint8_t home_report;
    uint8_t home_seq;
    uint8_t home_result;

    int16_t steps_ad; /* pas générés au dernier tick */
    int16_t steps_dec;

    uint8_t fw_major;
    uint8_t fw_minor;
    uint8_t fw_patch;

    uint8_t tx_buf[TSP1_MAX_FRAME];
} motor_ctx_t;

void motor_proto_init(motor_ctx_t *ctx, motor_send_fn send, void *user);

/* Traite une trame reçue. rx_ms = instant d'arrivée du premier octet de la
 * trame (sert au contrôle TTL), now_ms = instant de traitement. */
void motor_proto_handle(motor_ctx_t *ctx, const tsp1_frame_t *f,
                        uint32_t rx_ms, uint32_t now_ms);

/* Avance les deux axes de dt_ms, surveille la liaison et émet les trames
 * différées (MOVE_DONE, HOME_DONE, STOP_DONE). */
void motor_proto_tick(motor_ctx_t *ctx, uint32_t now_ms, uint32_t dt_ms,
                      uint8_t home_ad, uint8_t home_dec);

void motor_proto_set_estop_input(motor_ctx_t *ctx, uint8_t active);
void motor_proto_set_driver_fault(motor_ctx_t *ctx, uint8_t axis_mask, uint8_t fault);

/* Construit une charge utile STATUS de 30 octets (exposé pour les tests). */
void motor_proto_build_status(const motor_ctx_t *ctx, uint8_t *out);

uint8_t motor_proto_tracking_mask(const motor_ctx_t *ctx);

#endif /* MOTOR_PROTO_H */
