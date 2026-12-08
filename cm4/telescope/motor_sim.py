"""Contrôleur moteur simulé.

Il se place derrière un `LoopbackPair` et répond au protocole TSP1 exactement
comme l'ESP32 n°2 (`firmware/motor/`) : accusés, positions estimées,
référencement, butées logicielles, perte de liaison, arrêt d'urgence.

Le CM4 parle donc au même `MotorLink` en simulation et sur le matériel.
"""

from __future__ import annotations

import struct
import threading
import time
from dataclasses import dataclass, field

from . import protocol as p
from .config import MountConfig
from .link import LoopbackEnd, LoopbackPair
from .mount import MountGeometry
from .protocol import Frame, Parser


@dataclass
class _Axis:
    position: float = 0.0
    velocity: float = 0.0
    target: float | None = None
    max_rate: float = 800.0
    accel: float = 400.0
    tracking_rate: float = 0.0
    homed: bool = False
    home_sensor: bool = False
    limit_min: float = -288000.0
    limit_max: float = 288000.0
    home_offset: float = 0.0
    homing: bool = False
    limit_hit: bool = False
    fault: bool = False


@dataclass
class SimulatedMotorController:
    """ESP32 n°2 + TMC2209 + mécanique, simulés."""

    mount: MountConfig = field(default_factory=MountConfig)
    tick_s: float = 0.02
    driver_faults: bool = False
    home_search_rate: float = 900.0

    def __post_init__(self) -> None:
        pair = LoopbackPair()
        self.transport_a: LoopbackEnd = pair.a  # côté CM4
        self.transport_b: LoopbackEnd = pair.b  # côté « firmware »
        geometry = MountGeometry(self.mount)
        ad_limits = geometry.ad_limits()
        dec_limits = geometry.dec_limits()
        self.ad = _Axis(
            limit_min=float(ad_limits.min_steps),
            limit_max=float(ad_limits.max_steps),
            home_offset=self.mount.ad.home_offset_deg * self.mount.ad.steps_per_deg,
        )
        self.dec = _Axis(
            limit_min=float(dec_limits.min_steps),
            limit_max=float(dec_limits.max_steps),
            home_offset=self.mount.dec.home_offset_deg * self.mount.dec.steps_per_deg,
        )
        self._parser = Parser()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at = time.monotonic()
        self._status_accum = 0.0

        self.last_rx = time.monotonic()
        self.estop = False
        self.link_loss = False
        self.move_mask = 0
        self.move_report = 0
        self.move_result = 0
        self.move_seq = 0
        self.home_mask = 0
        self.home_started = 0.0
        self.home_seq = 0

        self.frames_rx = 0
        self.nacks = 0
        self.move_commands = 0

    # ------------------------------------------------------------------
    @property
    def cm4_transport(self) -> LoopbackEnd:
        return self.transport_a

    def start(self) -> "SimulatedMotorController":
        self._thread = threading.Thread(target=self._loop, name="motor-sim", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    # ------------------------------------------------------------------
    def _loop(self) -> None:
        last = time.monotonic()
        while not self._stop.is_set():
            data = self.transport_b.read(0.004)
            if data:
                frames, _ = self._parser.feed(data)
                for frame in frames:
                    self.frames_rx += 1
                    self.last_rx = time.monotonic()
                    self.link_loss = False
                    with self._lock:
                        self._handle(frame)
            now = time.monotonic()
            dt = now - last
            if dt > 0:
                with self._lock:
                    self._tick(min(0.2, dt), now)
                last = now
        with self._lock:
            for axis in (self.ad, self.dec):
                axis.velocity = 0.0
                axis.tracking_rate = 0.0
                axis.target = None

    # ------------------------------------------------------------------
    def _send(
        self,
        mtype: int,
        payload: bytes = b"",
        seq: int = 0,
        flags: int = p.FLAG_REPLY,
    ) -> None:
        self.transport_b.write(Frame(mtype, flags, seq, payload).encode())

    def _ack(self, seq: int) -> None:
        self._send(p.T_ACK, b"", seq)

    def _nack(self, seq: int, code: int) -> None:
        self.nacks += 1
        self._send(p.T_NACK, bytes([code]), seq)

    def _pos_bytes(self) -> bytes:
        return (
            int(round(self.ad.position)).to_bytes(4, "little", signed=True)
            + int(round(self.dec.position)).to_bytes(4, "little", signed=True)
        )

    def _finish_move(self, result: int, seq: int | None = None) -> None:
        mask = self.move_report or self.move_mask
        self.move_report = 0
        self.move_mask = 0
        self.move_result = result
        self._send(
            p.T_MOVE_DONE,
            bytes([mask or p.AXIS_BOTH]) + self._pos_bytes() + bytes([result]),
            self.move_seq if seq is None else seq,
        )

    # ------------------------------------------------------------------
    def _handle(self, frame: Frame) -> None:
        if self.estop and frame.type not in (
            p.T_CLEAR_ESTOP,
            p.T_GET_STATUS,
            p.T_PING,
            p.T_ESTOP,
        ):
            if frame.flags & p.FLAG_ACK_REQ:
                self._nack(frame.seq, p.ERR_ESTOP_ACTIVE)
            return
        handler = getattr(self, f"_h_{frame.type:02x}", None)
        if handler is None:
            if frame.flags & p.FLAG_ACK_REQ:
                self._nack(frame.seq, p.ERR_UNKNOWN_TYPE)
            return
        handler(frame)

    # -- handlers ------------------------------------------------------
    def _h_01(self, frame: Frame) -> None:  # PING
        if frame.flags & p.FLAG_ACK_REQ:
            self._ack(frame.seq)
        uptime = int((time.monotonic() - self._started_at) * 1000)
        self._send(p.T_PONG, uptime.to_bytes(4, "little") + bytes([p.VER]), frame.seq)

    def _h_03(self, frame: Frame) -> None:  # HELLO
        if frame.flags & p.FLAG_ACK_REQ:
            self._ack(frame.seq)
        self._send(
            p.T_HELLO_ACK,
            bytes([p.VER]) + (1000).to_bytes(2, "little") + bytes([2, 0]),
            frame.seq,
        )

    def _h_10(self, frame: Frame) -> None:  # HOME
        if len(frame.payload) < 5:
            self._nack(frame.seq, p.ERR_BAD_LEN)
            return
        mask = frame.payload[0] & p.AXIS_BOTH
        if not mask:
            self._nack(frame.seq, p.ERR_BAD_ARG)
            return
        if self.move_mask or self.home_mask:
            self._nack(frame.seq, p.ERR_BUSY)
            return
        if frame.flags & p.FLAG_ACK_REQ:
            self._ack(frame.seq)
        self.home_mask = mask
        self.home_started = time.monotonic()
        self.home_seq = frame.seq
        for axis, flag in ((self.ad, p.AXIS_AD), (self.dec, p.AXIS_DEC)):
            if mask & flag:
                axis.homing = True
                axis.target = None
                axis.velocity = 0.0
                axis.tracking_rate = 0.0

    def _h_20(self, frame: Frame) -> None:  # MOVE
        # <BiiHHH = 15 octets : masque, AD, DEC, vitesse, accélération, TTL
        if len(frame.payload) < 15:
            self._nack(frame.seq, p.ERR_BAD_LEN)
            return
        mask, target_ad, target_dec, rate, accel, ttl = struct.unpack(
            "<BiiHHH", frame.payload[:15]
        )
        mask &= p.AXIS_BOTH
        if not mask:
            self._nack(frame.seq, p.ERR_BAD_ARG)
            return
        if self.move_mask or self.home_mask:
            self._nack(frame.seq, p.ERR_BUSY)
            return
        if (mask & p.AXIS_AD and not self.ad.homed) or (
            mask & p.AXIS_DEC and not self.dec.homed
        ):
            self._nack(frame.seq, p.ERR_NOT_HOMED)
            return
        if mask & p.AXIS_AD and not (self.ad.limit_min <= target_ad <= self.ad.limit_max):
            self._nack(frame.seq, p.ERR_OUT_OF_RANGE)
            return
        if mask & p.AXIS_DEC and not (
            self.dec.limit_min <= target_dec <= self.dec.limit_max
        ):
            self._nack(frame.seq, p.ERR_OUT_OF_RANGE)
            return
        if frame.flags & p.FLAG_ACK_REQ:
            self._ack(frame.seq)
        for axis, flag, target in (
            (self.ad, p.AXIS_AD, target_ad),
            (self.dec, p.AXIS_DEC, target_dec),
        ):
            if mask & flag:
                axis.target = float(target)
                axis.max_rate = max(1.0, float(rate))
                axis.accel = max(1.0, float(accel))
                axis.tracking_rate = 0.0
                axis.limit_hit = False
        self.move_mask = mask
        self.move_report = mask
        self.move_result = p.RESULT_OK
        self.move_seq = frame.seq
        self.move_commands += 1

    def _h_22(self, frame: Frame) -> None:  # STOP
        if len(frame.payload) < 2:
            self._nack(frame.seq, p.ERR_BAD_LEN)
            return
        mask = frame.payload[0] & p.AXIS_BOTH
        decelerate = frame.payload[1]
        if frame.flags & p.FLAG_ACK_REQ:
            self._ack(frame.seq)
        for axis, flag in ((self.ad, p.AXIS_AD), (self.dec, p.AXIS_DEC)):
            if mask & flag:
                axis.target = None
                axis.tracking_rate = 0.0
                axis.homing = False
                if not decelerate:
                    axis.velocity = 0.0
        if self.move_report & mask:
            self.move_report &= ~mask
            if not self.move_report:
                self.move_result = p.RESULT_STOPPED
                self.move_mask = 0
                self._send(
                    p.T_MOVE_DONE,
                    bytes([mask]) + self._pos_bytes() + bytes([p.RESULT_STOPPED]),
                    self.move_seq,
                )
        self.home_mask = 0 if not (mask & self.home_mask) else self.home_mask
        self._send(p.T_STOP_DONE, bytes([mask]) + self._pos_bytes(), frame.seq)

    def _h_30(self, frame: Frame) -> None:  # SET_TRACK
        if len(frame.payload) < 9:
            self._nack(frame.seq, p.ERR_BAD_LEN)
            return
        mask, rate_ad, rate_dec = struct.unpack("<Bii", frame.payload[:9])
        if not (self.ad.homed and self.dec.homed):
            self._nack(frame.seq, p.ERR_NOT_HOMED)
            return
        if self.move_mask or self.home_mask:
            self._nack(frame.seq, p.ERR_BUSY)
            return
        if frame.flags & p.FLAG_ACK_REQ:
            self._ack(frame.seq)
        if mask & p.AXIS_AD:
            self.ad.tracking_rate = rate_ad / 1000.0
        if mask & p.AXIS_DEC:
            self.dec.tracking_rate = rate_dec / 1000.0
        self._send(
            p.T_TRACK_STATUS,
            bytes([mask])
            + int(round(self.ad.tracking_rate * 1000)).to_bytes(4, "little", signed=True)
            + int(round(self.dec.tracking_rate * 1000)).to_bytes(4, "little", signed=True),
            frame.seq,
        )

    def _h_32(self, frame: Frame) -> None:  # TRACK_STOP
        mask = (frame.payload[0] & p.AXIS_BOTH) if frame.payload else p.AXIS_BOTH
        if frame.flags & p.FLAG_ACK_REQ:
            self._ack(frame.seq)
        if mask & p.AXIS_AD:
            self.ad.tracking_rate = 0.0
        if mask & p.AXIS_DEC:
            self.dec.tracking_rate = 0.0
        self._send(p.T_TRACK_STATUS, bytes([mask]) + bytes(8), frame.seq)

    def _h_40(self, frame: Frame) -> None:  # GET_STATUS
        if frame.flags & p.FLAG_ACK_REQ:
            self._ack(frame.seq)
        self._emit_status(frame.seq)

    def _h_50(self, frame: Frame) -> None:  # SET_LIMITS
        if len(frame.payload) < 16:
            self._nack(frame.seq, p.ERR_BAD_LEN)
            return
        ad_min, ad_max, dec_min, dec_max = struct.unpack("<iiii", frame.payload[:16])
        if ad_min >= ad_max or dec_min >= dec_max:
            self._nack(frame.seq, p.ERR_BAD_ARG)
            return
        self.ad.limit_min, self.ad.limit_max = float(ad_min), float(ad_max)
        self.dec.limit_min, self.dec.limit_max = float(dec_min), float(dec_max)
        self._ack(frame.seq)

    def _h_51(self, frame: Frame) -> None:  # ESTOP
        self._ack(frame.seq)
        self.estop = True
        for axis in (self.ad, self.dec):
            axis.velocity = 0.0
            axis.tracking_rate = 0.0
            axis.target = None
            axis.homing = False
        if self.move_report:
            self._finish_move(p.RESULT_STOPPED)
        self.home_mask = 0

    def _h_52(self, frame: Frame) -> None:  # CLEAR_ESTOP
        self.estop = False
        self._ack(frame.seq)

    # -- sorties -------------------------------------------------------
    def _axis_flags(self, axis: _Axis) -> int:
        flags = 0
        if axis.homed:
            flags |= p.AXF_HOMED
        if axis.home_sensor:
            flags |= p.AXF_HOME_SENSOR
        if axis.position <= axis.limit_min + 1:
            flags |= p.AXF_LIMIT_MIN
        if axis.position >= axis.limit_max - 1:
            flags |= p.AXF_LIMIT_MAX
        if abs(axis.velocity) > 0.5 or axis.target is not None or axis.tracking_rate:
            flags |= p.AXF_MOVING
        if axis.fault:
            flags |= p.AXF_DRIVER_FAULT
        return flags

    def _emit_status(self, seq: int = 0) -> None:
        tracking = bool(self.ad.tracking_rate or self.dec.tracking_rate)
        if self.estop:
            state = p.STATE_ESTOP
        elif self.home_mask:
            state = p.STATE_HOMING
        elif self.move_mask:
            state = p.STATE_MOVING
        elif tracking:
            state = p.STATE_TRACKING
        elif self.ad.fault or self.dec.fault:
            state = p.STATE_ERROR
        else:
            state = p.STATE_IDLE
        flags = 0
        if self.estop:
            flags |= p.STF_ESTOP
        if self.link_loss:
            flags |= p.STF_LINK_LOSS
        if self.ad.fault:
            flags |= p.STF_AD_FAULT
        if self.dec.fault:
            flags |= p.STF_DEC_FAULT
        if self.ad.limit_hit or self.dec.limit_hit:
            flags |= p.STF_LIMITS
        payload = (
            bytes([state, flags])
            + int(round(self.ad.position)).to_bytes(4, "little", signed=True)
            + int(round(self.dec.position)).to_bytes(4, "little", signed=True)
            + int(round(self.ad.velocity * 1000)).to_bytes(4, "little", signed=True)
            + int(round(self.dec.velocity * 1000)).to_bytes(4, "little", signed=True)
            + self._axis_flags(self.ad).to_bytes(2, "little")
            + self._axis_flags(self.dec).to_bytes(2, "little")
            + (12000).to_bytes(2, "little")
            + (245).to_bytes(2, "little")
            + int((time.monotonic() - self._started_at) * 1000).to_bytes(4, "little")
        )
        self._send(p.T_STATUS, payload, seq, flags=0)

    # -- dynamique -----------------------------------------------------
    def _tick(self, dt: float, now: float) -> None:
        tracking = bool(self.ad.tracking_rate or self.dec.tracking_rate)
        limit_s = 5.0 if tracking else 1.5
        if not self.link_loss and (now - self.last_rx) > limit_s:
            if self.move_report or self.home_mask or tracking:
                self.link_loss = True
                self.ad.tracking_rate = 0.0
                self.dec.tracking_rate = 0.0
                self.home_mask = 0
                if self.move_report:
                    self._finish_move(p.RESULT_LINK_LOST)

        if self.estop:
            return

        for axis in (self.ad, self.dec):
            if axis.homing:
                self._tick_homing(axis, dt, now)
            else:
                self._integrate(axis, dt)

        if self.home_mask and not (self.ad.homing or self.dec.homing):
            mask = self.home_mask
            self.home_mask = 0
            result = 0 if (self.ad.homed and self.dec.homed) else 1
            self._send(
                p.T_HOME_DONE,
                bytes([mask]) + self._pos_bytes() + bytes([result]),
                self.home_seq,
            )

        if self.move_report:
            done = True
            for axis, flag in ((self.ad, p.AXIS_AD), (self.dec, p.AXIS_DEC)):
                if not (self.move_report & flag):
                    continue
                if axis.target is not None or abs(axis.velocity) > 0.5:
                    done = False
            if done:
                self._finish_move(p.RESULT_OK)

        self._status_accum += dt
        if self._status_accum >= 0.2:
            self._status_accum = 0.0
            self._emit_status()

    def _integrate(self, axis: _Axis, dt: float) -> None:
        if axis.target is not None:
            remaining = axis.target - axis.position
            if abs(remaining) <= 0.5:
                axis.position = axis.target
                axis.velocity = 0.0
                axis.target = None
                return
            direction = 1.0 if remaining > 0 else -1.0
            v_stop = (2.0 * axis.accel * abs(remaining)) ** 0.5
            desired = min(axis.max_rate, v_stop) * direction
            if axis.velocity * direction < desired * direction:
                axis.velocity = axis.velocity + axis.accel * dt * direction
                if axis.velocity * direction > desired * direction:
                    axis.velocity = desired
            else:
                axis.velocity = max(desired, axis.velocity - axis.accel * dt * direction)
        elif abs(axis.tracking_rate) > 1e-9:
            axis.velocity = axis.tracking_rate
        elif axis.velocity:
            step = axis.accel * dt
            if abs(axis.velocity) <= step:
                axis.velocity = 0.0
            else:
                axis.velocity -= step * (1.0 if axis.velocity > 0 else -1.0)

        axis.position += axis.velocity * dt

        if axis.position <= axis.limit_min:
            axis.position = axis.limit_min
            axis.velocity = 0.0
            axis.limit_hit = True
            if axis.target is not None:
                axis.target = None
                if self.move_report:
                    self._finish_move(p.RESULT_LIMIT)
        elif axis.position >= axis.limit_max:
            axis.position = axis.limit_max
            axis.velocity = 0.0
            axis.limit_hit = True
            if axis.target is not None:
                axis.target = None
                if self.move_report:
                    self._finish_move(p.RESULT_LIMIT)

    def _tick_homing(self, axis: _Axis, dt: float, now: float) -> None:
        elapsed = now - self.home_started
        axis.home_sensor = axis.position <= axis.home_offset + 10
        if axis.home_sensor:
            axis.position = axis.home_offset
            axis.velocity = 0.0
            axis.homed = True
            axis.homing = False
            axis.limit_hit = False
            return
        rate = -self.home_search_rate if elapsed < 0.5 else -150.0
        axis.velocity = rate
        axis.position += rate * dt
        if elapsed > 60.0:
            axis.homing = False
            axis.velocity = 0.0
