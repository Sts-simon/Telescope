"""Côté Python de la trame TSP1 (docs/protocole-uart.md).

Le format est volontairement identique à `firmware/common/tsp1.h` : les
constantes de type, les codes d'erreur et l'analyseur sont les mêmes, ce qui
permet de tester le dialogue avec un contrôleur simulé ou réel sans
traduction intermédiaire.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

SOF1 = 0xAA
SOF2 = 0x55
VER = 0x01
HEADER_LEN = 8
MAX_PAYLOAD = 1024

FLAG_ACK_REQ = 0x01
FLAG_REPLY = 0x02
FLAG_MORE = 0x04
FLAG_URGENT = 0x08

# Erreurs
ERR_CRC = 0x01
ERR_UNKNOWN_TYPE = 0x02
ERR_BAD_LEN = 0x03
ERR_BAD_ARG = 0x04
ERR_BAD_STATE = 0x05
ERR_BUSY = 0x10
ERR_NOT_HOMED = 0x11
ERR_OUT_OF_RANGE = 0x12
ERR_EXPIRED = 0x13
ERR_DRIVER_FAULT = 0x20
ERR_HOME_NOT_FOUND = 0x21
ERR_ESTOP_ACTIVE = 0x30
ERR_INTERNAL = 0x40
ERR_NOT_HANDLED = 0x50

ERROR_NAMES = {
    ERR_CRC: "CRC",
    ERR_UNKNOWN_TYPE: "UNKNOWN_TYPE",
    ERR_BAD_LEN: "BAD_LEN",
    ERR_BAD_ARG: "BAD_ARG",
    ERR_BAD_STATE: "BAD_STATE",
    ERR_BUSY: "BUSY",
    ERR_NOT_HOMED: "NOT_HOMED",
    ERR_OUT_OF_RANGE: "OUT_OF_RANGE",
    ERR_EXPIRED: "EXPIRED",
    ERR_DRIVER_FAULT: "DRIVER_FAULT",
    ERR_HOME_NOT_FOUND: "HOME_NOT_FOUND",
    ERR_ESTOP_ACTIVE: "ESTOP_ACTIVE",
    ERR_INTERNAL: "INTERNAL",
    ERR_NOT_HANDLED: "NOT_HANDLED",
}

# Axes
AXIS_AD = 0x01
AXIS_DEC = 0x02
AXIS_BOTH = 0x03

# Types — moteur
T_PING = 0x01
T_PONG = 0x02
T_HELLO = 0x03
T_HELLO_ACK = 0x04
T_ACK = 0x05
T_NACK = 0x06
T_ERROR = 0x07
T_HOME = 0x10
T_HOME_DONE = 0x11
T_MOVE = 0x20
T_MOVE_DONE = 0x21
T_STOP = 0x22
T_STOP_DONE = 0x23
T_SET_TRACK = 0x30
T_TRACK_STATUS = 0x31
T_TRACK_STOP = 0x32
T_GET_STATUS = 0x40
T_STATUS = 0x41
T_HEARTBEAT = 0x42
T_SET_LIMITS = 0x50
T_ESTOP = 0x51
T_CLEAR_ESTOP = 0x52

# Types — nœud web
T_HTTP_REQ = 0x60
T_HTTP_RES = 0x61
T_NODE_HELLO = 0x62
T_NODE_HELLO_ACK = 0x63

# États moteur
STATE_IDLE = 0
STATE_MOVING = 1
STATE_HOMING = 2
STATE_TRACKING = 3
STATE_ERROR = 4
STATE_ESTOP = 5

STATE_NAMES = {
    STATE_IDLE: "idle",
    STATE_MOVING: "moving",
    STATE_HOMING: "homing",
    STATE_TRACKING: "tracking",
    STATE_ERROR: "error",
    STATE_ESTOP: "estop",
}

# Résultats MOVE_DONE / HOME_DONE
RESULT_OK = 0
RESULT_STOPPED = 1
RESULT_LIMIT = 2
RESULT_DRIVER = 3
RESULT_LINK_LOST = 4

# Bits de l'état d'axe dans STATUS
AXF_HOMED = 0x0001
AXF_HOME_SENSOR = 0x0002
AXF_LIMIT_MIN = 0x0004
AXF_LIMIT_MAX = 0x0008
AXF_MOVING = 0x0010
AXF_DRIVER_FAULT = 0x0020
AXF_STALL = 0x0040

# Bits de STATUS.flags
STF_ESTOP = 0x01
STF_LINK_LOSS = 0x02
STF_AD_FAULT = 0x04
STF_DEC_FAULT = 0x08
STF_LIMITS = 0x10

STATUS_STRUCT = struct.Struct("<BBiii iHHHHI".replace(" ", ""))


def crc16(data: bytes) -> int:
    """CRC-16/CCITT-FALSE, identique au firmware (`0x29B1` pour "123456789")."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


@dataclass(frozen=True, slots=True)
class Frame:
    type: int
    flags: int = FLAG_ACK_REQ
    seq: int = 0
    payload: bytes = b""

    def encode(self) -> bytes:
        if len(self.payload) > MAX_PAYLOAD:
            raise ValueError("charge utile trop longue")
        header = struct.pack(
            "<BBBBBBH", SOF1, SOF2, VER, self.type, self.flags, self.seq,
            len(self.payload),
        )
        body = header[2:] + self.payload
        return header + self.payload + struct.pack("<H", crc16(body))


class Parser:
    """Analyseur à tampon : cherche `AA 55 01`, valide la longueur puis le
    CRC, et reprend la recherche un octet plus loin en cas d'erreur. Cette
    forme est plus simple à rendre robuste qu'un automate par octet et se
    comporte comme le firmware sur les mêmes flux (trame tronquée suivie
    d'une trame valide, faux en-tête, octets parasites).
    """

    def __init__(self) -> None:
        self.buf = bytearray()
        self.frames_ok = 0
        self.frames_bad = 0

    def feed(self, data: bytes) -> tuple[list[Frame], int]:
        """Consomme des octets ; retourne (trames, nombre d'erreurs)."""
        self.buf.extend(data)
        frames: list[Frame] = []
        errors = 0
        while True:
            frame, error = self._next_frame()
            if error:
                # une erreur fait toujours progresser d'un octet : on continue
                # la lecture, la trame valide suivante ne doit pas être perdue
                errors += 1
                continue
            if frame is None:
                break
            frames.append(frame)
        return frames, errors

    def _next_frame(self) -> tuple[Frame | None, bool]:
        buf = self.buf
        while True:
            index = buf.find(b"\xaa\x55\x01")
            if index < 0:
                # conserve un éventuel début AA 55
                if len(buf) > 2:
                    del buf[: len(buf) - 2]
                return None, False
            if index:
                del buf[:index]
                index = 0
            if len(buf) < HEADER_LEN:
                return None, False
            length = buf[6] | (buf[7] << 8)
            if length > MAX_PAYLOAD:
                self.frames_bad += 1
                del buf[:1]
                return None, True
            total = HEADER_LEN + length + 2
            if len(buf) < total:
                return None, False
            expected = buf[HEADER_LEN + length] | (buf[HEADER_LEN + length + 1] << 8)
            if crc16(bytes(buf[2 : HEADER_LEN + length])) != expected:
                self.frames_bad += 1
                del buf[:1]
                return None, True
            frame = Frame(
                type=buf[3],
                flags=buf[4],
                seq=buf[5],
                payload=bytes(buf[HEADER_LEN : HEADER_LEN + length]),
            )
            del buf[:total]
            self.frames_ok += 1
            return frame, False


# ----------------------------------------------------------------------
# Charges utiles
# ----------------------------------------------------------------------
def encode_move(
    axis_mask: int,
    target_ad: int,
    target_dec: int,
    max_rate: int,
    accel: int,
    ttl_ms: int,
) -> bytes:
    return struct.pack("<BiiHHH", axis_mask, target_ad, target_dec, max_rate, accel, ttl_ms)


def encode_home(axis_mask: int, search_rate: int, backoff_rate: int) -> bytes:
    return struct.pack("<BHH", axis_mask, search_rate, backoff_rate)


def encode_stop(axis_mask: int, mode: int = 1) -> bytes:
    return struct.pack("<BB", axis_mask, mode)


def encode_set_track(axis_mask: int, rate_ad: int, rate_dec: int) -> bytes:
    return struct.pack("<Bii", axis_mask, rate_ad, rate_dec)


def encode_track_stop(axis_mask: int) -> bytes:
    return struct.pack("<B", axis_mask)


def encode_set_limits(
    ad_min: int, ad_max: int, dec_min: int, dec_max: int
) -> bytes:
    return struct.pack("<iiii", ad_min, ad_max, dec_min, dec_max)


@dataclass(frozen=True, slots=True)
class MountStatus:
    state: int
    flags: int
    pos_ad: int
    pos_dec: int
    rate_ad: int
    rate_dec: int
    ad_flags: int
    dec_flags: int
    vbus_mv: int
    temp_cx10: int
    uptime_ms: int

    @classmethod
    def parse(cls, payload: bytes) -> "MountStatus":
        if len(payload) < 30:
            raise ValueError(f"STATUS de {len(payload)} octets, 30 attendus")
        fields = struct.unpack("<BBiiiiHHHHI", payload[:30])
        return cls(*fields)

    @property
    def estop(self) -> bool:
        return bool(self.flags & STF_ESTOP)

    @property
    def link_loss(self) -> bool:
        return bool(self.flags & STF_LINK_LOSS)

    @property
    def ad_homed(self) -> bool:
        return bool(self.ad_flags & AXF_HOMED)

    @property
    def dec_homed(self) -> bool:
        return bool(self.dec_flags & AXF_HOMED)

    @property
    def moving(self) -> bool:
        return bool(
            self.ad_flags & AXF_MOVING
            or self.dec_flags & AXF_MOVING
            or self.state in (STATE_MOVING, STATE_HOMING)
        )

    @property
    def tracking(self) -> bool:
        return self.state == STATE_TRACKING or bool(self.rate_ad or self.rate_dec)

    @property
    def fault(self) -> bool:
        return bool(self.flags & (STF_AD_FAULT | STF_DEC_FAULT))

    def to_dict(self) -> dict:
        return {
            "state": STATE_NAMES.get(self.state, "unknown"),
            "estop": self.estop,
            "link_loss": self.link_loss,
            "pos_ad": self.pos_ad,
            "pos_dec": self.pos_dec,
            "rate_ad": self.rate_ad,
            "rate_dec": self.rate_dec,
            "ad_homed": self.ad_homed,
            "dec_homed": self.dec_homed,
            "moving": self.moving,
            "tracking": self.tracking,
            "fault": self.fault,
            "vbus_mv": self.vbus_mv,
            "temp_c": self.temp_cx10 / 10.0,
            "uptime_ms": self.uptime_ms,
        }


def decode_move_done(payload: bytes) -> tuple[int, int, int, int]:
    mask, pos_ad, pos_dec, result = struct.unpack("<BiiB", payload[:10])
    return mask, pos_ad, pos_dec, result


def decode_home_done(payload: bytes) -> tuple[int, int, int, int]:
    mask, pos_ad, pos_dec, result = struct.unpack("<BiiB", payload[:10])
    return mask, pos_ad, pos_dec, result


def decode_track_status(payload: bytes) -> tuple[int, int, int]:
    return struct.unpack("<Bii", payload[:9])


def decode_stop_done(payload: bytes) -> tuple[int, int, int]:
    return struct.unpack("<Bii", payload[:9])
