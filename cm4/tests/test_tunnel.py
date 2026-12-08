"""Relais HTTP de l'ESP32 n°1 côté CM4 (docs/protocole-uart.md §5)."""

from __future__ import annotations

import json
import threading
import time

import pytest

from telescope import protocol as p
from telescope.link import LoopbackPair
from telescope.protocol import Frame, Parser
from telescope.tunnel import HttpTunnelServer


class StubService:
    """Service minimal : le tunnel ne teste que le transport et le routage."""

    sim = True
    _started_at = time.monotonic()

    class _Motor:
        status = None
        linked = True

    motor = _Motor()

    def state(self) -> dict:
        return {"system": {"state": "IDLE"}, "trailer": "x" * 2500}


def make_request(method: int, path: str, body: dict | None = None) -> bytes:
    raw_path = path.encode()
    payload = (
        bytes([method])
        + len(raw_path).to_bytes(2, "little")
        + raw_path
        + (json.dumps(body).encode() if body else b"")
    )
    return Frame(p.T_HTTP_REQ, p.FLAG_ACK_REQ, 1, payload).encode()


def test_get_state_roundtrip_and_fragmentation():
    pair = LoopbackPair()
    tunnel = HttpTunnelServer(pair.a, StubService()).start()
    responses: list[Frame] = []
    parser = Parser()
    stop = threading.Event()

    def node() -> None:
        """Joue le rôle de l'ESP32 : acquitte les fragments et les collecte."""
        while not stop.is_set():
            data = pair.b.read(0.02)
            if not data:
                continue
            frames, _ = parser.feed(data)
            for frame in frames:
                if frame.type == p.T_HTTP_RES:
                    responses.append(frame)
                    pair.b.write(Frame(p.T_ACK, p.FLAG_REPLY, frame.seq).encode())

    thread = threading.Thread(target=node, daemon=True)
    thread.start()
    try:
        pair.b.write(make_request(0, "/api/state"))
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if responses and not (responses[-1].flags & p.FLAG_MORE):
                break
            time.sleep(0.02)
    finally:
        stop.set()
        thread.join(timeout=1.0)
        tunnel.stop()

    assert responses, "aucune réponse HTTP_RES"
    assert len(responses) >= 3  # 2500+ octets => plusieurs fragments
    payload = b"".join(frame.payload for frame in responses)
    status = int.from_bytes(payload[:2], "little")
    body = json.loads(payload[2:].decode())
    assert status == 200
    assert body["system"]["state"] == "IDLE"
    assert len(body["trailer"]) == 2500
    # seul le dernier fragment est sans MORE
    more_flags = [bool(frame.flags & p.FLAG_MORE) for frame in responses]
    assert more_flags[-1] is False
    assert all(more_flags[:-1])


def test_unknown_route_returns_404_json():
    pair = LoopbackPair()
    tunnel = HttpTunnelServer(pair.a, StubService()).start()
    responses: list[Frame] = []
    parser = Parser()
    stop = threading.Event()

    def node() -> None:
        while not stop.is_set():
            data = pair.b.read(0.02)
            if not data:
                continue
            frames, _ = parser.feed(data)
            for frame in frames:
                if frame.type == p.T_HTTP_RES:
                    responses.append(frame)
                    pair.b.write(Frame(p.T_ACK, p.FLAG_REPLY, frame.seq).encode())

    thread = threading.Thread(target=node, daemon=True)
    thread.start()
    try:
        pair.b.write(make_request(1, "/api/inexistant", {"a": 1}))
        deadline = time.monotonic() + 5.0
        while not responses and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        stop.set()
        thread.join(timeout=1.0)
        tunnel.stop()

    assert responses
    payload = b"".join(frame.payload for frame in responses)
    assert int.from_bytes(payload[:2], "little") == 404
    body = json.loads(payload[2:].decode())
    assert body["error"]["code"] == "NOT_FOUND"


def test_bad_body_is_nacked():
    pair = LoopbackPair()
    tunnel = HttpTunnelServer(pair.a, StubService(), retries=1).start()
    raw_path = b"/api/state"
    payload = (
        bytes([1]) + len(raw_path).to_bytes(2, "little") + raw_path + b"{pas du json"
    )
    try:
        pair.b.write(Frame(p.T_HTTP_REQ, p.FLAG_ACK_REQ, 4, payload).encode())
        parser = Parser()
        deadline = time.monotonic() + 3.0
        nacked = False
        while time.monotonic() < deadline and not nacked:
            frames, _ = parser.feed(pair.b.read(0.02))
            nacked = any(
                frame.type == p.T_NACK and frame.payload[:1] == bytes([p.ERR_BAD_ARG])
                for frame in frames
            )
    finally:
        tunnel.stop()
    assert nacked
