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
        # Mirror the shim context: RemoteTarget.resize() updates these in
        # place, and the app's frames must echo them.
        class _Ctx:
            pass

        self.ctx = _Ctx()
        self.ctx.width = width
        self.ctx.height = height

    def loop_browser(self, dt):
        payload = self._input_provider()
        key = str(payload.get("key_last", ""))
        if payload.get("key_state") == "down" and len(key) == 1:
            self.typed += key
        if payload.get("left_clicked"):
            self.clicks += 1
        return {
            "headers": [1, 0, 4, 0],
            "floats": [0.0, 0.0, self.ctx.width, self.ctx.height, 1.0, 1.0, 1.0, 1.0],
            "strings": [f"typed={self.typed} clicks={self.clicks}"],
            "width": self.ctx.width,
            "height": self.ctx.height,
            "dpr": getattr(self.ctx, "device_pixel_ratio", None) or 1,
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


def test_composer_rect_hint_duck_types_app_hook(tmp_path: Path) -> None:
    """The client's synchronous focus path needs the composer rect on frames."""
    app_dir = _write_fixture_app(tmp_path)
    server = RemoteSceneServer(app_dir)
    server.tick(0.016)
    server.collect_frames()
    # No hook -> no rect.
    assert server.composer_rect_hint() is None

    app = server.target._app
    app.remote_composer_rect = lambda: [24, 129, 311, 98]
    assert server.composer_rect_hint() == [24.0, 129.0, 311.0, 98.0]

    # Malformed hooks must degrade to None, never kill a tick.
    app.remote_composer_rect = lambda: "not-a-rect"
    assert server.composer_rect_hint() is None
    def _boom():
        raise RuntimeError("boom")
    app.remote_composer_rect = _boom
    assert server.composer_rect_hint() is None


def test_client_focuses_proxy_in_gesture_and_never_blurs(tmp_path: Path) -> None:
    """iOS focus reliability contract, asserted on the built client."""
    from luvatrix_core.platform.web.remote_server import build_remote_client

    out = Path(build_remote_client(tmp_path / "client"))
    glue = (out / "client.js").read_text(encoding="utf-8")
    # Synchronous in-gesture focus: the touchend listener hit-tests the rect.
    assert 'canvas.addEventListener(\n  "touchend"' in glue
    assert "input.toScene" in glue
    assert "keyboard.focus()" in glue
    # Never blur from a snapshot: the old frame-driven blur stranded users
    # with a closed keyboard mid-draft.
    assert "keyboard.blur()" not in glue
    # The proxy rides over the composer rect (pointer-events: none keeps
    # taps on the canvas for scene hit-testing).
    assert "positionProxyOverComposer" in glue


def test_client_assets_are_cache_busted_and_no_store(tmp_path: Path) -> None:
    """A live preview must never serve a stale script to iOS Safari."""
    from luvatrix_core.platform.web.remote_server import build_remote_client

    out = Path(build_remote_client(tmp_path / "client"))
    html = (out / "index.html").read_text(encoding="utf-8")
    glue = (out / "client.js").read_text(encoding="utf-8")
    # Versioned asset URLs: the hash changes whenever input.js or the glue does.
    assert "src=\"./client.js?v=" in html
    assert "from \"./input.js?v=" in glue
    src = Path(
        "luvatrix_core/platform/web/remote_server.py"
    ).read_text(encoding="utf-8")
    assert 'self.send_header("Cache-Control", "no-store")' in src


def test_format_input_log_line_filters_and_serializes() -> None:
    """The raw snapshot logger: signal-bearing snapshots only, composer_value first."""
    from luvatrix_core.platform.web.remote_server import format_input_log_line

    # Idle heartbeat snapshot -> not worth a line.
    assert format_input_log_line({"mouse_x": 1.0}, now=1700000000.0) is None
    # A typing snapshot keeps composer_value + key events for correlation.
    line = format_input_log_line(
        {
            "composer_value": "ab",
            "key_events": [{"key": "a", "state": "down"}, {"key": "a", "state": "down"}],
            "touch_count": 0,
        },
        now=1700000000.0,
    )
    assert line is not None and line.endswith("\n")
    parsed = json.loads(line)
    assert parsed["composer_value"] == "ab"
    assert parsed["key_events"] == [{"key": "a", "state": "down"}, {"key": "a", "state": "down"}]
    assert parsed["ts"].startswith("2023-11-14T22:13:20")
    # A click-only snapshot is logged too (tap dedup diagnosis).
    assert format_input_log_line({"left_clicked": True}, now=1.0) is not None
    # Null composer_value still logs when keys are present (blur diagnosis).
    assert format_input_log_line({"composer_value": None, "key_events": [{"key": "x", "state": "down"}]}, now=1.0) is not None


def test_serve_web_remote_serves_app_assets_under_app_prefix(tmp_path: Path) -> None:
    """The /app/ route serves the app's own assets (fonts, icons) for @font-face."""
    import http.client

    app_dir = _write_fixture_app(tmp_path)
    (app_dir / "assets").mkdir()
    (app_dir / "assets" / "Switzer-400.ttf").write_bytes(b"fake-ttf-bytes")
    port = _start_remote_server(app_dir)
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/app/assets/Switzer-400.ttf")
    response = conn.getresponse()
    body = response.read()
    assert response.status == 200, response.status
    assert body == b"fake-ttf-bytes"
    assert response.getheader("Cache-Control") == "no-store"

    # Traversal out of the app dir must not serve files.
    conn.request("GET", "/app/../../../../etc/hostname")
    traversal = conn.getresponse()
    traversal.read()
    assert traversal.status == 404, traversal.status
    conn.close()


def test_resolve_scene_size_is_pure_and_clamped() -> None:
    """RED: scene size is a pure function of the reported device metrics.

    Identical metrics must always resolve identically (no clocks, counters,
    or hidden state); junk metrics clamp to sane sizes; devicePixelRatio and
    safe-area insets never change the scene (the scene is CSS px; DPR scales
    only the client's canvas backing store).
    """
    from luvatrix_core.platform.web.remote_server import resolve_scene_size

    metrics = {
        "viewport": {"width": 390.4, "height": 664.2},
        "devicePixelRatio": 3,
        "touch": True,
        "safeArea": {"top": 59, "bottom": 34, "left": 0, "right": 0},
    }
    first = resolve_scene_size(metrics)
    second = resolve_scene_size(metrics)
    assert first == (390, 664), first
    assert first == second, "identical metrics must resolve identically"
    # DPR never changes the scene; only the client's backing store scales.
    assert resolve_scene_size({**metrics, "devicePixelRatio": 1}) == first
    assert resolve_scene_size({**metrics, "devicePixelRatio": 3}) == first
    # Junk metrics clamp instead of crashing.
    assert resolve_scene_size({"viewport": {"width": -5, "height": 0}}) == (1, 1)
    assert resolve_scene_size({"viewport": {"width": 99999, "height": 99999}})[0] <= 16384
    assert resolve_scene_size({}) == (402, 874), "no metrics falls back to the CLI default"


def test_hello_metrics_size_the_session_scene(tmp_path: Path) -> None:
    """RED: a hello with device metrics sizes that connection's app instance."""
    port = _start_remote_server(_write_fixture_app(tmp_path))
    client = _RawWsClient("127.0.0.1", port)
    try:
        client.send_text(json.dumps({
            "type": "hello",
            "metrics": {
                "viewport": {"width": 390, "height": 664},
                "devicePixelRatio": 3,
                "touch": True,
                "safeArea": {"top": 59, "bottom": 34, "left": 0, "right": 0},
            },
        }))
        frames = client.recv_frames(1.2)
        sized = [(json.loads(text).get("frame") or {}) for _, _, text in frames]
        sizes = {(f.get("width"), f.get("height")) for f in sized}
        assert (390, 664) in sizes, f"hello-sized frames missing; got sizes {sizes}"
    finally:
        client.close()


def test_two_clients_get_independent_metric_sized_sessions(tmp_path: Path) -> None:
    """RED: each connection owns its app instance — no cross-session state."""
    port = _start_remote_server(_write_fixture_app(tmp_path))
    phone = _RawWsClient("127.0.0.1", port)
    desktop = _RawWsClient("127.0.0.1", port)
    try:
        phone.send_text(json.dumps({"type": "hello", "metrics": {"viewport": {"width": 390, "height": 844}}}))
        desktop.send_text(json.dumps({"type": "hello", "metrics": {"viewport": {"width": 1920, "height": 1080}}}))
        phone_frames = [(json.loads(text).get("frame") or {}) for _, _, text in phone.recv_frames(1.2)]
        desktop_frames = [(json.loads(text).get("frame") or {}) for _, _, text in desktop.recv_frames(0.6)]
        phone_sizes = {(f.get("width"), f.get("height")) for f in phone_frames}
        desktop_sizes = {(f.get("width"), f.get("height")) for f in desktop_frames}
        assert (390, 844) in phone_sizes, f"phone session not sized; got {phone_sizes}"
        assert (1920, 1080) in desktop_sizes, f"desktop session not sized; got {desktop_sizes}"
        # Typing in the desktop session must not leak into the phone session.
        desktop.send_text(json.dumps({"type": "input", "snapshot": {"key_last": "z", "key_state": "down"}}))
        phone.recv_frames(0.4)
        leaked = [text for _, _, text in phone.recv_frames(0.6)]
        assert not any("typed=z" in text for text in leaked), "session state leaked across clients"
    finally:
        phone.close()
        desktop.close()


def test_viewport_snapshot_resizes_the_session_scene(tmp_path: Path) -> None:
    """RED: an input snapshot's viewport re-layouts the same session."""
    port = _start_remote_server(_write_fixture_app(tmp_path))
    client = _RawWsClient("127.0.0.1", port)
    try:
        client.send_text(json.dumps({"type": "hello", "metrics": {"viewport": {"width": 390, "height": 844}}}))
        client.recv_frames(0.8)
        client.send_text(json.dumps({
            "type": "input",
            "snapshot": {"viewport": {"width": 390, "height": 664}},
        }))
        frames = [(json.loads(text).get("frame") or {}) for _, _, text in client.recv_frames(1.2)]
        sizes = {(f.get("width"), f.get("height")) for f in frames}
        assert (390, 664) in sizes, f"viewport resize missing from frames; got {sizes}"
    finally:
        client.close()


def test_websocket_handshake_is_http_1_1_for_webkit(tmp_path: Path) -> None:
    """RED: WebKit/Safari rejects WebSocket upgrades answered over HTTP/1.0.

    BaseHTTPRequestHandler defaults to protocol_version HTTP/1.0, and the
    upgrade status line then reads "HTTP/1.0 101" — Chrome tolerates it but
    WebKit (real Safari) fails the handshake with "Server ignored WebSocket
    handshake". RFC 6455 requires HTTP/1.1.
    """
    port = _start_remote_server(_write_fixture_app(tmp_path))
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall(
            (
                "GET /ws HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(4096)
            if not chunk:
                break
            head += chunk
        status_line = head.split(b"\r\n", 1)[0].decode()
        assert status_line.startswith("HTTP/1.1 101"), (
            f"upgrade must be answered over HTTP/1.1, got {status_line!r}"
        )
    finally:
        sock.close()


def test_viewport_snapshot_carries_dpr_to_the_session_ctx(tmp_path: Path) -> None:
    """RED: the app's layout needs the client's devicePixelRatio.

    The crispness fix (device-pixel-grid snapped fits) lives app-side; the
    runtime must deliver the reported DPR to the session's app context at
    hello time and on every viewport resize, so the fit can quantize to the
    real device grid (dpr 3 on iPhone) instead of a default of 1.
    """
    port = _start_remote_server(_write_fixture_app(tmp_path))
    client = _RawWsClient("127.0.0.1", port)
    try:
        client.send_text(json.dumps({
            "type": "hello",
            "metrics": {"viewport": {"width": 390, "height": 844}, "devicePixelRatio": 3, "touch": True, "safeArea": {}},
        }))
        frames = [(json.loads(text).get("frame") or {}) for _, _, text in client.recv_frames(1.2)]
        assert any(f.get("dpr") == 3 for f in frames), "hello dpr must reach the app ctx"
        client.send_text(json.dumps({
            "type": "input",
            "snapshot": {"viewport": {"width": 390, "height": 350, "devicePixelRatio": 3}},
        }))
        frames = [(json.loads(text).get("frame") or {}) for _, _, text in client.recv_frames(1.2)]
        assert any(f.get("dpr") == 3 and f.get("height") == 350 for f in frames), (
            "viewport snapshots must carry the dpr through the resize"
        )
    finally:
        client.close()


def test_frames_are_lossless_json_command_buffers(tmp_path: Path) -> None:
    """RED: nothing in the frame path is lossy-compressed.

    The blur complaint suspected lossy frames; the wire format must be raw
    JSON command buffers (text opcodes, exact IEEE-754 doubles) with no
    binary/image payloads — every float must round-trip exactly.
    """
    port = _start_remote_server(_write_fixture_app(tmp_path))
    client = _RawWsClient("127.0.0.1", port)
    try:
        client.send_text(json.dumps({
            "type": "hello",
            "metrics": {"viewport": {"width": 390, "height": 844}, "devicePixelRatio": 3, "touch": True, "safeArea": {}},
        }))
        raw_frames = [payload for _, _, payload in client.recv_frames(1.2)]
        assert raw_frames, "server sent no frames"
        for payload in raw_frames:
            for chunk in (payload[:4000], payload[-4000:]):
                assert "base64" not in chunk, "frames must not embed compressed payloads"
        parsed = [json.loads(p) for p in raw_frames]
        for message in parsed:
            frame = message.get("frame") or {}
            floats = frame.get("floats") or []
            assert all(isinstance(v, (int, float)) for v in floats), (
                "frame floats must be exact JSON numbers, not encoded images"
            )
            # Exact-double round-trip: the literal re-serializes bit-identically.
            for value in floats:
                assert float(json.dumps(value)) == value
    finally:
        client.close()
