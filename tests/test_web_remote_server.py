"""RED: serve-web-remote streams scene frames over WebSocket and takes input.

A thin client connects, receives one command-buffer frame per tick plus
on-demand frames after its input snapshots arrive, and sends
``{"type": "input", "snapshot": {...}}`` messages that reach the app's
InputManager. No Pyodide anywhere.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import threading
import time
from pathlib import Path

import pytest

from luvatrix_core.platform.web.remote_server import (
    RemoteSceneServer,
    build_websocket_app,
    run_remote_server,
)


def _write_fixture_app(root: Path) -> Path:
    app_dir = root / "counter_app"
    app_dir.mkdir(parents=True)
    (app_dir / "app.toml").write_text(
        'app_id = "remote.counter"\n'
        'protocol_version = "3"\n'
        'entrypoint = "app_main:create"\n'
        'platform_support = ["web"]\n',
        encoding="utf-8",
    )
    (app_dir / "app_main.py").write_text(
        """from luvatrix.app import App


class CounterApp(App):
    def __init__(self):
        self.typed = ""
        self.clicks = 0

    def init_browser(self, *, width, height, input_provider, manifest):
        self._input_provider = input_provider
        self._w = width
        self._h = height

    def loop_browser(self, dt):
        payload = self._input_provider()
        key = str(payload.get("key_last", ""))
        if payload.get("key_state") == "down" and len(key) == 1:
            self.typed += key
        if payload.get("left_clicked"):
            self.clicks += 1
        return {
            "headers": [1, 0, 4, 0],
            "floats": [0.0, 0.0, self._w, self._h, 1.0, 1.0, 1.0, 1.0],
            "strings": [f"typed={self.typed} clicks={self.clicks}"],
            "width": self._w,
            "height": self._h,
        }

    def teardown_browser(self):
        pass


def create():
    return CounterApp()
""",
        encoding="utf-8",
    )
    return app_dir


class _FakeWebSocket:
    """Minimal aiohttp-style websocket for in-process testing."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.received: dict[str, object] = {}
        self._queue: list[str] = []

    async def send_str(self, text: str) -> None:
        self.sent.append(text)

    async def receive_str(self, timeout=None):
        if self._queue:
            return self._queue.pop(0)
        raise TimeoutError("no message")

    async def close(self):
        return None

    def client_send(self, message: dict) -> None:
        self._queue.append(json.dumps(message))


def test_server_serves_client_and_streams_frames(tmp_path: Path) -> None:
    app_dir = _write_fixture_app(tmp_path)
    server = RemoteSceneServer(app_dir)
    ws = _FakeWebSocket()
    handler = build_websocket_app(server)

    # The handler drives itself per connection; here we only assert the
    # server's own tick/mailbox surface that the handler consumes.
    server.tick(0.016)
    frames = server.collect_frames()
    assert frames, "server produced no frames"
    first = frames[0]
    assert first["width"] == 402
    assert "strings" in first


def test_input_reaches_app_and_changes_frame(tmp_path: Path) -> None:
    app_dir = _write_fixture_app(tmp_path)
    server = RemoteSceneServer(app_dir)
    server.tick(0.016)
    server.push_input({"key_last": "h", "key_state": "down"})
    server.tick(0.016)
    frames = server.collect_frames()
    joined = json.dumps(frames)
    assert "typed=h" in joined

    server.push_input({"left_clicked": True})
    server.tick(0.016)
    frames = server.collect_frames()
    assert "clicks=1" in json.dumps(frames)


def test_http_page_is_pyodide_free(tmp_path: Path) -> None:
    app_dir = _write_fixture_app(tmp_path)
    server = RemoteSceneServer(app_dir)
    html = server.client_html()
    assert "pyodide" not in html.lower()
    assert "WebSocket" in html


def test_server_emits_focus_input_when_app_reports_it(tmp_path: Path) -> None:
    """The frame protocol carries focusInput so the client can open the OS keyboard."""
    app_dir = _write_fixture_app(tmp_path)
    server = RemoteSceneServer(app_dir)
    server.tick(0.016)
    server.collect_frames()
    # The fixture app does not implement remote_focus_input -> no flag.
    assert server.focus_input_hint() is False

    # Grant the app the hint method and watch the server pick it up.
    app = server.target._app
    app.remote_focus_input = lambda: True
    assert server.focus_input_hint() is True
    app.remote_focus_input = lambda: False
    assert server.focus_input_hint() is False


class _RawWsClient:
    """Minimal RFC 6455 client for exercising the real socket transport."""

    def __init__(self, host: str, port: int, *, piggyback: bytes | None = None) -> None:
        self._sock = socket.create_connection((host, port), timeout=5.0)
        self._buf = b""
        key = base64.b64encode(os.urandom(16)).decode()
        request = (
            f"GET /ws HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode()
        self._sock.sendall(request + (piggyback or b""))
        response = self._read_headers()
        assert b" 101 " in response.split(b"\r\n")[0], response

    def _read_headers(self) -> bytes:
        while b"\r\n\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                break
            self._buf += chunk
        head, self._buf = self._buf.split(b"\r\n\r\n", 1)
        return head

    def send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def close(self) -> None:
        self._sock.close()

    def recv_frames(self, duration: float) -> list[tuple[int, bool, str]]:
        """Collect (opcode, masked, text) frames until the duration elapses."""
        frames: list[tuple[int, bool, str]] = []
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            self._sock.settimeout(max(0.05, deadline - time.monotonic()))
            try:
                opcode, masked, payload = self._read_frame()
            except TimeoutError:
                continue
            except ConnectionError:
                break
            frames.append((opcode, masked, payload.decode("utf-8", errors="replace")))
        return frames

    def _read_frame(self) -> tuple[int, bool, bytes]:
        header = self._recv_exact(2)
        opcode = header[0] & 0x0F
        masked = bool(header[1] & 0x80)
        length = header[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]
        mask = self._recv_exact(4) if masked else b"\x00\x00\x00\x00"
        payload = bytearray(self._recv_exact(length))
        for i in range(len(payload)):
            payload[i] ^= mask[i % 4]
        return opcode, masked, bytes(payload)

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("socket closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out


def _masked_frame(text: str) -> bytes:
    """Build a masked client text frame without sending it (for piggyback tests)."""
    payload = text.encode("utf-8")
    mask = os.urandom(4)
    header = bytearray([0x81])
    length = len(payload)
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    header.extend(mask)
    return bytes(header) + bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _start_remote_server(app_dir: Path) -> int:
    port = _free_port()
    thread = threading.Thread(
        target=run_remote_server,
        args=(app_dir,),
        kwargs={"host": "127.0.0.1", "port": port},
        daemon=True,
    )
    thread.start()
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return port
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("remote server did not start")


def test_remote_server_sends_unmasked_rfc6455_frames(tmp_path: Path) -> None:
    port = _start_remote_server(_write_fixture_app(tmp_path))
    client = _RawWsClient("127.0.0.1", port)
    try:
        frames = client.recv_frames(0.6)
        assert frames, "server sent no frames"
        for opcode, masked, _ in frames:
            assert opcode == 0x1, f"expected text frames, got opcode {opcode}"
            assert not masked, "server frames must be unmasked per RFC 6455"
    finally:
        client.close()


def test_long_masked_input_round_trips(tmp_path: Path) -> None:
    port = _start_remote_server(_write_fixture_app(tmp_path))
    client = _RawWsClient("127.0.0.1", port)
    try:
        message = json.dumps(
            {
                "type": "input",
                "snapshot": {"key_last": "k", "key_state": "down", "padding": "x" * 200},
            }
        )
        assert len(message) > 126
        client.send_text(message)
        frames = client.recv_frames(1.0)
        joined = "".join(text for _, _, text in frames)
        assert "typed=k" in joined, "long masked input snapshot did not reach the app"
    finally:
        client.close()


def test_input_sent_with_handshake_is_not_swallowed(tmp_path: Path) -> None:
    port = _start_remote_server(_write_fixture_app(tmp_path))
    piggyback = _masked_frame(
        json.dumps({"type": "input", "snapshot": {"key_last": "k", "key_state": "down"}})
    )
    client = _RawWsClient("127.0.0.1", port, piggyback=piggyback)
    try:
        frames = client.recv_frames(1.0)
        joined = "".join(text for _, _, text in frames)
        assert "typed=k" in joined, "frame sent with the upgrade was swallowed by request buffering"
    finally:
        client.close()


def test_frames_stream_without_client_input(tmp_path: Path) -> None:
    port = _start_remote_server(_write_fixture_app(tmp_path))
    client = _RawWsClient("127.0.0.1", port)
    try:
        frames = client.recv_frames(0.6)
        assert len(frames) >= 3, f"expected continuous ticks, got {len(frames)} frames"
    finally:
        client.close()


def test_serve_web_remote_serves_built_client_page(tmp_path: Path) -> None:
    import http.client

    port = _start_remote_server(_write_fixture_app(tmp_path))
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/?dev=taps")
    response = conn.getresponse()
    body = response.read().decode("utf-8")
    conn.close()
    assert response.status == 200, response.status
    assert "stage" in body, "client page does not mount the canvas stage"
    assert "pyodide" not in body.lower(), "served client page must stay Pyodide-free"

def test_composer_value_survives_key_event_reapplication(tmp_path: Path) -> None:
    """iOS ships committed text (composer_value) next to double-fired key events.

    The shim re-applies the payload through ``apply_hdi_events`` once for the
    full snapshot and again for the key-event pass; that second pass must not
    wipe the composer_value the first pass just set (the presence guard).
    """
    from luvatrix_core.platform.web.python_shim.luvatrix.app import BrowserAppContext, InputManager

    app_dir = _write_fixture_app(tmp_path)
    server = RemoteSceneServer(app_dir)
    server.tick(0.016)
    server.push_input(
        {
            "composer_value": "ab",
            "key_events": [
                {"key": "a", "state": "down"},
                {"key": "a", "state": "down"},
                {"key": "b", "state": "down"},
            ],
        }
    )
    server.tick(0.016)
    ctx = BrowserAppContext(
        width=1,
        height=1,
        input_provider=lambda: dict(server.target._input_payload),
        manifest={},
    )
    manager = InputManager(ctx)
    state = manager.snapshot()
    assert getattr(state, "composer_value", None) == "ab"

    # A blurred proxy ships composer_value=null -> the app falls back to keys.
    server.push_input({"composer_value": None, "key_events": [{"key": "c", "state": "down"}]})
    server.tick(0.016)
    state = manager.snapshot()
    assert getattr(state, "composer_value", None) is None
    assert str(getattr(state, "key_last", "")) == "c"
