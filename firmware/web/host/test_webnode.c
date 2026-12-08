/* test_webnode.c — tests hôte du relais HTTP ↔ UART (aucun matériel requis).
 *
 *   make -C firmware test
 */
#include <stdio.h>
#include <string.h>

#include "tsp1.h"
#include "webnode.h"

static int failures;

#define CHECK(cond)                                                      \
    do {                                                                 \
        if (!(cond)) {                                                   \
            printf("  ECHEC %s:%d  %s\n", __FILE__, __LINE__, #cond);    \
            failures++;                                                  \
        }                                                                \
    } while (0)

static int decode_one(const uint8_t *buf, size_t len, tsp1_frame_t *out)
{
    tsp1_parser_t parser;
    size_t i;

    tsp1_parser_init(&parser);
    for (i = 0; i < len; i++) {
        if (tsp1_parser_feed(&parser, buf[i], out) == TSP1_PARSE_FRAME) {
            return 1;
        }
    }
    return 0;
}

static void feed(webnode_t *n, uint8_t type, uint8_t flags, uint8_t seq,
                 const uint8_t *payload, uint16_t len, uint32_t now_ms)
{
    tsp1_frame_t f;

    memset(&f, 0, sizeof(f));
    f.type = type;
    f.flags = flags;
    f.seq = seq;
    f.len = len;
    if (len > 0u && payload != NULL) {
        memcpy(f.payload, payload, len);
    }
    webnode_on_frame(n, &f, now_ms);
}

/* Envoie le HTTP_REQ en attente et retourne son numéro de séquence. */
static uint8_t send_request(webnode_t *n, uint32_t now_ms)
{
    uint8_t out[TSP1_MAX_FRAME];
    tsp1_frame_t f;
    int len = webnode_next_tx(n, out, sizeof(out), now_ms);

    CHECK(len > 0);
    if (len <= 0) {
        return 0;
    }
    CHECK(decode_one(out, (size_t)len, &f));
    CHECK(f.type == TSP1_T_HTTP_REQ);
    CHECK((f.flags & TSP1_FLAG_ACK_REQ) != 0u);
    return f.seq;
}

static void test_request_framing(void)
{
    static webnode_t n;
    uint8_t out[TSP1_MAX_FRAME];
    tsp1_frame_t f;
    int len;

    printf("== cadrage d'une requete GET\n");
    webnode_init(&n, 0);
    CHECK(webnode_submit(&n, WEBNODE_METHOD_GET, "/api/state", NULL, 0, 0) ==
          WEBNODE_OK);

    len = webnode_next_tx(&n, out, sizeof(out), 0);
    CHECK(len > 0);
    CHECK(decode_one(out, (size_t)len, &f));
    CHECK(f.type == TSP1_T_HTTP_REQ);
    CHECK((f.flags & TSP1_FLAG_ACK_REQ) != 0u);
    CHECK(f.payload[0] == WEBNODE_METHOD_GET);
    CHECK(tsp1_get_u16(&f.payload[1]) == strlen("/api/state"));
    CHECK(memcmp(&f.payload[3], "/api/state", strlen("/api/state")) == 0);
    CHECK(f.len == 3u + strlen("/api/state"));
    /* Une seule trame due : pas de doublon immédiat. */
    CHECK(webnode_next_tx(&n, out, sizeof(out), 0) == 0);
}

static void test_request_framing_post(void)
{
    static webnode_t n;
    uint8_t out[TSP1_MAX_FRAME];
    const char *body = "{\"lat\":45}";
    size_t body_len = strlen(body);
    tsp1_frame_t f;
    int len;

    printf("== cadrage d'une requete POST avec corps\n");
    webnode_init(&n, 0);
    CHECK(webnode_submit(&n, WEBNODE_METHOD_POST, "/api/site",
                         (const uint8_t *)body, (uint16_t)body_len, 0) ==
          WEBNODE_OK);
    len = webnode_next_tx(&n, out, sizeof(out), 0);
    CHECK(decode_one(out, (size_t)len, &f));
    CHECK(f.payload[0] == WEBNODE_METHOD_POST);
    CHECK(tsp1_get_u16(&f.payload[1]) == strlen("/api/site"));
    CHECK(memcmp(&f.payload[3], "/api/site", strlen("/api/site")) == 0);
    CHECK(memcmp(&f.payload[3 + strlen("/api/site")], body, body_len) == 0);
    CHECK(f.len == 1u + 2u + strlen("/api/site") + body_len);
}

static void test_reassembly(void)
{
    static webnode_t n;
    uint8_t buf[8];
    uint8_t seq;
    const uint8_t *res;
    uint16_t status = 0;
    uint32_t len = 0;

    printf("== reassemblage d'une reponse en 3 fragments\n");
    webnode_init(&n, 0);
    CHECK(webnode_submit(&n, WEBNODE_METHOD_GET, "/api/state", NULL, 0, 0) ==
          WEBNODE_OK);
    seq = send_request(&n, 0);
    feed(&n, TSP1_T_ACK, TSP1_FLAG_REPLY, seq, NULL, 0, 5u);

    tsp1_put_u16(buf, 200);
    memcpy(&buf[2], "AAA", 3);
    feed(&n, TSP1_T_HTTP_RES, TSP1_FLAG_ACK_REQ | TSP1_FLAG_MORE,
         (uint8_t)(seq + 1u), buf, 5, 10u);
    CHECK(webnode_result(&n, NULL, NULL) == NULL);

    /* Fragment réémis (acquittement perdu) : ignoré. */
    feed(&n, TSP1_T_HTTP_RES, TSP1_FLAG_ACK_REQ | TSP1_FLAG_MORE,
         (uint8_t)(seq + 1u), buf, 5, 11u);
    CHECK(n.res_frags == 1u);

    tsp1_put_u16(buf, 200);
    memcpy(&buf[2], "BBB", 3);
    feed(&n, TSP1_T_HTTP_RES, TSP1_FLAG_ACK_REQ | TSP1_FLAG_MORE,
         (uint8_t)(seq + 2u), buf, 5, 12u);
    CHECK(webnode_result(&n, NULL, NULL) == NULL);

    tsp1_put_u16(buf, 200);
    memcpy(&buf[2], "CC", 2);
    feed(&n, TSP1_T_HTTP_RES, TSP1_FLAG_ACK_REQ, (uint8_t)(seq + 3u), buf, 4, 13u);

    res = webnode_result(&n, &status, &len);
    CHECK(res != NULL);
    CHECK(status == 200u);
    CHECK(len == 8u);
    if (res != NULL && len == 8u) {
        CHECK(memcmp(res, "AAABBBCC", 8) == 0);
    }

    /* Fragment isolé après la fin : ignoré, résultat inchangé. */
    feed(&n, TSP1_T_HTTP_RES, 0, (uint8_t)(seq + 3u), buf, 4, 20u);
    res = webnode_result(&n, &status, &len);
    CHECK(res != NULL);
    CHECK(len == 8u);
}

static void test_overflow(void)
{
    static webnode_t n;
    static uint8_t big[TSP1_MAX_PAYLOAD];
    uint8_t seq;
    int i;
    int fragments = 0;
    const uint8_t *res;
    uint16_t status = 0;
    uint32_t len = 0;

    printf("== rejet d'une reponse trop volumineuse\n");
    webnode_init(&n, 0);
    CHECK(webnode_submit(&n, WEBNODE_METHOD_GET, "/api/state", NULL, 0, 0) ==
          WEBNODE_OK);
    seq = send_request(&n, 0);
    feed(&n, TSP1_T_ACK, TSP1_FLAG_REPLY, seq, NULL, 0, 0u);

    tsp1_put_u16(big, 200);
    memset(&big[2], 'x', TSP1_MAX_PAYLOAD - 2u);

    for (i = 0; i < 200; i++) {
        feed(&n, TSP1_T_HTTP_RES, TSP1_FLAG_MORE, (uint8_t)(seq + 1u + i), big,
             TSP1_MAX_PAYLOAD, (uint32_t)(i + 1));
        fragments++;
        if (n.overflows > 0u) {
            break;
        }
    }
    CHECK(n.overflows == 1u);
    /* 64 fragments de 1022 octets remplissent 65 408 octets, le 65e déborde. */
    CHECK(fragments == 65);
    CHECK(n.res_len <= WEBNODE_MAX_RESPONSE);
    res = webnode_result(&n, &status, &len);
    CHECK(res != NULL);
    CHECK(status == WEBNODE_STATUS_BAD_GATEWAY);
    CHECK(len > 0u);
    if (res != NULL && len > 0u) {
        CHECK(strstr((const char *)res, "INTERNAL") != NULL ||
              strstr((const char *)res, "volumineuse") != NULL);
    }
}

static void test_timeout(void)
{
    static webnode_t n;
    uint8_t seq;
    const uint8_t *res;
    uint16_t status = 0;
    uint32_t len = 0;

    printf("== delai depasse -> 504 apres 5 s\n");
    webnode_init(&n, 0);
    CHECK(webnode_submit(&n, WEBNODE_METHOD_GET, "/api/state", NULL, 0, 0) ==
          WEBNODE_OK);
    seq = send_request(&n, 0);
    feed(&n, TSP1_T_ACK, TSP1_FLAG_REPLY, seq, NULL, 0, 100u);

    webnode_tick(&n, 100);
    CHECK(webnode_result(&n, NULL, NULL) == NULL);

    webnode_tick(&n, WEBNODE_RESPONSE_TIMEOUT_MS + 1u);
    res = webnode_result(&n, &status, &len);
    CHECK(res != NULL);
    CHECK(status == WEBNODE_STATUS_TIMEOUT);
    if (res != NULL) {
        CHECK(strstr((const char *)res, "\"code\":\"LINK\"") != NULL);
    }
    CHECK(n.timeouts == 1u);
}

static void test_no_ack(void)
{
    static webnode_t n;
    uint8_t out[TSP1_MAX_FRAME];
    uint16_t status = 0;

    printf("== absence d'accuse -> 503 apres 3 retransmissions\n");
    webnode_init(&n, 0);
    CHECK(webnode_submit(&n, WEBNODE_METHOD_GET, "/api/state", NULL, 0, 0) ==
          WEBNODE_OK);
    CHECK(webnode_next_tx(&n, out, sizeof(out), 0) > 0);
    CHECK(webnode_next_tx(&n, out, sizeof(out), 100) == 0);
    CHECK(webnode_next_tx(&n, out, sizeof(out), 150) > 0);
    CHECK(webnode_next_tx(&n, out, sizeof(out), 300) > 0);
    CHECK(webnode_next_tx(&n, out, sizeof(out), 450) > 0);
    CHECK(webnode_next_tx(&n, out, sizeof(out), 600) == 0);
    CHECK(webnode_result(&n, &status, NULL) != NULL);
    CHECK(status == WEBNODE_STATUS_UNAVAILABLE);
}

static void test_link_health(void)
{
    static webnode_t n;

    printf("== sante de la liaison\n");
    webnode_init(&n, 0);
    CHECK(webnode_link_up(&n, 0) == 1);
    CHECK(webnode_link_up(&n, 9999) == 1);
    CHECK(webnode_link_up(&n, 10000) == 0);

    feed(&n, TSP1_T_ACK, 0, 7, NULL, 0, 10000u);
    CHECK(webnode_link_up(&n, 10000) == 1);
    CHECK(webnode_link_up(&n, 19999) == 1);
    CHECK(webnode_link_up(&n, 20000) == 0);
}

static void test_queue_and_bounds(void)
{
    static webnode_t n;
    static uint8_t body[WEBNODE_BODY_MAX];
    uint8_t out[TSP1_MAX_FRAME];
    char long_path[WEBNODE_PATH_MAX + 4];
    int i;
    uint16_t status = 0;

    printf("== file d'attente et bornes\n");
    webnode_init(&n, 0);
    memset(body, 'a', sizeof(body));
    memset(long_path, 'p', sizeof(long_path) - 1u);
    long_path[sizeof(long_path) - 1u] = '\0';

    CHECK(webnode_submit(&n, WEBNODE_METHOD_GET, long_path, NULL, 0, 0) ==
          WEBNODE_ERR_TOO_LONG);
    CHECK(webnode_submit(&n, WEBNODE_METHOD_GET, "/api/state", body,
                         WEBNODE_BODY_MAX + 1u, 0) == WEBNODE_ERR_TOO_LONG);
    CHECK(webnode_submit(&n, 7, "/api/state", NULL, 0, 0) == WEBNODE_ERR_ARG);

    for (i = 0; i < (int)WEBNODE_QUEUE_LEN; i++) {
        CHECK(webnode_submit(&n, WEBNODE_METHOD_GET, "/api/state", NULL, 0, 0) ==
              WEBNODE_OK);
    }
    CHECK(webnode_submit(&n, WEBNODE_METHOD_GET, "/api/state", NULL, 0, 0) ==
          WEBNODE_ERR_FULL);

    /* La première requête part, échoue faute d'acquittement, puis la
     * suivante démarre après libération du résultat. */
    CHECK(webnode_next_tx(&n, out, sizeof(out), 0) > 0);
    CHECK(webnode_next_tx(&n, out, sizeof(out), 150) > 0);
    CHECK(webnode_next_tx(&n, out, sizeof(out), 300) > 0);
    CHECK(webnode_next_tx(&n, out, sizeof(out), 450) > 0);
    CHECK(webnode_next_tx(&n, out, sizeof(out), 600) == 0);
    CHECK(webnode_result(&n, &status, NULL) != NULL);
    CHECK(status == WEBNODE_STATUS_UNAVAILABLE);
    webnode_result_done(&n);
    CHECK(webnode_next_tx(&n, out, sizeof(out), 1000) > 0);
}

int main(void)
{
    test_request_framing();
    test_request_framing_post();
    test_reassembly();
    test_overflow();
    test_timeout();
    test_no_ack();
    test_link_health();
    test_queue_and_bounds();

    if (failures != 0) {
        printf("\n%d echec(s)\n", failures);
        return 1;
    }
    printf("\ntous les tests du noeud web sont passes\n");
    return 0;
}
