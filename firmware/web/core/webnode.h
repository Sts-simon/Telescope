/* webnode.h — relais HTTP ↔ UART du nœud web (ESP32 n°1).
 *
 * Module PORTABLE : aucune dépendance ESP-IDF, compilable et testable sur
 * hôte (firmware/web/host/test_webnode.c).
 *
 * Rôle : transformer une requête HTTP `GET/POST /api/...` en une trame TSP1
 * `HTTP_REQ` vers le CM4, puis réassembler les fragments `HTTP_RES` en un
 * corps unique prêt à être renvoyé au navigateur. Le module ne fait aucun
 * accès réseau, aucun accès UART et n'alloue pas de mémoire dynamique.
 *
 * Budget mémoire statique (une instance `webnode_t`) :
 *   - tampon de réponse     65 536 o  (réponse CM4, bornée, 64 Kio)
 *   - file de requêtes       4 × (192 + 768 + 8) o ≈ 3 872 o
 *   - requête en cours             ≈   968 o
 *   - trames de contrôle     6 × 13 o   ≈    78 o
 *   - divers (compteurs)          ≈    60 o
 *   soit environ 70 Kio, alloués statiquement par l'appelant.
 *
 * Voir docs/protocole-uart.md §5 pour le format des trames.
 */
#ifndef WEBNODE_H
#define WEBNODE_H

#include <stddef.h>
#include <stdint.h>

#include "tsp1.h"

/* Méthodes HTTP relayées. */
#define WEBNODE_METHOD_GET 0u
#define WEBNODE_METHOD_POST 1u

/* Bornes : la charge utile HTTP_REQ doit tenir dans TSP1_MAX_PAYLOAD (1024).
 * 1 (méthode) + 2 (longueur du chemin) + chemin + corps ≤ 1024. */
#define WEBNODE_PATH_MAX 192u
#define WEBNODE_BODY_MAX 768u
#define WEBNODE_QUEUE_LEN 4u
#define WEBNODE_CTRL_QUEUE 6u
#define WEBNODE_MAX_RESPONSE 65536u

/* Temporisations (ms). */
#define WEBNODE_ACK_TIMEOUT_MS 150u
#define WEBNODE_MAX_RETRIES 3u
#define WEBNODE_RESPONSE_TIMEOUT_MS 5000u
#define WEBNODE_LINK_TIMEOUT_MS 10000u

/* Statuts HTTP produits localement quand le CM4 n'a pas répondu. */
#define WEBNODE_STATUS_BAD_GATEWAY 502u
#define WEBNODE_STATUS_UNAVAILABLE 503u
#define WEBNODE_STATUS_TIMEOUT 504u

/* Résultats des appels de soumission. */
typedef enum {
    WEBNODE_OK = 0,
    WEBNODE_ERR_ARG = 1,
    WEBNODE_ERR_TOO_LONG = 2,
    WEBNODE_ERR_FULL = 3
} webnode_status_t;

/* Phases de la requête en cours. */
enum {
    WEBNODE_PHASE_IDLE = 0,
    WEBNODE_PHASE_WAIT_ACK = 1,
    WEBNODE_PHASE_WAIT_RES = 2,
    WEBNODE_PHASE_DONE = 3
};

typedef struct {
    uint8_t method;
    uint16_t path_len;
    uint16_t body_len;
    char path[WEBNODE_PATH_MAX];
    uint8_t body[WEBNODE_BODY_MAX];
} webnode_request_t;

typedef struct {
    uint8_t type;
    uint8_t flags;
    uint8_t seq;
    uint8_t len;
    uint8_t payload[8];
} webnode_ctrl_t;

typedef struct {
    /* File d'attente : la liaison UART est en stop-and-wait, une seule
     * requête est en vol à la fois. */
    webnode_request_t queue[WEBNODE_QUEUE_LEN];
    uint8_t q_head;
    uint8_t q_count;

    webnode_request_t current;
    uint8_t phase;
    uint8_t seq;
    uint8_t retries;
    uint32_t tx_deadline_ms;
    uint32_t res_deadline_ms;

    /* Réponse en cours d'assemblage. */
    uint16_t status;
    uint32_t res_len;
    uint16_t res_frags;
    uint8_t last_frag_seq;
    uint8_t res_overflow;

    /* Résultat prêt à être servi par le gestionnaire HTTP. */
    uint8_t result_ready;
    uint16_t result_status;
    uint32_t result_len;
    uint8_t res[WEBNODE_MAX_RESPONSE];

    /* Trames de contrôle à émettre (ACK, NACK, HELLO, PING). */
    webnode_ctrl_t ctrl[WEBNODE_CTRL_QUEUE];
    uint8_t ctrl_head;
    uint8_t ctrl_count;

    /* Santé de la liaison et compteurs de diagnostic. */
    uint32_t last_rx_ms;
    uint8_t link_up;
    uint8_t hello_acked;
    uint8_t fw_maj;
    uint8_t fw_min;
    uint8_t fw_patch;
    uint32_t frames_rx;
    uint32_t frames_tx;
    uint32_t timeouts;
    uint32_t overflows;
    uint32_t dropped_ctrl;
} webnode_t;

/* Initialise le nœud. `now_ms` est un compteur milliseconde monotone
 * (esp_timer côté ESP32, compteur manuel côté test). */
void webnode_init(webnode_t *n, uint32_t now_ms);

/* Met une requête en file d'attente. Le corps peut être NULL si body_len = 0.
 * Le chemin inclut la chaîne de requête éventuelle (« /api/catalog?q=m42 »). */
webnode_status_t webnode_submit(webnode_t *n, uint8_t method, const char *path,
                                const uint8_t *body, uint16_t body_len,
                                uint32_t now_ms);

/* Écrit dans `out` la prochaine trame à émettre sur l'UART :
 * trame de contrôle en attente, sinon HTTP_REQ (première émission ou
 * retransmission), sinon rien. Retourne le nombre d'octets écrits, 0 si
 * aucune trame n'est due. À appeler en boucle jusqu'à obtenir 0. */
int webnode_next_tx(webnode_t *n, uint8_t *out, size_t out_cap, uint32_t now_ms);

/* Traite une trame reçue du CM4 (acquitte si ACK_REQ, réassemble la réponse). */
void webnode_on_frame(webnode_t *n, const tsp1_frame_t *f, uint32_t now_ms);

/* Traite une erreur de trame (CRC, longueur) : envoie un NACK. */
void webnode_on_parse_error(webnode_t *n, uint8_t code, uint32_t now_ms);

/* Met à jour les échéances et l'état de la liaison. */
void webnode_tick(webnode_t *n, uint32_t now_ms);

/* Résultat disponible : retourne le corps (jamais NULL si result_ready) et
 * renseigne le statut et la longueur. */
const uint8_t *webnode_result(const webnode_t *n, uint16_t *status, uint32_t *len);

/* Libère le résultat : la requête suivante peut démarrer. */
void webnode_result_done(webnode_t *n);

/* 1 si une trame valide a été reçue depuis moins de WEBNODE_LINK_TIMEOUT_MS. */
int webnode_link_up(webnode_t *n, uint32_t now_ms);

/* Demande l'envoi de HELLO / PING (ignorée si la file de contrôle est pleine). */
void webnode_send_hello(webnode_t *n, uint8_t maj, uint8_t min, uint8_t patch);
void webnode_ping(webnode_t *n);

#endif /* WEBNODE_H */
