/* Tests hôte de la trame TSP1 (aucune dépendance ESP-IDF). */
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "tsp1.h"

static void test_crc(void)
{
    const char *s = "123456789";
    assert(tsp1_crc16((const uint8_t *)s, 9) == 0x29B1);
    assert(tsp1_crc16((const uint8_t *)"", 0) == 0xFFFF);
}

static void test_roundtrip(void)
{
    uint8_t payload[5] = {0x01, 0x02, 0x03, 0x04, 0x05};
    uint8_t buf[TSP1_MAX_FRAME];
    size_t n = tsp1_encode(TSP1_T_MOVE, TSP1_FLAG_ACK_REQ, 7, payload, 5, buf, sizeof buf);
    assert(n == TSP1_HEADER_LEN + 5 + 2);
    assert(buf[0] == 0xAA && buf[1] == 0x55 && buf[2] == TSP1_VER);

    tsp1_parser_t p;
    tsp1_frame_t f;
    tsp1_parser_init(&p);
    int got = 0;
    for (size_t i = 0; i < n; i++) {
        int r = tsp1_parser_feed(&p, buf[i], &f);
        if (r == TSP1_PARSE_FRAME) {
            got++;
            assert(f.type == TSP1_T_MOVE);
            assert(f.flags == TSP1_FLAG_ACK_REQ);
            assert(f.seq == 7);
            assert(f.len == 5);
            assert(memcmp(f.payload, payload, 5) == 0);
        }
    }
    assert(got == 1);
    assert(p.frames_ok == 1);
}

static void test_resync_after_garbage(void)
{
    uint8_t buf[TSP1_MAX_FRAME];
    size_t n = tsp1_encode(TSP1_T_STATUS, 0, 1, NULL, 0, buf, sizeof buf);

    tsp1_parser_t p;
    tsp1_frame_t f;
    tsp1_parser_init(&p);
    const uint8_t garbage[] = {0x00, 0xFF, 0xAA, 0x13, 0xAA, 0x55, 0x99};
    int got = 0;
    for (size_t i = 0; i < sizeof garbage; i++) {
        got += (tsp1_parser_feed(&p, garbage[i], &f) == TSP1_PARSE_FRAME);
    }
    for (size_t i = 0; i < n; i++) {
        got += (tsp1_parser_feed(&p, buf[i], &f) == TSP1_PARSE_FRAME);
    }
    assert(got == 1);
    assert(f.type == TSP1_T_STATUS);
    assert(f.len == 0);
}

static void test_bad_crc(void)
{
    uint8_t buf[TSP1_MAX_FRAME];
    size_t n = tsp1_encode(TSP1_T_GET_STATUS, TSP1_FLAG_ACK_REQ, 3, NULL, 0, buf, sizeof buf);
    buf[3] ^= 0x01; /* corrompt le TYPE, donc le CRC */

    tsp1_parser_t p;
    tsp1_frame_t f;
    tsp1_parser_init(&p);
    int frames = 0, errors = 0;
    for (size_t i = 0; i < n; i++) {
        int r = tsp1_parser_feed(&p, buf[i], &f);
        frames += (r == TSP1_PARSE_FRAME);
        errors += (r == TSP1_PARSE_CRC_ERROR);
    }
    assert(frames == 0);
    assert(errors == 1);
    assert(p.frames_bad == 1);
}

static void test_truncated_frame(void)
{
    uint8_t buf[TSP1_MAX_FRAME];
    size_t n = tsp1_encode(TSP1_T_HEARTBEAT, 0, 1, (const uint8_t *)"\x01\x02", 2, buf, sizeof buf);
    tsp1_parser_t p;
    tsp1_frame_t f;
    tsp1_parser_init(&p);
    for (size_t i = 0; i < n - 2; i++) {
        assert(tsp1_parser_feed(&p, buf[i], &f) == TSP1_PARSE_NONE);
    }
    /* une trame complète qui suit doit être acceptée */
    uint8_t buf2[TSP1_MAX_FRAME];
    size_t n2 = tsp1_encode(TSP1_T_STATUS, 0, 2, NULL, 0, buf2, sizeof buf2);
    int got = 0;
    for (size_t i = 0; i < n2; i++) {
        got += (tsp1_parser_feed(&p, buf2[i], &f) == TSP1_PARSE_FRAME);
    }
    assert(got == 1);
}

static void test_encode_buffer_too_small(void)
{
    uint8_t buf[8];
    assert(tsp1_encode(TSP1_T_STATUS, 0, 0, NULL, 0, buf, sizeof buf) == 0);
    uint8_t big[TSP1_MAX_PAYLOAD + 1];
    memset(big, 0, sizeof big);
    uint8_t out[TSP1_MAX_FRAME];
    assert(tsp1_encode(TSP1_T_STATUS, 0, 0, big, TSP1_MAX_PAYLOAD + 1, out, sizeof out) == 0);
}

static void test_ints(void)
{
    uint8_t b[4];
    tsp1_put_i32(b, -123456);
    assert(tsp1_get_i32(b) == -123456);
    tsp1_put_u32(b, 0xDEADBEEF);
    assert(tsp1_get_u32(b) == 0xDEADBEEF);
    tsp1_put_u16(b, 6685);
    assert(tsp1_get_u16(b) == 6685);
}

static void test_max_payload_frame(void)
{
    static uint8_t payload[TSP1_MAX_PAYLOAD];
    static uint8_t buf[TSP1_MAX_FRAME];
    for (size_t i = 0; i < sizeof payload; i++) {
        payload[i] = (uint8_t)(i * 7u);
    }
    size_t n = tsp1_encode(TSP1_T_HTTP_RES, TSP1_FLAG_MORE, 9, payload, TSP1_MAX_PAYLOAD, buf, sizeof buf);
    assert(n == TSP1_MAX_FRAME);
    tsp1_parser_t p;
    static tsp1_frame_t f;
    tsp1_parser_init(&p);
    int got = 0;
    for (size_t i = 0; i < n; i++) {
        got += (tsp1_parser_feed(&p, buf[i], &f) == TSP1_PARSE_FRAME);
    }
    assert(got == 1);
    assert(f.len == TSP1_MAX_PAYLOAD);
    assert(memcmp(f.payload, payload, TSP1_MAX_PAYLOAD) == 0);
}

int main(void)
{
    test_crc();
    test_roundtrip();
    test_resync_after_garbage();
    test_bad_crc();
    test_truncated_frame();
    test_encode_buffer_too_small();
    test_ints();
    test_max_payload_frame();
    printf("tsp1: 8 tests OK\n");
    return 0;
}
