/* État d'un axe : position en micro-pas, référencement, butées, suivi.
 * Portable : n'inclut que tsp1.h et la bibliothèque standard.
 */
#include "axis.h"

#include <string.h>

static void axis_clear_homed(axis_t *a)
{
    a->flags &= (uint16_t)~AXIS_F_HOMED;
}

static void axis_fail_home(axis_t *a, uint8_t result)
{
    planner_stop(&a->planner, 0);
    a->state = AXIS_ST_IDLE;
    a->home_phase = HOME_PHASE_FAILED;
    a->home_result = result;
    axis_clear_homed(a);
}

void axis_init(axis_t *a, int32_t pos, int32_t limit_min, int32_t limit_max)
{
    memset(a, 0, sizeof *a);
    planner_init(&a->planner, pos, limit_min, limit_max);
    a->pos = pos;
    a->home_offset = 0;
    a->home_max_travel = 40000; /* 25° de recherche maximum */
    a->home_timeout_ms = 180000;
    a->home_rate_search = 400;
    a->home_rate_backoff = 100;
    a->state = AXIS_ST_IDLE;
    a->home_phase = HOME_PHASE_IDLE;
}

void axis_set_limits(axis_t *a, int32_t limit_min, int32_t limit_max)
{
    planner_set_limits(&a->planner, limit_min, limit_max);
}

int axis_move_abs(axis_t *a, int32_t target, int32_t rate, int32_t accel)
{
    if ((a->flags & AXIS_F_HOMED) == 0u) {
        return TSP1_ERR_NOT_HOMED;
    }
    if (a->state == AXIS_ST_HOMING || a->state == AXIS_ST_MOVING) {
        return TSP1_ERR_BUSY;
    }
    /* Un déplacement annule le suivi : le CM4 le redemandera explicitement. */
    a->track_rate_msteps = 0;
    a->track_acc = 0;
    if (planner_start_move(&a->planner, target, rate, accel) != 0) {
        return TSP1_ERR_OUT_OF_RANGE;
    }
    a->limit_hit = 0;
    a->move_result = 0;
    a->state = (target == a->pos) ? AXIS_ST_IDLE : AXIS_ST_MOVING;
    return 0;
}

int axis_start_home(axis_t *a, uint32_t now_ms)
{
    if (a->state == AXIS_ST_MOVING || a->state == AXIS_ST_HOMING) {
        return TSP1_ERR_BUSY;
    }
    axis_clear_homed(a);
    a->track_rate_msteps = 0;
    a->track_acc = 0;
    a->home_phase = HOME_PHASE_SEARCH;
    a->home_start_ms = now_ms;
    a->home_phase_travel = 0;
    a->home_result = 0;
    a->limit_hit = 0;
    a->state = AXIS_ST_HOMING;
    /* Recherche vers les positions négatives : le capteur Home est en butée
     * basse du débattement mécanique. */
    planner_start_jog(&a->planner, -1, a->home_rate_search, PLANNER_MAX_ACCEL);
    return 0;
}

void axis_home_abort(axis_t *a)
{
    if (a->state != AXIS_ST_HOMING) {
        return;
    }
    planner_stop(&a->planner, 0);
    a->home_phase = HOME_PHASE_FAILED;
    a->home_result = HOME_ERR_SENSOR;
    a->state = AXIS_ST_IDLE;
    axis_clear_homed(a);
}

int axis_set_track(axis_t *a, int32_t rate_msteps)
{
    if ((a->flags & AXIS_F_HOMED) == 0u) {
        return TSP1_ERR_NOT_HOMED;
    }
    if (rate_msteps > TRACK_MAX_MSTEPS) {
        rate_msteps = TRACK_MAX_MSTEPS;
    } else if (rate_msteps < -TRACK_MAX_MSTEPS) {
        rate_msteps = -TRACK_MAX_MSTEPS;
    }
    a->track_rate_msteps = rate_msteps;
    a->track_acc = 0;
    if (rate_msteps == 0) {
        if (a->state == AXIS_ST_TRACKING) {
            a->state = AXIS_ST_IDLE;
        }
        return 0;
    }
    if (a->state == AXIS_ST_MOVING || a->state == AXIS_ST_HOMING) {
        return TSP1_ERR_BUSY;
    }
    a->state = AXIS_ST_TRACKING;
    a->limit_hit = 0;
    return 0;
}

void axis_stop(axis_t *a, int decelerate)
{
    planner_stop(&a->planner, decelerate);
    if (decelerate && a->state == AXIS_ST_MOVING) {
        /* L'axe reste MOVING jusqu'à l'arrêt effectif : move_result = 1. */
        a->move_result = 1;
        return;
    }
    if (a->state == AXIS_ST_MOVING) {
        a->move_result = 1;
    }
    a->track_rate_msteps = 0;
    a->track_acc = 0;
    a->state = AXIS_ST_IDLE;
}

void axis_abort(axis_t *a, uint8_t result)
{
    planner_stop(&a->planner, 1);
    a->move_result = result;
    a->track_rate_msteps = 0;
    a->track_acc = 0;
    if (a->state == AXIS_ST_HOMING) {
        a->home_phase = HOME_PHASE_FAILED;
        a->home_result = HOME_ERR_SENSOR;
        axis_clear_homed(a);
    }
    if (a->state != AXIS_ST_MOVING) {
        a->state = AXIS_ST_IDLE;
    }
}

/* Séquence de référencement à trois phases :
 *   SEARCH   : jog négatif rapide jusqu'au capteur ;
 *   BACKOFF  : jog positif lent jusqu'au relâchement (décollement du capteur) ;
 *   APPROACH : jog négatif lent jusqu'au front avant, puis position = offset.
 * L'arrêt sur capteur est immédiat (pas de décélération) : à 0,5 °/s le
 * dépassement resterait inférieur à un micro-pas, et une décélération
 * fausserait la référence.
 */
static int32_t axis_home_tick(axis_t *a, uint8_t sensor, uint32_t now_ms, uint32_t dt_us)
{
    if (now_ms - a->home_start_ms > a->home_timeout_ms) {
        axis_fail_home(a, HOME_ERR_TIMEOUT);
        return 0;
    }

    switch (a->home_phase) {
    case HOME_PHASE_SEARCH:
        if (sensor) {
            planner_stop(&a->planner, 0);
            a->pos = a->planner.pos;
            a->home_phase_travel = 0;
            a->home_phase = HOME_PHASE_BACKOFF;
            planner_start_jog(&a->planner, 1, a->home_rate_backoff, PLANNER_MAX_ACCEL);
            return 0;
        }
        if (a->planner.limit_hit) {
            axis_fail_home(a, HOME_ERR_SENSOR);
            return 0;
        }
        break;

    case HOME_PHASE_BACKOFF:
        if (!sensor) {
            planner_stop(&a->planner, 0);
            a->pos = a->planner.pos;
            a->home_phase_travel = 0;
            a->home_phase = HOME_PHASE_APPROACH;
            planner_start_jog(&a->planner, -1, a->home_rate_backoff, PLANNER_MAX_ACCEL);
            return 0;
        }
        if (a->home_phase_travel > a->home_max_travel) {
            axis_fail_home(a, HOME_ERR_SENSOR);
            return 0;
        }
        break;

    case HOME_PHASE_APPROACH:
        if (sensor) {
            planner_stop(&a->planner, 0);
            a->pos = a->home_offset;
            planner_set_position(&a->planner, a->home_offset);
            a->home_phase = HOME_PHASE_OK;
            a->home_result = 0;
            a->flags |= AXIS_F_HOMED;
            a->state = AXIS_ST_IDLE;
            return 0;
        }
        if (a->home_phase_travel > a->home_max_travel) {
            axis_fail_home(a, HOME_ERR_SENSOR);
            return 0;
        }
        break;

    default:
        a->state = AXIS_ST_IDLE;
        return 0;
    }

    int32_t steps = planner_tick(&a->planner, dt_us);
    a->pos = a->planner.pos;
    if (steps != 0) {
        a->home_phase_travel += (steps < 0) ? -steps : steps;
    }
    return steps;
}

int32_t axis_tick(axis_t *a, uint8_t home_sensor, uint32_t now_ms, uint32_t dt_ms)
{
    uint32_t dt_us = dt_ms * 1000u;
    int32_t steps = 0;

    if (home_sensor != 0u) {
        a->flags |= AXIS_F_HOME_SENSOR;
    } else {
        a->flags &= (uint16_t)~AXIS_F_HOME_SENSOR;
    }

    switch (a->state) {
    case AXIS_ST_MOVING:
        steps = planner_tick(&a->planner, dt_us);
        a->pos = a->planner.pos;
        if (a->planner.limit_hit) {
            a->limit_hit = 1;
        }
        if (!planner_busy(&a->planner)) {
            a->state = AXIS_ST_IDLE;
            if (a->limit_hit != 0u) {
                a->move_result = 2; /* butée atteinte */
            }
        }
        break;

    case AXIS_ST_HOMING:
        steps = axis_home_tick(a, home_sensor, now_ms, dt_us);
        if (a->home_phase == HOME_PHASE_FAILED) {
            steps = 0;
        }
        break;

    case AXIS_ST_TRACKING: {
        int32_t s = planner_track_steps(&a->track_acc, a->track_rate_msteps, dt_us);
        if (s != 0) {
            int32_t next = a->pos + s;
            if (next > a->planner.limit_max || next < a->planner.limit_min) {
                /* Le suivi ne force jamais une butée : le pas est refusé et
                 * le suivi s'arrête (la position ne bouge pas). */
                a->track_rate_msteps = 0;
                a->track_acc = 0;
                a->limit_hit = 1;
                a->state = AXIS_ST_IDLE;
                s = 0;
            } else {
                a->pos = next;
                a->planner.pos = next;
            }
        }
        steps = s;
        break;
    }

    default:
        /* axe immobile : on résorbe une éventuelle décélération */
        if (planner_busy(&a->planner)) {
            steps = planner_tick(&a->planner, dt_us);
            a->pos = a->planner.pos;
        }
        break;
    }

    if (a->pos <= a->planner.limit_min) {
        a->flags |= AXIS_F_LIMIT_MIN;
    } else {
        a->flags &= (uint16_t)~AXIS_F_LIMIT_MIN;
    }
    if (a->pos >= a->planner.limit_max) {
        a->flags |= AXIS_F_LIMIT_MAX;
    } else {
        a->flags &= (uint16_t)~AXIS_F_LIMIT_MAX;
    }
    if (a->state == AXIS_ST_MOVING || a->state == AXIS_ST_HOMING) {
        a->flags |= AXIS_F_MOVING;
    } else {
        a->flags &= (uint16_t)~AXIS_F_MOVING;
    }
    return steps;
}

int32_t axis_rate_msteps(const axis_t *a)
{
    if (a->state == AXIS_ST_TRACKING) {
        return a->track_rate_msteps;
    }
    if (a->state == AXIS_ST_MOVING) {
        return a->planner.rate * a->planner.dir * 1000;
    }
    return 0;
}

uint8_t axis_state(const axis_t *a)
{
    switch (a->state) {
    case AXIS_ST_MOVING:
        return 1;
    case AXIS_ST_HOMING:
        return 2;
    case AXIS_ST_TRACKING:
        return 3;
    case AXIS_ST_ERROR:
        return 4;
    default:
        return 0;
    }
}
