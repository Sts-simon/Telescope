/* Tests hôte de l'état d'axe : référencement, butées, suivi.
 * Aucun matériel : le capteur Home est simulé par un seuil de position.
 */
#include <assert.h>
#include <stdio.h>

#include "axis.h"

#define HOME_SENSOR_POS (-5000)
#define HOME_OFFSET_TEST 3200

static void home_axis(axis_t *a, int32_t sensor_threshold)
{
    uint32_t now = 0;
    assert(axis_start_home(a, 0) == 0);
    int iter = 0;
    while (a->state == AXIS_ST_HOMING && iter < 400000) {
        uint8_t sensor = (a->pos <= sensor_threshold) ? 1u : 0u;
        now += 1;
        (void)axis_tick(a, sensor, now, 1);
        iter++;
    }
    assert(a->state == AXIS_ST_IDLE);
    assert(iter < 400000);
}

static void test_homing_reaches_offset(void)
{
    axis_t a;
    axis_init(&a, 0, -288000, 288000);
    a.home_offset = HOME_OFFSET_TEST;

    home_axis(&a, HOME_SENSOR_POS);

    assert(a.home_phase == HOME_PHASE_OK);
    assert((a.flags & AXIS_F_HOMED) != 0u);
    assert(a.pos == HOME_OFFSET_TEST);
    assert(a.planner.pos == HOME_OFFSET_TEST);
    assert(a.move_result == 0);
}

static void test_move_requires_homing(void)
{
    axis_t a;
    axis_init(&a, 0, -288000, 288000);
    assert(axis_move_abs(&a, 1600, 800, 400) == TSP1_ERR_NOT_HOMED);
    assert(axis_set_track(&a, 6685) == TSP1_ERR_NOT_HOMED);
}

static void test_move_out_of_range(void)
{
    axis_t a;
    axis_init(&a, 0, -10000, 10000);
    a.home_offset = HOME_OFFSET_TEST;
    home_axis(&a, HOME_SENSOR_POS);

    assert(axis_move_abs(&a, 10001, 800, 400) == TSP1_ERR_OUT_OF_RANGE);
    assert(axis_move_abs(&a, -10001, 800, 400) == TSP1_ERR_OUT_OF_RANGE);
    assert(axis_move_abs(&a, 9000, 800, 400) == 0);
    assert(axis_move_abs(&a, 100, 800, 400) == TSP1_ERR_BUSY);
}

static void test_move_reaches_target(void)
{
    axis_t a;
    axis_init(&a, 0, -288000, 288000);
    a.home_offset = HOME_OFFSET_TEST;
    home_axis(&a, HOME_SENSOR_POS);

    assert(axis_move_abs(&a, 10000, 800, 400) == 0);
    uint32_t now = 100000;
    int iter = 0;
    while (a.state == AXIS_ST_MOVING && iter < 200000) {
        now += 1;
        (void)axis_tick(&a, 0, now, 1);
        assert(a.pos <= 10000);
        iter++;
    }
    assert(a.state == AXIS_ST_IDLE);
    assert(a.pos == 10000);
    assert(a.move_result == 0);
    assert(axis_rate_msteps(&a) == 0);
}

static void test_soft_limit_enforced_while_moving(void)
{
    axis_t a;
    axis_init(&a, 0, -10000, 10000);
    a.home_offset = HOME_OFFSET_TEST;
    home_axis(&a, HOME_SENSOR_POS);

    assert(axis_move_abs(&a, 9999, 800, 400) == 0);
    /* Les butées se resserrent pendant le mouvement : le planificateur doit
     * s'arrêter en butée, sans jamais la dépasser. */
    axis_set_limits(&a, -10000, 5000);

    uint32_t now = 200000;
    int iter = 0;
    while (a.state == AXIS_ST_MOVING && iter < 200000) {
        now += 1;
        (void)axis_tick(&a, 0, now, 1);
        assert(a.pos <= 5000);
        iter++;
    }
    assert(a.state == AXIS_ST_IDLE);
    assert(a.pos == 5000);
    assert(a.limit_hit == 1);
    assert(a.move_result == 2);
}

static void test_immediate_stop(void)
{
    axis_t a;
    axis_init(&a, 0, -288000, 288000);
    a.home_offset = HOME_OFFSET_TEST;
    home_axis(&a, HOME_SENSOR_POS);

    assert(axis_move_abs(&a, -50000, 800, 400) == 0);
    uint32_t now = 300000;
    for (int i = 0; i < 500; i++) {
        now += 1;
        (void)axis_tick(&a, 0, now, 1);
    }
    assert(a.state == AXIS_ST_MOVING);
    int32_t stopped_at = a.pos;

    axis_stop(&a, 0); /* arrêt d'urgence logiciel */
    assert(a.state == AXIS_ST_IDLE);
    assert(a.move_result == 1);
    for (int i = 0; i < 100; i++) {
        now += 1;
        assert(axis_tick(&a, 0, now, 1) == 0);
    }
    assert(a.pos == stopped_at);
}

static void test_tracking_and_limit(void)
{
    axis_t a;
    axis_init(&a, 0, -10000, 10000);
    a.home_offset = 0;
    home_axis(&a, HOME_SENSOR_POS);
    int32_t start = a.pos;

    assert(axis_set_track(&a, 800000) == 0); /* 0,8 µpas/ms */
    assert(a.state == AXIS_ST_TRACKING);

    uint32_t now = 400000;
    int32_t moved = 0;
    for (int i = 0; i < 100; i++) {
        now += 1;
        moved += axis_tick(&a, 0, now, 1);
    }
    assert(moved > 0);
    assert(a.pos > start);
    assert(axis_rate_msteps(&a) == 800000);

    /* Une butée atteinte arrête le suivi, sans la franchir. La butée est
     * posée juste devant la position courante, en cours de suivi. */
    int32_t limit_from = a.pos;
    axis_set_limits(&a, limit_from - 1000, limit_from + 6);
    int iter = 0;
    while (a.state == AXIS_ST_TRACKING && iter < 1000) {
        now += 1;
        (void)axis_tick(&a, 0, now, 1);
        iter++;
    }
    assert(a.state == AXIS_ST_IDLE);
    assert(a.pos <= limit_from + 6);
    assert(a.pos >= limit_from);
    assert(a.limit_hit == 1);
    assert(a.track_rate_msteps == 0);
}

static void test_home_failure_on_limit(void)
{
    axis_t a;
    axis_init(&a, 0, -1000, 1000);
    uint32_t now = 0;
    assert(axis_start_home(&a, 0) == 0);
    int iter = 0;
    while (a.state == AXIS_ST_HOMING && iter < 100000) {
        now += 1;
        (void)axis_tick(&a, 0, now, 1); /* capteur jamais actif */
        iter++;
    }
    assert(a.state == AXIS_ST_IDLE);
    assert(a.home_phase == HOME_PHASE_FAILED);
    assert(a.home_result == HOME_ERR_SENSOR);
    assert((a.flags & AXIS_F_HOMED) == 0u);
    assert(a.pos == -1000);
}

static void test_home_timeout(void)
{
    axis_t a;
    axis_init(&a, 0, -10000000, 10000000);
    a.home_timeout_ms = 3000;
    uint32_t now = 0;
    assert(axis_start_home(&a, 0) == 0);
    int iter = 0;
    while (a.state == AXIS_ST_HOMING && iter < 10000) {
        now += 1;
        (void)axis_tick(&a, 0, now, 1);
        iter++;
    }
    assert(a.home_phase == HOME_PHASE_FAILED);
    assert(a.home_result == HOME_ERR_TIMEOUT);
    assert(iter >= 3000);
}

int main(void)
{
    test_homing_reaches_offset();
    test_move_requires_homing();
    test_move_out_of_range();
    test_move_reaches_target();
    test_soft_limit_enforced_while_moving();
    test_immediate_stop();
    test_tracking_and_limit();
    test_home_failure_on_limit();
    test_home_timeout();
    printf("axis: 9 tests OK\n");
    return 0;
}
