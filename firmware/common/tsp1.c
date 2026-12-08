#include "tsp1.h"

#include <string.h>

/* Automate de réception, octet par octet :
 *   S_SOF1 -> S_SOF2 -> S_HEADER (6 octets : VER TYPE FLAGS SEQ LENL LENH)
 *          -> S_PAYLOAD (LEN octets) -> S_CRC_LO -> S_CRC_HI -> trame
 *
 * Resynchronisation : un faux en-tête (`AA 55` suivi d'un octet quelconque)
 * ne doit pas faire perdre la trame valide qui suit. Sur toute erreur
 * (VER inattendu, LEN > max, CRC faux), on recherche la prochaine paire
 * `AA 55` **dans les octets déjà tamponnés** et on les réinjecte.
 * La profondeur de réinjection est bornée par TSP1_RESYNC_DEPTH.
 */
enum {
    S_SOF1 = 0,
    S_SOF2,
    S_HEADER,
    S_PAYLOAD,
    S_CRC_LO,
    S_CRC_HI
};

#define TSP1_RESYNC_DEPTH 8

uint16_t tsp1_crc16(const uint8_t *data, size_t len)
{
    uint16_t crc = 0xFFFFu;
    size_t i;
    for (i = 0; i < len; i++) {
        crc ^= (uint16_t)data[i] << 8;
        for (int b = 0; b < 8; b++) {
            if (crc & 0x8000u) {
                crc = (uint16_t)((crc << 1) ^ 0x1021u);
            } else {
                crc = (uint16_t)(crc << 1);
            }
        }
    }
    return crc;
}

size_t tsp1_encode(uint8_t type, uint8_t flags, uint8_t seq,
                   const uint8_t *payload, uint16_t len,
                   uint8_t *out, size_t out_cap)
{
    if (len > TSP1_MAX_PAYLOAD) {
        return 0;
    }
    size_t total = (size_t)TSP1_HEADER_LEN + len + 2u;
    if (out == NULL || out_cap < total) {
        return 0;
    }
    out[0] = TSP1_SOF1;
    out[1] = TSP1_SOF2;
    out[2] = TSP1_VER;
    out[3] = type;
    out[4] = flags;
    out[5] = seq;
    out[6] = (uint8_t)(len & 0xFFu);
    out[7] = (uint8_t)(len >> 8);
    for (uint16_t i = 0; i < len; i++) {
        out[TSP1_HEADER_LEN + i] = (payload != NULL) ? payload[i] : 0u;
    }
    uint16_t crc = tsp1_crc16(&out[2], (size_t)6u + len);
    out[TSP1_HEADER_LEN + len] = (uint8_t)(crc & 0xFFu);
    out[TSP1_HEADER_LEN + len + 1u] = (uint8_t)(crc >> 8);
    return total;
}

void tsp1_parser_init(tsp1_parser_t *p)
{
    if (p == NULL) {
        return;
    }
    memset(p, 0, sizeof *p);
    p->state = S_SOF1;
}

/* Réinjecte les octets buf[from..p->idx) après réinitialisation. */
static void parser_rescan(tsp1_parser_t *p, uint16_t from, int depth);

static int consume(tsp1_parser_t *p, uint8_t byte, tsp1_frame_t *out, int depth)
{
    switch (p->state) {
    case S_SOF1:
        if (byte == TSP1_SOF1) {
            p->state = S_SOF2;
        }
        return TSP1_PARSE_NONE;

    case S_SOF2:
        if (byte == TSP1_SOF2) {
            p->state = S_HEADER;
            p->idx = 0;
        } else if (byte != TSP1_SOF1) {
            p->state = S_SOF1;
        }
        return TSP1_PARSE_NONE;

    case S_HEADER:
        /* Le premier octet d'en-tête est toujours VER : un faux SOF2 se
         * détecte ici, sans attendre le CRC. */
        if (p->idx == 0u && byte != TSP1_VER) {
            p->frames_bad++;
            p->state = S_SOF1;
            if (depth < TSP1_RESYNC_DEPTH) {
                p->buf[0] = byte;
                p->idx = 1;
                parser_rescan(p, 0, depth + 1);
            }
            return TSP1_PARSE_CRC_ERROR;
        }
        p->buf[p->idx++] = byte;
        if (p->idx < 6u) {
            return TSP1_PARSE_NONE;
        }
        p->want = (uint16_t)(p->buf[4] | ((uint16_t)p->buf[5] << 8));
        if (p->want > TSP1_MAX_PAYLOAD) {
            p->frames_bad++;
            p->state = S_SOF1;
            if (depth < TSP1_RESYNC_DEPTH) {
                parser_rescan(p, 1, depth + 1);
            }
            return TSP1_PARSE_LEN_ERROR;
        }
        p->state = (p->want == 0u) ? S_CRC_LO : S_PAYLOAD;
        return TSP1_PARSE_NONE;

    case S_PAYLOAD:
        p->buf[p->idx++] = byte;
        if (p->idx >= (uint16_t)(6u + p->want)) {
            p->state = S_CRC_LO;
        }
        return TSP1_PARSE_NONE;

    case S_CRC_LO:
        /* Les deux octets de CRC sont eux aussi conservés dans buf : après
         * une trame tronquée, ils peuvent être le début `AA 55` de la trame
         * suivante et doivent donc être réexaminés lors du rescan. */
        p->buf[p->idx++] = byte;
        p->state = S_CRC_HI;
        return TSP1_PARSE_NONE;

    case S_CRC_HI: {
        p->buf[p->idx++] = byte;
        uint16_t crc_rx = (uint16_t)(p->buf[6u + p->want] |
                                     ((uint16_t)p->buf[7u + p->want] << 8));
        uint16_t crc_calc = tsp1_crc16(p->buf, (size_t)6u + p->want);
        p->state = S_SOF1;
        if (crc_rx != crc_calc) {
            p->frames_bad++;
            if (depth < TSP1_RESYNC_DEPTH) {
                parser_rescan(p, 1, depth + 1);
            }
            return TSP1_PARSE_CRC_ERROR;
        }
        p->frames_ok++;
        if (out != NULL) {
            out->type = p->buf[1];
            out->flags = p->buf[2];
            out->seq = p->buf[3];
            out->len = p->want;
            memcpy(out->payload, &p->buf[6], p->want);
        }
        return TSP1_PARSE_FRAME;
    }

    default:
        p->state = S_SOF1;
        return TSP1_PARSE_NONE;
    }
}

static void parser_rescan(tsp1_parser_t *p, uint16_t from, int depth)
{
    uint8_t tail[TSP1_MAX_FRAME];
    uint16_t n = 0;
    uint16_t len = p->idx;
    uint16_t i;

    /* Recherche de la prochaine paire AA 55 dans les octets déjà reçus. */
    uint16_t start = UINT16_MAX;
    for (i = from; i + 1u < len; i++) {
        if (p->buf[i] == TSP1_SOF1 && p->buf[i + 1u] == TSP1_SOF2) {
            start = i;
            break;
        }
    }
    if (start == UINT16_MAX || depth >= TSP1_RESYNC_DEPTH) {
        /* Aucune paire AA 55, mais un dernier octet AA peut ouvrir une trame
         * dont le SOF2 arrive dans l'octet suivant. */
        uint8_t last = (len > 0u) ? p->buf[len - 1u] : 0u;
        p->state = (last == TSP1_SOF1) ? S_SOF2 : S_SOF1;
        p->idx = 0;
        return;
    }
    /* Copie des octets à réinjecter (au plus TSP1_MAX_FRAME), puis remise à
     * zéro : les octets seront reconsummés un par un. */
    for (i = start; i < len && n < (uint16_t)sizeof tail; i++) {
        tail[n++] = p->buf[i];
    }
    p->state = S_SOF1;
    p->idx = 0;
    tsp1_frame_t scratch;
    for (i = 0; i < n; i++) {
        (void)consume(p, tail[i], &scratch, depth + 1);
    }
}

int tsp1_parser_feed(tsp1_parser_t *p, uint8_t byte, tsp1_frame_t *out)
{
    if (p == NULL) {
        return TSP1_PARSE_NONE;
    }
    return consume(p, byte, out, 0);
}

void tsp1_put_u16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)(v >> 8);
}

void tsp1_put_u32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
    p[2] = (uint8_t)((v >> 16) & 0xFFu);
    p[3] = (uint8_t)((v >> 24) & 0xFFu);
}

void tsp1_put_i32(uint8_t *p, int32_t v)
{
    tsp1_put_u32(p, (uint32_t)v);
}

uint16_t tsp1_get_u16(const uint8_t *p)
{
    return (uint16_t)(p[0] | ((uint16_t)p[1] << 8));
}

uint32_t tsp1_get_u32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

int32_t tsp1_get_i32(const uint8_t *p)
{
    return (int32_t)tsp1_get_u32(p);
}
