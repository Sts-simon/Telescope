/* Tests hôte du traducteur de protocole (aucune dépendance ESP-IDF).
 *
 * Les trames sont réellement encodées par tsp1_encode puis réassemblées par
 * l'analyseur, comme sur le fil : les charges utiles de réponse sont ensuite
 * relues octet par octet.
 */
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "motor_proto.h"
#include "tsp1.h"

#define MAX_CAPTURED 64

static motor_ctx_t ctx;
static uint8_t captured[MAX_CAPTURED][TSP1_MAX_FRAME];
static size_t captured_len[MAX_CAPTURED];
static int captured_count;
static uint32_t clock_ms = 1000;

static void capture_send(const uint8_t *buf, size_t len, void *user)
{
    (void)user;
    if (captured_count < MAX_CAPTURED) {
        assert(len <= TSP1_MAX_FRAME);
        memcpy(captured[captured_count], buf, len);
        captured_len[captured_count] = len;
        captured_count++;
    }
}

static int decode_at(int index, tsp1_frame_t *out)
{
    tsp1_parser_t p;
    tsp1_parser_init(&p);
    for (size_t i = 0; i < captured_len[index]; i++) {
        if (tsp1_parser_feed(&p, captured[index][i], out) == TSP1_PARSE_FRAME) {
            return 1;
        }
    }
    return 0;
}

static void push_times(uint8_t type, uint8_t flags, uint8_t seq,
                       const uint8_t *payload, uint16_t len,
                       uint32_t rx_ms, uint32_t now_ms)
{
    uint8_t buf[TSP1_MAX_FRAME];
    size_t n = tsp1_encode(type, flags, seq, payload, len, buf, sizeof buf);
    assert(n > 0);

    tsp1_parser_t p;
    tsp1_frame_t f;
    tsp1_parser_init(&p);
    int got = 0;
    for (size_t i = 0; i < n; i++) {
        if (tsp1_parser_feed(&p, buf[i], &f) == TSP1_PARSE_FRAME) {
            motor_proto_handle(&ctx, &f, rx_ms, now_ms);
            got++;
        }
    }
    assert(got == 1);
}

static void push(uint8_t type, uint8_t flags, uint8_t seq,
                 const uint8_t *payload, uint16_t len)
{
    push_times(type, flags, seq, payload, len, clock_ms, clock_ms);
}

static void command(uint8_t type, uint8_t seq, const uint8_t *payload, uint16_t len)
{
    push(type, TSP1_FLAG_ACK_REQ, seq, payload, len);
}

static void build_move(uint8_t *p, uint8_t mask, int32_t ad, int32_t dec,
                       uint16_t rate, uint16_t accel, uint16_t ttl)
{
    p[0] = mask;
    tsp1_put_i32(&p[1], ad);
    tsp1_put_i32(&p[5], dec);
    tsp1_put_u16(&p[9], rate);
    tsp1_put_u16(&p[11], accel);
    tsp1_put_u16(&p[13], ttl);
}

/* Simule le CM4 : un battement toutes les 400 ms, sinon la supervision de
 * liaison couperait le mouvement au bout de 1500 ms. */
static void tick_n(int n, int heartbeat)
{
    for (int i = 0; i < n; i++) {
        clock_ms += 1;
        if (heartbeat != 0 && (i % 400) == 0) {
            uint8_t hb[2];
            tsp1_put_u16(hb, (uint16_t)i);
            push(TSP1_T_HEARTBEAT, 0, (uint8_t)(i & 0xFF), hb, 2);
        }
        motor_proto_tick(&ctx, clock_ms, 1, 0, 0);
    }
}

static void reset_ctx(void)
{
    captured_count = 0;
    clock_ms = 1000;
    motor_proto_init(&ctx, capture_send, NULL);
    ctx.ad.flags |= AXIS_F_HOMED;
    ctx.dec.flags |= AXIS_F_HOMED;
    ctx.ad.pos = 0;
    ctx.ad.planner.pos = 0;
    ctx.dec.pos = 0;
    ctx.dec.planner.pos = 0;
    ctx.vbus_mv = 12000;
    ctx.temp_cx10 = 250;
}

static void test_move_and_reply(void)
{
    reset_ctx();
    uint8_t p[15];
    build_move(p, TSP1_AXIS_BOTH, 1600, -800, 800, 400, 0);
    command(TSP1_T_MOVE, 7, p, 15);

    assert(captured_count == 1);
    tsp1_frame_t f;
    assert(decode_at(0, &f));
    assert(f.type == TSP1_T_ACK);
    assert(f.seq == 7);
    assert((f.flags & TSP1_FLAG_REPLY) != 0u);
    assert(f.len == 0);

    /* 1600 µpas à 800 µpas/s en trapèze : 4 s, plus les arrondis de rampe. */
    tick_n(5000, 1);

    assert(captured_count == 2);
    assert(decode_at(1, &f));
    assert(f.type == TSP1_T_MOVE_DONE);
    assert(f.len == 10);
    assert(f.payload[0] == TSP1_AXIS_BOTH);
    assert(tsp1_get_i32(&f.payload[1]) == 1600);
    assert(tsp1_get_i32(&f.payload[5]) == -800);
    assert(f.payload[9] == MOVE_RESULT_OK);
    assert(ctx.ad.pos == 1600);
    assert(ctx.dec.pos == -800);
    assert(ctx.ad.state == AXIS_ST_IDLE);
}

static void test_duplicate_seq_is_acked_but_not_reexecuted(void)
{
    reset_ctx();
    uint8_t p[15];
    build_move(p, TSP1_AXIS_AD, 1600, 0, 800, 400, 0);
    command(TSP1_T_MOVE, 7, p, 15);
    tick_n(5000, 1);
    assert(ctx.ad.pos == 1600);

    int frames_before = captured_count;
    assert(frames_before == 2); /* ACK + MOVE_DONE */

    command(TSP1_T_MOVE, 7, p, 15); /* retransmission */
    assert(captured_count == frames_before + 1);
    tsp1_frame_t f;
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_ACK);
    assert(f.seq == 7);

    tick_n(500, 1);
    assert(captured_count == frames_before + 1); /* aucun second MOVE_DONE */
    assert(ctx.ad.pos == 1600);
}

static void test_ttl_expired(void)
{
    reset_ctx();
    uint8_t p[15];
    build_move(p, TSP1_AXIS_AD, 100, 0, 800, 400, 100);
    push_times(TSP1_T_MOVE, TSP1_FLAG_ACK_REQ, 8, p, 15, 1000, 1200);

    assert(captured_count == 1);
    tsp1_frame_t f;
    assert(decode_at(0, &f));
    assert(f.type == TSP1_T_NACK);
    assert(f.payload[0] == TSP1_ERR_EXPIRED);
    assert(ctx.ad.state == AXIS_ST_IDLE);
    assert(ctx.ad.pos == 0);
}

static void test_status_layout(void)
{
    reset_ctx();
    ctx.ad.pos = 1234;
    ctx.ad.planner.pos = 1234;
    ctx.dec.pos = -4321;
    ctx.dec.planner.pos = -4321;
    ctx.uptime_ms = 987654;
    ctx.vbus_mv = 11800;
    ctx.temp_cx10 = 312;

    command(TSP1_T_GET_STATUS, 9, NULL, 0);
    assert(captured_count == 2);

    tsp1_frame_t f;
    assert(decode_at(0, &f));
    assert(f.type == TSP1_T_ACK);
    assert(decode_at(1, &f));
    assert(f.type == TSP1_T_STATUS);
    assert(f.len == 30);
    assert(f.payload[0] == 0); /* idle */
    assert(f.payload[1] == 0);
    assert(tsp1_get_i32(&f.payload[2]) == 1234);
    assert(tsp1_get_i32(&f.payload[6]) == -4321);
    assert(tsp1_get_i32(&f.payload[10]) == 0);
    assert(tsp1_get_i32(&f.payload[14]) == 0);
    assert((tsp1_get_u16(&f.payload[18]) & AXIS_F_HOMED) != 0u);
    assert((tsp1_get_u16(&f.payload[20]) & AXIS_F_HOMED) != 0u);
    assert(tsp1_get_u16(&f.payload[22]) == 11800);
    assert(tsp1_get_u16(&f.payload[24]) == 312);
    assert(tsp1_get_u32(&f.payload[26]) == 987654);

    /* état combiné : arrêt d'urgence prioritaire */
    command(TSP1_T_ESTOP, 10, NULL, 0);
    command(TSP1_T_GET_STATUS, 11, NULL, 0);
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_STATUS);
    assert(f.payload[0] == 5);
    assert((f.payload[1] & 0x01u) != 0u);
}

static void test_estop_blocks_everything(void)
{
    reset_ctx();
    command(TSP1_T_ESTOP, 10, NULL, 0);
    tsp1_frame_t f;
    assert(decode_at(0, &f));
    assert(f.type == TSP1_T_ACK);

    uint8_t p[15];
    build_move(p, TSP1_AXIS_AD, 500, 0, 800, 400, 0);
    command(TSP1_T_MOVE, 11, p, 15);
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_NACK);
    assert(f.payload[0] == TSP1_ERR_ESTOP_ACTIVE);

    uint8_t track[9] = {TSP1_AXIS_AD, 0, 0, 0, 0, 0, 0, 0, 0};
    command(TSP1_T_SET_TRACK, 12, track, 9);
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_NACK);
    assert(f.payload[0] == TSP1_ERR_ESTOP_ACTIVE);

    /* Le bouton physique est encore actif : refus de lever l'arrêt. */
    motor_proto_set_estop_input(&ctx, 1);
    command(TSP1_T_CLEAR_ESTOP, 13, NULL, 0);
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_NACK);
    assert(f.payload[0] == TSP1_ERR_BAD_STATE);

    motor_proto_set_estop_input(&ctx, 0);
    command(TSP1_T_CLEAR_ESTOP, 14, NULL, 0);
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_ACK);

    command(TSP1_T_MOVE, 15, p, 15);
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_ACK);
}

static void test_argument_errors(void)
{
    reset_ctx();
    tsp1_frame_t f;
    uint8_t junk[3] = {1, 2, 3};

    command(0x7Eu, 20, junk, 3);
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_NACK);
    assert(f.payload[0] == TSP1_ERR_UNKNOWN_TYPE);

    command(TSP1_T_MOVE, 21, junk, 3);
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_NACK);
    assert(f.payload[0] == TSP1_ERR_BAD_LEN);

    /* cible hors butées */
    uint8_t p[15];
    build_move(p, TSP1_AXIS_AD, 999999, 0, 800, 400, 0);
    command(TSP1_T_MOVE, 22, p, 15);
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_NACK);
    assert(f.payload[0] == TSP1_ERR_OUT_OF_RANGE);
}

static void test_not_homed_and_busy(void)
{
    reset_ctx();
    ctx.ad.flags &= (uint16_t)~AXIS_F_HOMED;
    uint8_t p[15];
    build_move(p, TSP1_AXIS_AD, 500, 0, 800, 400, 0);
    command(TSP1_T_MOVE, 30, p, 15);

    tsp1_frame_t f;
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_NACK);
    assert(f.payload[0] == TSP1_ERR_NOT_HOMED);

    ctx.ad.flags |= AXIS_F_HOMED;
    command(TSP1_T_MOVE, 31, p, 15);
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_ACK);

    build_move(p, TSP1_AXIS_AD, 800, 0, 800, 400, 0);
    command(TSP1_T_MOVE, 32, p, 15);
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_NACK);
    assert(f.payload[0] == TSP1_ERR_BUSY);

    /* ni suivi ni référencement pendant un mouvement */
    uint8_t track[9] = {TSP1_AXIS_AD, 0x21, 0x1A, 0, 0, 0, 0, 0, 0};
    command(TSP1_T_SET_TRACK, 33, track, 9);
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_NACK);
    assert(f.payload[0] == TSP1_ERR_BUSY);

    uint8_t home[5] = {TSP1_AXIS_AD, 0x90, 0x01, 0x64, 0x00};
    command(TSP1_T_HOME, 34, home, 5);
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_NACK);
    assert(f.payload[0] == TSP1_ERR_BUSY);
}

static void test_tracking(void)
{
    reset_ctx();
    uint8_t p[9];
    p[0] = TSP1_AXIS_AD;
    tsp1_put_i32(&p[1], 6685);
    tsp1_put_i32(&p[5], 0);
    command(TSP1_T_SET_TRACK, 40, p, 9);

    assert(captured_count == 2);
    tsp1_frame_t f;
    assert(decode_at(0, &f));
    assert(f.type == TSP1_T_ACK);
    assert(decode_at(1, &f));
    assert(f.type == TSP1_T_TRACK_STATUS);
    assert(f.len == 9);
    assert(f.payload[0] == TSP1_AXIS_AD);
    assert(tsp1_get_i32(&f.payload[1]) == 6685);
    assert(tsp1_get_i32(&f.payload[5]) == 0);
    assert(ctx.ad.state == AXIS_ST_TRACKING);

    tick_n(1600, 1);
    assert(ctx.ad.pos == 10); /* 6,685 µpas/s × 1,6 s */
    assert(ctx.ad.state == AXIS_ST_TRACKING);

    uint8_t stop[1] = {TSP1_AXIS_AD};
    command(TSP1_T_TRACK_STOP, 41, stop, 1);
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_TRACK_STATUS);
    assert(f.payload[0] == 0);
    assert(ctx.ad.state == AXIS_ST_IDLE);
}

static void test_link_loss_stops_motion(void)
{
    reset_ctx();
    uint8_t p[15];
    build_move(p, TSP1_AXIS_AD, 40000, 0, 800, 400, 0);
    command(TSP1_T_MOVE, 50, p, 15);
    tick_n(300, 1);
    assert(ctx.ad.state == AXIS_ST_MOVING);

    tick_n(4000, 0); /* plus aucune trame : supervision de liaison */

    tsp1_frame_t f;
    assert(decode_at(captured_count - 1, &f));
    assert(f.type == TSP1_T_MOVE_DONE);
    assert(f.payload[9] == MOVE_RESULT_LINK_LOSS);
    assert(ctx.link_loss == 1);
    assert(ctx.ad.state == AXIS_ST_IDLE);
    assert(ctx.ad.pos < 40000);
}

static void test_stop_still_reports_move_done(void)
{
    reset_ctx();
    uint8_t p[15];
    build_move(p, TSP1_AXIS_AD, 40000, 0, 800, 400, 0);
    command(TSP1_T_MOVE, 60, p, 15);
    tick_n(1000, 1);
    assert(ctx.ad.state == AXIS_ST_MOVING);

    uint8_t s[2] = {TSP1_AXIS_AD, 1}; /* arrêt décéléré */
    command(TSP1_T_STOP, 61, s, 2);
    tick_n(4000, 1);

    tsp1_frame_t f;
    int seen_move_done = 0;
    int seen_stop_done = 0;
    for (int i = 0; i < captured_count; i++) {
        if (!decode_at(i, &f)) {
            continue;
        }
        if (f.type == TSP1_T_MOVE_DONE && f.payload[9] == MOVE_RESULT_STOPPED) {
            seen_move_done = 1;
        }
        if (f.type == TSP1_T_STOP_DONE) {
            /* u8 mask + i32 pos_ad + i32 pos_dec = 9 octets */
            assert(f.len == 9);
            assert(f.payload[0] == TSP1_AXIS_AD);
            seen_stop_done = 1;
        }
    }
    assert(seen_move_done);
    assert(seen_stop_done);
    assert(ctx.ad.state == AXIS_ST_IDLE);
    assert(ctx.ad.pos < 40000);
}

int main(void)
{
    test_move_and_reply();
    test_duplicate_seq_is_acked_but_not_reexecuted();
    test_ttl_expired();
    test_status_layout();
    test_estop_blocks_everything();
    test_argument_errors();
    test_not_homed_and_busy();
    test_tracking();
    test_link_loss_stops_motion();
    test_stop_still_reports_move_done();
    printf("motor_proto: 10 tests OK\n");
    return 0;
}
