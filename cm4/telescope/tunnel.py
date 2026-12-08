"""Côté CM4 du relais HTTP de l'ESP32 n°1 (docs/protocole-uart.md §5).

L'ESP32 n'analyse pas les réponses : il transmet méthode, chemin et corps,
et renvoie au navigateur le statut et le corps JSON reçus. Ce module fournit
la contrepartie CM4 : lecture des `HTTP_REQ`, appel du même routeur que le
serveur HTTP local (`web.handle_api`), renvoi des `HTTP_RES` fragmentés.

Il est testable sur hôte avec un `LoopbackPair`, sans UART réel.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Callable

from . import protocol as p
from .link import LinkError, Transport
from .protocol import Frame, Parser
from .service import TelescopeService

MAX_FRAGMENT = 1000


class HttpTunnelServer:
    def __init__(
        self,
        transport: Transport,
        service: TelescopeService,
        ack_timeout_s: float = 0.2,
        retries: int = 3,
    ) -> None:
        self.transport = transport
        self.service = service
        self.ack_timeout_s = ack_timeout_s
        self.retries = retries
        self._parser = Parser()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._acks: dict[int, int] = {}
        self._cond = threading.Condition()
        self._pending: list[Frame] = []
        self.requests = 0
        self.fragments_sent = 0

    # ------------------------------------------------------------------
    def start(self) -> "HttpTunnelServer":
        self._thread = threading.Thread(
            target=self._loop, name="uart-http-tunnel", daemon=True
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        while not self._stop.is_set():
            while self._pending:
                self._handle(self._pending.pop(0))
            data = self.transport.read(0.02)
            if not data:
                continue
            frames, _ = self._parser.feed(data)
            for frame in frames:
                self._handle(frame)

    # ------------------------------------------------------------------
    def _send(self, mtype: int, payload: bytes, seq: int, flags: int) -> None:
        self.transport.write(Frame(mtype, flags, seq, payload).encode())

    def _ack(self, seq: int) -> None:
        self._send(p.T_ACK, b"", seq, p.FLAG_REPLY)

    def _nack(self, seq: int, code: int) -> None:
        self._send(p.T_NACK, bytes([code]), seq, p.FLAG_REPLY)

    def _handle(self, frame: Frame) -> None:
        if frame.type == p.T_ACK:
            # acquittement d'un fragment HTTP_RES : débloque l'envoi suivant
            self.acknowledge(frame.seq)
            return
        if frame.type == p.T_PING:
            if frame.flags & p.FLAG_ACK_REQ:
                self._ack(frame.seq)
            return
        if frame.type == p.T_NODE_HELLO:
            if frame.flags & p.FLAG_ACK_REQ:
                self._ack(frame.seq)
            payload = bytes([p.VER, 1, 0, 0])
            self._send(p.T_NODE_HELLO_ACK, payload, frame.seq, p.FLAG_REPLY)
            return
        if frame.type != p.T_HTTP_REQ:
            if frame.flags & p.FLAG_ACK_REQ:
                self._nack(frame.seq, p.ERR_UNKNOWN_TYPE)
            return
        if len(frame.payload) < 3:
            self._nack(frame.seq, p.ERR_BAD_LEN)
            return

        method_byte = frame.payload[0]
        path_len = frame.payload[1] | (frame.payload[2] << 8)
        if 3 + path_len > len(frame.payload):
            self._nack(frame.seq, p.ERR_BAD_LEN)
            return
        try:
            path = frame.payload[3 : 3 + path_len].decode("utf-8")
        except UnicodeDecodeError:
            self._nack(frame.seq, p.ERR_BAD_ARG)
            return
        raw_body = frame.payload[3 + path_len :]

        if frame.flags & p.FLAG_ACK_REQ:
            self._ack(frame.seq)

        method = "GET" if method_byte == 0 else "POST"
        body: dict | None = None
        if raw_body:
            try:
                parsed = json.loads(raw_body.decode("utf-8"))
                body = parsed if isinstance(parsed, dict) else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._nack(frame.seq, p.ERR_BAD_ARG)
                return

        from .web import handle_api  # import tardif : web importe service

        status, payload = handle_api(self.service, method, path, body)
        self._send_response(frame.seq, status, payload)
        self.requests += 1

    def _send_response(self, seq: int, status: int, payload: dict) -> None:
        blob = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        header = status.to_bytes(2, "little")
        chunks = [
            blob[index : index + MAX_FRAGMENT]
            for index in range(0, len(blob), MAX_FRAGMENT)
        ] or [b""]
        # Le code de statut n'est présent que dans le premier fragment : les
        # suivants ne contiennent que la suite du corps (b"".join côté nœud).
        for index, chunk in enumerate(chunks):
            more = p.FLAG_MORE if index < len(chunks) - 1 else 0
            head = header if index == 0 else b""
            self._send_fragment(seq + index, head + chunk, more)
            self.fragments_sent += 1

    def _pump_acks(self, timeout: float) -> None:
        """Lit la liaison pendant l'attente d'un accusé.

        L'envoi fragmenté est bloquant et se déroule dans le thread de lecture
        (`_handle` appelé par `_loop`) : c'est donc ici qu'il faut continuer à
        lire les ACK, sinon ils ne seraient jamais traités.
        """
        data = self.transport.read(timeout)
        if not data:
            return
        frames, _ = self._parser.feed(data)
        for frame in frames:
            if frame.type == p.T_ACK:
                self.acknowledge(frame.seq)
            else:
                self._pending.append(frame)

    def _send_fragment(self, seq: int, payload: bytes, more: int) -> None:
        """Envoi avec accusé (stop-and-wait) : le nœud web acquitte chaque
        fragment, ce qui évite de saturer son tampon."""
        seq &= 0xFF
        for attempt in range(self.retries + 1):
            self._send(p.T_HTTP_RES, payload, seq, p.FLAG_REPLY | more)
            deadline = time.monotonic() + self.ack_timeout_s
            while time.monotonic() < deadline:
                if seq in self._acks:
                    self._acks.pop(seq, None)
                    return
                self._pump_acks(0.01)
            if seq in self._acks:
                self._acks.pop(seq, None)
                return
            if attempt == self.retries:
                raise LinkError(f"fragment {seq} non acquitté")

    def acknowledge(self, seq: int) -> None:
        """À appeler quand le nœud web envoie un ACK."""
        with self._cond:
            self._acks[seq] = 1
            self._cond.notify_all()
