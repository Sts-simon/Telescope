#ifndef PLANNER_H
#define PLANNER_H

#include <stdint.h>

/* Limites de sécurité électromécaniques du firmware (309 × 16 × 180 /
 * 360 = 1600 µpas/deg). Elles bornent toute consigne, même erronée. */
#define PLANNER_MAX_RATE 800  /* µpas/s   (0,5 °/s) */
#define PLANNER_MAX_ACCEL 400 /* µpas/s²  */

typedef enum {
    PLANNER_MODE_IDLE = 0,
    PLANNER_MODE_POSITION,
    PLANNER_MODE_VELOCITY
} planner_mode_t;

typedef enum {
    PLANNER_PHASE_IDLE = 0,
    PLANNER_PHASE_ACCEL,
    PLANNER_PHASE_DECEL
} planner_phase_t;

typedef struct {
    int32_t pos;      /* position courante, µpas */
    int32_t target;   /* cible du mouvement absolu, µpas */
    int32_t rate;     /* vitesse courante (magnitude), µpas/s */
    int32_t rate_max; /* consigne de vitesse, µpas/s */
    int32_t accel;    /* µpas/s² */
    int32_t limit_min;
    int32_t limit_max;
    int32_t dir;     /* +1 / -1 */
    int32_t vel_rem; /* reste d'intégration de la rampe */
    int64_t step_acc;
    uint8_t mode;
    uint8_t phase;
    uint8_t limit_hit;
} planner_t;

void planner_init(planner_t *p, int32_t pos, int32_t limit_min, int32_t limit_max);
void planner_set_limits(planner_t *p, int32_t limit_min, int32_t limit_max);
void planner_set_position(planner_t *p, int32_t pos);

/* Mouvement absolu. Retourne 0, ou -1 si la cible est hors butées. */
int planner_start_move(planner_t *p, int32_t target, int32_t rate_max, int32_t accel);

/* Vitesse continue (référencement, recherche). dir = ±1. */
void planner_start_jog(planner_t *p, int32_t dir, int32_t rate, int32_t accel);

/* decelerate = 0 : arrêt immédiat ; 1 : rampe de décélération. */
void planner_stop(planner_t *p, int decelerate);

int planner_busy(const planner_t *p);
int32_t planner_remaining(const planner_t *p);

/* Délai théorique jusqu'au prochain pas (µs), 0 à l'arrêt. Utile pour un
 * générateur de pas à timer ; le firmware utilise planner_tick. */
int32_t planner_step_interval_us(const planner_t *p);

/* Avance le profil de dt_us. Retourne le nombre de pas signés générés. */
int32_t planner_tick(planner_t *p, uint32_t dt_us);

/* Accumule une consigne de suivi (µpas/s ×1000) et retourne les pas dus. */
int32_t planner_track_steps(int64_t *acc, int32_t rate_msteps, uint32_t dt_us);

int32_t planner_isqrt_u64(uint64_t v);

#endif /* PLANNER_H */
