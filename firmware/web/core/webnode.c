/* webnode.c — implémentation du relais HTTP ↔ UART (portable, sans IDF). */
#include "webnode.h"

#include <stdio.h>
#include <string.h>

/* Corps JSON produit localement lorsqu'aucune réponse du CM4 n'est
 * disponible. Format identique à docs/api.md. */
#define ERR_JSON_LINK \
    "{\"ok\":false,\"error\":{\"code\":\"LINK\",\"message\":\"%s\"}}"
#define ERR_JSON_INTERNAL \
    "{\"ok\":false,\"error\":{\"code\":\"INTERNAL\",\"message\":\"%s\"}}"

static int32_t deadline_passed(uint32_t now_ms, uint32_t deadline_ms)
{
    return (int32_t)(now_ms - deadline_ms) >= 0;
}

/* ------------------------------------------------------------------ */
/* Trames de contrôle                                                  */
/* ------------------------------------------------------------------ */

static void ctrl_push(webnode_t *n, uint8_t type, uint8_t flags, uint8_t seq,
                      const uint8_t *payload, uint8_t len)
{
    webnode_ctrl_t *slot;

    if (len > sizeof(n->ctrl[0].payload)) {
        len = (uint8_t)sizeof(n->ctrl[0].payload);
    }
    if (n->ctrl_count == WEBNODE_CTRL_QUEUE) {
        /* File pleine : on sacrifie la trame la plus ancienne (un ACK
         * périmé n'a plus d'utilité) pour ne jamais perdre un ACK récent. */
        n->ctrl_head = (uint8_t)((n->ctrl_head + 1u) % WEBNODE_CTRL_QUEUE);
        n->ctrl_count--;
        n->dropped_ctrl++;
    }
    slot = &n->ctrl[(n->ctrl_head + n->ctrl_count) % WEBNODE_CTRL_QUEUE];
    slot->type = type;
    slot->flags = flags;
    slot->seq = seq;
    slot->len = len;
    if (len > 0u && payload != NULL) {
        memcpy(slot->payload, payload, len);
    }
}

static void send_ack(webnode_t *n, uint8_t seq)
{
    ctrl_push(n, TSP1_T_ACK, TSP1_FLAG_REPLY, seq, NULL, 0);
}

void webnode_send_hello(webnode_t *n, uint8_t maj, uint8_t min, uint8_t patch)
{
    uint8_t payload[4];

    if (n == NULL) {
        return;
    }
    payload[0] = TSP1_VER;
    payload[1] = maj;
    payload[2] = min;
    payload[3] = patch;
    ctrl_push(n, TSP1_T_NODE_HELLO, TSP1_FLAG_ACK_REQ, 0, payload, 4);
}

void webnode_ping(webnode_t *n)
{
    if (n == NULL) {
        return;
    }
    ctrl_push(n, TSP1_T_PING, TSP1_FLAG_ACK_REQ, 0, NULL, 0);
}

void webnode_on_parse_error(webnode_t *n, uint8_t code, uint32_t now_ms)
{
    (void)now_ms;
    if (n == NULL) {
        return;
    }
    ctrl_push(n, TSP1_T_NACK, TSP1_FLAG_REPLY, 0, &code, 1);
}

/* ------------------------------------------------------------------ */
/* Résultat                                                            */
/* ------------------------------------------------------------------ */

static void finish(webnode_t *n, uint16_t status)
{
    n->phase = WEBNODE_PHASE_DONE;
    n->result_ready = 1;
    n->result_status = status;
    n->result_len = n->res_len;
}

static void finish_error(webnode_t *n, uint16_t status, const char *message,
                         int internal)
{
    int written = snprintf((char *)n->res, sizeof(n->res),
                           internal ? ERR_JSON_INTERNAL : ERR_JSON_LINK, message);

    if (written < 0) {
        written = 0;
    }
    if ((uint32_t)written >= sizeof(n->res)) {
        written = (int)sizeof(n->res) - 1;
    }
    n->res_len = (uint32_t)written;
    n->status = status;
    finish(n, status);
}

/* ------------------------------------------------------------------ */
/* Cycle de vie                                                        */
/* ------------------------------------------------------------------ */

void webnode_init(webnode_t *n, uint32_t now_ms)
{
    if (n == NULL) {
        return;
    }
    memset(n, 0, sizeof(*n));
    n->phase = WEBNODE_PHASE_IDLE;
    n->last_rx_ms = now_ms;
    n->link_up = 1;
}

webnode_status_t webnode_submit(webnode_t *n, uint8_t method, const char *path,
                                const uint8_t *body, uint16_t body_len,
                                uint32_t now_ms)
{
    webnode_request_t *req;
    size_t path_len;

    (void)now_ms;
    if (n == NULL || path == NULL) {
        return WEBNODE_ERR_ARG;
    }
    if (method != WEBNODE_METHOD_GET && method != WEBNODE_METHOD_POST) {
        return WEBNODE_ERR_ARG;
    }
    path_len = strlen(path);
    if (path_len == 0u || path_len >= WEBNODE_PATH_MAX) {
        return WEBNODE_ERR_TOO_LONG;
    }
    if (body_len > WEBNODE_BODY_MAX) {
        return WEBNODE_ERR_TOO_LONG;
    }
    /* La charge utile doit tenir dans une trame. */
    if (1u + 2u + path_len + body_len > TSP1_MAX_PAYLOAD) {
        return WEBNODE_ERR_TOO_LONG;
    }
    if (n->q_count >= WEBNODE_QUEUE_LEN) {
        return WEBNODE_ERR_FULL;
    }

    req = &n->queue[(n->q_head + n->q_count) % WEBNODE_QUEUE_LEN];
    memset(req, 0, sizeof(*req));
    req->method = method;
    req->path_len = (uint16_t)path_len;
    req->body_len = body_len;
    memcpy(req->path, path, path_len + 1u);
    if (body_len > 0u && body != NULL) {
        memcpy(req->body, body, body_len);
    }
    n->q_count++;
    return WEBNODE_OK;
}

static void start_current(webnode_t *n, uint32_t now_ms)
{
    const webnode_request_t *src =
        &n->queue[n->q_head % WEBNODE_QUEUE_LEN];

    n->current = *src;
    n->q_head = (uint8_t)((n->q_head + 1u) % WEBNODE_QUEUE_LEN);
    n->q_count--;

    n->seq = (uint8_t)(n->seq + 1u);
    n->retries = 0;
    n->phase = WEBNODE_PHASE_WAIT_ACK;
    n->tx_deadline_ms = now_ms + WEBNODE_ACK_TIMEOUT_MS;
    n->res_deadline_ms = now_ms + WEBNODE_RESPONSE_TIMEOUT_MS;
    n->status = 0;
    n->res_len = 0;
    n->res_frags = 0;
    n->last_frag_seq = 0;
    n->res_overflow = 0;
}

static int encode_request(webnode_t *n, uint8_t *out, size_t out_cap,
                          uint32_t now_ms)
{
    uint8_t payload[TSP1_MAX_PAYLOAD];
    size_t total = 1u + 2u + n->current.path_len + n->current.body_len;
    size_t written;

    if (total > sizeof(payload)) {
        return 0;
    }
    payload[0] = n->current.method;
    tsp1_put_u16(&payload[1], n->current.path_len);
    memcpy(&payload[3], n->current.path, n->current.path_len);
    if (n->current.body_len > 0u) {
        memcpy(&payload[3 + n->current.path_len], n->current.body,
               n->current.body_len);
    }
    written = tsp1_encode(TSP1_T_HTTP_REQ, TSP1_FLAG_ACK_REQ, n->seq, payload,
                          (uint16_t)total, out, out_cap);
    if (written == 0u) {
        return 0;
    }
    n->tx_deadline_ms = now_ms + WEBNODE_ACK_TIMEOUT_MS;
    n->frames_tx++;
    return (int)written;
}

int webnode_next_tx(webnode_t *n, uint8_t *out, size_t out_cap, uint32_t now_ms)
{
    if (n == NULL || out == NULL) {
        return 0;
    }

    /* 1. Trames de contrôle prioritaires (ACK d'un fragment reçu…). */
    if (n->ctrl_count > 0u) {
        const webnode_ctrl_t *c = &n->ctrl[n->ctrl_head];
        size_t written = tsp1_encode(c->type, c->flags, c->seq, c->payload,
                                     c->len, out, out_cap);

        n->ctrl_head = (uint8_t)((n->ctrl_head + 1u) % WEBNODE_CTRL_QUEUE);
        n->ctrl_count--;
        if (written == 0u) {
            return 0;
        }
        n->frames_tx++;
        return (int)written;
    }

    switch (n->phase) {
    case WEBNODE_PHASE_WAIT_ACK:
        if (!deadline_passed(now_ms, n->tx_deadline_ms)) {
            return 0;
        }
        if (n->retries >= WEBNODE_MAX_RETRIES) {
            n->timeouts++;
            finish_error(n, WEBNODE_STATUS_UNAVAILABLE,
                         "Aucun accusé de réception du calculateur.", 0);
            return 0;
        }
        n->retries++;
        return encode_request(n, out, out_cap, now_ms);

    case WEBNODE_PHASE_IDLE:
        if (n->result_ready || n->q_count == 0u) {
            return 0;
        }
        start_current(n, now_ms);
        return encode_request(n, out, out_cap, now_ms);

    default:
        return 0;
    }
}

/* ------------------------------------------------------------------ */
/* Réception                                                           */
/* ------------------------------------------------------------------ */

static void handle_response(webnode_t *n, const tsp1_frame_t *f)
{
    uint16_t status;
    uint16_t body_len;

    if (f->len < 2u) {
        finish_error(n, WEBNODE_STATUS_BAD_GATEWAY,
                     "Fragment de réponse invalide (charge utile trop courte).", 0);
        return;
    }
    /* Un fragment réémis (acquittement perdu) porte le même SEQ : ignoré. */
    if (n->res_frags > 0u && f->seq == n->last_frag_seq) {
        return;
    }
    status = tsp1_get_u16(f->payload);
    body_len = (uint16_t)(f->len - 2u);

    if (n->res_frags == 0u) {
        n->status = status;
    }
    if (n->res_len + body_len > WEBNODE_MAX_RESPONSE) {
        n->overflows++;
        finish_error(n, WEBNODE_STATUS_BAD_GATEWAY,
                     "Réponse du calculateur trop volumineuse.", 1);
        return;
    }
    memcpy(n->res + n->res_len, &f->payload[2], body_len);
    n->res_len += body_len;
    n->res_frags++;
    n->last_frag_seq = f->seq;

    if ((f->flags & TSP1_FLAG_MORE) == 0u) {
        finish(n, n->status);
    }
}

void webnode_on_frame(webnode_t *n, const tsp1_frame_t *f, uint32_t now_ms)
{
    if (n == NULL || f == NULL) {
        return;
    }
    n->last_rx_ms = now_ms;
    n->link_up = 1;
    n->frames_rx++;

    if ((f->flags & TSP1_FLAG_ACK_REQ) != 0u) {
        send_ack(n, f->seq);
    }

    switch (f->type) {
    case TSP1_T_ACK:
        if (n->phase == WEBNODE_PHASE_WAIT_ACK && f->seq == n->seq) {
            n->phase = WEBNODE_PHASE_WAIT_RES;
        }
        break;

    case TSP1_T_NACK: {
        uint8_t code = (f->len >= 1u) ? f->payload[0] : 0u;

        if (n->phase == WEBNODE_PHASE_WAIT_ACK ||
            n->phase == WEBNODE_PHASE_WAIT_RES) {
            char msg[96];

            snprintf(msg, sizeof(msg),
                     "Le calculateur a refusé la requête (code 0x%02X).",
                     (unsigned)code);
            finish_error(n, WEBNODE_STATUS_BAD_GATEWAY, msg, 0);
        }
        break;
    }

    case TSP1_T_HTTP_RES:
        if (n->phase == WEBNODE_PHASE_WAIT_ACK) {
            /* Réponse directe sans ACK préalable : tolérée. */
            n->phase = WEBNODE_PHASE_WAIT_RES;
        }
        if (n->phase == WEBNODE_PHASE_WAIT_RES) {
            handle_response(n, f);
        }
        break;

    case TSP1_T_NODE_HELLO_ACK:
        n->hello_acked = 1;
        if (f->len >= 4u) {
            n->fw_maj = f->payload[1];
            n->fw_min = f->payload[2];
            n->fw_patch = f->payload[3];
        }
        break;

    default:
        break;
    }
}

void webnode_tick(webnode_t *n, uint32_t now_ms)
{
    if (n == NULL) {
        return;
    }
    n->link_up = (uint8_t)webnode_link_up(n, now_ms);

    if (n->phase == WEBNODE_PHASE_WAIT_ACK ||
        n->phase == WEBNODE_PHASE_WAIT_RES) {
        if (deadline_passed(now_ms, n->res_deadline_ms)) {
            n->timeouts++;
            finish_error(n, WEBNODE_STATUS_TIMEOUT,
                         "Délai dépassé : pas de réponse du calculateur.", 0);
        }
    }
}

const uint8_t *webnode_result(const webnode_t *n, uint16_t *status, uint32_t *len)
{
    if (n == NULL || !n->result_ready) {
        return NULL;
    }
    if (status != NULL) {
        *status = n->result_status;
    }
    if (len != NULL) {
        *len = n->result_len;
    }
    return n->res;
}

void webnode_result_done(webnode_t *n)
{
    if (n == NULL) {
        return;
    }
    n->result_ready = 0;
    n->phase = WEBNODE_PHASE_IDLE;
    n->result_len = 0;
    memset(n->res, 0, sizeof(n->res));
}

int webnode_link_up(webnode_t *n, uint32_t now_ms)
{
    if (n == NULL) {
        return 0;
    }
    return deadline_passed(now_ms, n->last_rx_ms + WEBNODE_LINK_TIMEOUT_MS) ? 0 : 1;
}
