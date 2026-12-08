"""RED: serve-web-remote streams scene frames over WebSocket and takes input.

A thin client connects, receives one command-buffer frame per tick plus
on-demand frames after its input snapshots arrive, and sends
``{"type": "input", "snapshot": {...}}`` messages that reach the app's
InputManager. No Pyodide anywhere.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from luvatrix_core.platform.web.remote_server import (
    RemoteSceneServer,
    build_websocket_app,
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

    # First message is a ready frame with the app manifest.
    import asyncio

    async def run():
        await handler(ws)
        return None

    # Drive a few ticks.
    asyncio.get_event_loop()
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