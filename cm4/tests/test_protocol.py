"""Trame TSP1 côté Python (miroir de firmware/common/tsp1.c)."""

from __future__ import annotations

import struct

import pytest

from telescope import protocol as p


def test_crc16_check_value():
    assert p.crc16(b"123456789") == 0x29B1
    assert p.crc16(b"") == 0xFFFF


def test_roundtrip_and_header_layout():
    payload = bytes([1, 2, 3, 4, 5])
    blob = p.Frame(p.T_MOVE, p.FLAG_ACK_REQ, 7, payload).encode()
    assert blob[:3] == bytes([0xAA, 0x55, 0x01])
    assert blob[3] == p.T_MOVE
    assert blob[4] == p.FLAG_ACK_REQ
    assert blob[5] == 7
    assert struct.unpack("<H", blob[6:8])[0] == len(payload)
    assert blob[8 : 8 + 5] == payload

    parser = p.Parser()
    frames, errors = parser.feed(blob)
    assert errors == 0
    assert len(frames) == 1
    frame = frames[0]
    assert (frame.type, frame.flags, frame.seq, frame.payload) == (
        p.T_MOVE,
        p.FLAG_ACK_REQ,
        7,
        payload,
    )


def test_parser_survives_chunked_and_noisy_stream():
    """Le bruit entre deux trames ne doit pas les faire perdre (flux découpé)."""
    blob = p.Frame(p.T_STATUS, 0, 1, bytes(30)).encode()
    other = p.Frame(p.T_ACK, p.FLAG_REPLY, 9).encode()
    stream = b"\x00\xff\xaa\x13" + blob + b"\xaa\x55\x99\x00" + other + b"\x55"
    parser = p.Parser()
    frames = []
    for index in range(0, len(stream), 3):
        got, _ = parser.feed(stream[index : index + 3])
        frames.extend(got)
    assert [frame.type for frame in frames] == [p.T_STATUS, p.T_ACK]
    assert frames[0].len if hasattr(frames[0], "len") else True
    assert len(frames[0].payload) == 30


def test_bad_crc_is_reported_and_next_frame_survives():
    bad = bytearray(p.Frame(p.T_GET_STATUS, p.FLAG_ACK_REQ, 3).encode())
    bad[3] ^= 0x01
    good = p.Frame(p.T_STATUS, 0, 4, bytes(30)).encode()
    parser = p.Parser()
    frames, errors = parser.feed(bytes(bad) + good)
    assert errors >= 1
    assert any(frame.type == p.T_STATUS for frame in frames)


def test_status_payload_layout():
    payload = (
        bytes([p.STATE_MOVING, p.STF_ESTOP | p.STF_LINK_LOSS | p.STF_AD_FAULT])
        + (-288000).to_bytes(4, "little", signed=True)
        + (144000).to_bytes(4, "little", signed=True)
        + (6685).to_bytes(4, "little", signed=True)
        + (-120).to_bytes(4, "little", signed=True)
        + (p.AXF_HOMED | p.AXF_MOVING).to_bytes(2, "little")
        + (p.AXF_HOMED | p.AXF_DRIVER_FAULT).to_bytes(2, "little")
        + (12000).to_bytes(2, "little")
        + (245).to_bytes(2, "little")
        + (123456).to_bytes(4, "little")
    )
    assert len(payload) == 30
    status = p.MountStatus.parse(payload)
    assert status.state == p.STATE_MOVING
    assert status.pos_ad == -288000
    assert status.pos_dec == 144000
    assert status.rate_ad == 6685
    assert status.estop and status.link_loss
    assert status.ad_homed and status.dec_homed
    assert status.moving
    assert status.fault
    assert status.vbus_mv == 12000
    assert status.temp_cx10 == 245
    assert status.uptime_ms == 123456


def test_status_requires_30_bytes():
    with pytest.raises(ValueError):
        p.MountStatus.parse(bytes(29))


def test_payload_builders():
    assert len(p.encode_move(p.AXIS_BOTH, 100, -200, 800, 400, 1000)) == 15
    assert len(p.encode_home(p.AXIS_BOTH, 400, 100)) == 5
    assert len(p.encode_set_track(p.AXIS_BOTH, 6685, 0)) == 9
    assert len(p.encode_set_limits(-288000, 288000, -152000, 152000)) == 16

    mask, pos_ad, pos_dec, result = p.decode_move_done(
        struct.pack("<BiiB", 3, 10, -20, 0)
    )
    assert (mask, pos_ad, pos_dec, result) == (3, 10, -20, 0)


def test_max_payload_bound():
    blob = p.Frame(p.T_HTTP_RES, p.FLAG_MORE, 9, bytes(p.MAX_PAYLOAD)).encode()
    parser = p.Parser()
    frames, errors = parser.feed(blob)
    assert not errors
    assert len(frames) == 1
    assert len(frames[0].payload) == p.MAX_PAYLOAD

    with pytest.raises(ValueError):
        p.Frame(p.T_HTTP_RES, 0, 1, bytes(p.MAX_PAYLOAD + 1)).encode()
