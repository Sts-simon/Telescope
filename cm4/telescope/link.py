"""Liaison UART vers un contrôleur TSP1 (moteur, ou nœud web).

La même classe sert au matériel réel (port série POSIX, sans pyserial) et à
la simulation (`LoopbackPair`) : le code appelant ne sait pas laquelle des
deux est en place.
"""

from __future__ import annotations

import os
import select
import termios
import threading
import time
from typing import Protocol

from . import protocol as p
from .protocol import Frame, MountStatus, Parser


class LinkError(RuntimeError):
    """Erreur de liaison (timeout, port absent, trame refusée)."""


class MotorError(LinkError):
    def __init__(self, code: int) -> None:
        self.code = code
        super().__init__(p.ERROR_NAMES.get(code, f"erreur 0x{code:02X}"))


class Transport(Protocol):
    def write(self, data: bytes) -> None: ...
    def read(self, timeout: float) -> bytes: ...
    def close(self) -> None: ...


# ----------------------------------------------------------------------
# Transports
# ----------------------------------------------------------------------
class _Queue:
    """File d'octets partagée entre les deux extrémités d'une boucle locale."""

    def __init__(self) -> None:
        self._data = bytearray()
        self._cond = threading.Condition()
        self._closed = False

    def push(self, data: bytes) -> None:
        with self._cond:
            self._data.extend(data)
            self._cond.notify_all()

    def pop(self, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        with self._cond:
            while not self._data and not self._closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return b""
                self._cond.wait(remaining)
            data = bytes(self._data)
            self._data.clear()
            return data

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()


class LoopbackEnd:
    def __init__(self, inbox: _Queue, outbox: _Queue) -> None:
        self._inbox = inbox
        self._outbox = outbox

    def write(self, data: bytes) -> None:
        self._outbox.push(data)

    def read(self, timeout: float) -> bytes:
        return self._inbox.pop(timeout)

    def close(self) -> None:
        self._inbox.close()
        self._outbox.close()


class LoopbackPair:
    """Deux extrémités reliées en mémoire, comme un câble UART."""

    def __init__(self) -> None:
        a_to_b, b_to_a = _Queue(), _Queue()
        self.a = LoopbackEnd(b_to_a, a_to_b)
        self.b = LoopbackEnd(a_to_b, b_to_a)


class SerialTransport:
    """Port série POSIX brut (8N1), sans dépendance à pyserial.

    Le CM4 utilise `/dev/ttyAMA*` ; le mode non bloquant + select évite tout
    blocage du thread lecteur.
    """

    _BAUDS = {
        9600: termios.B9600,
        19200: termios.B19200,
        38400: termios.B38400,
        57600: termios.B57600,
        115200: termios.B115200,
        230400: termios.B230400,
        460800: termios.B460800,
        921600: termios.B921600,
    }

    def __init__(self, port: str, baud: int = 115200) -> None:
        if baud not in self._BAUDS:
            raise LinkError(f"débit non supporté : {baud}")
        try:
            self._fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except OSError as exc:
            raise LinkError(f"ouverture de {port} impossible : {exc}") from exc
        try:
            attrs = termios.tcgetattr(self._fd)
            iflag, oflag, cflag, lflag, _ispeed, _ospeed, cc = attrs
            iflag = 0
            oflag = 0
            lflag = 0
            cflag = termios.CREAD | termios.CLOCAL | termios.CS8
            cc = list(cc)
            cc[termios.VMIN] = 0
            cc[termios.VTIME] = 0
            termios.tcsetattr(
                self._fd,
                termios.TCSANOW,
                [iflag, oflag, cflag, lflag, self._BAUDS[baud], self._BAUDS[baud], cc],
            )
            termios.tcflush(self._fd, termios.TCIOFLUSH)
        except termios.error as exc:
            os.close(self._fd)
            raise LinkError(f"configuration de {port} impossible : {exc}") from exc

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            try:
                written = os.write(self._fd, view)
            except BlockingIOError:
                time.sleep(0.001)
                continue
            except OSError as exc:
                raise LinkError(f"écriture série : {exc}") from exc
            view = view[written:]

    def read(self, timeout: float) -> bytes:
        try:
            ready, _, _ = select.select([self._fd], [], [], max(0.0, timeout))
        except OSError as exc:
            raise LinkError(f"lecture série : {exc}") from exc
        if not ready:
            return b""
        try:
            return os.read(self._fd, 4096)
        except BlockingIOError:
            return b""
        except OSError as exc:
            raise LinkError(f"lecture série : {exc}") from exc

    def close(self) -> None:
        try:
            os.close(self._fd)
        except OSError:
            pass


# ----------------------------------------------------------------------
# Client TSP1 générique (stop-and-wait, acquittements, télémétrie)
# ----------------------------------------------------------------------
class DeviceLink:
    def __init__(
        self,
        transport: Transport,
        ack_timeout_s: float = 0.15,
        retries: int = 3,
        link_loss_s: float = 2.0,
        heartbeat_s: float = 0.0,
    ) -> None:
        self.transport = transport
        self.ack_timeout_s = ack_timeout_s
        self.retries = retries
        self.link_loss_s = link_loss_s
        self.heartbeat_s = heartbeat_s

        self._parser = Parser()
        self._cond = threading.Condition()
        self._acks: dict[int, tuple[str, int]] = {}
        self._replies: dict[int, list[Frame]] = {}
        self._seq = 0
        self._closing = threading.Event()
        self._thread: threading.Thread | None = None
        self._heartbeat_thread: threading.Thread | None = None
        self.last_rx = 0.0
        self.link_errors = 0
        self.frames_rx = 0
        self.estop = False
        self.status: MountStatus | None = None
        self.on_frame = None  # callback(Frame) pour les trames non sollicitées

    # -- cycle de vie ---------------------------------------------------
    def start(self) -> "DeviceLink":
        self.last_rx = time.monotonic()
        self._thread = threading.Thread(
            target=self._reader_loop, name="tsp1-reader", daemon=True
        )
        self._thread.start()
        if self.heartbeat_s > 0:
            self._heartbeat_thread = threading.Thread(
                target=self._heartbeat_loop, name="tsp1-heartbeat", daemon=True
            )
            self._heartbeat_thread.start()
        return self

    def close(self) -> None:
        self._closing.set()
        try:
            self.transport.close()
        except Exception:  # noqa: BLE001 - fermeture best effort
            pass
        with self._cond:
            self._cond.notify_all()

    @property
    def linked(self) -> bool:
        return (time.monotonic() - self.last_rx) < self.link_loss_s

    @property
    def last_rx_ms(self) -> int | None:
        if self.last_rx <= 0:
            return None
        return int((time.monotonic() - self.last_rx) * 1000)

    # -- boucles -------------------------------------------------------
    def _reader_loop(self) -> None:
        while not self._closing.is_set():
            try:
                data = self.transport.read(0.05)
            except Exception:  # noqa: BLE001 - port disparu : on sort proprement
                self._closing.set()
                break
            if not data:
                continue
            frames, _errors = self._parser.feed(data)
            if frames:
                now = time.monotonic()
                with self._cond:
                    self.last_rx = now
                for frame in frames:
                    self._dispatch(frame)

    def _dispatch(self, frame: Frame) -> None:
        with self._cond:
            self.frames_rx += 1
            self.last_rx = time.monotonic()
            if frame.type == p.T_ACK:
                self._acks[frame.seq] = ("ack", 0)
                self._cond.notify_all()
                return
            if frame.type == p.T_NACK:
                code = frame.payload[0] if frame.payload else p.ERR_INTERNAL
                self._acks[frame.seq] = ("nack", code)
                self._cond.notify_all()
                return
            if frame.type == p.T_STATUS and len(frame.payload) >= 30:
                self.status = MountStatus.parse(frame.payload)
                self.estop = self.status.estop
            self._replies.setdefault(frame.seq, []).append(frame)
            self._cond.notify_all()
        if self.on_frame is not None:
            try:
                self.on_frame(frame)
            except Exception:  # noqa: BLE001 - un callback ne doit pas tuer le lecteur
                pass

    def _heartbeat_loop(self) -> None:
        counter = 0
        while not self._closing.wait(self.heartbeat_s):
            try:
                counter = (counter + 1) & 0xFFFF
                self.send_notify(p.T_HEARTBEAT, counter.to_bytes(2, "little"))
            except LinkError:
                pass

    # -- primitives ----------------------------------------------------
    def _next_seq(self) -> int:
        with self._cond:
            seq = self._seq
            self._seq = (self._seq + 1) & 0xFF
            return seq

    def send_notify(self, mtype: int, payload: bytes = b"") -> None:
        self.transport.write(Frame(mtype, 0, 0, payload).encode())

    def request(
        self,
        mtype: int,
        payload: bytes = b"",
        await_type: int | None = None,
        await_timeout: float = 1.0,
        flags: int = p.FLAG_ACK_REQ,
    ) -> Frame | None:
        """Envoie une commande, attend ACK/NACK puis éventuellement un résultat."""
        seq = self._next_seq()
        with self._cond:
            self._acks.pop(seq, None)
            self._replies.pop(seq, None)

        acknowledged = False
        for attempt in range(self.retries + 1):
            self.transport.write(Frame(mtype, flags, seq, payload).encode())
            deadline = time.monotonic() + self.ack_timeout_s
            with self._cond:
                while seq not in self._acks:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._cond.wait(remaining)
                state = self._acks.get(seq)
            if state is None:
                if attempt == self.retries:
                    self.link_errors += 1
                    raise LinkError(
                        f"pas d'accusé pour le type 0x{mtype:02X} (seq {seq})"
                    )
                continue
            kind, code = state
            if kind == "nack":
                raise MotorError(code)
            acknowledged = True
            break

        if not acknowledged or await_type is None:
            return None

        deadline = time.monotonic() + await_timeout
        with self._cond:
            while True:
                frames = self._replies.get(seq, [])
                for frame in frames:
                    if frame.type == await_type:
                        frames.remove(frame)
                        return frame
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise LinkError(
                        f"pas de réponse 0x{await_type:02X} (seq {seq})"
                    )
                self._cond.wait(remaining)

    def wait_for(self, mtype: int, timeout: float) -> Frame:
        """Attend une trame non sollicitée d'un type donné (toutes séquences)."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                for seq, frames in self._replies.items():
                    for frame in frames:
                        if frame.type == mtype:
                            frames.remove(frame)
                            return frame
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise LinkError(f"pas de trame 0x{mtype:02X}")
                self._cond.wait(remaining)


# ----------------------------------------------------------------------
# Utilisation « contrôleur moteur »
# ----------------------------------------------------------------------
class MotorLink(DeviceLink):
    def __init__(
        self,
        transport: Transport,
        ack_timeout_s: float = 0.15,
        retries: int = 3,
        heartbeat_s: float = 0.5,
        link_loss_s: float = 2.0,
    ) -> None:
        super().__init__(transport, ack_timeout_s, retries, link_loss_s, heartbeat_s)

    def hello(self, timeout: float = 1.0) -> Frame | None:
        payload = bytes([p.VER, 1, 0, 0])
        return self.request(
            p.T_HELLO, payload, await_type=p.T_HELLO_ACK, await_timeout=timeout
        )

    def ping(self, timeout: float = 1.0) -> Frame | None:
        return self.request(p.T_PING, b"", await_type=p.T_PONG, await_timeout=timeout)

    def set_limits(
        self, ad_min: int, ad_max: int, dec_min: int, dec_max: int
    ) -> None:
        self.request(
            p.T_SET_LIMITS, p.encode_set_limits(ad_min, ad_max, dec_min, dec_max)
        )

    def move(
        self,
        target_ad: int,
        target_dec: int,
        axis_mask: int = p.AXIS_BOTH,
        max_rate: int = 800,
        accel: int = 400,
        ttl_ms: int = 1000,
        timeout: float = 120.0,
    ) -> Frame:
        payload = p.encode_move(axis_mask, target_ad, target_dec, max_rate, accel, ttl_ms)
        self.request(p.T_MOVE, payload)
        return self.wait_for(p.T_MOVE_DONE, timeout)

    def home(self, axis_mask: int = p.AXIS_BOTH, timeout: float = 240.0) -> Frame:
        payload = p.encode_home(axis_mask, 400, 100)
        self.request(p.T_HOME, payload)
        return self.wait_for(p.T_HOME_DONE, timeout)

    def stop(self, axis_mask: int = p.AXIS_BOTH) -> Frame:
        self.request(p.T_STOP, p.encode_stop(axis_mask, 1))
        return self.wait_for(p.T_STOP_DONE, timeout=30.0)

    def set_track(self, rate_ad: int = 0, rate_dec: int = 0) -> None:
        self.request(
            p.T_SET_TRACK, p.encode_set_track(p.AXIS_BOTH, rate_ad, rate_dec)
        )

    def stop_track(self) -> None:
        self.request(p.T_TRACK_STOP, p.encode_track_stop(p.AXIS_BOTH))

    def get_status(self, timeout: float = 1.0) -> MountStatus | None:
        self.request(p.T_GET_STATUS, b"", await_type=p.T_STATUS, await_timeout=timeout)
        return self.status

    def emergency_stop(self) -> None:
        self.estop = True
        self.request(p.T_ESTOP, b"")

    def clear_estop(self) -> None:
        self.request(p.T_CLEAR_ESTOP, b"")
        self.estop = False
