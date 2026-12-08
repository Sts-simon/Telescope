/* Traduction des trames TSP1 en actions sur les deux axes.
 *
 * Deux points d'entrée :
 *   - motor_proto_handle : commandes reçues (acquitte puis exécute) ;
 *   - motor_proto_tick   : progression des axes, surveillance de liaison et
 *     émission des trames de résultat différées.
 *
 * L'acquittement précède toujours l'exécution (protocole §1) et un SEQ déjà
 * exécuté est acquitté sans réexécution (idempotence, anneau de 8).
 */
#include "motor_proto.h"

#include <string.h>

#define MOVE_PAYLOAD_LEN 15u
#define STOP_PAYLOAD_LEN 2u
#define SET_TRACK_LEN 9u
#define SET_LIMITS_LEN 16u
#define HOME_PAYLOAD_LEN 5u
#define TRACK_STOP_LEN 1u
#define HELLO_PAYLOAD_LEN 4u
#define STATUS_LEN 30u
#define TRACK_STATUS_LEN 9u
#define MOVE_DONE_LEN 10u
#define HOME_DONE_LEN 10u
#define STOP_DONE_LEN 9u

static void send_frame(motor_ctx_t *ctx, uint8_t type, uint8_t flags, uint8_t seq,
                       const uint8_t *payload, uint16_t len)
{
    size_t n = tsp1_encode(type, flags, seq, payload, len, ctx->tx_buf, sizeof ctx->tx_buf);
    if (n > 0 && ctx->send != NULL) {
        ctx->send(ctx->tx_buf, n, ctx->send_user);
    }
}

static void send_ack(motor_ctx_t *ctx, uint8_t seq)
{
    send_frame(ctx, TSP1_T_ACK, TSP1_FLAG_REPLY, seq, NULL, 0);
}

static void send_nack(motor_ctx_t *ctx, uint8_t seq, uint8_t code)
{
    uint8_t p = code;
    send_frame(ctx, TSP1_T_NACK, TSP1_FLAG_REPLY, seq, &p, 1);
}

static int seq_seen(const motor_ctx_t *ctx, uint8_t seq)
{
    for (uint8_t i = 0; i < ctx->seq_count; i++) {
        if (ctx->seq_ring[i] == seq) {
            return 1;
        }
    }
    return 0;
}

static void seq_remember(motor_ctx_t *ctx, uint8_t seq)
{
    ctx->seq_ring[ctx->seq_next] = seq;
    ctx->seq_next = (uint8_t)((ctx->seq_next + 1u) % 8u);
    if (ctx->seq_count < 8u) {
        ctx->seq_count++;
    }
}

static uint8_t axis_index_state(const axis_t *a)
{
    return axis_state(a);
}

uint8_t motor_proto_tracking_mask(const motor_ctx_t *ctx)
{
    uint8_t mask = 0;
    if (ctx->ad.state == AXIS_ST_TRACKING) {
        mask |= TSP1_AXIS_AD;
    }
    if (ctx->dec.state == AXIS_ST_TRACKING) {
        mask |= TSP1_AXIS_DEC;
    }
    return mask;
}

void motor_proto_build_status(const motor_ctx_t *ctx, uint8_t *out)
{
    uint8_t ad_st = axis_index_state(&ctx->ad);
    uint8_t dec_st = axis_index_state(&ctx->dec);
    uint16_t fault_mask = (uint16_t)(ctx->ad.flags | ctx->dec.flags);

    uint8_t state = 0;
    if (ctx->estop != 0u) {
        state = 5;
    } else if (ad_st == 4u || dec_st == 4u || (fault_mask & AXIS_F_DRIVER_FAULT) != 0u) {
        state = 4;
    } else if (ad_st == 2u || dec_st == 2u) {
        state = 2;
    } else if (ad_st == 1u || dec_st == 1u) {
        state = 1;
    } else if (ad_st == 3u || dec_st == 3u) {
        state = 3;
    }

    uint8_t flags = 0;
    if (ctx->estop != 0u) {
        flags |= 0x01u;
    }
    if (ctx->link_loss != 0u) {
        flags |= 0x02u;
    }
    if ((ctx->ad.flags & AXIS_F_DRIVER_FAULT) != 0u) {
        flags |= 0x04u;
    }
    if ((ctx->dec.flags & AXIS_F_DRIVER_FAULT) != 0u) {
        flags |= 0x08u;
    }
    if ((ctx->ad.flags & (AXIS_F_LIMIT_MIN | AXIS_F_LIMIT_MAX)) != 0u ||
        (ctx->dec.flags & (AXIS_F_LIMIT_MIN | AXIS_F_LIMIT_MAX)) != 0u) {
        flags |= 0x10u;
    }

    out[0] = state;
    out[1] = flags;
    tsp1_put_i32(&out[2], ctx->ad.pos);
    tsp1_put_i32(&out[6], ctx->dec.pos);
    tsp1_put_i32(&out[10], axis_rate_msteps(&ctx->ad));
    tsp1_put_i32(&out[14], axis_rate_msteps(&ctx->dec));
    tsp1_put_u16(&out[18], ctx->ad.flags);
    tsp1_put_u16(&out[20], ctx->dec.flags);
    tsp1_put_u16(&out[22], ctx->vbus_mv);
    tsp1_put_u16(&out[24], ctx->temp_cx10);
    tsp1_put_u32(&out[26], ctx->uptime_ms);
}

static void send_status(motor_ctx_t *ctx, uint8_t seq, uint8_t flags)
{
    uint8_t p[STATUS_LEN];
    motor_proto_build_status(ctx, p);
    send_frame(ctx, TSP1_T_STATUS, (uint8_t)(flags | TSP1_FLAG_REPLY), seq, p, STATUS_LEN);
}

static void send_track_status(motor_ctx_t *ctx, uint8_t seq)
{
    uint8_t p[TRACK_STATUS_LEN];
    p[0] = motor_proto_tracking_mask(ctx);
    tsp1_put_i32(&p[1], ctx->ad.track_rate_msteps);
    tsp1_put_i32(&p[5], ctx->dec.track_rate_msteps);
    send_frame(ctx, TSP1_T_TRACK_STATUS, TSP1_FLAG_REPLY, seq, p, TRACK_STATUS_LEN);
}

static void send_move_done(motor_ctx_t *ctx, uint8_t mask, uint8_t result)
{
    uint8_t p[MOVE_DONE_LEN];
    p[0] = mask;
    tsp1_put_i32(&p[1], ctx->ad.pos);
    tsp1_put_i32(&p[5], ctx->dec.pos);
    p[9] = result;
    send_frame(ctx, TSP1_T_MOVE_DONE, TSP1_FLAG_REPLY, ctx->move_seq, p, MOVE_DONE_LEN);
}

static void send_home_done(motor_ctx_t *ctx, uint8_t mask, uint8_t result)
{
    uint8_t p[HOME_DONE_LEN];
    p[0] = mask;
    tsp1_put_i32(&p[1], ctx->ad.pos);
    tsp1_put_i32(&p[5], ctx->dec.pos);
    p[9] = result;
    send_frame(ctx, TSP1_T_HOME_DONE, TSP1_FLAG_REPLY, ctx->home_seq, p, HOME_DONE_LEN);
}

static void send_stop_done(motor_ctx_t *ctx, uint8_t mask)
{
    uint8_t p[STOP_DONE_LEN];
    p[0] = mask;
    tsp1_put_i32(&p[1], ctx->ad.pos);
    tsp1_put_i32(&p[5], ctx->dec.pos);
    send_frame(ctx, TSP1_T_STOP_DONE, TSP1_FLAG_REPLY, ctx->stop_seq, p, STOP_DONE_LEN);
}

static void engage_estop(motor_ctx_t *ctx)
{
    ctx->estop = 1;
    axis_stop(&ctx->ad, 0);
    axis_stop(&ctx->dec, 0);
    ctx->move_mask = 0;
    ctx->home_mask = 0;
    ctx->stop_mask = 0;
}

void motor_proto_init(motor_ctx_t *ctx, motor_send_fn send, void *user)
{
    memset(ctx, 0, sizeof *ctx);
    ctx->send = send;
    ctx->send_user = user;
    ctx->vbus_mv = 12000;
    ctx->fw_major = 1;
    ctx->fw_minor = 0;
    ctx->fw_patch = 0;
    axis_init(&ctx->ad, 0, -180 * 1600, 180 * 1600);
    axis_init(&ctx->dec, 0, -95 * 1600, 95 * 1600);
}

void motor_proto_set_estop_input(motor_ctx_t *ctx, uint8_t active)
{
    ctx->estop_input = (active != 0u) ? 1u : 0u;
    if (ctx->estop_input != 0u && ctx->estop == 0u) {
        /* Le bouton physique coupe les drivers sans attendre le logiciel. */
        engage_estop(ctx);
    }
}

void motor_proto_set_driver_fault(motor_ctx_t *ctx, uint8_t axis_mask, uint8_t fault)
{
    if ((axis_mask & TSP1_AXIS_AD) != 0u) {
        if (fault != 0u) {
            ctx->ad.flags |= AXIS_F_DRIVER_FAULT;
        } else {
            ctx->ad.flags &= (uint16_t)~AXIS_F_DRIVER_FAULT;
        }
    }
    if ((axis_mask & TSP1_AXIS_DEC) != 0u) {
        if (fault != 0u) {
            ctx->dec.flags |= AXIS_F_DRIVER_FAULT;
        } else {
            ctx->dec.flags &= (uint16_t)~AXIS_F_DRIVER_FAULT;
        }
    }
}

static void start_home(motor_ctx_t *ctx, uint8_t mask, uint16_t search_rate,
                       uint16_t backoff_rate, uint32_t now_ms)
{
    axis_t *axes[2] = {&ctx->ad, &ctx->dec};
    const uint8_t bits[2] = {TSP1_AXIS_AD, TSP1_AXIS_DEC};
    for (int i = 0; i < 2; i++) {
        if ((mask & bits[i]) == 0u) {
            continue;
        }
        axis_t *a = axes[i];
        a->home_rate_search = (search_rate == 0u) ? HOME_RATE_SEARCH_DEFAULT : (int32_t)search_rate;
        a->home_rate_backoff = (backoff_rate == 0u) ? HOME_RATE_BACKOFF_DEFAULT : (int32_t)backoff_rate;
        if (a->home_rate_search > PLANNER_MAX_RATE) {
            a->home_rate_search = PLANNER_MAX_RATE;
        }
        if (a->home_rate_backoff > PLANNER_MAX_RATE) {
            a->home_rate_backoff = PLANNER_MAX_RATE;
        }
        (void)axis_start_home(a, now_ms);
    }
    ctx->home_mask = mask;
    ctx->home_report = mask;
    ctx->home_result = 0;
}

void motor_proto_handle(motor_ctx_t *ctx, const tsp1_frame_t *f,
                        uint32_t rx_ms, uint32_t now_ms)
{
    const uint8_t seq = f->seq;
    const uint8_t ack_req = (uint8_t)((f->flags & TSP1_FLAG_ACK_REQ) != 0u);

    ctx->last_rx_ms = now_ms;

    if (ack_req != 0u && seq_seen(ctx, seq)) {
        send_ack(ctx, seq);
        return;
    }

    switch (f->type) {
    case TSP1_T_PING: {
        uint8_t p[5];
        tsp1_put_u32(&p[0], ctx->uptime_ms);
        p[4] = TSP1_VER;
        if (ack_req != 0u) {
            send_ack(ctx, seq);
        }
        send_frame(ctx, TSP1_T_PONG, TSP1_FLAG_REPLY, seq, p, 5);
        break;
    }

    case TSP1_T_HELLO: {
        uint8_t p[5];
        if (f->len != HELLO_PAYLOAD_LEN) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_LEN);
            }
            break;
        }
        p[0] = TSP1_VER;
        tsp1_put_u16(&p[1], (uint16_t)TSP1_MAX_PAYLOAD);
        p[3] = 2; /* deux axes */
        p[4] = 0; /* réservé */
        if (ack_req != 0u) {
            send_ack(ctx, seq);
        }
        send_frame(ctx, TSP1_T_HELLO_ACK, TSP1_FLAG_REPLY, seq, p, 5);
        break;
    }

    case TSP1_T_HEARTBEAT:
        if (f->len != 2u) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_LEN);
            }
            break;
        }
        if (ack_req != 0u) {
            send_ack(ctx, seq);
        }
        break;

    case TSP1_T_MOVE: {
        if (f->len != MOVE_PAYLOAD_LEN) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_LEN);
            }
            break;
        }
        uint8_t mask = f->payload[0];
        int32_t t_ad = tsp1_get_i32(&f->payload[1]);
        int32_t t_dec = tsp1_get_i32(&f->payload[5]);
        uint16_t rate = tsp1_get_u16(&f->payload[9]);
        uint16_t accel = tsp1_get_u16(&f->payload[11]);
        uint16_t ttl = tsp1_get_u16(&f->payload[13]);

        if (mask == 0u || (mask & (uint8_t)~TSP1_AXIS_BOTH) != 0u || rate == 0u || accel == 0u) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_ARG);
            }
            break;
        }
        if (ctx->estop != 0u) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_ESTOP_ACTIVE);
            }
            break;
        }
        if (ttl != 0u && (uint32_t)(now_ms - rx_ms) > (uint32_t)ttl) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_EXPIRED);
            }
            break;
        }
        if (ctx->move_mask != 0u || ctx->home_mask != 0u ||
            ctx->ad.state == AXIS_ST_MOVING || ctx->dec.state == AXIS_ST_MOVING ||
            ctx->ad.state == AXIS_ST_HOMING || ctx->dec.state == AXIS_ST_HOMING) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BUSY);
            }
            break;
        }
        if (((mask & TSP1_AXIS_AD) != 0u && (ctx->ad.flags & AXIS_F_HOMED) == 0u) ||
            ((mask & TSP1_AXIS_DEC) != 0u && (ctx->dec.flags & AXIS_F_HOMED) == 0u)) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_NOT_HOMED);
            }
            break;
        }
        if (((mask & TSP1_AXIS_AD) != 0u &&
             (t_ad < ctx->ad.planner.limit_min || t_ad > ctx->ad.planner.limit_max)) ||
            ((mask & TSP1_AXIS_DEC) != 0u &&
             (t_dec < ctx->dec.planner.limit_min || t_dec > ctx->dec.planner.limit_max))) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_OUT_OF_RANGE);
            }
            break;
        }

        if (ack_req != 0u) {
            send_ack(ctx, seq);
        }
        seq_remember(ctx, seq);

        ctx->move_mask = mask;
        ctx->move_report = mask;
        ctx->move_result = MOVE_RESULT_OK;
        ctx->move_seq = seq;

        if ((mask & TSP1_AXIS_AD) != 0u &&
            axis_move_abs(&ctx->ad, t_ad, rate, accel) != 0) {
            ctx->move_result = MOVE_RESULT_DRIVER;
        }
        if ((mask & TSP1_AXIS_DEC) != 0u &&
            axis_move_abs(&ctx->dec, t_dec, rate, accel) != 0) {
            ctx->move_result = MOVE_RESULT_DRIVER;
        }
        ctx->link_loss = 0;
        break;
    }

    case TSP1_T_STOP: {
        if (f->len != STOP_PAYLOAD_LEN) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_LEN);
            }
            break;
        }
        uint8_t mask = f->payload[0];
        uint8_t mode = f->payload[1];
        if (mask == 0u || (mask & (uint8_t)~TSP1_AXIS_BOTH) != 0u || mode > 1u) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_ARG);
            }
            break;
        }
        if (ack_req != 0u) {
            send_ack(ctx, seq);
        }
        seq_remember(ctx, seq);
        if ((mask & TSP1_AXIS_AD) != 0u) {
            if (ctx->ad.state == AXIS_ST_HOMING) {
                axis_home_abort(&ctx->ad);
            }
            axis_stop(&ctx->ad, mode != 0u);
        }
        if ((mask & TSP1_AXIS_DEC) != 0u) {
            if (ctx->dec.state == AXIS_ST_HOMING) {
                axis_home_abort(&ctx->dec);
            }
            axis_stop(&ctx->dec, mode != 0u);
        }
        /* Le mouvement interrompu reste signalé par MOVE_DONE(result=1) ;
         * STOP_DONE n'est émis qu'une fois les axes effectivement arrêtés. */
        ctx->stop_mask = mask;
        ctx->stop_seq = seq;
        if (ctx->ad.state != AXIS_ST_MOVING && ctx->dec.state != AXIS_ST_MOVING) {
            send_stop_done(ctx, mask);
            ctx->stop_mask = 0;
        }
        break;
    }

    case TSP1_T_SET_TRACK: {
        if (f->len != SET_TRACK_LEN) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_LEN);
            }
            break;
        }
        uint8_t mask = f->payload[0];
        int32_t rate_ad = tsp1_get_i32(&f->payload[1]);
        int32_t rate_dec = tsp1_get_i32(&f->payload[5]);
        if (mask == 0u || (mask & (uint8_t)~TSP1_AXIS_BOTH) != 0u) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_ARG);
            }
            break;
        }
        if (ctx->estop != 0u) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_ESTOP_ACTIVE);
            }
            break;
        }
        if (((mask & TSP1_AXIS_AD) != 0u && (ctx->ad.flags & AXIS_F_HOMED) == 0u) ||
            ((mask & TSP1_AXIS_DEC) != 0u && (ctx->dec.flags & AXIS_F_HOMED) == 0u)) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_NOT_HOMED);
            }
            break;
        }
        if (((mask & TSP1_AXIS_AD) != 0u && (ctx->ad.state == AXIS_ST_MOVING ||
                                             ctx->ad.state == AXIS_ST_HOMING)) ||
            ((mask & TSP1_AXIS_DEC) != 0u && (ctx->dec.state == AXIS_ST_MOVING ||
                                              ctx->dec.state == AXIS_ST_HOMING))) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BUSY);
            }
            break;
        }
        if (ack_req != 0u) {
            send_ack(ctx, seq);
        }
        seq_remember(ctx, seq);
        /* Les consignes hors plage sont bornées, pas refusées : un suivi
         * légèrement trop rapide ne doit pas interrompre l'observation. */
        if ((mask & TSP1_AXIS_AD) != 0u) {
            (void)axis_set_track(&ctx->ad, rate_ad);
        }
        if ((mask & TSP1_AXIS_DEC) != 0u) {
            (void)axis_set_track(&ctx->dec, rate_dec);
        }
        ctx->link_loss = 0;
        send_track_status(ctx, seq);
        break;
    }

    case TSP1_T_TRACK_STOP: {
        if (f->len != TRACK_STOP_LEN) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_LEN);
            }
            break;
        }
        uint8_t mask = f->payload[0];
        if (mask == 0u || (mask & (uint8_t)~TSP1_AXIS_BOTH) != 0u) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_ARG);
            }
            break;
        }
        if (ack_req != 0u) {
            send_ack(ctx, seq);
        }
        seq_remember(ctx, seq);
        if ((mask & TSP1_AXIS_AD) != 0u) {
            (void)axis_set_track(&ctx->ad, 0);
        }
        if ((mask & TSP1_AXIS_DEC) != 0u) {
            (void)axis_set_track(&ctx->dec, 0);
        }
        send_track_status(ctx, seq);
        break;
    }

    case TSP1_T_HOME: {
        if (f->len != HOME_PAYLOAD_LEN) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_LEN);
            }
            break;
        }
        uint8_t mask = f->payload[0];
        uint16_t search = tsp1_get_u16(&f->payload[1]);
        uint16_t backoff = tsp1_get_u16(&f->payload[3]);
        if (mask == 0u || (mask & (uint8_t)~TSP1_AXIS_BOTH) != 0u) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_ARG);
            }
            break;
        }
        if (ctx->estop != 0u) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_ESTOP_ACTIVE);
            }
            break;
        }
        if (ctx->move_mask != 0u || ctx->ad.state == AXIS_ST_MOVING ||
            ctx->dec.state == AXIS_ST_MOVING || ctx->home_mask != 0u) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BUSY);
            }
            break;
        }
        if (ack_req != 0u) {
            send_ack(ctx, seq);
        }
        seq_remember(ctx, seq);
        ctx->home_seq = seq;
        start_home(ctx, mask, search, backoff, now_ms);
        break;
    }

    case TSP1_T_SET_LIMITS: {
        if (f->len != SET_LIMITS_LEN) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_LEN);
            }
            break;
        }
        int32_t ad_min = tsp1_get_i32(&f->payload[0]);
        int32_t ad_max = tsp1_get_i32(&f->payload[4]);
        int32_t dec_min = tsp1_get_i32(&f->payload[8]);
        int32_t dec_max = tsp1_get_i32(&f->payload[12]);
        if (ad_min >= ad_max || dec_min >= dec_max) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_ARG);
            }
            break;
        }
        if (ack_req != 0u) {
            send_ack(ctx, seq);
        }
        seq_remember(ctx, seq);
        axis_set_limits(&ctx->ad, ad_min, ad_max);
        axis_set_limits(&ctx->dec, dec_min, dec_max);
        break;
    }

    case TSP1_T_GET_STATUS:
        if (f->len != 0u) {
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_LEN);
            }
            break;
        }
        if (ack_req != 0u) {
            send_ack(ctx, seq);
        }
        send_status(ctx, seq, 0);
        break;

    case TSP1_T_ESTOP:
        if (ack_req != 0u) {
            send_ack(ctx, seq);
        }
        seq_remember(ctx, seq);
        engage_estop(ctx);
        break;

    case TSP1_T_CLEAR_ESTOP:
        if (ctx->estop_input != 0u) {
            /* Le bouton physique est encore actif : refus explicite. */
            if (ack_req != 0u) {
                send_nack(ctx, seq, TSP1_ERR_BAD_STATE);
            }
            break;
        }
        if (ack_req != 0u) {
            send_ack(ctx, seq);
        }
        seq_remember(ctx, seq);
        ctx->estop = 0;
        ctx->link_loss = 0;
        break;

    case TSP1_T_ACK:
    case TSP1_T_NACK:
    case TSP1_T_STATUS:
    case TSP1_T_PONG:
    case TSP1_T_HELLO_ACK:
    case TSP1_T_MOVE_DONE:
    case TSP1_T_HOME_DONE:
    case TSP1_T_STOP_DONE:
    case TSP1_T_TRACK_STATUS:
    case TSP1_T_ERROR:
        /* Trames de réponse : jamais de réponse à une réponse. */
        break;

    default:
        if (ack_req != 0u) {
            send_nack(ctx, seq, TSP1_ERR_UNKNOWN_TYPE);
        }
        break;
    }
}

void motor_proto_tick(motor_ctx_t *ctx, uint32_t now_ms, uint32_t dt_ms,
                      uint8_t home_ad, uint8_t home_dec)
{
    ctx->uptime_ms = now_ms;

    ctx->steps_ad = (int16_t)axis_tick(&ctx->ad, home_ad, now_ms, dt_ms);
    ctx->steps_dec = (int16_t)axis_tick(&ctx->dec, home_dec, now_ms, dt_ms);

    /* Surveillance de liaison : sans trame valide, on décélère et on
     * s'arrête. Le suivi ne reprend que sur SET_TRACK explicite. */
    uint32_t age = now_ms - ctx->last_rx_ms;
    uint8_t moving = (uint8_t)(ctx->ad.state == AXIS_ST_MOVING ||
                               ctx->dec.state == AXIS_ST_MOVING ||
                               ctx->ad.state == AXIS_ST_HOMING ||
                               ctx->dec.state == AXIS_ST_HOMING);
    if (moving != 0u && age > LINK_TIMEOUT_MOVE_MS) {
        axis_abort(&ctx->ad, MOVE_RESULT_LINK_LOSS);
        axis_abort(&ctx->dec, MOVE_RESULT_LINK_LOSS);
        ctx->link_loss = 1;
        if (ctx->move_result < MOVE_RESULT_LINK_LOSS) {
            ctx->move_result = MOVE_RESULT_LINK_LOSS;
        }
    }
    if (motor_proto_tracking_mask(ctx) != 0u && age > LINK_TIMEOUT_TRACK_MS) {
        (void)axis_set_track(&ctx->ad, 0);
        (void)axis_set_track(&ctx->dec, 0);
        ctx->link_loss = 1;
    }

    /* STOP_DONE n'est émis qu'une fois les axes effectivement arrêtés. */
    if (ctx->stop_mask != 0u) {
        uint8_t mask = ctx->stop_mask;
        uint8_t busy = 0;
        if ((mask & TSP1_AXIS_AD) != 0u && ctx->ad.state == AXIS_ST_MOVING) {
            busy = 1;
        }
        if ((mask & TSP1_AXIS_DEC) != 0u && ctx->dec.state == AXIS_ST_MOVING) {
            busy = 1;
        }
        if (busy == 0u) {
            send_stop_done(ctx, mask);
            ctx->stop_mask = 0;
        }
    }

    if (ctx->move_mask != 0u) {
        uint8_t pending = 0;
        if ((ctx->move_mask & TSP1_AXIS_AD) != 0u) {
            if (ctx->ad.state == AXIS_ST_IDLE) {
                if (ctx->ad.move_result > ctx->move_result) {
                    ctx->move_result = ctx->ad.move_result;
                }
            } else {
                pending |= TSP1_AXIS_AD;
            }
        }
        if ((ctx->move_mask & TSP1_AXIS_DEC) != 0u) {
            if (ctx->dec.state == AXIS_ST_IDLE) {
                if (ctx->dec.move_result > ctx->move_result) {
                    ctx->move_result = ctx->dec.move_result;
                }
            } else {
                pending |= TSP1_AXIS_DEC;
            }
        }
        ctx->move_mask = pending;
        if (pending == 0u) {
            send_move_done(ctx, ctx->move_report, ctx->move_result);
        }
    }

    if (ctx->home_mask != 0u) {
        uint8_t pending = 0;
        const axis_t *axes[2] = {&ctx->ad, &ctx->dec};
        const uint8_t bits[2] = {TSP1_AXIS_AD, TSP1_AXIS_DEC};
        for (int i = 0; i < 2; i++) {
            if ((ctx->home_mask & bits[i]) == 0u) {
                continue;
            }
            const axis_t *a = axes[i];
            if (a->home_phase == HOME_PHASE_OK) {
                continue;
            }
            if (a->home_phase == HOME_PHASE_FAILED) {
                if (a->home_result > ctx->home_result) {
                    ctx->home_result = a->home_result;
                }
                continue;
            }
            pending |= bits[i];
        }
        ctx->home_mask = pending;
        if (pending == 0u) {
            send_home_done(ctx, ctx->home_report, ctx->home_result);
        }
    }
}
