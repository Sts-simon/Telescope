/* Tests hôte du planificateur trapézoïdal (aucune dépendance ESP-IDF). */
#include <assert.h>
#include <stdio.h>

#include "planner.h"

static void test_isqrt(void)
{
    assert(planner_isqrt_u64(0) == 0);
    assert(planner_isqrt_u64(1) == 1);
    assert(planner_isqrt_u64(800) == 28); /* 28² = 784, 29² = 841 */
    assert(planner_isqrt_u64(640000) == 800);
}

static void test_move_reaches_target(void)
{
    planner_t p;
    planner_init(&p, 0, -288000, 288000);
    assert(planner_start_move(&p, 16000, 800, 400) == 0);

    int32_t prev = p.pos;
    int32_t max_rate = 0;
    int iter = 0;
    while (planner_busy(&p) && iter < 200000) {
        int32_t steps = planner_tick(&p, 1000);
        assert(p.pos >= prev);   /* monotone croissant */
        assert(p.pos <= 16000);  /* jamais au-delà de la cible */
        assert(p.pos - prev <= 1);
        assert(steps <= 1);
        prev = p.pos;
        if (p.rate > max_rate) {
            max_rate = p.rate;
        }
        iter++;
    }
    assert(!planner_busy(&p));
    assert(p.pos == 16000);
    assert(max_rate <= PLANNER_MAX_RATE);
    assert(iter > 100);
}

static void test_accel_limited_start(void)
{
    planner_t p;
    planner_init(&p, 0, -288000, 288000);
    assert(planner_start_move(&p, 16000, 800, 400) == 0);

    for (int i = 0; i < 10; i++) {
        (void)planner_tick(&p, 1000);
    }
    /* a·t = 400 µpas/s² × 10 ms = 4 µpas/s (tolérance d'un pas de rampe). */
    assert(p.rate <= 5);
    assert(p.rate >= 1);
    assert(p.pos <= 2);
}

static void test_deceleration_before_target(void)
{
    planner_t p;
    planner_init(&p, 0, -288000, 288000);
    assert(planner_start_move(&p, 16000, 800, 400) == 0);

    int saw_decel = 0;
    int32_t decel_pos = -1;
    int32_t decel_rate = 0;
    while (planner_busy(&p)) {
        (void)planner_tick(&p, 1000);
        if (!saw_decel && p.phase == PLANNER_PHASE_DECEL) {
            saw_decel = 1;
            decel_pos = p.pos;
            decel_rate = p.rate;
        }
    }
    assert(saw_decel);
    assert(decel_pos < 16000);
    assert(decel_rate >= 700);
    /* Distance d'arrêt théorique v²/(2a) = 800 µpas. */
    assert(16000 - decel_pos < 1200);
    assert(p.pos == 16000);
    assert(p.rate == 0);
}

static void test_negative_direction(void)
{
    planner_t p;
    planner_init(&p, 0, -288000, 288000);
    assert(planner_start_move(&p, -3000, 800, 400) == 0);
    int iter = 0;
    while (planner_busy(&p) && iter < 100000) {
        int32_t steps = planner_tick(&p, 1000);
        assert(steps <= 0);
        assert(p.pos >= -3000);
        iter++;
    }
    assert(p.pos == -3000);
}

static void test_start_move_out_of_limits(void)
{
    planner_t p;
    planner_init(&p, 0, -1000, 1000);
    assert(planner_start_move(&p, 1001, 800, 400) == -1);
    assert(planner_start_move(&p, -1001, 800, 400) == -1);
    assert(planner_start_move(&p, 500, 0, 400) == -1);
    assert(planner_start_move(&p, 500, 800, 0) == -1);
    assert(!planner_busy(&p));
}

static void test_jog_stops_at_limit(void)
{
    planner_t p;
    planner_init(&p, 900, -1000, 1000);
    planner_start_jog(&p, 1, 800, 400);

    int iter = 0;
    while (!p.limit_hit && iter < 100000) {
        (void)planner_tick(&p, 1000);
        assert(p.pos <= 1000);
        iter++;
    }
    assert(p.limit_hit == 1);
    assert(p.pos == 1000);
    assert(!planner_busy(&p));
    assert(planner_tick(&p, 1000) == 0);
}

static void test_jog_decelerates_on_stop(void)
{
    planner_t p;
    planner_init(&p, 0, -288000, 288000);
    planner_start_jog(&p, 1, 800, 400);
    for (int i = 0; i < 4000; i++) {
        (void)planner_tick(&p, 1000);
    }
    assert(p.rate >= 790);

    planner_stop(&p, 1);
    int iter = 0;
    while (planner_busy(&p) && iter < 5000) {
        (void)planner_tick(&p, 1000);
        iter++;
    }
    assert(!planner_busy(&p));
    assert(p.rate == 0);
    /* Décélération en ~2 s à 400 µpas/s² : moins de 1 000 µpas parcourus. */
    assert(iter > 1000 && iter < 3000);
}

static void test_tracking_steps(void)
{
    int64_t acc = 0;
    int32_t total = 0;
    for (int i = 0; i < 150; i++) {
        total += planner_track_steps(&acc, 6685, 1000);
    }
    assert(total == 1); /* 6,685 µpas/s × 0,15 s */

    for (int i = 0; i < 850; i++) {
        total += planner_track_steps(&acc, 6685, 1000);
    }
    assert(total == 6); /* 6,685 µpas/s × 1 s */

    acc = 0;
    total = 0;
    for (int i = 0; i < 1000; i++) {
        total += planner_track_steps(&acc, -6685, 1000);
    }
    assert(total == -6);

    /* Une consigne nulle ne génère jamais de pas, même avec un reste. */
    acc = 999999999;
    assert(planner_track_steps(&acc, 0, 1000) == 0);
    assert(acc == 999999999);
}

static void test_step_interval(void)
{
    planner_t p;
    planner_init(&p, 0, -288000, 288000);
    assert(planner_step_interval_us(&p) == 0);
    planner_start_jog(&p, 1, 800, 400);
    for (int i = 0; i < 4000; i++) {
        (void)planner_tick(&p, 1000);
    }
    assert(planner_step_interval_us(&p) == 1250); /* 1/800 s */
}

int main(void)
{
    test_isqrt();
    test_move_reaches_target();
    test_accel_limited_start();
    test_deceleration_before_target();
    test_negative_direction();
    test_start_move_out_of_limits();
    test_jog_stops_at_limit();
    test_jog_decelerates_on_stop();
    test_tracking_steps();
    test_step_interval();
    printf("planner: 10 tests OK\n");
    return 0;
}
