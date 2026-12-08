/* Planificateur de mouvement trapézoïdal — portable, arithmétique entière.
 *
 * Principe : au lieu de précalculer une table de délais, on intègre à pas
 * fixe (1 ms par défaut). À chaque tick :
 *   1. la vitesse est rapprochée de la consigne en respectant l'accélération
 *      (le reste de division est conservé : la vitesse moyenne reste exacte
 *      même quand dv < 1 µpas/s par tick) ;
 *   2. la consigne est plafonnée par la vitesse d'arrêt v = sqrt(2·a·d), ce
 *      qui garantit l'absence de dépassement sans calcul flottant ;
 *   3. la position avance de v·dt, accumulé au 1e6.
 *
 * Les butées logicielles sont appliquées ici même : aucun pas ne peut sortir
 * de [limit_min, limit_max], quelle que soit la commande d'origine.
 */
#include "planner.h"

#define PLANNER_ONE_STEP 1000000 /* 1 µpas exprimé en µpas·µs / µs */

static int32_t iabs32(int32_t v)
{
    return (v < 0) ? -v : v;
}

int32_t planner_isqrt_u64(uint64_t v)
{
    uint64_t rem = 0;
    uint64_t root = 0;
    for (int i = 31; i >= 0; i--) {
        root <<= 1;
        rem = (rem << 2) | ((v >> (unsigned)(2 * i)) & 3u);
        if (root < rem) {
            rem -= root + 1u;
            root += 2u;
        }
    }
    return (int32_t)(root >> 1);
}

static int32_t clamp_rate(int32_t rate)
{
    if (rate > PLANNER_MAX_RATE) {
        return PLANNER_MAX_RATE;
    }
    if (rate < 1) {
        return 1;
    }
    return rate;
}

static int32_t clamp_accel(int32_t accel)
{
    if (accel <= 0 || accel > PLANNER_MAX_ACCEL) {
        return PLANNER_MAX_ACCEL;
    }
    return accel;
}

void planner_init(planner_t *p, int32_t pos, int32_t limit_min, int32_t limit_max)
{
    p->pos = pos;
    p->target = pos;
    p->rate = 0;
    p->rate_max = 0;
    p->accel = PLANNER_MAX_ACCEL;
    p->limit_min = limit_min;
    p->limit_max = limit_max;
    p->dir = 1;
    p->vel_rem = 0;
    p->step_acc = 0;
    p->mode = PLANNER_MODE_IDLE;
    p->phase = PLANNER_PHASE_IDLE;
    p->limit_hit = 0;
}

void planner_set_limits(planner_t *p, int32_t limit_min, int32_t limit_max)
{
    p->limit_min = limit_min;
    p->limit_max = limit_max;
}

void planner_set_position(planner_t *p, int32_t pos)
{
    p->pos = pos;
    p->target = pos;
    p->step_acc = 0;
    p->rate = 0;
    p->mode = PLANNER_MODE_IDLE;
    p->phase = PLANNER_PHASE_IDLE;
}

int planner_start_move(planner_t *p, int32_t target, int32_t rate_max, int32_t accel)
{
    if (target < p->limit_min || target > p->limit_max) {
        return -1;
    }
    if (rate_max <= 0 || accel <= 0) {
        return -1;
    }
    p->mode = PLANNER_MODE_POSITION;
    p->target = target;
    p->rate_max = clamp_rate(rate_max);
    p->accel = clamp_accel(accel);
    p->dir = (target >= p->pos) ? 1 : -1;
    p->rate = 0;
    p->vel_rem = 0;
    p->step_acc = 0;
    p->limit_hit = 0;
    p->phase = PLANNER_PHASE_ACCEL;
    if (target == p->pos) {
        p->mode = PLANNER_MODE_IDLE;
        p->phase = PLANNER_PHASE_IDLE;
    }
    return 0;
}

void planner_start_jog(planner_t *p, int32_t dir, int32_t rate, int32_t accel)
{
    p->mode = PLANNER_MODE_VELOCITY;
    p->dir = (dir < 0) ? -1 : 1;
    p->rate_max = clamp_rate(rate);
    p->accel = clamp_accel(accel);
    p->rate = 0;
    p->vel_rem = 0;
    p->step_acc = 0;
    p->limit_hit = 0;
    p->phase = PLANNER_PHASE_ACCEL;
}

void planner_stop(planner_t *p, int decelerate)
{
    if (!decelerate) {
        p->rate = 0;
        p->vel_rem = 0;
        p->step_acc = 0;
        p->mode = PLANNER_MODE_IDLE;
        p->phase = PLANNER_PHASE_IDLE;
        return;
    }
    /* Consigne nulle : le tick suivant décélère puis repasse en IDLE. */
    p->mode = PLANNER_MODE_VELOCITY;
    p->rate_max = 0;
    p->phase = PLANNER_PHASE_DECEL;
}

int planner_busy(const planner_t *p)
{
    return p->mode != PLANNER_MODE_IDLE;
}

int32_t planner_remaining(const planner_t *p)
{
    return iabs32(p->target - p->pos);
}

int32_t planner_step_interval_us(const planner_t *p)
{
    if (p->rate <= 0) {
        return 0;
    }
    return 1000000 / p->rate;
}

int32_t planner_tick(planner_t *p, uint32_t dt_us)
{
    if (dt_us == 0u || p->mode == PLANNER_MODE_IDLE) {
        return 0;
    }

    int32_t dist = 0;
    int32_t wanted = 0;

    if (p->mode == PLANNER_MODE_POSITION) {
        int32_t rem = p->target - p->pos;
        if (rem != 0) {
            p->dir = (rem > 0) ? 1 : -1;
        }
        dist = iabs32(rem);
        /* Vitesse maximale permettant encore de s'arrêter : sqrt(2·a·d). */
        int32_t v_stop = planner_isqrt_u64(2u * (uint64_t)p->accel * (uint64_t)dist);
        if (v_stop < 1) {
            v_stop = 1;
        }
        wanted = (v_stop < p->rate_max) ? v_stop : p->rate_max;
        p->phase = (wanted < p->rate_max) ? PLANNER_PHASE_DECEL : PLANNER_PHASE_ACCEL;
    } else {
        wanted = p->rate_max;
        p->phase = (wanted >= p->rate) ? PLANNER_PHASE_ACCEL : PLANNER_PHASE_DECEL;
    }

    /* Rampe de vitesse ; le reste conserve les fractions de µpas/s. */
    p->vel_rem += (int32_t)((int64_t)p->accel * (int64_t)dt_us);
    int32_t dv = p->vel_rem / PLANNER_ONE_STEP;
    p->vel_rem -= dv * PLANNER_ONE_STEP;
    if (p->rate < wanted) {
        p->rate += dv;
        if (p->rate > wanted) {
            p->rate = wanted;
        }
    } else if (p->rate > wanted) {
        p->rate -= dv;
        if (p->rate < wanted) {
            p->rate = wanted;
        }
    }

    /* Intégration : v [µpas/s] × dt [µs] = µpas × 1e6. */
    p->step_acc += (int64_t)p->rate * (int64_t)dt_us;
    int32_t steps = (int32_t)(p->step_acc / PLANNER_ONE_STEP);
    p->step_acc -= (int64_t)steps * PLANNER_ONE_STEP;

    if (p->mode == PLANNER_MODE_POSITION && steps > dist) {
        steps = dist;
    }

    int32_t next = p->pos + ((p->dir > 0) ? steps : -steps);
    if (next > p->limit_max) {
        next = p->limit_max;
        p->limit_hit = 1;
    } else if (next < p->limit_min) {
        next = p->limit_min;
        p->limit_hit = 1;
    }
    steps = next - p->pos;
    p->pos = next;

    if (p->limit_hit) {
        p->rate = 0;
        p->step_acc = 0;
        p->mode = PLANNER_MODE_IDLE;
        p->phase = PLANNER_PHASE_IDLE;
        return steps;
    }

    if (p->mode == PLANNER_MODE_POSITION && p->pos == p->target) {
        p->rate = 0;
        p->step_acc = 0;
        p->mode = PLANNER_MODE_IDLE;
        p->phase = PLANNER_PHASE_IDLE;
    } else if (p->mode == PLANNER_MODE_VELOCITY && p->rate_max == 0 && p->rate == 0) {
        p->mode = PLANNER_MODE_IDLE;
        p->phase = PLANNER_PHASE_IDLE;
    }
    return steps;
}

int32_t planner_track_steps(int64_t *acc, int32_t rate_msteps, uint32_t dt_us)
{
    /* rate en µpas/s ×1000 : rate·dt / 1e9 donne des µpas. */
    *acc += (int64_t)rate_msteps * (int64_t)dt_us;
    int64_t steps = *acc / 1000000000LL;
    *acc -= steps * 1000000000LL;
    return (int32_t)steps;
}
