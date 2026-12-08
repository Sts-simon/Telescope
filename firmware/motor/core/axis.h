#ifndef AXIS_H
#define AXIS_H

#include <stdint.h>

#include "planner.h"
#include "tsp1.h"

/* Drapeaux d'un axe, sérialisés tels quels dans STATUS. */
#define AXIS_F_HOMED 0x0001u
#define AXIS_F_HOME_SENSOR 0x0002u
#define AXIS_F_LIMIT_MIN 0x0004u
#define AXIS_F_LIMIT_MAX 0x0008u
#define AXIS_F_MOVING 0x0010u
#define AXIS_F_DRIVER_FAULT 0x0020u
#define AXIS_F_STALL 0x0040u

/* Vitesse de suivi maximale autorisée (µpas/s ×1000). */
#define TRACK_MAX_MSTEPS 800000

/* Résultats HOME_DONE (docs/protocole-uart.md §4). */
#define HOME_ERR_SENSOR 1u
#define HOME_ERR_TIMEOUT 2u

typedef enum {
    AXIS_ST_IDLE = 0,
    AXIS_ST_MOVING,
    AXIS_ST_HOMING,
    AXIS_ST_TRACKING,
    AXIS_ST_ERROR
} axis_state_t;

typedef enum {
    HOME_PHASE_IDLE = 0,
    HOME_PHASE_SEARCH,
    HOME_PHASE_BACKOFF,
    HOME_PHASE_APPROACH,
    HOME_PHASE_OK,
    HOME_PHASE_FAILED
} axis_home_phase_t;

typedef struct {
    planner_t planner;
    int32_t pos;              /* µpas (recopie de planner.pos) */
    int32_t track_rate_msteps; /* µpas/s ×1000 */
    int64_t track_acc;
    int32_t home_offset;      /* position attribuée au capteur */
    int32_t home_max_travel;  /* µpas parcourus autorisés par phase */
    int32_t home_phase_travel;
    int32_t home_rate_search;
    int32_t home_rate_backoff;
    uint32_t home_start_ms;
    uint32_t home_timeout_ms;
    uint8_t state;
    uint8_t home_phase;
    uint8_t home_result;
    uint8_t move_result;
    uint8_t limit_hit;
    uint16_t flags;
} axis_t;

void axis_init(axis_t *a, int32_t pos, int32_t limit_min, int32_t limit_max);
void axis_set_limits(axis_t *a, int32_t limit_min, int32_t limit_max);

/* Retourne 0 ou un code TSP1_ERR_* (NOT_HOMED, BUSY, OUT_OF_RANGE). */
int axis_move_abs(axis_t *a, int32_t target, int32_t rate, int32_t accel);
int axis_start_home(axis_t *a, uint32_t now_ms);
void axis_home_abort(axis_t *a);
int axis_set_track(axis_t *a, int32_t rate_msteps);
void axis_stop(axis_t *a, int decelerate);

/* Arrêt et raison transmise dans MOVE_DONE.result. */
void axis_abort(axis_t *a, uint8_t result);

/* Avance l'axe de dt_ms et retourne les pas signés à générer. */
int32_t axis_tick(axis_t *a, uint8_t home_sensor, uint32_t now_ms, uint32_t dt_ms);

int32_t axis_rate_msteps(const axis_t *a);
uint8_t axis_state(const axis_t *a);

#endif /* AXIS_H */
