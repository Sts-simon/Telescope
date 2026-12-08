/* TSP1 — trame UART commune aux deux liaisons (voir docs/protocole-uart.md).
 *
 * Ce module est portable : aucune dépendance ESP-IDF, compilable sur hôte.
 */
#ifndef TSP1_H
#define TSP1_H

#include <stddef.h>
#include <stdint.h>

#define TSP1_SOF1 0xAAu
#define TSP1_SOF2 0x55u
#define TSP1_VER 0x01u

#define TSP1_HEADER_LEN 8u
#define TSP1_MAX_PAYLOAD 1024u
#define TSP1_MAX_FRAME (TSP1_HEADER_LEN + TSP1_MAX_PAYLOAD + 2u)

/* FLAGS */
#define TSP1_FLAG_ACK_REQ 0x01u
#define TSP1_FLAG_REPLY 0x02u
#define TSP1_FLAG_MORE 0x04u
#define TSP1_FLAG_URGENT 0x08u

/* Codes d'erreur, communs aux deux liaisons. */
#define TSP1_ERR_CRC 0x01u
#define TSP1_ERR_UNKNOWN_TYPE 0x02u
#define TSP1_ERR_BAD_LEN 0x03u
#define TSP1_ERR_BAD_ARG 0x04u
#define TSP1_ERR_BAD_STATE 0x05u
#define TSP1_ERR_BUSY 0x10u
#define TSP1_ERR_NOT_HOMED 0x11u
#define TSP1_ERR_OUT_OF_RANGE 0x12u
#define TSP1_ERR_EXPIRED 0x13u
#define TSP1_ERR_DRIVER_FAULT 0x20u
#define TSP1_ERR_HOME_NOT_FOUND 0x21u
#define TSP1_ERR_ESTOP_ACTIVE 0x30u
#define TSP1_ERR_INTERNAL 0x40u
#define TSP1_ERR_NOT_HANDLED 0x50u

/* Masques d'axes */
#define TSP1_AXIS_AD 0x01u
#define TSP1_AXIS_DEC 0x02u
#define TSP1_AXIS_BOTH 0x03u

/* Types — liaison CM4 <-> ESP32 moteur (0x01..0x5F) */
#define TSP1_T_PING 0x01u
#define TSP1_T_PONG 0x02u
#define TSP1_T_HELLO 0x03u
#define TSP1_T_HELLO_ACK 0x04u
#define TSP1_T_ACK 0x05u
#define TSP1_T_NACK 0x06u
#define TSP1_T_ERROR 0x07u
#define TSP1_T_HOME 0x10u
#define TSP1_T_HOME_DONE 0x11u
#define TSP1_T_MOVE 0x20u
#define TSP1_T_MOVE_DONE 0x21u
#define TSP1_T_STOP 0x22u
#define TSP1_T_STOP_DONE 0x23u
#define TSP1_T_SET_TRACK 0x30u
#define TSP1_T_TRACK_STATUS 0x31u
#define TSP1_T_TRACK_STOP 0x32u
#define TSP1_T_GET_STATUS 0x40u
#define TSP1_T_STATUS 0x41u
#define TSP1_T_HEARTBEAT 0x42u
#define TSP1_T_SET_LIMITS 0x50u
#define TSP1_T_ESTOP 0x51u
#define TSP1_T_CLEAR_ESTOP 0x52u

/* Types — liaison ESP32 web <-> CM4 (0x60..0x6F) */
#define TSP1_T_HTTP_REQ 0x60u
#define TSP1_T_HTTP_RES 0x61u
#define TSP1_T_NODE_HELLO 0x62u
#define TSP1_T_NODE_HELLO_ACK 0x63u

typedef struct {
    uint8_t type;
    uint8_t flags;
    uint8_t seq;
    uint16_t len;
    uint8_t payload[TSP1_MAX_PAYLOAD];
} tsp1_frame_t;

/* États de l'automate de réception. */
enum {
    TSP1_PARSE_NONE = 0,
    TSP1_PARSE_FRAME = 1,
    TSP1_PARSE_CRC_ERROR = 2,
    TSP1_PARSE_LEN_ERROR = 3
};

typedef struct {
    uint8_t state;
    uint8_t buf[TSP1_HEADER_LEN + TSP1_MAX_PAYLOAD];
    uint16_t idx;
    uint16_t want;
    uint32_t frames_ok;
    uint32_t frames_bad;
} tsp1_parser_t;

typedef enum { TSP1_OK = 0, TSP1_ERR_NONE = 0 } tsp1_status_t;

/* CRC-16/CCITT-FALSE : poly 0x1021, init 0xFFFF, contrôle "123456789" = 0x29B1 */
uint16_t tsp1_crc16(const uint8_t *data, size_t len);

/* Encode une trame complète. Retourne le nombre d'octets écrits, 0 si le
 * tampon de sortie est trop petit (aucune écriture partielle). */
size_t tsp1_encode(uint8_t type, uint8_t flags, uint8_t seq,
                   const uint8_t *payload, uint16_t len,
                   uint8_t *out, size_t out_cap);

void tsp1_parser_init(tsp1_parser_t *p);

/* Consomme un octet. Retourne TSP1_PARSE_FRAME quand une trame valide est
 * disponible dans *out, TSP1_PARSE_CRC_ERROR / TSP1_PARSE_LEN_ERROR sur
 * erreur (le récepteur doit alors répondre NACK si ACK_REQ, puis continuer). */
int tsp1_parser_feed(tsp1_parser_t *p, uint8_t byte, tsp1_frame_t *out);

/* Accès entier little-endian. */
void tsp1_put_u16(uint8_t *p, uint16_t v);
void tsp1_put_u32(uint8_t *p, uint32_t v);
void tsp1_put_i32(uint8_t *p, int32_t v);
uint16_t tsp1_get_u16(const uint8_t *p);
uint32_t tsp1_get_u32(const uint8_t *p);
int32_t tsp1_get_i32(const uint8_t *p);

#endif /* TSP1_H */
